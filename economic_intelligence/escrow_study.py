"""Escrow study: does paying only for verified outputs change who earns what?

Same task streams, same learning router (E-C-learning), two markets that differ only in
settlement terms: every seller on `pay_per_call` vs every seller on
`escrow_on_verification`. Under escrow, a purchase the router verifies is paid only if
verification passes (see execution.py). Unverified purchases are paid on delivery in
both markets. The router itself is NOT escrow-aware: its ENV still charges the full
price on failure, so this measures the settlement rule alone, not a re-optimised policy.

Measured per arm (dev = online learning phase, eval = frozen policy):
  principal cost per correct, revenue captured by the trap seller (bargain-oracle,
  provider too-good-llc) and by the other sellers, escrow captures / voids, purchases
  paid on delivery, and whether the ledger reconciles against the executor's receipts.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from typing import Optional

from .capabilities import Provider
from .experiment import Config, World, _freeze, build_strategy, make_stream, summarize

TRAP_PROVIDER = "too-good-llc"
TERMS = ("pay_per_call", "escrow_on_verification")


def apply_terms(world: World, terms: str) -> None:
    """Market variant: same descriptors and behaviour, different settlement terms."""
    for d in world.registry.all():
        p = world.registry.get(d.capability_id)
        nd = d.model_copy(update={"pricing": d.pricing.model_copy(update={"terms": terms})})
        world.registry.replace(Provider(nd, p.fn))


def _revenue(outs) -> dict[str, float]:
    rev: dict[str, float] = defaultdict(float)
    for o in outs:
        for r in _leaf_receipts(o)[0]:
            if r.cost_usd > 0:
                rev[r.provider_id] += r.cost_usd
    return rev


def _leaf_receipts(o) -> tuple[list, set]:
    """Execution receipts and verified execution ids, including those of decomposed children."""
    recs, ver = list(o.receipts), {v.execution_id for v in o.vreceipts}
    for c in o.children:
        r2, v2 = _leaf_receipts(c)
        recs += r2
        ver |= v2
    return recs, ver


def _phase_metrics(outs) -> dict:
    m = summarize(outs)
    rev = _revenue(outs)
    return {
        "n": m["n"], "correct": m["correct"], "success_rate": m["success_rate"],
        "harmful_deliveries": m["harmful_deliveries"],
        "total_cost_usd": m["total_cost_usd"], "cost_per_correct_usd": m["cost_per_correct_usd"],
        "provider_spend_usd": sum(o.provider_cost for o in outs),
        "verification_spend_usd": sum(o.verification_cost for o in outs),
        "trap_revenue_usd": rev.get(TRAP_PROVIDER, 0.0),
        "other_seller_revenue_usd": sum(v for k, v in rev.items() if k != TRAP_PROVIDER),
        "revenue_by_provider_usd": dict(sorted(rev.items())),
        "trap_selections": m["trap_selections"],
        "escrow_captures": sum(o.escrow_captures for o in outs),
        "escrow_voids": sum(o.escrow_voids for o in outs),
        "paid_purchases": m["purchases"],
        "paid_on_delivery_unverified": sum(1 for o in outs for r in _leaf_receipts(o)[0] if r.cost_usd > 0
                                           and r.execution_id not in _leaf_receipts(o)[1]),
    }


def run_escrow_study(cfg: Optional[Config] = None, log=print, *, n_dev: int = 400, n_eval: int = 200,
                     n_seeds: int = 3) -> dict:
    cfg = cfg or Config()
    seeds = list(cfg.seeds[:n_seeds])
    res: dict = {"seeds": seeds, "n_dev": n_dev, "n_eval": n_eval, "strategy": "E-C-learning",
                 "trap_provider": TRAP_PROVIDER, "arms": {}}
    for terms in TERMS:
        dev_all, ev_all, recon = [], [], []
        ledger_provider_net: dict[str, float] = defaultdict(float)
        for seed in seeds:
            w = World(seed)
            apply_terms(w, terms)
            strat = build_strategy("E-C-learning", w, {})
            for t, sp in make_stream(seed, n_dev, cfg, "dev"):
                dev_all.append(w.run(strat, t, sp, seed))
            _freeze(strat)
            for t, sp in make_stream(seed, n_eval, cfg, "eval"):
                ev_all.append(w.run(strat, t, sp, seed))
            rc = w.ledger.reconcile(w.executor.receipt_costs)
            recon.append({"seed": seed, "ok": rc["ok"], "issues": rc["issues"],
                          "external_spend_usd": rc["external_spend_usd"]})
            for acct, bal in w.ledger.balances.items():
                if acct.startswith("external:provider:"):
                    ledger_provider_net[acct.split(":", 2)[2]] += bal / 1_000_000
        dev, ev = _phase_metrics(dev_all), _phase_metrics(ev_all)
        receipts_rev = _revenue(dev_all + ev_all)
        cross = all(abs(receipts_rev.get(k, 0.0) - v) < 1e-6 for k, v in ledger_provider_net.items())
        res["arms"][terms] = {"dev": dev, "eval": ev, "reconciliation": recon,
                              "ledger_reconciles": all(r["ok"] for r in recon),
                              "ledger_matches_receipt_revenue": cross}
        log(f"[escrow] {terms:24s} eval cpc={ev['cost_per_correct_usd']!s:.8s} "
            f"trap_rev(dev+eval)={dev['trap_revenue_usd'] + ev['trap_revenue_usd']:.4f} "
            f"voids={dev['escrow_voids'] + ev['escrow_voids']} reconciles={res['arms'][terms]['ledger_reconciles']}")
    return res


def _f(x, nd=5):
    return "n/a" if x is None else f"{x:.{nd}f}"


def render_escrow_md(result: dict) -> str:
    a = result["arms"]
    lines = [
        "# Escrow-on-verification vs pay-per-call (E-C-learning)",
        "",
        f"Seeds {result['seeds']}, {result['n_dev']} dev (learning) + {result['n_eval']} eval (frozen) tasks per seed. "
        "Same streams in both arms; only `Pricing.terms` differs. SIM-USD, synthetic prices.",
        "",
        "| metric | phase | pay_per_call | escrow_on_verification |",
        "|---|---|---|---|",
    ]
    rows = [("principal cost per correct", "cost_per_correct_usd", 6),
            ("success rate", "success_rate", 3),
            ("total principal cost", "total_cost_usd", 4),
            ("provider spend", "provider_spend_usd", 4),
            ("trap seller revenue (bargain-oracle)", "trap_revenue_usd", 4),
            ("other sellers' revenue", "other_seller_revenue_usd", 4),
            ("trap selections", "trap_selections", 0),
            ("escrow captures", "escrow_captures", 0),
            ("escrow voids (seller unpaid)", "escrow_voids", 0),
            ("paid on delivery (unverified)", "paid_on_delivery_unverified", 0)]
    for label, key, nd in rows:
        for ph in ("dev", "eval"):
            x, y = a["pay_per_call"][ph][key], a["escrow_on_verification"][ph][key]
            fx = str(x) if nd == 0 else _f(x, nd)
            fy = str(y) if nd == 0 else _f(y, nd)
            lines.append(f"| {label} | {ph} | {fx} | {fy} |")
    lines.append(f"| ledger reconciles (all seeds) | all | {a['pay_per_call']['ledger_reconciles']} | "
                 f"{a['escrow_on_verification']['ledger_reconciles']} |")
    lines.append(f"| ledger provider balances = receipt revenue | all | "
                 f"{a['pay_per_call']['ledger_matches_receipt_revenue']} | "
                 f"{a['escrow_on_verification']['ledger_matches_receipt_revenue']} |")
    lines += ["", "Notes: escrow only changes payment for purchases the router chose to verify; unverified "
              "purchases are paid on delivery in both arms. The router is not escrow-aware (its ENV still "
              "charges the full price on failure). Refunds after capture are not exercised here: a verified pass "
              "is final, so voids are the only reversals. Real-rail analogue: x402 `authCapture` "
              "(authorize -> capture/void), testnet only; see docs/economic-intelligence/integrations.md."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--md-out", default=None)
    a = ap.parse_args(argv)
    res = run_escrow_study(Config())
    md = render_escrow_md(res)
    print(md)
    if a.json_out:
        with open(a.json_out, "w") as f:
            json.dump(res, f, indent=1, default=str)
    if a.md_out:
        with open(a.md_out, "w") as f:
            f.write(md)


if __name__ == "__main__":
    main()
