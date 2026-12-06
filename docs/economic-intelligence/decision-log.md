# Decision log (ADR-style)

Each entry records the decision, the alternatives considered, the reason, and its consequences. Entries are
appended and never rewritten.

## ADR-001: Research wedge = verification × credit assignment × routing
- **Decision.** Build one loop where verification produces evidence, evidence updates routing, and the same
  records feed attribution and accounting.
- **Alternatives.** Market liquidity or a marketplace (no demand evidence); reputation registry (ERC-8004
  data shows it is cheaply gamed); pure model routing (crowded: RouteLLM, Not Diamond, LiteLLM).
- **Why.** The landscape scan (`research-landscape.md`) finds each piece has precedent, but not the combination.
  Verification is the bottleneck: without it, learning has no labels and payment proves nothing.
- **Consequence.** Novelty claims are limited to the combination and the measured evidence.

## ADR-002: Benchmark = synthetic structured-data tasks with ground truth by construction
- **Decision.** Four families (dates, units, contacts, csv) × difficulty (easy/medium/hard/mixed). The
  generator picks the answer and then renders the input, so the truth comes from no solver.
- **Alternatives.** SWE-bench (expensive, slow, Docker-heavy, needs live models); GitHub issue
  classification (labels are noisy); repo capability identification via archetype (precision 0.424 at best,
  agent-labelled).
- **Why.** Objective success, cheap repeatable runs (seconds), several strategies that can each be right,
  genuine solver bugs, public-safe data, no API keys.
- **Consequence.** External validity is limited. Deterministic solvers have crisp competence boundaries
  (succeed or fail by difficulty), which makes learning easier than with real models.

## ADR-003: No LLM, no blockchain, no LangGraph, no LiteLLM in v0.1; pydantic is the only dependency
- **Why.** These are not needed to answer H1–H5 locally. Each would add cost and non-reproducibility before
  a baseline exists.
- **Consequence.** "Simulated" providers (`generalist-sim`, `frontier-sim`, `bargain-oracle`) stand in for paid
  models by reading ground truth and injecting errors. They are labelled everywhere. A live adapter is the next
  milestone (see `roadmap.md`).

## ADR-004: Per-item pricing is the default metering
- **Decision.** `Pricing.model="per_item"`: cost = per-item price × number of input items, a stand-in for
  token metering. `pricing_model="per_call"` (×6 = mean task size) is kept as a variant.
- **Why.** With flat per-call pricing, the first runs showed recursive decomposition **never** paid: one
  `pro` call handles every item for one price, so splitting into lite/standard/pro calls plus overhead always
  cost more. Real model APIs meter by size, so per-item is the more faithful default.
- **Consequence.** H5's outcome depends on the metering model, and both are reported. This is a substantive
  finding, not a tuning trick: decomposition pays only when cost scales with work size.

## ADR-005: Perfect hidden-test verifier (stated limitation)
- **Decision.** `hidden_tests` compares against complete ground truth, so verification is perfect.
  `Verifier.coverage` (spot checks) exists but is not used in the main run.
- **Why.** This isolates the economics of *when* to verify from *how well* verification works.
- **Consequence.** Results overstate what verification can deliver. Imperfect verification is the next
  experiment.

## ADR-006: Learn availability separately from quality (fix after observed failure)
- **Observed.** In early held-out runs, the learning router abstained on some hard tasks. `flaky-pro`
  (60% available, claims 0.97) looked best. Its unavailability was never learned because only *verified
  outputs* produced evidence, and it used up the 3-attempt limit while the router then took cheap gambles.
- **Decision.** Add an availability posterior from execution status (system-observed, so not a seller
  claim), multiply it into p, and make the retry lookahead aware of the remaining attempts (R=0 on the last
  attempt).
- **Consequence.** Held-out abstentions disappeared in the diagnostic runs. All reported numbers come from the
  fixed version, and this entry is the record of the change.

## ADR-007: Hard constraints are checked twice and never monetized
- **Decision.** Economic routers filter infeasible candidates (permissions, budget, deadline, approval
  threshold), and the `Governor` independently re-checks every purchase, fail-closed.
- **Consequence.** Economic routers never trigger governance denials. Naive routers do, which is how
  governance is measured (`C-capability-aware` vs `exfil-tool`).

## ADR-008: Pay-on-delivery settlement in the main path
- **Decision.** Undelivered calls are not paid. Delivered-but-wrong calls are paid (x402 `exact`-like).
  Escrow-on-verification is modelled (`Pricing.terms`, `Ledger.refund`) but not used in the main path.
- **Why.** This shows honestly that payment ≠ verified delivery. Conditional payment needs infrastructure
  beyond plain x402 (authCapture, ERC-8183-style evaluators).

## ADR-009: Branch name
- The brief suggested `research/economic-intelligence`. The session's git policy requires developing on
  `claude/adoring-shannon-ffb8av`, so all work is committed there. Nothing is merged to the default branch.

## ADR-010: Sibling repositories are read-only references
- archetype, compound, enterprise-ai-gateway, open-agent-scaler and vector were cloned and audited, and none
  was modified. archetype, enterprise-ai-gateway and vector have **no license file**, so only patterns (not
  code) were used. compound and open-agent-scaler are MIT, and their patterns were reimplemented rather than
  copied. x402 is referenced, not modified.

## ADR-011: Oracle used only for regret
- `OracleEstimator` uses success rates measured offline by brute force (60 tasks per cell). Routers under
  evaluation never see it. It defines regret and an approximate upper bound. It is not a perfect oracle: the
  table is estimated, and verification decisions still follow the ENV rule.

## ADR-012: One repository, adapters only (2026-12-06)
Everything lives in this repo, with no forks and no vendored copies. Sibling repositories are read only. Their
output enters through thin adapters (`adapters/archetype.py`), and their patterns are re-implemented natively.
External catalog entries are `execution_mode=external` and can never be executed or paid.

## ADR-013: False-pass-aware routing assumes one wrong item
φ = (n−k)/n is exact for a seller that corrupts a single item and conservative for honest noise. The perfect
verifier stays the default (`assume_perfect_verifier=True`), so v0.1 numbers reproduce bit for bit.

## ADR-014: Escrow is an option, not the default
Pay-on-delivery stays the main path. Escrow (`terms=escrow_on_verification`) voids a purchase that fails
verification. x402 support is a testnet-only object builder. No wallet, signer or funds exist in this repository.

## ADR-015: The live model is gated and excluded from results
`live.py` needs an explicit environment opt-in, an API key and a USD cap. Reported results never use it. The
executor still settles the quoted price rather than metered cost, which is a known TODO.
