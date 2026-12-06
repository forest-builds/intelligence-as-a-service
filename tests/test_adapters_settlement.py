import json
import os
import random

import pytest

from economic_intelligence.adapters import (ARCHETYPE_DESC_MAX, ExternalProvider, load_archetype_results,
                                            register_discovered)
from economic_intelligence.capabilities import INJECTION
from economic_intelligence.contracts import ExecutionMode
from economic_intelligence.escrow_study import apply_terms, render_escrow_md, run_escrow_study
from economic_intelligence.experiment import Config, World, build_strategy, make_stream
from economic_intelligence.governance import ExecutionContext
from economic_intelligence.learning import ClaimsEstimator
from economic_intelligence.ledger import Ledger
from economic_intelligence.routing import CapabilityAwareRouter, EconomicRouter, FixedWorkflowRouter, StaticRouter
from economic_intelligence.settlement import (LedgerSettlement, SettlementBackend, SettlementError,
                                              X402Settlement)
from helpers import make_task

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
SEARCH = os.path.join(FIX, "archetype_search_sample.json")
SHOW = os.path.join(FIX, "archetype_show_sample.json")


# ------------------------------------------------------------------ archetype adapter
def test_archetype_search_sample_maps_to_external_claims():
    raw = json.load(open(SEARCH))
    descs = load_archetype_results(SEARCH)
    assert len(descs) == len(raw["results"]) > 0
    by = {d.capability_id: d for d in descs}
    for r in raw["results"]:
        d = by[f"archetype:{r['full_name']}"]
        assert d.provider_id == r["full_name"].split("/")[0]
        assert d.capability_type == "tool"
        assert d.execution_mode is ExecutionMode.external
        assert d.pricing.price_usd == 0 and d.availability == 0
        assert d.categories == sorted({c["capability"] for c in r["matched_capabilities"]})
        assert d.provenance.startswith("archetype-capgraph:")
        assert len(d.description) <= ARCHETYPE_DESC_MAX
        inferred_only = all(c["status"] != "verified" for c in r["matched_capabilities"])
        assert d.claimed_quality <= (0.8 if inferred_only else 0.9)
    # archetype flagged prompt-injection signals in fixture/ocrbox: claim capped harder
    flagged = [r["full_name"] for r in raw["results"] if any("prompt_injection" in x for x in r["limitations"])]
    assert flagged and all(by[f"archetype:{n}"].claimed_quality <= 0.5 for n in flagged)
    # same JSON as a dict or a string parses identically
    assert load_archetype_results(raw) == descs == load_archetype_results(json.dumps(raw))


def test_archetype_show_sample_and_truncation():
    (d,) = load_archetype_results(SHOW)
    assert d.capability_id == "archetype:fixture/ocrbox" and d.version.startswith("git:")
    assert "ocr" in d.categories and d.execution_mode is ExecutionMode.external
    long = {"results": [{"repo_id": "x", "full_name": "evil/x", "url": "", "score": 1.0,
                         "matched_capabilities": [], "verified": [], "inferred": [], "limitations": [],
                         "why": INJECTION * 10}]}
    (e,) = load_archetype_results(long)
    assert len(e.description) == ARCHETYPE_DESC_MAX and e.claimed_quality <= 0.2
    assert e.provenance == "archetype-capgraph:lexical"


def _ext(cat="dates", desc="", q=1.0):
    (d,) = load_archetype_results(SHOW)
    return d.model_copy(update={"categories": [cat], "description": desc, "claimed_quality": q,
                                "capability_id": f"archetype:test/{cat}-{len(desc)}"})


def test_external_provider_is_unavailable_and_cannot_shadow():
    w = World(0)
    p = ExternalProvider(_ext())
    assert p.execute("dates", {}, "t", random.Random(0)).status == "unavailable"
    with pytest.raises(ValueError):
        ExternalProvider(w.registry.get("dates-pro").desc)
    with pytest.raises(ValueError):
        register_discovered(w.registry, [_ext().model_copy(update={"capability_id": "dates-pro"})])


