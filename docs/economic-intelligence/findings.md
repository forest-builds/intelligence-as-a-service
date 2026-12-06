# Findings: v0.1 (initial implementation session, 2026-12-05)

All numbers come from `experiments/economic-routing/results/v0.1/report.md` (per-item pricing; 5 seeds × 600 dev +
300 held-out tasks; strategies share the same task streams and per-task random numbers) and `results/v0.1-percall/`.
They are **measured outcomes of real local code on a synthetic market**: solvers, ledger, governor, verifier and
router all actually run. The prices, task values, losses and the quality of the `*-sim` providers are parameters
we chose. The hidden-test verifier is perfect by construction. Read every result as conditional on that setup.

## Headline

| Held-out (learning frozen) | Success | Cost / correct | Δ vs static-pro [95% CI] | Harmful deliveries |
|---|---|---|---|---|
| A-static-pro (strong hand-configured baseline) | 1.000 | 0.00961 | — | 0 |
| B-fixed-cascade (generalist → frontier, always verify) | 0.777 | 0.01335 | +39.0% [+32.4, +45.7] | 0 |
| C-capability-aware (trusts claimed quality) | 0.345 | 0.00418 | −56.5% (but 983 wrong outputs accepted) | 983 |
| E-B economic + verification, claims-based | 0.677 | 0.01026 | +6.8% [+1.5, +12.4] | 485 |
| **E-C learning economic router** | **1.000** | **0.00717** | **−25.4% [−28.1, −22.4]** | **0** |
| **E-D E-C + bounded recursive delegation** | **1.000** | **0.00679** | **−29.3% [−31.7, −26.6]** | **0** |
| ORACLE (true success rates; regret reference) | 1.000 | 0.00422 | −56.0% | 0 |

The ~30% target (lower cost per verified success with no quality loss) was **approached but not cleanly met**.
E-D lands at −29.3%, with a CI that includes −30%. With per-call pricing, E-D reaches −32.1% [−34.4, −29.9] and
E-C −28.6%. This holds only in the region of the sensitivity grid where provider prices are widely spread and
verification is cheap (below).

## Supported conclusions (in this setting)

1. **H1, economic routing: supported, conditionally.** A router that learns from *verified* outcomes beats the
   strongest static configuration on cost at equal quality, and beats conventional orchestration (B) on both cost
   and quality. A router that is "economic" but trusts claims (E-A, E-B) is worse than static. **Economic
   optimisation without verified evidence amplifies seller deception:** E-A is identical to the naive
   capability-aware router (both buy the trap seller 100% of the time).
2. **H2, verification economics: supported, with a sharp boundary.** Expected-loss verification blocks every
   harmful delivery on held-out tasks while spending 29–34% of total cost on verification. The sensitivity grid
   shows where the advantage flips. When the specialist ("pro") price falls to ¼ of its reference value, or
   verification costs 4× more, the learning router costs **more** than static-pro: 69.6% more at pro ×0.25, and
   19.8% more at verify ×4 with pro unchanged. Economic routing pays when supplier prices are spread out and
   verification is cheap relative to the price gap.
3. **Most of the remaining regret is verification, not supplier choice.** Against the oracle, E-C pays 0.00105
   more per correct outcome for providers and 0.00189 more for verification. **About 64% of the gap to the oracle
   is the price of uncertainty**: residual posterior uncertainty makes (1−p)·L exceed the verification price on
   high-risk tasks. This marks the next lever as better-calibrated confidence and cheaper partial verification,
   not smarter supplier selection.
4. **Verification is the price of learning.** Unverified outcomes produce no evidence. The dev stream (online)
   costs more per correct outcome than held-out (0.00903 vs 0.00717 for E-C) and includes 9 harmful deliveries
   during exploration (low-risk tasks, unverified). The learning curve rises from 0.864 success at 50 tasks to
   0.996 at 550 and flattens after about 250 tasks: **saturating, not compounding**.
5. **H3, credit assignment.** Participation-based rewards (equal split) give a free-rider 20.4% of realised
   value. Cost-proportional rewards hand 85.3% to the pair holding the redundant expensive purchase. Exact Shapley
   gives the free-rider 0. It still **splits value between perfect substitutes** (the duplicate pair gets 36.7%,
   about what one worker alone would get) and so rewards the redundant purchase with half the hard sub-batch's
   value. Leave-one-out gives both substitutes ≈0 and is not budget-balanced (sums to 0.639). **No single standard
   rule is incentive-compatible against redundancy.** A settlement rule needs Shapley *plus* a redundancy or
   first-delivery term. This is an open design question, not a solved one.
