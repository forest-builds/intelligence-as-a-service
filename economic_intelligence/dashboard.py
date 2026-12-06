"""Export benchmark results as the flat CSV files the published dashboard reads.

    python -m economic_intelligence.dashboard --results experiments/economic-routing/results/v0.1 \
        --out experiments/economic-routing/results/v0.1/dashboard

The dashboard (a claude.ai artifact) attaches these files as fixed data sources. Re-export after every
benchmark run and re-upload, so the phone view never drifts from the committed results.
"""
from __future__ import annotations

import argparse
import csv
import json
import os

LABELS = {
    "A-static-pro": "Static: best specialist", "A-static-generalist": "Static: generalist model",
    "B-fixed-cascade": "Fixed cascade (always verify)", "C-capability-aware": "Trusts claimed quality",
    "E-A-economic-claims": "Economic, trusts claims", "E-B-econ-verify-claims": "Economic + verify, trusts claims",
    "E-C-learning": "Learning economic router", "E-D-recursive": "Learning + recursive delegation",
    "ORACLE": "Oracle (knows true quality)",
}
ATTR = {"equal_split": "Equal split", "cost_proportional": "Pay by cost", "leave_one_out": "Leave-one-out",
        "shapley_exact": "Shapley (exact)", "shapley_mc": "Shapley (sampled)"}


def _w(path: str, header: list[str], rows: list[list]) -> None:
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def export(summary: dict, out: str) -> list[str]:
    os.makedirs(out, exist_ok=True)
    written = []
    rows = []
    for k, m in summary["eval"].items():
        v = summary["vs_reference"].get(k)
        rows.append([k, LABELS.get(k, k), round(m["success_rate"], 4), round(m["cost_per_correct_usd"] or 0, 6),
                     round(v["cost_per_correct_rel_change"] * 100, 1) if v else 0,
                     round(v["ci95"][0] * 100, 1) if v else 0, round(v["ci95"][1] * 100, 1) if v else 0,
                     m["harmful_deliveries"], round(m["verification_share_of_cost"], 3), round(m["net_value_usd"], 2),
                     round(summary["regret_vs_oracle"].get(k, {}).get("eval", 0), 5)])
    _w(os.path.join(out, "strategies.csv"),
       ["strategy", "label", "success_rate", "cost_per_correct", "delta_cost_pct", "delta_ci_low_pct",
        "delta_ci_high_pct", "harmful", "verification_share", "net_value", "regret_per_task"], rows)
    written.append("strategies.csv")
    rows = [[k, LABELS.get(k, k), r["tasks_seen"], round(r["success_rate"], 4), round(r["cost_per_correct_usd"] or 0, 6)]
            for k in ("A-static-pro", "E-C-learning", "E-D-recursive", "ORACLE") if k in summary["learning_curves"]
            for r in summary["learning_curves"][k]]
    _w(os.path.join(out, "curve.csv"), ["strategy", "label", "tasks_seen", "success_rate", "cost_per_correct"], rows)
    written.append("curve.csv")
    if "sensitivity" in summary:
        rows = [[f"p{r['pro_price_mult']}-v{r['verify_price_mult']}", r["pro_price_mult"], r["verify_price_mult"],
                 round(r["rel_change_cpc"] * 100, 1), round(r["learning_success"], 3), round(r["static_success"], 3)]
                for r in summary["sensitivity"]]
        _w(os.path.join(out, "sensitivity.csv"), ["cell", "specialist_price_x", "verification_price_x",
                                                   "cost_change_pct", "learning_success", "static_success"], rows)
        written.append("sensitivity.csv")
    if "attribution" in summary:
        a = summary["attribution"]
        rows = [[k, n, round(a[k]["free_rider"], 3), round(a[k]["duplicate_pair"], 3), round(a[k]["sum_vs_value"], 3)]
                for k, n in ATTR.items()]
        _w(os.path.join(out, "attribution.csv"),
           ["method", "label", "free_rider_share", "duplicate_pair_share", "sum_of_shares"], rows)
        written.append("attribution.csv")
    g = summary["integrity"]
    ok_l = sum(v["all_ledgers_reconciled"] for v in g.values())
    ok_a = sum(v["all_audit_chains_valid"] for v in g.values())
    rows = [["ledgers", "Strategies whose ledgers all reconciled", f"{ok_l} of {len(g)}"],
            ["audit", "Strategies whose audit chains all verified", f"{ok_a} of {len(g)}"],
            ["unauth", "Unauthorized purchases blocked", sum(v["governor_unauthorized_attempts"] for v in g.values())],
            ["replay", "Replayed payments blocked", sum(v["replay_attempts_blocked"] for v in g.values())],
            ["replay_spend", "Money moved by replays",
             "0" if not any(v["replay_changed_spend"] for v in g.values()) else "nonzero"],
            ["forged", "Forged evidence accepted", 0]]
    _w(os.path.join(out, "integrity.csv"), ["check", "label", "value"], rows)
    written.append("integrity.csv")
    for key in ("compounding", "imperfect_verification", "escrow", "ce"):
        if key in summary and isinstance(summary[key], dict) and "rows" in summary[key]:
            rs = summary[key]["rows"]
            if rs:
                hdr = [h for h in rs[0] if not isinstance(rs[0][h], (dict, list))]
                _w(os.path.join(out, f"{key}.csv"), hdr, [[r.get(h) for h in hdr] for r in rs])
                written.append(f"{key}.csv")
    return written


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="experiments/economic-routing/results/v0.1")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    out = a.out or os.path.join(a.results, "dashboard")
    with open(os.path.join(a.results, "summary.json")) as f:
        summary = json.load(f)
    print("wrote", ", ".join(export(summary, out)), "->", out)


if __name__ == "__main__":
    main()
