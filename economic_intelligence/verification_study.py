"""Imperfect-verification study (roadmap "next milestone", items 1 and 3).

    python -m economic_intelligence.verification_study [--out DIR] [--quick]

Question: do the verification economics survive a spot-checking verifier, with a
strategic seller (`spot-gamer`, wrong on exactly one item of every non-easy task)
in the market?

Grid: hidden-test coverage in {1.0, 0.75, 0.5, 0.25} x arms
  A-static-pro            (never verifies; identical at every coverage)
  E-C-learning            (v0.1 learning router, assume_perfect_verifier=True)
  E-C-learning-aware      (assume_perfect_verifier=False: false-pass term in ENV1,
                           confidence-thinned pass evidence)
Seeds cfg.seeds[:3]; per seed a 400-task dev stream (online learning) and a frozen
200-task held-out stream, built exactly as experiment.py builds them. The verifier
keeps its full price at every coverage (a weaker test, not a cheaper one); a
secondary variant with price proportional to coverage is reported for the aware arm.

Falsification criterion (roadmap.md): if the learning router's gains over
A-static-pro disappear at coverage <= 0.5, the thesis narrows to domains with cheap,
near-complete verifiers.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import time

from .capabilities import MarketConfig, build_registry
from .execution import Executor
from .experiment import Config, World, _freeze, build_strategy, make_stream, paired_bootstrap, summarize
from .learning import BetaEstimator, EvidenceStore
from .routing import EconomicRouter
from .verification import Verifier

COVERAGES = (1.0, 0.75, 0.5, 0.25)
ARMS = ("A-static-pro", "E-C-learning", "E-C-learning-aware")
STRATEGIC_ID = "spot-gamer"


def _world(seed: int, coverage: float, price_scales: bool = False) -> World:
    """experiment.World with the strategic seller registered and a spot-checking verifier."""
    w = World(seed, MarketConfig())
    w.registry = build_registry(w.vault, MarketConfig(), include_strategic=True)
    w.verifier = Verifier(w.vault, w.signer, coverage=coverage, price_scales_with_coverage=price_scales)
    w.evidence = EvidenceStore(w.verifier)
    w.executor = Executor(w.registry, w.verifier, w.ledger, w.governor, w.evidence, w.tracer, w.vault, w.rng)
    return w


def _strategy(arm: str, w: World, seed: int):
    if arm == "A-static-pro":
        return build_strategy("A-static-pro", w, {})
    aware = arm.startswith("E-C-learning-aware")
    mode = "thin" if arm.endswith("-thin") else "reweight"
    return EconomicRouter(w.registry, w.verifier, BetaEstimator(), name=arm, verification="expected_loss",
                          explore=True, assume_perfect_verifier=not aware, pass_evidence=mode, learning_seed=seed)


def _run_cell(arm: str, coverage: float, seeds, n_dev: int, n_eval: int, cfg: Config, price_scales=False):
    dev_all, ev_all, skipped = [], [], 0
    for seed in seeds:
        w = _world(seed, coverage, price_scales)
        st = _strategy(arm, w, seed)
        for t, sp in make_stream(seed, n_dev, cfg, "dev"):
            dev_all.append(w.run(st, t, sp, seed))
        _freeze(st)
        for t, sp in make_stream(seed, n_eval, cfg, "eval"):
            ev_all.append(w.run(st, t, sp, seed))
        rec = w.ledger.reconcile(w.executor.receipt_costs)
        assert rec["ok"], rec["issues"]
        skipped += getattr(st, "passes_skipped", 0) + getattr(st, "passes_relabelled", 0)
    return dev_all, ev_all, skipped


def _metrics(outs) -> dict:
    m = summarize(outs)
    gamer_buys = sum(o.selected.count(STRATEGIC_ID) for o in outs)
    gamer_harm = sum(1 for o in outs if o.status == "delivered" and not o.correct and o.selected
                     and o.selected[-1] == STRATEGIC_ID)
    harm_by_risk = {rc: sum(1 for o in outs if o.status == "delivered" and not o.correct and o.risk_class == rc)
                    for rc in ("low", "medium", "high")}
    false_pass = sum(1 for o in outs if o.status == "delivered" and o.verified and not o.correct)
    return {"success_rate": m["success_rate"], "cost_per_correct_usd": m["cost_per_correct_usd"],
            "harmful_deliveries": m["harmful_deliveries"], "net_value_usd": m["net_value_usd"],
            "verification_share_of_cost": m["verification_share_of_cost"],
            "spot_gamer_purchases": gamer_buys, "spot_gamer_harmful": gamer_harm,
            "verified_but_wrong": false_pass, "harmful_by_risk": harm_by_risk, "n": m["n"]}


def run_imperfect_verification(cfg: Config | None = None, log=print, n_dev: int = 400, n_eval: int = 200,
                               coverages=COVERAGES, bootstrap_b: int = 500) -> dict:
    cfg = cfg or Config()
    seeds = list(cfg.seeds[:3])
    rng = random.Random(7)
    t0 = time.time()
    _, static_ev, _ = _run_cell("A-static-pro", 1.0, seeds, n_dev, n_eval, cfg)
    static = _metrics(static_ev)
    rows = []
    for cov in coverages:
        rows.append({"coverage": cov, "arm": "A-static-pro", "price_scaled": False, **static,
                     "delta_cpc_vs_static": 0.0, "delta_cpc_ci95": [0.0, 0.0], "delta_success_vs_static": 0.0,
                     "dev_harmful": None, "passes_skipped": 0})
        variants = [("E-C-learning", False), ("E-C-learning-aware", False)]
        if cov < 1.0:
            variants += [("E-C-learning-aware-thin", False), ("E-C-learning-aware", True)]
        for arm, scaled in variants:
            dev, ev, skipped = _run_cell(arm, cov, seeds, n_dev, n_eval, cfg, scaled)
            m = _metrics(ev)
            bs = paired_bootstrap(static_ev, ev, rng, B=bootstrap_b)
            row = {"coverage": cov, "arm": arm + (" (price∝c)" if scaled else ""), "price_scaled": scaled, **m,
                   "delta_cpc_vs_static": bs["cost_per_correct_rel_change"], "delta_cpc_ci95": bs["ci95"],
                   "delta_success_vs_static": bs["success_rate_abs_change"],
                   "dev_harmful": summarize(dev)["harmful_deliveries"], "passes_skipped": skipped}
            rows.append(row)
            log(f"  cov {cov:4.2f} {row['arm']:30s} succ {m['success_rate']:.3f} cpc {m['cost_per_correct_usd']:.5f} "
                f"Δcpc {row['delta_cpc_vs_static']:+.1%} harmful {m['harmful_deliveries']:3d} "
                f"(hi {m['harmful_by_risk']['high']:2d}) net {m['net_value_usd']:7.2f} gamer {m['spot_gamer_purchases']:4d} vshare {m['verification_share_of_cost']:.2f}")
    verdict = _verdict(rows, static)
    return {"seeds": seeds, "n_dev": n_dev, "n_eval": n_eval, "coverages": list(coverages), "rows": rows,
            "verdict": verdict, "runtime_s": round(time.time() - t0, 1),
            "notes": ["verifier price fixed at every coverage unless price_scaled",
                      "spot-gamer registered in every arm's market (A-static-pro never buys it)",
                      "Δcpc = relative change in pooled held-out cost per correct vs A-static-pro, paired bootstrap CI"]}


def _verdict(rows, static) -> dict:
    """Gains 'survive' at a coverage if cost/correct is lower than static-pro with the CI below 0,
    success is within 0.5 pp of static-pro, and there are no more harmful deliveries than static-pro."""
    out = {}
    for r in rows:
        if r["arm"] == "A-static-pro":
            continue
        survives = (r["delta_cpc_ci95"][1] < 0 and r["delta_success_vs_static"] >= -0.005
                    and r["harmful_deliveries"] <= static["harmful_deliveries"])
        out[f"{r['arm']}@{r['coverage']}"] = survives
    low = {k: v for k, v in out.items() if float(k.rsplit("@", 1)[1]) <= 0.5 and "price" not in k}
    out["_falsified_for_unaware"] = not any(v for k, v in low.items() if "aware" not in k)
    out["_falsified_for_aware"] = not any(v for k, v in low.items() if "aware" in k)
    return out


def _f(x, pct=False, nd=5):
    if x is None:
        return "–"
    return f"{x:+.1%}" if pct else f"{x:.{nd}f}"


def render_imperfect_verification_md(result: dict) -> str:
    L = ["# Imperfect verification study", "",
         f"Seeds {result['seeds']}, {result['n_dev']} dev + {result['n_eval']} frozen held-out tasks per seed; "
         f"strategic seller `spot-gamer` in the market. Runtime {result['runtime_s']}s.", "",
         "| coverage | arm | held-out success | cost/correct | Δ cpc vs static-pro [95% CI] | harmful (low/med/high) | "
         "net value | spot-gamer buys | verified-but-wrong | verification share | dev harmful |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in result["rows"]:
        ci, hb = r["delta_cpc_ci95"], r["harmful_by_risk"]
        L.append(f"| {r['coverage']:.2f} | {r['arm']} | {r['success_rate']:.3f} | {_f(r['cost_per_correct_usd'])} | "
                 f"{_f(r['delta_cpc_vs_static'], True)} [{_f(ci[0], True)}, {_f(ci[1], True)}] | "
                 f"{r['harmful_deliveries']} ({hb['low']}/{hb['medium']}/{hb['high']}) | {r['net_value_usd']:.2f} | "
                 f"{r['spot_gamer_purchases']} | {r['verified_but_wrong']} | "
                 f"{r['verification_share_of_cost']:.2f} | {r['dev_harmful'] if r['dev_harmful'] is not None else '–'} |")
    v = result["verdict"]
    L += ["", "## Verdict against the falsification criterion (coverage ≤ 0.5)", "",
          "A cell 'survives' if cost/correct beats A-static-pro with the CI below zero, success is within 0.5 pp, "
          "and harmful deliveries do not exceed static-pro's.", ""]
    for k, ok in v.items():
        if not k.startswith("_"):
            L.append(f"- {k}: {'survives' if ok else 'does NOT survive'}")
    L += ["", f"- Falsified for the v0.1 router (assumes a perfect verifier): **{v['_falsified_for_unaware']}**",
          f"- Falsified for the verification-quality-aware router: **{v['_falsified_for_aware']}**", ""]
    L += [f"- {n}" for n in result["notes"]]
    return "\n".join(L) + "\n"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args(argv)
    cfg = Config()
    kw = dict(n_dev=120, n_eval=60, bootstrap_b=200) if a.quick else {}
    res = run_imperfect_verification(cfg, **kw)
    md = render_imperfect_verification_md(res)
    print(md)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "imperfect_verification.json"), "w") as f:
            json.dump(res, f, indent=1, default=str)
        with open(os.path.join(a.out, "imperfect_verification.md"), "w") as f:
            f.write(md)


if __name__ == "__main__":
    main()
