# Architecture (v0.1): what exists, what is deferred

A single local Python package, `economic_intelligence/`, whose only dependency is pydantic. There are no
services, network calls, blockchain, LLM or LangGraph. Every component is in-process, so an experiment can be
replayed from a seed and a config.

## Lifecycle of one task

```
 Principal ──TaskIntent(budget, value V, loss L, deadline, risk, policy_ref)──┐
                                                                              ▼
 [governance] Policy (frozen, digest) ── Governor.register ── AuditLog (hash chain)
                                                                              │
 [ledger] reserve(task budget) ◄──────────────────────────────────────────────┤
                                                                              ▼
 ┌─► [routing] Router.decide(task, ctx, excluded, spent, attempts_left)
 │       uses [discovery] CapabilityRegistry.discover(category)  (claims)
 │       and  [learning]  estimator.estimate / sample / availability  (observed)
 │       → RoutingDecision{candidates[ENV, p, n, rejections], selected, verify?}
 │                                    │
 │   [governance] Governor.authorize_purchase  — fail-closed, deny-by-default
 │                                    │ allowed
 │   [execution] Provider.execute → ExecutionReceipt
 │   [ledger] settle(provider) only if delivered (pay-on-delivery)
 │   [learning] observe_availability(delivered?)
 │                                    │ verify?
 │   [verification] Verifier.verify → signed VerificationReceipt; settle(verifier)
 │   [learning] EvidenceStore.append(obs) — only with a valid signature → router.observe
 └── fail → exclude capability, retry (≤ max_attempts)        pass / unverified → deliver
                                                                              │
 [ledger] release unspent reservation ── reconcile(ledger vs receipts) at end of run
 [experimenter only] grade against GroundTruthVault (never visible to the system)
 [telemetry] OTel-shaped spans for every step under one trace_id
```

`RecursiveCoordinator` (Experiment D) wraps this. For a heterogeneous task it compares the router's own ENV for
"direct" against "split by item level − coordination overhead". If splitting wins, it derives a narrower child
policy per sub-task, records an internal budget transfer, runs the children, and merges their outputs. A failed
child fails the parent and the remaining children are cancelled.

## Layer → module map

| Layer (brief §8) | Module(s) | Implemented in v0.1 | Deferred |
|---|---|---|---|
| 1 Principal & governance | `governance.py` (`Policy`, `Governor`, `AuditLog`, `derive_child_policy`) | Frozen policy plus digest tamper check; permission/type/allowlist/provider/budget/deadline/depth/transaction limits; approval gate (scripted in experiments: absent principal → deny); revoke/cancel kill switch; hash-chained audit | Authentication of principals (IDs are trusted strings); multi-tenant isolation; policy versioning UI |
| 2 Capability discovery | `capabilities.py` (`CapabilityRegistry`, `CapabilityDescriptor` in `contracts.py`) | Local registry of 21 capabilities (9 candidates per category): 12 deterministic tier solvers, 2 simulated models, and adversarial fixtures (simulated trap seller, 4 resale wrappers, flaky-pro, exfil-tool) | Archetype adapter, MCP registry, A2A Agent Cards |
| 3 Economic router | `routing.py` | Static, cascade, claims-based, and economic routers (claims / Beta-learning / oracle) with expected-loss verification and retry lookahead | Contextual features beyond (category, difficulty); quotes and negotiation (`EconomicQuote` is defined but unused) |
| 4 Recursive execution | `execution.py` (`Executor`, `RecursiveCoordinator`) | Parent/child tasks, budget inheritance, depth limit, failure propagation, cancellation, idempotent settlement keys | Checkpointing/resume; depth > 1 in practice; RLM-style recursive *inference* (different thing) |
| 5 Verification | `verification.py` | `schema_check` (weak) and `hidden_tests` (complete, so perfect, which is a stated limitation); `coverage` knob for spot checks; HMAC-signed receipts | Partial hidden tests in experiments; cross-model judges; human review; external attestations |
| 6 Credit assignment | `attribution.py` | Equal split, cost-proportional, leave-one-out, exact and MC Shapley over counterfactual re-grading of recorded outputs | Attribution feeding settlement; attribution in sequential (non-parallel) traces |
| 7 Settlement | `ledger.py` | Simulated double-entry micro-unit ledger: reservations, idempotency, refunds, internal transfers, reconciliation, cycle detection | x402 testnet adapter, signed payment receipts, escrow via `authCapture` |
| 8 Learning & memory | `learning.py` | Append-only signed-evidence store; Beta-Bernoulli per (capability, version, category, difficulty) with pooled prior, claim prior, forgetting γ, version discount; separate availability posterior; Brier and ECE | Persistence across runs (in-memory only); distribution-shift detection beyond forgetting |
| 9 Observability | `telemetry.py` | OTel-shaped spans (trace_id/span_id/parent_span_id); sample trace exported per run | OTel/Langfuse exporters |
| Experiment harness | `experiment.py`, `report.py`, `tasks.py` | Task families with ground truth by construction, controls vs experiments, paired bootstrap, drift, sensitivity, attribution, manifests | Real-task benchmark; live models |

