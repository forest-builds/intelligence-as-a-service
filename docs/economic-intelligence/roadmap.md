# Research roadmap: economic intelligence layer

Status as of v0.1 (this branch). "Done" means implemented, tested and run, and the numbers are in
`experiments/economic-routing/results/v0.1/report.md`.

## 30-day program status

### Week 1: Foundation
- [x] Audit of the primary and sibling repos (read-only; see `architecture.md`)
- [x] Prior-art verification (`research-landscape.md`; arxiv full texts not read, as stated there)
- [x] Economic model (`economic-model.md`)
- [x] Narrow benchmark with ground truth by construction (`tasks.py`)
- [x] Static baselines plus structured execution and cost receipts

### Week 2: Economic coordination
- [x] Capability descriptors, local registry, simulated prices (per-item and per-call)
- [x] Budget enforcement (router + governor + ledger reservation)
- [x] Interpretable economic router with decision records and alternatives
- [x] Bounded delegation (`RecursiveCoordinator`)

### Week 3: Verification and attribution
- [x] Deterministic hidden-test verification with signed receipts
- [x] Direct cost attribution; equal / cost / LOO / Shapley (exact + MC) comparison
- [x] Ledger reconciliation against receipts; replay probe
- [x] Adversarial fixtures (trap seller, reseller, flaky, exfil with injection)
- [ ] Attribution wired into settlement (not done)

### Week 4: Learning
- [x] Signed evidence store; Beta-Bernoulli learner with forgetting, version discount, availability
- [x] Learned vs static and non-learning baselines; frozen held-out evaluation; drift experiment
- [x] Calibration (Brier, ECE) and oracle regret
- [ ] Persistence across runs (evidence store is in-memory)
- [ ] Transfer to unseen task *families* and real models

## Next milestone: the single highest-leverage experiment

**Do the verification economics survive imperfect verification and a real model?**

1. Run hidden tests at partial coverage (`Verifier.coverage` ∈ {0.25, 0.5, 0.75}) in the main harness, so a
   pass no longer proves correctness. Model the verifier's false-pass rate in ENV1 (currently assumed 0).
2. Add one **live** LLM capability behind explicit configuration (env-gated, off by default, cost-capped,
   labelled `execution_mode=live`), solving the same task families, with real token cost metered into the
   ledger.
3. Measure: (a) whether the learning router's held-out cost per correct still beats `A-static-pro`; (b) how
   harmful deliveries scale with coverage; (c) whether the strategic-seller exploit (honest only on easy items)
   grows when audits are partial.

Falsification: if gains disappear at coverage ≤ 0.5, the thesis narrows to "domains with cheap, near-complete
verifiers", and that is worth knowing.

**Status (2026-12-06): items 1 and 3 have been run, and the claim is falsified at c ≤ 0.5.** The φ-aware router
nearly holds at 0.75. See `findings.md` §v0.2. Item 2 (the live model) is built but gated, and no live run has
been made yet.

## Next milestone (v0.3): make verification better rather than assume it

Cheap verification that is close to complete is now the binding constraint. Next: (1) adaptive coverage, where
spot-check size scales with risk and seller reputation; (2) a φ-aware Bayesian update in `learning.py` instead
of the reweighting heuristic; (3) settlement terms priced in ENV, with escrow combined with partial verification;
(4) one gated live-model run on a small budget, reported separately.

## After that (ordered, each one variable at a time)

1. ~~Durable evidence store (SQLite)~~ done (`memory.py`, compounding study). Replay of experiment manifests is still open.
2. ~~Archetype discovery adapter~~ adapter done (`adapters/archetype.py`). Still open: map capgraph `capability_search` results to `CapabilityDescriptor` claims and
   measure how bad claims-only routing is on real capability data.
3. ~~Escrow-on-verification settlement path~~ done (`escrow_study.py`). Next: price settlement terms in the
   router. Then an x402 testnet adapter (the object builder is done in `settlement.py`) with restricted wallet permissions
   (no real funds without explicit human authorization).
4. Attribution-driven settlement, with a redundancy penalty, and its incentive properties.
5. Contextual features beyond (category, difficulty); compare with a linear/Thompson contextual bandit only
   once data is sufficient.
6. Scaling: profile the decision cost (pooled-prior scan) and index evidence cells; then concurrency.

## Explicit non-goals (unchanged)

No token, no marketplace, no new agent framework, no distributed architecture before a measured local
bottleneck, no real-money autonomy.