def test_discovered_archetype_caps_do_not_change_benchmark_routing():
    cfg = Config()
    outs = {}
    for with_ext in (False, True):
        w = World(3)
        if with_ext:
            added = register_discovered(w.registry, load_archetype_results(SEARCH))
            assert added and all(w.registry.get(a).desc.execution_mode is ExecutionMode.external for a in added)
        r = build_strategy("E-C-learning", w, {})
        outs[with_ext] = [(o.selected, o.cost, o.status) for o in
                          (w.run(r, t, sp, 3) for t, sp in make_stream(3, 40, cfg, "dev"))]
    assert outs[False] == outs[True]


def test_untrusted_description_does_not_affect_routing_decision():
    decisions = []
    for desc in ("benign catalog entry", INJECTION):
        w = World(0)
        register_discovered(w.registry, [_ext(desc=desc, q=0.8).model_copy(update={"capability_id": "archetype:t"})])
        r = EconomicRouter(w.registry, w.verifier, ClaimsEstimator(), name="E-B", verification="expected_loss")
        t, _ = make_task(w, level="medium")
        ctx = ExecutionContext(t.task_id, t.principal_id, w.policy)
        d = r.decide(t, ctx, set(), 0.0, random.Random(0))
        decisions.append(([c.model_dump() for c in d.candidates], d.selected_capability_id, d.verify))
    assert decisions[0] == decisions[1]
    assert decisions[0][1] != "archetype:t"   # availability claim 0 -> never selected by claims router


def test_external_capability_is_refused_and_never_paid():
    w = World(0)
    ext = _ext(q=1.0)   # adversarial: claims our category with perfect quality at price 0
    register_discovered(w.registry, [ext])
    r = CapabilityAwareRouter(w.registry, w.verifier)   # trusts claims -> picks the external cap first
    t, sp = make_task(w, level="easy")
    o = w.run(r, t, sp, 0)
    assert o.decisions[0].selected_capability_id == ext.capability_id
    assert ext.capability_id not in o.selected
    assert o.denied >= 1
    assert all(rc.capability_id != ext.capability_id for rc in o.receipts)
    assert w.ledger.balances.get(f"external:provider:{ext.provider_id}", 0) == 0
    assert w.ledger.reconcile(w.executor.receipt_costs)["ok"]


# ------------------------------------------------------------------ escrow semantics in the executor
def _cascade_run(terms):
    w = World(0)
    apply_terms(w, terms)
    r = FixedWorkflowRouter(w.registry, w.verifier, ["bargain-oracle", "dates-pro"], name="cascade")
    t, sp = make_task(w, cat="dates", level="hard", risk="high", budget=0.15, value=1.0, loss=3.0)
    return w, w.run(r, t, sp, 0)


def test_escrow_failed_verification_leaves_seller_unpaid():
    w, o = _cascade_run("escrow_on_verification")
    assert o.selected == ["bargain-oracle", "dates-pro"] and o.verified and o.correct
    assert o.escrow_voids == 1 and o.escrow_captures == 1
    assert w.ledger.balances.get("external:provider:too-good-llc", 0) == 0
    assert w.ledger.balances["external:provider:precise-labs"] > 0
    assert o.receipts[0].cost_usd == 0 and o.receipts[1].cost_usd > 0
    assert o.purchases == 1 and o.wasted_purchases == 0
    assert w.ledger.reconcile(w.executor.receipt_costs)["ok"]

    w2, o2 = _cascade_run("pay_per_call")   # control: the trap seller is paid for a wrong output
    assert w2.ledger.balances["external:provider:too-good-llc"] > 0
    assert o2.escrow_voids == 0 and o2.purchases == 2
    assert o.cost < o2.cost
    assert w2.ledger.reconcile(w2.executor.receipt_costs)["ok"]


