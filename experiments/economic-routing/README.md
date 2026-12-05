# Experiment: economic routing v0.1

Does a router that learns from **verified** outcomes allocate computational work better than static selection,
conventional orchestration, or claims-based routing? This compares cost per verified success, quality, harm and
governance integrity.

## Run it

```bash
pip install -r requirements.txt            # pydantic, pytest; no API keys, no network, no wallet
python -m pytest -q tests                  # 47 tests
python -m economic_intelligence.experiment --config experiments/economic-routing/configs/v0.1.json \
       --out experiments/economic-routing/results/v0.1                     # ~50 s on one core
python -m economic_intelligence.experiment --config experiments/economic-routing/configs/v0.1-percall.json \
       --out experiments/economic-routing/results/v0.1-percall             # per-call pricing variant
python -m economic_intelligence.experiment --quick --out /tmp/smoke        # ~3 s smoke run
```

## Layout

| Path | What |
|---|---|
| `configs/v0.1.json` | Main config: 5 seeds, 600 dev + 300 held-out tasks, 9 strategies, drift + sensitivity + attribution |
| `configs/v0.1-percall.json` | Same tasks under flat per-call pricing (tests whether recursion still pays) |
| `results/<run>/report.md` | Human-readable results with CIs |
| `results/<run>/summary.json` | All metrics, learning curves, integrity checks |
| `results/<run>/manifest.json` | Config hash, git commit, Python/pydantic versions, execution-mode labels |
| `results/<run>/learning_curves.csv` | Dev-stream blocks of 50 tasks, pooled over seeds |
| `results/v0.1/sample_trace.jsonl` | One complete decomposed task trace: intent → split → child routing → execution → verification → outcome |

## Strategies (one variable at a time)

| Arm | Adds |
|---|---|
| A-static-pro / A-static-generalist | Control A: predetermined capability, no verification |
| B-fixed-cascade | Control B: generalist → frontier, always verify |
| C-capability-aware | Control C: highest claimed quality |
| E-A-economic-claims | Experiment A: + price, budget, deadline, hard constraints (claims as quality) |
| E-B-econ-verify-claims | Experiment B: + expected-loss verification and retry lookahead |
| E-C-learning | Experiment C: + verified-evidence Beta-Bernoulli learning (Thompson exploration in dev; frozen on held-out) |
| E-D-recursive | Experiment D: + bounded decomposition of heterogeneous tasks |
| ORACLE | True per-context success rates, used only to compute regret |

## Execution modes

Every capability is labelled. **deterministic**: real local solvers (`*-lite`, `*-standard`, `*-pro`, reseller,
flaky, exfil). **simulated**: `generalist-sim`, `frontier-sim`, `bargain-oracle`, which read hidden truth and
inject errors at set rates as stand-ins for paid models. **live**: none in v0.1.

## Reading the results

See `docs/economic-intelligence/findings.md` for interpretation, and limitations before any claim. Negative
results (the sensitivity region where learning loses, the drift arms that do not separate, the redundancy failure
of Shapley) are part of the findings.
