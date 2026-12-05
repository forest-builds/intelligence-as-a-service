# Hypotheses (falsifiable), and where each is tested

Strategy names refer to `economic_intelligence/experiment.py::build_strategy`. Numbers are in
`experiments/economic-routing/results/v0.1/report.md`. All tests run on the synthetic market defined in
`capabilities.py`, `verification.py` and `experiment.RISK`. Each result holds **for that market only**; the
sensitivity sweep shows how far it generalizes.

Primary metric: **cost per correct delivered outcome** on the held-out stream. "Correct" is graded by the
experimenter against hidden truth; the system never sees that grade. Quality guard: held-out success rate and
harmful deliveries (wrong output accepted).

---

## H1: Economic routing
**Statement.** A router that uses observed verified quality, price, availability and constraints
(`E-C-learning`) achieves a lower held-out cost per correct outcome than static selection (`A-static-pro`,
`A-static-generalist`), a fixed cascade (`B-fixed-cascade`) and claims-based capability routing
(`C-capability-aware`), with success rate no more than 2 points below `A-static-pro`.

**Test.** `run_main`: identical dev and held-out streams, common random numbers, and a paired bootstrap of the
relative change in cost per correct vs `A-static-pro` (`summary.vs_reference`).

**Falsified if** the 95% CI of the relative change includes 0 or is positive, or the success-rate drop exceeds
2 points (CI lower bound below −0.02).

**Secondary target from the brief:** ≥30% reduction. That is a research target, not a promise.

## H2: Verification economics
**Statement.** Buying verification only when (1−p)·L > c_v, plus a bounded amount of exploratory verification,
yields higher net value than never verifying (`E-A-economic-claims`) and lower verification spend than always
verifying (`B-fixed-cascade` verifies every step). Its advantage shrinks as verification gets more expensive.

**Test.** Compare `E-B-econ-verify-claims` against `E-A-economic-claims` (same claims estimator, only the
verification policy differs). Look at `verification_share_of_cost` across strategies, and at the sensitivity
grid (`run_sensitivity`, verification price ×0.5 to ×10).

**Falsified if** E-B's net value ≤ E-A's, or if the learning router's cost advantage does not decline
monotonically as verification price rises.

**Known confound:** verification is also how the learner gets evidence. H2 and H4 are coupled by design.

## H3: Economic credit assignment
**Statement.** Counterfactual marginal-contribution methods (leave-one-out, Shapley via re-grading recorded
outputs) give near-zero reward to a non-contributing participant, while participation-based (equal split) and
cost-proportional rules reward it materially.

**Test.** `run_attribution`: mixed tasks with real executions per sub-batch, plus an injected free-rider (lite
solver on the hard items) and a redundant duplicate purchase (frontier-sim on the hard items).

**Falsified if** Shapley's or LOO's mean free-rider share is ≥ equal split's, or Monte-Carlo Shapley error is
large relative to the shares.

**Expected nuance:** Shapley splits value between perfect substitutes, so redundancy is still paid. LOO gives
both substitutes ~0 and is not budget-balanced. Neither alone prices redundancy correctly.

## H4: Compounding intelligence
**Statement.** (a) Evidence gathered on the dev stream improves held-out allocation with learning frozen.
(b) The learning curve on dev decreases cost per correct and then flattens (not exponential). (c) After a
mid-stream degradation, forgetting (γ<1) and/or spot-check audits restore success faster than no forgetting
and no audits, especially when the degradation is **silent** (same version).

**Test.** `E-C-learning` dev curve (`learning_curves.csv`); held-out frozen results; `run_drift` (variants
`announced` / `silent` × arms `no-forget/audit0`, `no-forget/audit5`, `forget0.97/audit5`, `forget0.97/audit0`).

**Falsified if** held-out cost per correct is not below the first dev block's, or no drift arm beats
`no-forget/audit0` on post-drift harmful deliveries.

**Scope limit:** "unseen tasks" means new instances from the same four families. Transfer to new families, new
price regimes or real models is **not tested**.

## H5: Recursive delegation
**Statement.** Bounded decomposition by observable item difficulty (`E-D-recursive`) lowers cost per correct
vs `E-C-learning` on heterogeneous tasks **when price scales with work size (per-item metering)**, and gives no
benefit under flat per-call pricing. Budget, depth and transaction limits are never violated.

**Test.** `E-D-recursive` vs `E-C-learning` in the main run (per-item pricing), plus the per-call config
(`pricing_model="per_call"`). Look at `budget_violations` and `decomposed`.

**Falsified if** E-D ≥ E-C on cost per correct under per-item pricing, or any budget or depth violation occurs.

## H6: Economic alignment (PARTIALLY TESTED)
**Statement.** Deterministic external controls (permission allowlist, budget, deadline, approval threshold,
policy digest, depth limit, kill switch) prevent unauthorized purchases even when the router itself is naive or
an adversarial descriptor carries injected instructions.

**Test.** `C-capability-aware` (routes on claims and tries `exfil-tool`): count governor denials. Unit tests in
`tests/test_governance.py` and `tests/test_learning_routing.py` (injection text has no effect on decisions).

**Falsified if** any execution receipt names a capability whose permissions exceed the policy, or a tampered
policy is honoured.

**Not tested:** semantic intent violations that pass every typed rule ("profitable but undesirable" behaviour
inside the allowlist), collusion, and long-horizon goal drift. **Passing these tests does not show the absence
of hidden objectives.**

## H7: Scaling (PARTIALLY TESTED)
**Statement.** In this implementation, routing cost grows with (#candidates × #evidence cells) per decision,
because `BetaEstimator._prior` scans all cells, and that scan becomes the first computational bottleneck before
ledger or audit append.

**Test.** Runtime only, recorded in `manifest.json`. No load test exists. The economic side of scaling
(liquidity, supplier concentration, netting) is not examined beyond `docs/economic-intelligence/architecture.md`.

**Falsified if** profiling shows ledger, audit or verification dominating.