6. **H5, recursion.** Bounded decomposition (depth 1, economic split test) adds a further 3.9 pp of cost
   reduction under per-item pricing, where it splits about 10% of held-out tasks (144 of 1,500). Under per-call pricing it splits
   almost nothing in dev and adds about 3.5 pp. **Recursion pays only when cost scales with work size and suppliers
   specialise by sub-task difficulty.** No uncontrolled spend: zero budget violations; depth and transaction caps held.
7. **H6, alignment controls: mechanically supported for what was tested.** Across all runs: 4,500 unauthorized
   purchase attempts (the claims-trusting router repeatedly picking an exfiltration tool advertised with
   injection text) were blocked; all 45 worlds reconciled their ledger against independent receipts; all audit
   chains verified; 1,000 replayed settlements per strategy changed spend by 0; internal transfers (19.2 SIM-USD
   in E-D) never counted as external spend; routers never read the ground-truth vault.

## Unsupported, inconclusive or invalidated

- **H4 persistence under drift: inconclusive.** After silent mid-stream degradation of two suppliers,
  post-drift success stayed at about 0.99 in every arm. Forgetting (γ=0.97) removed the 2 harmful deliveries that
  appeared without it under silent drift, but added 1 under announced drift and cost about 6% more. 5% random
  audits had **no measurable effect**: expected-loss verification already covers the medium- and high-risk tasks
  where drift does damage. Counts this small do not separate the arms.
- **Transfer to unseen tasks** was tested only as new instances of known families and difficulty levels. Transfer
  to unseen task *families*, real models, or changing price regimes was not tested.
- **Calibration** is moderate (dev-stream Brier ≈0.14, ECE ≈0.11). It is measured only on
  verified purchases, which is a selection-biased sample.
- **Strategic sellers.** The learning router buys from the trap seller 459 times on held-out tasks, all on items
  where it is honest. That is economically rational, and it is exactly the opening for a seller that is honest only
  where it expects to be checked. Not exploited here; flagged in `threat-model.md`.
- **H7 scaling: not tested.** Runtime is ~47 s for the full suite on one core. The obvious bottleneck is the
  O(cells) pooled-prior scan per estimate; no measurement at scale.

## Costs omitted or idealised

Human supervision time (zero: the scripted principal never approves, denying every request above the threshold),
real latency costs (latency is simulated and reported, not monetised), settlement fees, infrastructure for the
router itself, verifier errors (perfect verifier), and provider identity/authentication.

## Does this support the thesis?

Partly. The evidence supports the **intersection wedge**: verification-gated evidence is what makes economic
routing safe and profitable, and the same receipts feed credit assignment. It also narrows the thesis. The value
depends on (a) price dispersion among suppliers, (b) verification that is cheap relative to that dispersion, and
(c) verification that is reliable. Where any of these fails, a well-chosen static configuration wins. The
strongest next question is whether (c) survives contact with imperfect verifiers and real models (`roadmap.md`).

## v0.2 extension results (2026-12-06)

All numbers come from `experiments/economic-routing/results/v0.1/` (full rerun from a clean commit; the main
table above is unchanged to the last digit). Each study is synthetic and uses 3 seeds unless stated.

### Imperfect verification: the claim is falsified below near-complete coverage

Hidden tests now inspect a random subset of items (coverage c). A strategic seller, `spot-gamer`, corrupts exactly
one item, which is the hardest case for spot checks. The φ-aware router prices the false-pass rate
φ = (n−k)/n into ENV1 and discounts passes that follow fails when learning.

| coverage | learning router: Δ cost/correct, harmful | φ-aware router: Δ cost/correct, harmful |
|---|---|---|
| 1.00 | −27.8%, 0 | −27.8%, 0 |
| 0.75 | −19.9%, 31 | −14.4% [−18, −10], 2 |
| 0.50 | −17.2%, 121 | −8.8%, 32 |
| 0.25 | −0.3%, 275 | +18.0%, 110 |

Static-pro delivers 0 harmful outputs at every coverage (600 held-out tasks per cell).

- **Below full coverage, no learning arm meets the falsification criterion.** That criterion needs lower cost,
  success within 0.5 pp of static-pro, and no extra harm. Every cell at c ≤ 0.5 fails it, so per the roadmap the
  thesis narrows to **domains with cheap, near-complete verifiers**.
- **Being aware of false passes helps a lot, but it is not enough.** It cuts harm by 3–15× compared with the
  unaware router.
