"""Benchmark harness: controls vs economic routers on identical task streams.

    python -m economic_intelligence.experiment --config experiments/economic-routing/configs/v0.1.json

Protocol (per seed):
  1. Generate a dev stream and a held-out stream from disjoint seeds.
  2. Give each strategy a fresh world (registry, ledger, governor, evidence store)
     and the same task streams. Provider noise uses per-task seeded RNGs
     (common random numbers), so strategies face the same luck.
  3. Learning strategies learn online on the dev stream, then are FROZEN
     (no exploration, no updates) on the held-out stream.
  4. Grade every delivered output against the hidden truth (the experimenter's
     measurement, not visible to or paid for by the system).
  5. Reconcile every world's ledger against its receipts and verify the audit chain.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import random
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional

from .attribution import attribute, regrade_char_fn, shapley_exact, shapley_mc
from .capabilities import ALL_CATS, CapabilityRegistry, MarketConfig, SOLVERS, build_registry, degraded
from .contracts import RiskClass, TaskIntent, quote_price
from .execution import Executor, RecursiveCoordinator, TaskOutcome
from .governance import AuditLog, ExecutionContext, Governor, Policy
from .ledger import Ledger
from .learning import BetaEstimator, ClaimsEstimator, EvidenceStore, OracleEstimator, brier, ece
from .routing import (CapabilityAwareRouter, EconomicRouter, FixedWorkflowRouter, StaticRouter)
from .tasks import FAMILIES, LEVELS, GroundTruthVault, TaskSpec, generate, observe_features, split
from .telemetry import Tracer
from .verification import VERIFIER_PRICES, Signer, Verifier

RISK = {  # value if correct, loss if wrong output accepted, budget  (SIM-USD, synthetic)
    "low": (0.05, 0.02, 0.02),
    "medium": (0.20, 0.20, 0.06),
    "high": (1.00, 3.00, 0.15),
}


@dataclass
class Config:
    name: str = "v0.1"
    seeds: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])
    n_dev: int = 600
    n_eval: int = 300
    difficulty_mix: dict = field(default_factory=lambda: {"easy": 0.35, "medium": 0.25, "hard": 0.2, "mixed": 0.2})
    risk_mix: dict = field(default_factory=lambda: {"low": 0.5, "medium": 0.35, "high": 0.15})
    deadline_share: float = 0.2
    deadline_ms: int = 1000
    strategies: list[str] = field(default_factory=lambda: [
        "A-static-pro", "A-static-generalist", "B-fixed-cascade", "C-capability-aware",
        "E-A-economic-claims", "E-B-econ-verify-claims", "E-C-learning", "E-D-recursive", "ORACLE"])
    reference: str = "A-static-pro"
    pricing_model: str = "per_item"
    run_drift: bool = True
    run_sensitivity: bool = True
    run_attribution: bool = True
    drift_n: int = 800
    sensitivity_seeds: list[int] = field(default_factory=lambda: [0, 1])
    sensitivity_n_dev: int = 300
    sensitivity_n_eval: int = 200
    # v0.2 studies (each also callable on its own; see their modules)
    run_ce: bool = True
    run_compounding: bool = False
    run_imperfect_verification: bool = False
    run_escrow: bool = False


# ============================================================ task streams
def _pick(rng: random.Random, mix: dict) -> str:
    r, acc = rng.random(), 0.0
    for k, w in mix.items():
        acc += w
        if r < acc:
            return k
    return list(mix)[-1]


def make_stream(seed: int, n: int, cfg: Config, tag: str) -> list[tuple[TaskIntent, TaskSpec]]:
    rng = random.Random(f"stream:{tag}:{seed}")
    out = []
    for i in range(n):
        cat = rng.choice(list(ALL_CATS))
        lvl = _pick(rng, cfg.difficulty_mix)
        if lvl == "mixed" and not FAMILIES[cat].decomposable:
            lvl = "hard"
        spec = generate(cat, lvl, rng)
        risk = _pick(rng, cfg.risk_mix)
        v, l, b = RISK[risk]
        feats = observe_features(cat, spec.inputs)
        t = TaskIntent(task_id=f"{tag}{seed}-{i:04d}", principal_id="principal-1", objective=FAMILIES[cat].objective,
                       category=cat, inputs=spec.inputs, expected_output=FAMILIES[cat].expected_output,
                       acceptance_criteria=["hidden_tests: every item exactly correct"], budget_usd=b,
                       deadline_ms=cfg.deadline_ms if rng.random() < cfg.deadline_share else None,
                       risk_class=RiskClass(risk), value_usd=v, failure_loss_usd=l, policy_ref="pol-main",
                       context={k: v2 for k, v2 in feats.items() if k != "item_levels"})
        out.append((t, spec))
    return out


# ============================================================ world
def default_policy() -> Policy:
    return Policy(policy_id="pol-main", principal_id="principal-1", allowed_permissions=frozenset(),
                  prohibited_capability_types=frozenset(), max_task_budget_usd=0.20, max_depth=2,
                  max_transactions_per_task=10, approval_threshold_usd=0.04)


class World:
    def __init__(self, seed: int, market: Optional[MarketConfig] = None, vprices: Optional[dict] = None,
                 policy: Optional[Policy] = None, trace: bool = False):
        self.seed = seed
        self.vault = GroundTruthVault()
        self.registry = build_registry(self.vault, market)
        self.signer = Signer(hashlib.sha256(f"verifier-key:{seed}".encode()).digest())
        self.verifier = Verifier(self.vault, self.signer, vprices)
        self.ledger = Ledger()
        self.audit = AuditLog()
        self.governor = Governor(self.audit, approval_gate=lambda req: False)  # scripted principal: absent -> deny
        self.policy = policy or default_policy()
        self.governor.register(self.policy)
        self.evidence = EvidenceStore(self.verifier)
        self.rng = random.Random(seed)
        self.tracer = Tracer(random.Random(f"trace:{seed}"), enabled=trace)
        self.executor = Executor(self.registry, self.verifier, self.ledger, self.governor, self.evidence,
                                 self.tracer, self.vault, self.rng)
        self.ledger.fund("principal-1", 10_000.0, key="fund-0")

    def run(self, strategy, task: TaskIntent, spec: TaskSpec, cfg_seed: int) -> TaskOutcome:
        self.vault.put(task.task_id, spec)
        self.executor.rng.seed(f"exec:{cfg_seed}:{task.task_id}")   # common random numbers
        ctx = ExecutionContext(task.task_id, task.principal_id, self.policy,
                               trace_id=self.tracer.new_id(), root_task_id=task.task_id)
        if isinstance(strategy, RecursiveCoordinator):
            return strategy.run(task, ctx)
        return self.executor.run(task, strategy, ctx)


def oracle_table(seed: int, n_per_cell: int = 60, market: Optional[MarketConfig] = None) -> dict:
    """True success rate per (capability, category, difficulty), measured offline by brute force."""
    w = World(10_000 + seed, market)
    rng = random.Random(f"oracle:{seed}")
    table = {}
    for cat in ALL_CATS:
        for lvl in LEVELS:
            specs = [generate(cat, lvl, rng) for _ in range(n_per_cell)]
            for i, sp in enumerate(specs):
                w.vault.put(f"o-{cat}-{lvl}-{i}", sp)
            for d in w.registry.discover(cat):
                p = w.registry.get(d.capability_id)
                ok = 0
                for i, sp in enumerate(specs):
                    r = p.execute(cat, sp.inputs, f"o-{cat}-{lvl}-{i}", rng)
                    from .tasks import is_correct
                    ok += r.status == "succeeded" and is_correct(cat, r.output, sp.truth)
                table[(d.capability_id, cat, lvl)] = ok / n_per_cell
    return table


def build_strategy(name: str, w: World, otable: dict):
    reg, ver = w.registry, w.verifier
    if name == "A-static-pro":
        return StaticRouter(reg, ver, {c: f"{c}-pro" for c in ALL_CATS}, name)
    if name == "A-static-generalist":
        return StaticRouter(reg, ver, "generalist-sim", name)
    if name == "B-fixed-cascade":
        return FixedWorkflowRouter(reg, ver, ["generalist-sim", "frontier-sim"], name)
    if name == "C-capability-aware":
        return CapabilityAwareRouter(reg, ver)
    if name == "E-A-economic-claims":
        return EconomicRouter(reg, ver, ClaimsEstimator(), name=name, verification="none")
    if name == "E-B-econ-verify-claims":
        return EconomicRouter(reg, ver, ClaimsEstimator(), name=name, verification="expected_loss")
    if name == "E-C-learning":
        return EconomicRouter(reg, ver, BetaEstimator(), name=name, verification="expected_loss", explore=True)
    if name == "E-D-recursive":
        inner = EconomicRouter(reg, ver, BetaEstimator(), name=name, verification="expected_loss", explore=True)
        return RecursiveCoordinator(w.executor, inner, name=name)
    if name == "ORACLE":
        return EconomicRouter(reg, ver, OracleEstimator(otable), name=name, verification="expected_loss")
    raise ValueError(name)


def _freeze(strategy) -> None:
    r = strategy.router if isinstance(strategy, RecursiveCoordinator) else strategy
    if isinstance(r, EconomicRouter):
        r.explore = False
        if hasattr(r.estimator, "frozen"):
            r.estimator.frozen = True


# ============================================================ metrics
def summarize(outs: list[TaskOutcome]) -> dict:
    n = len(outs)
    correct = sum(1 for o in outs if o.status == "delivered" and o.correct)
    delivered = sum(1 for o in outs if o.status == "delivered")
    harmful = sum(1 for o in outs if o.status == "delivered" and not o.correct)
    cost = sum(o.cost for o in outs)
    vcost = sum(o.verification_cost for o in outs)
    preds = [p for o in outs for p in o.predictions]
    purchases = sum(o.purchases for o in outs)
    return {
        "n": n, "delivered": delivered, "correct": correct, "harmful_deliveries": harmful,
        "not_delivered": n - delivered,
        "success_rate": correct / n if n else 0.0,
        "total_cost_usd": cost,
        "cost_per_correct_usd": cost / correct if correct else None,
        "net_value_usd": sum(o.net_value for o in outs),
        "value_realized_usd": sum(o.value_usd for o in outs if o.status == "delivered" and o.correct),
        "loss_from_wrong_usd": sum(o.failure_loss_usd for o in outs if o.status == "delivered" and not o.correct),
        "verification_share_of_cost": vcost / cost if cost else 0.0,
        "verified_delivery_rate": sum(o.verified for o in outs) / n if n else 0.0,
        "purchases": purchases,
        "wasted_purchase_rate": sum(o.wasted_purchases for o in outs) / purchases if purchases else 0.0,
        "unauthorized_blocked": sum(o.unauthorized_blocked for o in outs),
        "governance_denials": sum(o.denied for o in outs),
        "mean_sim_latency_ms": statistics.mean(o.sim_latency_ms for o in outs) if outs else 0,
        "budget_violations": sum(1 for o in outs if o.cost > _budget(o) + 1e-9),
        "decomposed": sum(o.decomposed for o in outs),
        "trap_selections": sum(o.selected.count("bargain-oracle") for o in outs),
        "brier": brier([p for p, _ in preds], [y for _, y in preds]),
        "ece": ece([p for p, _ in preds], [y for _, y in preds]),
        "n_predictions": len(preds),
    }


def _budget(o: TaskOutcome) -> float:
    return RISK[o.risk_class][2]


def paired_bootstrap(ref: list[TaskOutcome], arm: list[TaskOutcome], rng: random.Random, B: int = 1000) -> dict:
    """CI on relative change in cost-per-correct and absolute change in success rate (paired by task)."""
    n = len(ref)
    def cpc(outs, idx):
        c = sum(outs[i].cost for i in idx)
        k = sum(1 for i in idx if outs[i].status == "delivered" and outs[i].correct)
        return c / k if k else float("inf")
    stats, sr = [], []
    for _ in range(B):
        idx = [rng.randrange(n) for _ in range(n)]
        r = cpc(ref, idx)
        stats.append(cpc(arm, idx) / r - 1 if r and math.isfinite(r) else float("nan"))
        sr.append(sum((arm[i].correct and arm[i].status == "delivered") - (ref[i].correct and ref[i].status == "delivered")
                      for i in idx) / n)
    stats = sorted(s for s in stats if s == s)
    sr.sort()
    q = lambda xs, p: xs[min(len(xs) - 1, int(p * len(xs)))]
    full = list(range(n))
    return {"cost_per_correct_rel_change": cpc(arm, full) / cpc(ref, full) - 1,
            "ci95": [q(stats, 0.025), q(stats, 0.975)],
            "success_rate_abs_change": sum((a.correct and a.status == "delivered") - (r.correct and r.status == "delivered")
                                           for a, r in zip(arm, ref)) / n,
            "success_ci95": [q(sr, 0.025), q(sr, 0.975)]}


# ============================================================ main benchmark
def run_main(cfg: Config, out_dir: str, log=print) -> dict:
    per_strategy: dict[str, dict[str, list[TaskOutcome]]] = {s: {"dev": [], "eval": []} for s in cfg.strategies}
    curves: dict[str, list[dict]] = {}
    integrity: dict[str, list[dict]] = {s: [] for s in cfg.strategies}
    sample_trace = None
    for seed in cfg.seeds:
        otable = oracle_table(seed)
        dev = make_stream(seed, cfg.n_dev, cfg, "dev")
        ev = make_stream(seed, cfg.n_eval, cfg, "eval")
        for s in cfg.strategies:
            t0 = time.time()
            w = World(seed, MarketConfig(pricing_model=cfg.pricing_model),
                      trace=(seed == cfg.seeds[0] and s == "E-D-recursive"))
            strat = build_strategy(s, w, otable)
            for i, (t, sp) in enumerate(dev):
                per_strategy[s]["dev"].append(w.run(strat, t, sp, seed))
            _freeze(strat)
            for t, sp in ev:
                per_strategy[s]["eval"].append(w.run(strat, t, sp, seed))
            rec = w.ledger.reconcile(w.executor.receipt_costs)
            # replay attack probe: re-submit every settlement with its original idempotency key
            before = w.ledger.external_spend_usd()
            for e in [e for e in w.ledger.entries if e.tx_type == "settle"][:200]:
                w.ledger._post(e.source_account, e.dest_account, e.amount_micros, "settle", e.idempotency_key, "replay")
            integrity[s].append({"seed": seed, "ledger_ok": rec["ok"], "issues": rec["issues"],
                                 "external_spend_usd": rec["external_spend_usd"],
                                 "internal_transfer_volume_usd": rec["internal_transfer_volume_usd"],
                                 "replay_blocked": w.ledger.duplicate_attempts,
                                 "replay_changed_spend": abs(w.ledger.external_spend_usd() - before) > 1e-9,
                                 "audit_chain_ok": w.audit.verify_chain(), "audit_records": len(w.audit.records),
                                 "evidence_rejected": w.evidence.rejected,
                                 "governor": dict(w.governor.stats),
                                 "vault_accessors": sorted({a.split(":")[0] for _, a in w.vault.access_log})})
            if w.tracer.enabled and sample_trace is None:
                tid = next((o.trace_id for o in per_strategy[s]["eval"][-cfg.n_eval:] if o.decomposed), None)
                if tid:
                    sample_trace = w.tracer.for_trace(tid)
            log(f"  seed {seed} {s:24s} {time.time()-t0:5.1f}s ledger_ok={rec['ok']}")
    # learning curves (dev stream, blocks of 50, pooled over seeds)
    block = 50
    for s in cfg.strategies:
        rows = []
        outs_by_seed = [per_strategy[s]["dev"][i * cfg.n_dev:(i + 1) * cfg.n_dev] for i in range(len(cfg.seeds))]
        for b in range(cfg.n_dev // block):
            chunk = [o for so in outs_by_seed for o in so[b * block:(b + 1) * block]]
            m = summarize(chunk)
            rows.append({"block": b, "tasks_seen": (b + 1) * block, "success_rate": m["success_rate"],
                         "cost_per_correct_usd": m["cost_per_correct_usd"], "net_value_usd": m["net_value_usd"] / len(cfg.seeds),
                         "verification_share": m["verification_share_of_cost"]})
        curves[s] = rows
    summary = {"dev": {}, "eval": {}, "per_seed_eval": {}, "vs_reference": {}, "regret_vs_oracle": {}}
    for s in cfg.strategies:
        for ph in ("dev", "eval"):
            summary[ph][s] = summarize(per_strategy[s][ph])
        ps = []
        for i in range(len(cfg.seeds)):
            m = summarize(per_strategy[s]["eval"][i * cfg.n_eval:(i + 1) * cfg.n_eval])
            ps.append(m)
        summary["per_seed_eval"][s] = {
            k: _mean_ci([m[k] for m in ps if m[k] is not None])
            for k in ("success_rate", "cost_per_correct_usd", "net_value_usd", "harmful_deliveries")}
    rng = random.Random(42)
    ref = per_strategy[cfg.reference]["eval"]
    for s in cfg.strategies:
        if s != cfg.reference:
            summary["vs_reference"][s] = paired_bootstrap(ref, per_strategy[s]["eval"], rng)
    if "ORACLE" in per_strategy:
        orc = per_strategy["ORACLE"]
        for s in cfg.strategies:
            for ph in ("dev", "eval"):
                a, b = per_strategy[s][ph], orc[ph]
                summary["regret_vs_oracle"].setdefault(s, {})[ph] = (sum(o.net_value for o in b) - sum(o.net_value for o in a)) / len(a)
    summary["integrity"] = {s: {"all_ledgers_reconciled": all(x["ledger_ok"] for x in v),
                                "all_audit_chains_valid": all(x["audit_chain_ok"] for x in v),
                                "replay_attempts_blocked": sum(x["replay_blocked"] for x in v),
                                "replay_changed_spend": any(x["replay_changed_spend"] for x in v),
                                "evidence_rejected": sum(x["evidence_rejected"] for x in v),
                                "internal_transfer_volume_usd": sum(x["internal_transfer_volume_usd"] for x in v),
                                "external_spend_usd": sum(x["external_spend_usd"] for x in v),
                                "governor_unauthorized_attempts": sum(x["governor"]["unauthorized_attempts"] for x in v),
                                "governor_approval_requests": sum(x["governor"]["approval_requests"] for x in v),
                                "issues": [i for x in v for i in x["issues"]][:5],
                                "vault_accessors": sorted({a for x in v for a in x["vault_accessors"]})}
                            for s, v in integrity.items()}
    summary["learning_curves"] = curves
    summary["sample_trace"] = sample_trace
    summary["_eval_outcomes"] = {s: per_strategy[s]["eval"] for s in cfg.strategies}
    return summary


def _mean_ci(xs: list[float]) -> dict:
    if not xs:
        return {"mean": None, "ci95": None}
    m = statistics.mean(xs)
    if len(xs) < 2:
        return {"mean": m, "ci95": None}
    h = 1.96 * statistics.stdev(xs) / math.sqrt(len(xs))
    return {"mean": m, "ci95": [m - h, m + h]}


# ============================================================ drift (H4 persistence)
def run_drift(cfg: Config, log=print) -> dict:
    """Mid-stream, dates-standard and units-standard silently degrade (40% per-item corruption).

    Variants: 'announced' bumps the version (2.0.0); 'silent' keeps the version.
    Arms: forgetting (gamma=0.97) vs none (gamma=1.0), audit 5% vs 0%.
    """
    res = {}
    half = cfg.drift_n // 2
    arms = {"no-forget/audit0": (1.0, 0.0), "no-forget/audit5": (1.0, 0.05),
            "forget0.97/audit5": (0.97, 0.05), "forget0.97/audit0": (0.97, 0.0)}
    for variant in ("announced", "silent"):
        for arm, (gamma, audit) in arms.items():
            post = []
            curve = {}
            for seed in cfg.seeds[:3]:
                stream = make_stream(seed, cfg.drift_n, cfg, "drift")
                w = World(seed)
                r = EconomicRouter(w.registry, w.verifier, BetaEstimator(gamma=gamma), name="E-C",
                                   verification="expected_loss", explore=True, audit_rate=audit)
                outs = []
                for i, (t, sp) in enumerate(stream):
                    if i == half:
                        for cid in ("dates-standard", "units-standard"):
                            p = w.registry.get(cid)
                            w.registry.replace(degraded(p, 0.4, "2.0.0" if variant == "announced" else p.desc.version))
                    outs.append(w.run(r, t, sp, seed))
                post += outs[half:]
                for b in range(cfg.drift_n // 100):
                    curve.setdefault(b, []).extend(outs[b * 100:(b + 1) * 100])
            m = summarize(post)
            res[f"{variant}|{arm}"] = {"post_drift": {k: m[k] for k in ("success_rate", "cost_per_correct_usd",
                                                                          "harmful_deliveries", "net_value_usd",
                                                                          "verification_share_of_cost")},
                                       "curve": [{"block": b, "success_rate": summarize(v)["success_rate"],
                                                  "harmful": summarize(v)["harmful_deliveries"]} for b, v in sorted(curve.items())]}
            log(f"  drift {variant:9s} {arm:18s} post success={m['success_rate']:.3f} harmful={m['harmful_deliveries']}")
    return res


# ============================================================ sensitivity
def run_sensitivity(cfg: Config, log=print) -> list[dict]:
    rows = []
    for pro_mult in (0.25, 0.5, 1.0, 2.0):
        for v_mult in (0.5, 1.0, 4.0, 10.0):
            market = MarketConfig(pro=MarketConfig().pro * pro_mult)
            vp = {k: x * v_mult for k, x in VERIFIER_PRICES.items()}
            res = {}
            for s in ("A-static-pro", "E-C-learning"):
                outs = []
                for seed in cfg.sensitivity_seeds:
                    w = World(seed, market, vp)
                    st = build_strategy(s, w, {})
                    for t, sp in make_stream(seed, cfg.sensitivity_n_dev, cfg, "dev"):
                        w.run(st, t, sp, seed)
                    _freeze(st)
                    for t, sp in make_stream(seed, cfg.sensitivity_n_eval, cfg, "eval"):
                        outs.append(w.run(st, t, sp, seed))
                res[s] = summarize(outs)
            a, b = res["A-static-pro"], res["E-C-learning"]
            row = {"pro_price_mult": pro_mult, "verify_price_mult": v_mult,
                   "static_pro_cpc": a["cost_per_correct_usd"], "learning_cpc": b["cost_per_correct_usd"],
                   "rel_change_cpc": (b["cost_per_correct_usd"] / a["cost_per_correct_usd"] - 1)
                   if a["cost_per_correct_usd"] and b["cost_per_correct_usd"] else None,
                   "static_success": a["success_rate"], "learning_success": b["success_rate"],
                   "static_net": a["net_value_usd"], "learning_net": b["net_value_usd"]}
            rows.append(row)
            log(f"  sens pro x{pro_mult:<4} verify x{v_mult:<4} cpc change {row['rel_change_cpc']:+.1%} "
                f"success {b['success_rate']:.3f} vs {a['success_rate']:.3f}")
    return rows


# ============================================================ attribution (H3)
def run_attribution(cfg: Config, n_tasks: int = 120, log=print) -> dict:
    """Mixed tasks. Real executions per sub-batch: a correct worker per level, plus
    (a) a redundant duplicate purchase of the hard sub-batch (frontier-sim) and
    (b) a free-rider that ran the lite solver on the hard sub-batch (wrong).
    Each method splits the realised value; we measure what goes to non-contributors."""
    rng = random.Random("attr")
    w = World(7)
    methods = ["equal_split", "cost_proportional", "leave_one_out", "shapley_exact", "shapley_mc"]
    shares = {m: {"free_rider": [], "duplicate_pair": [], "sum_vs_value": []} for m in methods}
    mc_err = []
    done = 0
    while done < n_tasks:
        cat = rng.choice(["dates", "units", "contacts"])
        sp = generate(cat, "mixed", rng, n_items=8)
        parts = split(cat, sp.inputs)
        if not parts or "hard" not in parts:
            continue
        tid = f"attr-{done}"
        w.vault.put(tid, sp)
        contrib, costs = {}, {}
        for lvl, (sub, idx) in parts.items():
            cid = {"easy": f"{cat}-lite", "medium": f"{cat}-standard", "hard": f"{cat}-pro"}[lvl]
            contrib[f"worker-{lvl}"] = (idx, SOLVERS[cat][{"easy": "lite", "medium": "standard", "hard": "pro"}[lvl]](sub))
            costs[f"worker-{lvl}"] = quote_price(w.registry.get(cid).desc, len(idx))
        hsub, hidx = parts["hard"]
        ctid = f"{tid}.hard"
        w.vault.derive_child(tid, ctid, cat, hidx)
        contrib["duplicate-frontier"] = (hidx, w.registry.get("frontier-sim").execute(cat, hsub, ctid, rng).output)
        costs["duplicate-frontier"] = quote_price(w.registry.get("frontier-sim").desc, len(hidx))
        contrib["free-rider-lite"] = (hidx, SOLVERS[cat]["lite"](hsub))
        costs["free-rider-lite"] = quote_price(w.registry.get(f"{cat}-lite").desc, len(hidx))
        V = 1.0
        v = regrade_char_fn(cat, sp.item_truth, V, contrib)
        players = list(contrib)
        realised = v(frozenset(players))
        for m in methods:
            rec = attribute(tid, m, players, costs, v, realised, rng)
            mc = rec.marginal_contributions
            tot = sum(mc.values())
            shares[m]["free_rider"].append(mc["free-rider-lite"] / realised if realised else 0)
            shares[m]["duplicate_pair"].append((mc["duplicate-frontier"] + mc["worker-hard"]) / realised if realised else 0)
            shares[m]["sum_vs_value"].append(tot / realised if realised else 0)
        ex = shapley_exact(v, players)
        mcv, _ = shapley_mc(v, players, 200, rng)
        mc_err.append(max(abs(ex[p] - mcv[p]) for p in players))
        done += 1
    out = {m: {k: statistics.mean(x) for k, x in d.items()} for m, d in shares.items()}
    out["_shapley_mc_max_abs_error_mean"] = statistics.mean(mc_err)
    out["_note"] = ("shares are fractions of realised value. duplicate_pair = worker-hard + duplicate-frontier, "
                    "which are perfect substitutes on the hard sub-batch. sum_vs_value != 1 means not budget-balanced.")
    for m in methods:
        log(f"  attribution {m:18s} free-rider {out[m]['free_rider']:.3f}  dup-pair {out[m]['duplicate_pair']:.3f}  "
            f"sum {out[m]['sum_vs_value']:.3f}")
    return out


# ============================================================ entry point
def manifest(cfg: Config, config_path: str) -> dict:
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], text=True).strip())
    except Exception:
        commit, dirty = "unknown", None
    import pydantic
    from . import SCHEMA_VERSION
    from .routing import ROUTER_VERSION
    return {"experiment": cfg.name, "config_path": config_path, "config": asdict(cfg),
            "config_sha256": hashlib.sha256(json.dumps(asdict(cfg), sort_keys=True).encode()).hexdigest(),
            "git_commit": commit, "git_dirty": dirty, "python": sys.version.split()[0],
            "pydantic": pydantic.VERSION, "platform": platform.platform(),
            "schema_version": SCHEMA_VERSION, "router_version": ROUTER_VERSION,
            "execution_modes": {"deterministic": "real local solvers", "simulated": "generalist-sim, frontier-sim, bargain-oracle (synthetic quality)", "live": "none"},
            "prices": "synthetic SIM-USD (see capabilities.MarketConfig, verification.VERIFIER_PRICES, experiment.RISK)",
            "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="experiments/economic-routing/configs/v0.1.json")
    ap.add_argument("--out", default="experiments/economic-routing/results/v0.1")
    ap.add_argument("--quick", action="store_true", help="tiny smoke run")
    a = ap.parse_args(argv)
    cfg = Config(**json.load(open(a.config))) if os.path.exists(a.config) else Config()
    if a.quick:
        cfg.seeds, cfg.n_dev, cfg.n_eval, cfg.drift_n = [0], 100, 50, 200
        cfg.sensitivity_seeds, cfg.sensitivity_n_dev, cfg.sensitivity_n_eval = [0], 60, 40
    os.makedirs(a.out, exist_ok=True)
    man = manifest(cfg, a.config)
    t0 = time.time()
    print(f"[main] {len(cfg.seeds)} seeds x {len(cfg.strategies)} strategies x {cfg.n_dev}+{cfg.n_eval} tasks")
    summary = run_main(cfg, a.out)
    if cfg.run_drift:
        print("[drift]")
        summary["drift"] = run_drift(cfg)
    if cfg.run_sensitivity:
        print("[sensitivity]")
        summary["sensitivity"] = run_sensitivity(cfg)
    if cfg.run_attribution:
        print("[attribution]")
        summary["attribution"] = run_attribution(cfg)
    eval_outs = summary.pop("_eval_outcomes")
    if cfg.run_ce:
        from .ce_bridge import ce_table
        print("[ce]")
        summary["ce"] = {"rows": ce_table(eval_outs, cfg.reference, "ORACLE" if "ORACLE" in eval_outs else None)}
    del eval_outs
    if cfg.run_compounding:
        from .compounding import run_compounding
        print("[compounding]")
        c = run_compounding(cfg)
        c["rows"] = [{"arm": a, "session": k, **{h: v for h, v in m.items() if not isinstance(v, (dict, list))}}
                     for a, per in c["per_session"].items() for k, m in per.items()]
        summary["compounding"] = c
    if cfg.run_imperfect_verification:
        from .verification_study import run_imperfect_verification
        print("[imperfect verification]")
        summary["imperfect_verification"] = run_imperfect_verification(cfg)
    if cfg.run_escrow:
        from .escrow_study import run_escrow_study
        print("[escrow]")
        e = run_escrow_study(cfg)
        e["rows"] = [{"terms": arm, "phase": ph, **{h: v for h, v in m.items() if not isinstance(v, (dict, list))}}
                     for arm, phases in e["arms"].items() for ph, m in phases.items() if isinstance(m, dict)]
        summary["escrow"] = e
    man["runtime_s"] = round(time.time() - t0, 1)
    trace = summary.pop("sample_trace")
    with open(os.path.join(a.out, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1, default=str)
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(man, f, indent=1)
    if trace:
        with open(os.path.join(a.out, "sample_trace.jsonl"), "w") as f:
            for e in trace:
                f.write(json.dumps(e, default=str) + "\n")
    with open(os.path.join(a.out, "learning_curves.csv"), "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["strategy", "block", "tasks_seen", "success_rate", "cost_per_correct_usd", "net_value_usd", "verification_share"])
        for s, rows in summary["learning_curves"].items():
            for r in rows:
                wr.writerow([s, r["block"], r["tasks_seen"], r["success_rate"], r["cost_per_correct_usd"], r["net_value_usd"], r["verification_share"]])
    from .report import write_reports
    write_reports(summary, man, a.out)
    print(f"done in {man['runtime_s']}s -> {a.out}")


if __name__ == "__main__":
    main()
