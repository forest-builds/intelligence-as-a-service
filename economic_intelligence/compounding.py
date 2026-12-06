"""H4: does durable economic memory make learning compound ACROSS sessions?

    python -m economic_intelligence.compounding [--out DIR] [--sessions 6] [--n 150]

Protocol. For each of 3 seeds (cfg.seeds[:3]) we run S sequential sessions of N tasks. Every
session is a fresh World (new registry, ledger, governor, verifier key: world seed = 1000*seed + k),
i.e. nothing survives in process memory. Arms:
  * cold              - E-C learning router with a fresh BetaEstimator every session, no memory.
  * persistent        - same router; at session start a fresh BetaEstimator is warm-started by
                        replaying the SQLite evidence store (all earlier sessions, oldest -> newest,
                        with current advertised versions passed so stale-version evidence is discounted).
                        Accepted observations of this session are appended to the same file.
  * persistent+decay  - as persistent, with session_decay=0.7 (evidence from k sessions ago weighs 0.7**k).
  * A-static-pro      - reference: always the category's pro specialist, no verification.
All arms within a (seed, session) see the same task stream and per-task random numbers.
Every arm learns online for the whole session (no frozen phase).

Non-stationarity (cumulative: a shift introduced in session k stays in force for sessions > k):
  * session 1-2: default market and difficulty mix (session 2 is a pure stationary repeat).
  * session 3:   difficulty mix shifts to easy 0.10 / medium 0.20 / hard 0.35 / mixed 0.35.
  * session 4:   dates-standard and units-standard silently degrade (capabilities.degraded,
                 40% per-item corruption, SAME version string), so stored evidence is stale and
                 nothing announces it.
  * session 5:   dates-pro announces version 2.0.0 with NO behaviour change; stored evidence for
                 1.0.0 is discounted (version_discount=0.1) although it is still accurate.
  * session 6:   frontier-sim price halves (MarketConfig.frontier 0.005 -> 0.0025). Prices are not
                 evidence, so memory should be unaffected.

Metrics per session per arm, pooled over seeds: success rate, cost per correct, harmful deliveries
(wrong output accepted), verification share of cost, verifications bought, "cold-cell verifications"
(decisions to verify where the selected cell had evidence_n < router.info_n, i.e. the
information-purchase trigger; it can also include verifications that were economically justified
anyway, so it is an upper bound on pure exploration), and early cost per correct over the first
`early_n` tasks of the session (the amortized-exploration question).
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from dataclasses import replace as dc_replace
from typing import Optional

from .capabilities import MarketConfig, Provider, degraded
from .experiment import Config, World, build_strategy, make_stream, summarize
from .learning import BetaEstimator
from .memory import SQLiteEvidenceStore

ARMS = ["cold", "persistent", "persistent+decay", "A-static-pro"]
DECAY = {"persistent": 1.0, "persistent+decay": 0.7}
HARD_MIX = {"easy": 0.10, "medium": 0.20, "hard": 0.35, "mixed": 0.35}

SHIFTS = {
    1: "baseline",
    2: "stationary repeat",
    3: "difficulty mix -> hard/mixed",
    4: "+ dates/units-standard silently degraded 40% (same version)",
    5: "+ dates-pro v2.0.0 announced (no behaviour change)",
    6: "+ frontier-sim price halved",
}


def _session_world(seed: int, k: int, cfg: Config) -> tuple[World, Config]:
    market = MarketConfig(pricing_model=cfg.pricing_model, frontier=MarketConfig().frontier * (0.5 if k >= 6 else 1.0))
    w = World(1000 * seed + k, market)
    if k >= 4:
        for cid in ("dates-standard", "units-standard"):
            p = w.registry.get(cid)
            w.registry.replace(degraded(p, 0.4, p.desc.version))
    if k >= 5:
        p = w.registry.get("dates-pro")
        w.registry.replace(Provider(p.desc.model_copy(update={"version": "2.0.0"}), p.fn))
    scfg = dc_replace(cfg, difficulty_mix=HARD_MIX if k >= 3 else cfg.difficulty_mix)
    return w, scfg


def _cold_cell_verifications(outs, info_n: int) -> int:
    n = 0
    for o in outs:
        for d in o.decisions:
            if not d.verify or d.selected_capability_id is None:
                continue
            c = next((c for c in d.candidates if c.capability_id == d.selected_capability_id), None)
            if c is not None and c.evidence_n < info_n:
                n += 1
    return n


def _metrics(outs, early, info_n: int) -> dict:
    m = summarize(outs)
    e = summarize(early)
    return {"n": m["n"], "success_rate": m["success_rate"], "cost_per_correct": m["cost_per_correct_usd"],
            "harmful": m["harmful_deliveries"], "verification_share": m["verification_share_of_cost"],
            "verifications": sum(o.verifications for o in outs),
            "cold_cell_verifications": _cold_cell_verifications(outs, info_n),
            "total_cost": m["total_cost_usd"], "net_value": m["net_value_usd"],
            "early_cost_per_correct": e["cost_per_correct_usd"], "early_success_rate": e["success_rate"]}


def run_compounding(cfg: Optional[Config] = None, log=print, *, sessions: int = 6, n_per_session: int = 150,
                    early_n: int = 50, out_dir: Optional[str] = None) -> dict:
    cfg = cfg or Config()
    seeds = list(cfg.seeds[:3])
    t0 = time.time()
    tmp = None
    if out_dir is None:
        tmp = tempfile.TemporaryDirectory(prefix="ei-memory-")
        db_dir = tmp.name
    else:
        db_dir = out_dir
        os.makedirs(db_dir, exist_ok=True)
    outs = {a: {k: [] for k in range(1, sessions + 1)} for a in ARMS}
    early = {a: {k: [] for k in range(1, sessions + 1)} for a in ARMS}
    integrity: dict[str, list[dict]] = {a: [] for a in DECAY}
    replayed: dict[str, dict[int, int]] = {a: {} for a in DECAY}
    info_n = 3
    try:
        for seed in seeds:
            paths = {a: os.path.join(db_dir, f"memory-seed{seed}-{a.replace('+', '_')}.sqlite") for a in DECAY}
            for p in paths.values():
                if os.path.exists(p):
                    raise FileExistsError(f"{p} exists; memory files are append-only, use a fresh out dir")
            for k in range(1, sessions + 1):
                for arm in ARMS:
                    w, scfg = _session_world(seed, k, cfg)
                    stream = make_stream(seed, n_per_session, scfg, f"s{k}-")
                    if arm == "A-static-pro":
                        strat = build_strategy("A-static-pro", w, {})
                    else:
                        strat = build_strategy("E-C-learning", w, {})
                        info_n = strat.info_n
                        est = BetaEstimator()
                        if arm in DECAY:
                            store = SQLiteEvidenceStore(paths[arm], w.verifier, run_id=f"seed{seed}-session{k}")
                            replayed[arm][k] = replayed[arm].get(k, 0) + store.replay_into(
                                est, current_versions={d.capability_id: d.version for d in w.registry.all()},
                                session_decay=DECAY[arm])
                            w.evidence = store
                            w.executor.evidence = store
                        strat.estimator = est
                    so = [w.run(strat, t, sp, 1000 * seed + k) for t, sp in stream]
                    outs[arm][k] += so
                    early[arm][k] += so[:early_n]
                    if arm in DECAY:
                        integrity[arm].append({"seed": seed, "session": k, **{kk: v for kk, v in w.evidence.stats().items()
                                                                              if kk != "head"}})
                        w.evidence.close()
            log(f"  compounding seed {seed} done ({time.time() - t0:.1f}s)")
    finally:
        if tmp is not None:
            tmp.cleanup()
    per_session = {a: {k: _metrics(outs[a][k], early[a][k], info_n) for k in outs[a]} for a in ARMS}
    overall = {a: _metrics([o for k in outs[a] for o in outs[a][k]], [o for k in early[a] for o in early[a][k]], info_n)
               for a in ARMS}
    return {"config": {"seeds": seeds, "sessions": sessions, "n_per_session": n_per_session, "early_n": early_n,
                       "decay": DECAY, "hard_mix": HARD_MIX, "shifts": {k: SHIFTS.get(k, SHIFTS[6] + " (repeat)")
                                                                        for k in range(1, sessions + 1)}},
            "per_session": per_session, "overall": overall,
            "replayed_observations": replayed,
            "integrity": {a: {"all_chains_ok": all(x["chain_ok"] for x in v),
                              "final_rows": sum(x["observations"] for x in v if x["session"] == sessions),
                              "rejections_total": sum(x["rejected_this_instance"] for x in v),
                              "verifier_keys_per_file": max((x["verifier_keys"] for x in v), default=0)}
                          for a, v in integrity.items()},
            "runtime_s": round(time.time() - t0, 1)}


# ------------------------------------------------------------------ rendering
def _f(x, nd=5):
    return "—" if x is None else f"{x:.{nd}f}"


def _rel(a, b):
    return None if (a is None or b is None or b == 0) else a / b - 1


def render_compounding_md(res: dict) -> str:
    c = res["config"]
    ps = res["per_session"]
    S = c["sessions"]
    L = [f"# H4 compounding: durable memory across sessions",
         "",
         f"{len(c['seeds'])} seeds × {S} sessions × {c['n_per_session']} tasks; fresh World per session; "
         f"metrics pooled over seeds. Early = first {c['early_n']} tasks of each session. Runtime {res['runtime_s']}s.",
         "", "Shifts (cumulative): " + "; ".join(f"S{k}: {v}" for k, v in c["shifts"].items()), "",
         "| Session | Arm | Success | Cost/correct | Early cost/correct | Harmful | Verif. share | Verifications | Cold-cell verif. |",
         "|---|---|---|---|---|---|---|---|---|"]
    for k in range(1, S + 1):
        for a in ARMS:
            m = ps[a][str(k)] if str(k) in ps[a] else ps[a][k]
            L.append(f"| S{k} | {a} | {m['success_rate']:.3f} | {_f(m['cost_per_correct'])} | "
                     f"{_f(m['early_cost_per_correct'])} | {m['harmful']} | {m['verification_share']:.3f} | "
                     f"{m['verifications']} | {m['cold_cell_verifications']} |")
    L += ["", "## Overall (all sessions)", "", "| Arm | Success | Cost/correct | Harmful | Verifications | Cold-cell verif. |",
          "|---|---|---|---|---|---|"]
    for a in ARMS:
        m = res["overall"][a]
        L.append(f"| {a} | {m['success_rate']:.3f} | {_f(m['cost_per_correct'])} | {m['harmful']} | "
                 f"{m['verifications']} | {m['cold_cell_verifications']} |")
    L += ["", "## Persistent vs cold, per session (relative change in cost per correct; harmful difference)", "",
          "| Session | persistent: cpc | early cpc | Δharmful | persistent+decay: cpc | early cpc | Δharmful |",
          "|---|---|---|---|---|---|---|"]
    get = lambda a, k: ps[a][k] if k in ps[a] else ps[a][str(k)]
    for k in range(1, S + 1):
        cold = get("cold", k)
        row = [f"S{k}"]
        for a in ("persistent", "persistent+decay"):
            m = get(a, k)
            r1, r2 = _rel(m["cost_per_correct"], cold["cost_per_correct"]), _rel(m["early_cost_per_correct"], cold["early_cost_per_correct"])
            row += ["—" if r1 is None else f"{r1:+.1%}", "—" if r2 is None else f"{r2:+.1%}",
                    f"{m['harmful'] - cold['harmful']:+d}"]
        L.append("| " + " | ".join(row) + " |")
    integ = res["integrity"]
    L += ["", "Integrity: " + "; ".join(f"{a}: chains ok={v['all_chains_ok']}, final rows={v['final_rows']}, "
                                         f"rejections={v['rejections_total']}, verifier keys per file={v['verifier_keys_per_file']}"
                                         for a, v in integ.items()),
          "",
          "Notes: S1 is identical across learning arms by construction (empty memory). Cold-cell verifications "
          "count decisions to verify where the selected cell had fewer than info_n=3 effective observations; "
          "this is an upper bound on pure information purchases. Availability is relearned each session "
          "(not verifier-signed, so not persisted). Each session's verifier has a different key: rows are "
          "verified at ingest and protected afterwards by the hash chain and append-only triggers."]
    return "\n".join(L) + "\n"


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--sessions", type=int, default=6)
    ap.add_argument("--n", type=int, default=150)
    a = ap.parse_args(argv)
    res = run_compounding(Config(), sessions=a.sessions, n_per_session=a.n, out_dir=a.out)
    md = render_compounding_md(res)
    print(md)
    if a.out:
        with open(os.path.join(a.out, "compounding.json"), "w") as f:
            json.dump(res, f, indent=1, default=str)
        with open(os.path.join(a.out, "compounding.md"), "w") as f:
            f.write(md)


if __name__ == "__main__":
    main()