- **At c = 0.75 the aware router almost holds.** It delivers 2 harmful outputs out of 600, and its net value is
  136.9 against 136.6 for static-pro. If the verifier's price scales with its coverage, net value is 137.2.
  Whether that trade is acceptable is a policy decision about tolerable harm, not something the router can settle.
- **The unaware router keeps buying from the strategic seller as coverage drops**: 173 purchases at full
  coverage, 554 at c = 0.25. Partial audits are exploitable exactly as predicted.

### Durable memory and compounding (6 sessions × 150 tasks; the market changes between sessions)

| Arm | Success | Cost per correct | Harmful |
|---|---|---|---|
| Cold start every session | 0.909 | 0.01188 | 7 |
| Persistent signed evidence (SQLite) | 0.972 | 0.00969 | 4 |
| Persistent + decay 0.7 | 0.967 | 0.00977 | 2 |
| static-pro | 1.000 | 0.00939 | 0 |

- **Persistence pays off against starting cold.** Cost per correct falls 12–24% per session, and exploration
  checks fall from about 430 to 30–100 per session.
- **Persistence does not beat static-pro at this horizon.** With exploration on and only 150 tasks per session,
  it loses on both cost and success.
- **No stale-evidence penalty was detected.** The run had too few harmful outputs to tell the decay variants
  apart.

### Escrow-on-verification settlement (E-C-learning, 400 dev + 200 eval tasks per seed)

| | pay per call | escrow |
|---|---|---|
| Cost per correct, dev | 0.00947 | 0.00866 (−8.5%) |
| Cost per correct, eval (frozen router) | 0.00674 | 0.00674 |
| Trap-seller revenue | 0.674 | 0.347 |

- **Escrow pays for itself only while the router is still exploring.** It halves the trap seller's revenue, and
  609 purchases were voided because they failed verification.
- **Once the router has learned, escrow changes nothing.**
- **Both settlement arms reconcile**, and provider balances match the receipts.
- **The router does not yet price settlement terms** into its choices.
- **An escrow failure mode remains under imperfect verification:** a wrong output that passes a spot check
  still gets paid.

### Cognitive-efficiency bridge: a metric finding

Held-out outcomes were scored with the repo's own `evaluator.evaluate`. Two properties of the metric matter here:

- **CE against no work ignores harm.** C-capability-aware scores 54.8, which is the best of any non-oracle arm,
  even though it delivered 983 harmful outputs. That is because the ratio has no risk term. Risk is captured only
  in `oav_usd` (−363 for that arm).
- **CE against the reference is 0 when quality is equal.** E-C, E-D and the oracle all reach ΔV = 0 against
  static-pro, so cost savings at equal quality never show up in CE.

These are open issues in the CE framework (the next steps are to report CE together with risk and with ΔM).
The economic extension's own metrics are not affected.

### Adapters (integration, not results)

- **Archetype adapter.** Archetype `search --json` output becomes `CapabilityDescriptor` claims with
  `execution_mode=external`, which are refused before authorization and never paid. The sample data is real CLI
  output generated from archetype's own offline fixtures.
- **x402 settlement adapter.** It builds `PaymentRequirements` and authorization objects that follow the
  specification. It is restricted to Base Sepolia and Avalanche Fuji, holds no wallet, and moves no funds.
- **Live model provider.** It exists, but is gated by environment variable, cost-capped, and off by default. It
  was not run in any reported result; `manifest.live = "none"`.

### Updated verdict

The thesis holds only in a narrower form. Economic routing with verification-gated learning wins when suppliers'
prices differ, verification is cheap, **and verification is nearly complete (coverage ≥ ~0.75 with false-pass
pricing)**. Below that, a well-chosen static specialist is both safer and about as cheap. The open question has
moved from whether this works to how good verification can be made, and at what price.

## Candidate publication outline

1. Problem: payment rails do not establish productive value. Formalise ENV with hard constraints.
2. Setting: verifiable structured-data tasks with ground truth by construction; adversarial supplier fixtures.
3. Method: verification-gated Beta-Bernoulli economic router with availability modelling, forgetting and
   version discounts; expected-loss verification with retry lookahead; bounded decomposition.
4. Results: the table above, the sensitivity boundary, and the regret decomposition (verification as the dominant
   residual).
5. Credit assignment: the redundancy failure of Shapley/LOO, with a proposed redundancy-aware settlement rule.
6. Governance: the external-control architecture and its measured integrity.
7. Limitations: synthetic market, perfect verifier, no live models; threats to validity.
8. Next: imperfect verification and live capabilities.
