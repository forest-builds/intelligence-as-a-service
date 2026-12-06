"""One CLI for the lab.

    python -m economic_intelligence run [--config C.json] [--out DIR] [--quick]
        full economic-routing benchmark (delegates to economic_intelligence.experiment.main)
    python -m economic_intelligence evaluate --input workflow.json [--output results.json]
        Cognitive Efficiency Evaluator on one logged workflow (delegates to evaluator.evaluate)
    python -m economic_intelligence ce [--seeds 0 1] [--n-dev 100] [--n-eval 50] [--json]
        run a small benchmark in-process and print the paper's CE metrics per strategy
        (via economic_intelligence.ce_bridge, which reuses evaluator.evaluate)
"""

from __future__ import annotations

import argparse
import json
import sys


def _ce(argv) -> None:
    from . import experiment as ex
    from .ce_bridge import ce_table, format_ce_table

    ap = argparse.ArgumentParser(prog="python -m economic_intelligence ce")
    ap.add_argument("--seeds", type=int, nargs="+", default=[0])
    ap.add_argument("--n-dev", type=int, default=100)
    ap.add_argument("--n-eval", type=int, default=50)
    ap.add_argument("--strategies", nargs="+", default=None)
    ap.add_argument("--reference", default="A-static-pro")
    ap.add_argument("--oracle", default="ORACLE")
    ap.add_argument("--json", action="store_true", help="print rows as JSON")
    a = ap.parse_args(argv)
    cfg = ex.Config(seeds=a.seeds, n_dev=a.n_dev, n_eval=a.n_eval)
    strategies = a.strategies or cfg.strategies
    if a.reference not in strategies:
        strategies = [a.reference] + list(strategies)
    outs: dict[str, list] = {s: [] for s in strategies}
    for seed in cfg.seeds:   # same protocol as experiment.run_main: learn on dev, freeze, score held-out eval
        otable = ex.oracle_table(seed)
        dev = ex.make_stream(seed, cfg.n_dev, cfg, "dev")
        ev = ex.make_stream(seed, cfg.n_eval, cfg, "eval")
        for s in strategies:
            w = ex.World(seed, ex.MarketConfig(pricing_model=cfg.pricing_model))
            strat = ex.build_strategy(s, w, otable)
            for t, sp in dev:
                w.run(strat, t, sp, seed)
            ex._freeze(strat)
            outs[s].extend(w.run(strat, t, sp, seed) for t, sp in ev)
    rows = ce_table(outs, a.reference, a.oracle if a.oracle in outs else None)
    if a.json:
        print(json.dumps(rows, indent=1))
    else:
        print(f"held-out eval: {len(cfg.seeds)} seed(s) x {cfg.n_eval} tasks; SIM-USD; "
              f"baseline={a.reference}; overuse vs {a.oracle if a.oracle in outs else 'n/a'}")
        print(format_ce_table(rows, a.reference))


def main(argv=None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, rest = argv[0], argv[1:]
    if cmd == "run":
        from .experiment import main as run_main
        run_main(rest)
    elif cmd == "evaluate":
        from evaluator.evaluate import main as eval_main
        old = sys.argv
        sys.argv = ["python -m economic_intelligence evaluate"] + rest
        try:
            eval_main()
        finally:
            sys.argv = old
    elif cmd == "ce":
        _ce(rest)
    else:
        print(f"unknown command {cmd!r}\n{__doc__}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