## Claims vs observed performance

`CapabilityDescriptor` fields (`claimed_quality`, `claimed_latency_ms`, `availability`, `description`) are
**provider claims**. Observed performance exists only in `learning.BetaEstimator` cells built from signed
verification receipts, plus the availability counts observed from execution status. `description` is
untrusted text: no router reads it. The claim enters the learner only as a prior worth one pseudo-observation
(`claim_weight=1.0`).

## Execution modes (always labelled)

- **deterministic**: real local solvers (`dates/units/contacts/csv` × `lite/standard/pro`, plus resale, flaky
  and exfil wrappers). Their failures are genuine bugs on unsupported inputs.
- **simulated**: `generalist-sim`, `frontier-sim`, `bargain-oracle`. They read ground truth and inject
  errors at configured per-item rates. Their quality is **synthetic**.
- **live**: none in v0.1.

## Integration boundaries with sibling repositories (read-only audit, no code copied)

| Repo | License | What it actually has | Boundary for us |
|---|---|---|---|
| archetype | **none (no LICENSE)** → patterns only | Working capgraph (sqlite): `GraphStore.assertions_for(subject_id, predicate)`, `evidence_rows(ids)`, `capability_search(store, query, k, filters)` → `Result{repo_id, matched_capabilities, verified, inferred, limitations}`; CLI `… capgraph.cli search --json`. Held-out extraction precision 0.424 (25 repos, agent-written labels, no runtime verification) | A future `ArchetypeDiscovery` adapter maps each `Result`/assertion to a `CapabilityDescriptor` whose quality is a **claim** (assertion confidence, verified vs inferred status). Our evidence store, not archetype's confidence, decides routing. Called via the CLI/JSON boundary, never imported wholesale |
| compound | MIT | Brier score plus 10-bin reliability; weight relearning blended with the prior at a 5-sample minimum; "skipped" instead of invented outcomes; disposition tracking | Adopted as *patterns*: Brier/ECE in `learning.py`; never invent an outcome (unverified deliveries produce no evidence). Brokerage, holdings and price code are out of scope |
| enterprise-ai-gateway | **none** | Deny-by-default layered policy resolution with recorded reason. **Hooks swallow errors (fail-open) and the audit is plain pino logs, not hash-chained**; no authentication | Pattern only: reasoned deny decisions. We deliberately fail **closed** and hash-chain the audit. No code reused |
| open-agent-scaler | MIT | Frozen-dataclass Agent/Team/Skill specs; LangGraph export is a no-op linear template | Little reusable. Agent populations here are capability descriptors |
| vector | **none** | `DecisionPacket` with alternatives, tripwires and audit trace; method-tagged scores; LLM-driven scoring and stubs | `RoutingDecision` keeps every candidate with its ENV, p, evidence n and rejection reasons (alternatives plus audit). Tripwires are future work |
| x402 (fork) | upstream Apache-2.0 | Payment protocol | Settlement adapter **deferred**. `Ledger` is the interface boundary. x402 settles payment and does not verify delivery (see `economic-model.md`) |

## Scaling notes (not built, H7)

The per-decision cost is O(candidates × evidence cells), from the pooled-prior scan. Index cells by
(capability, category) before scaling. The ledger and audit are append-only lists, so a durable store is
needed past a single process. Gross-volume scenarios such as 10B tx/day are illustrative only. Netting and
batching would sit behind the `Ledger` interface.