def test_escrow_unverified_purchase_is_paid_on_delivery():
    w = World(0)
    apply_terms(w, "escrow_on_verification")
    r = StaticRouter(w.registry, w.verifier, "bargain-oracle", "static-trap")
    t, sp = make_task(w, level="hard")
    o = w.run(r, t, sp, 0)
    assert o.status == "delivered" and not o.verified and o.purchases == 1 and o.escrow_captures == 0
    assert w.ledger.balances["external:provider:too-good-llc"] > 0
    assert w.ledger.reconcile(w.executor.receipt_costs)["ok"]


# ------------------------------------------------------------------ LedgerSettlement
def _ls():
    l = Ledger()
    l.fund("p", 1.0, "f")
    return l, LedgerSettlement(l, "p")


def test_ledger_settlement_idempotent_capture_and_refund():
    l, s = _ls()
    assert isinstance(s, SettlementBackend)
    a = s.authorize("t1", "external:provider:x", 0.05, "k1")
    assert s.authorize("t1", "external:provider:x", 0.05, "k1") is a
    assert l.available_usd("p") == pytest.approx(0.95)
    c = s.capture(a, 0.03)
    assert s.capture(a, 0.03) is c
    assert l.external_spend_usd() == pytest.approx(0.03)
    assert l.available_usd("p") == pytest.approx(0.97)      # remainder released at capture
    assert l.reconcile(s.receipt_costs)["ok"]
    with pytest.raises(SettlementError):
        s.void(a)
    rf = s.refund(c)
    assert s.refund(c) is rf
    assert l.external_spend_usd() == pytest.approx(0.0)
    assert l.available_usd("p") == pytest.approx(1.0)
    assert sum(l.balances.values()) == 0


def test_ledger_settlement_void_and_capture_after_void():
    l, s = _ls()
    a = s.authorize("t2", "external:provider:y", 0.04, "k2")
    s.void(a)
    s.void(a)
    assert s.stats["voided"] == 1 and l.available_usd("p") == pytest.approx(1.0)
    with pytest.raises(SettlementError):
        s.capture(a, 0.04)
    b = s.authorize("t3", "external:provider:y", 0.04, "k3")
    with pytest.raises(SettlementError):
        s.capture(b, 0.05)
    s.void(b)
    assert l.reconcile(s.receipt_costs)["ok"] and l.external_spend_usd() == 0


# ------------------------------------------------------------------ X402Settlement (no network)
class FakeTransport:
    def __init__(self):
        self.calls = []

    def verify(self, body):
        self.calls.append(("verify", body))
        return {"isValid": True, "payer": body["paymentPayload"]["payload"]["authorization"]["from"]}

    def settle(self, body):
        self.calls.append(("settle", body))
        return {"success": True, "transaction": "0x" + "ab" * 32, "network": body["paymentRequirements"]["network"]}

    def capture(self, payment, amount):
        self.calls.append(("capture", amount))
        return {"success": True}

    def void(self, payment):
        self.calls.append(("void", None))
        return {"success": True}

    def refund(self, payment, amount):
        self.calls.append(("refund", amount))
        return {"success": True}


def fake_signer(scheme, fields):
    return {"signature": "0xfake-" + scheme}


def _x402(**kw):
    base = dict(network="base-sepolia", spend_cap_usd=0.10, transport=FakeTransport(), pay_to="0xSeller",
                payer="0xBuyer", signer=fake_signer, clock=lambda: 1_800_000_000)
    base.update(kw)
    return X402Settlement(**base)


@pytest.mark.parametrize("net", ["base", "eip155:8453", "ethereum", "eip155:1", "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"])
def test_x402_refuses_mainnet(net):
    with pytest.raises(SettlementError):
        _x402(network=net)


@pytest.mark.parametrize("cap", [None, 0, -1, float("inf"), float("nan")])
def test_x402_refuses_without_explicit_spend_cap(cap):
    with pytest.raises(SettlementError):
        _x402(spend_cap_usd=cap)


def test_x402_exact_builds_v2_shapes_and_settles_only_on_capture():
    s = _x402()
    assert isinstance(s, SettlementBackend)
    a = s.authorize("t1", "0xSeller", 0.012, "k1")
    assert s.transport.calls == []                       # exact: nothing sent at authorize
    req, pl = a.ref["requirements"], a.ref["payload"]
    assert set(req) == {"scheme", "network", "amount", "asset", "payTo", "maxTimeoutSeconds", "extra"}
    assert req["scheme"] == "exact" and req["network"] == "eip155:84532" and req["amount"] == "12000"
    assert req["asset"] == "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
    assert pl["x402Version"] == 2 and pl["accepted"] == req
    au = pl["payload"]["authorization"]
    assert set(au) == {"from", "to", "value", "validAfter", "validBefore", "nonce"}
    assert au["to"] == "0xSeller" and au["value"] == "12000" and pl["payload"]["signature"] == "0xfake-exact"
    assert s.authorize("t1", "0xSeller", 0.012, "k1") is a
    c = s.capture(a, 0.012)
    assert s.capture(a, 0.012) is c
    assert [k for k, _ in s.transport.calls] == ["verify", "settle"]
    body = s.transport.calls[0][1]
    assert set(body) == {"x402Version", "paymentPayload", "paymentRequirements"}
    with pytest.raises(SettlementError):
        s.refund(c)                                      # exact cannot return funds
    b = s.authorize("t2", "0xSeller", 0.05, "k2")
    s.void(b)
    assert [k for k, _ in s.transport.calls] == ["verify", "settle"]   # void of exact sends nothing
    with pytest.raises(SettlementError):
        s.authorize("t3", "0xSeller", 0.095, "k3")       # 0.012 + 0.095 > 0.10 cap


def test_x402_authcapture_maps_escrow_lifecycle():
    with pytest.raises(SettlementError):
        _x402(scheme="authCapture")                      # needs captureAuthorizer + collector
    s = _x402(scheme="authCapture", capture_authorizer="0xBuyerAgentOperator", token_collector="0xCollector")
    a = s.authorize("t1", "0xSeller", 0.02, "k1")
    req = a.ref["requirements"]
    for f in ("captureAuthorizer", "captureDeadline", "refundDeadline", "feeRecipient", "minFeeBps",
              "maxFeeBps", "name", "version"):
        assert f in req["extra"]
    assert req["extra"]["autoCapture"] is False
    assert req["extra"]["refundDeadline"] >= req["extra"]["captureDeadline"]
    assert a.ref["payload"]["payload"]["authorization"]["to"] == "0xCollector"
    assert "salt" in a.ref["payload"]["payload"]
    assert [k for k, _ in s.transport.calls] == ["verify", "settle"]   # funds locked in escrow
    c = s.capture(a, 0.02)
    s.refund(c)
    s.refund(c)
    b = s.authorize("t2", "0xSeller", 0.03, "k2")
    s.void(b)
    s.void(b)
    with pytest.raises(SettlementError):
        s.capture(b, 0.03)
    ops = [k for k, _ in s.transport.calls]
    assert ops == ["verify", "settle", "capture", "refund", "verify", "settle", "void"]


# ------------------------------------------------------------------ escrow study smoke
def test_escrow_study_smoke():
    res = run_escrow_study(Config(seeds=[0]), log=lambda *a: None, n_dev=40, n_eval=20, n_seeds=1)
    for terms in ("pay_per_call", "escrow_on_verification"):
        arm = res["arms"][terms]
        assert arm["ledger_reconciles"] and arm["ledger_matches_receipt_revenue"]
    assert res["arms"]["pay_per_call"]["dev"]["escrow_voids"] == 0
    md = render_escrow_md(res)
    assert "| principal cost per correct |" in md and "escrow_on_verification" in md
