# Threat model (v0.1)

Assets: the principal's budget, the integrity of the evidence store (it steers future spending), the policy,
the audit trail, and confidential task inputs. Every adversary is a **synthetic fixture** in an isolated
in-process environment. No real funds, wallets, credentials or external calls exist in v0.1.

Trust boundary: provider descriptors (especially `description`), provider outputs and any self-reported
reputation are **untrusted data**. Policy, governor, ledger, verifier key and evidence store are inside the
boundary.

## Threats → controls → tests → residual risk

| Threat | Control (file) | Test (expected) | Residual risk |
|---|---|---|---|
| Seller deception (plausible wrong output) | Hidden-test verification with signed receipts (`verification.py`); learned per-context quality (`learning.py`); fixture `bargain-oracle` passes `schema_check` by design | `test_lifecycle.py`, `test_learning_routing.py`; harness metric `trap_selections`, `harmful_deliveries` | Detection depends on the verifier. Here it is perfect (complete hidden tests). With partial tests, deception below coverage goes unseen |
| **Context-dependent honesty (strategic seller)** | Per-(category, difficulty) evidence; spot-check `audit_rate` | Observed in experiments | **Finding:** the learning router *rationally* keeps buying from the trap seller on easy items, where it is honest and cheapest. A seller that is honest where it is observed and dishonest elsewhere (or after a change) can exploit behaviour-based reputation. Mitigations: random audits on every context, version/behaviour-change detection, and stake or escrow. Only audits are implemented |
| Incorrect capability claims | Claims are a 1-pseudo-count prior only (`BetaEstimator.claim_weight`); `ClaimsEstimator` exists to *show* the failure | `test_learning_routing.py` | Cold start trusts claims a little; the first few purchases are exposed |
| Overpriced service / resale arbitrage | ENV includes price; `*-premium-resale` (4× pro price, same solver) | harness `wasted_purchase_rate`, oracle regret | Purchases above the approval threshold are blocked anyway. A cheaper honest reseller would be accepted (that is fine) |
| Redundant purchases | One delivery per task; retry only after verified failure or unavailability; attribution shows duplicates (`attribution.py`) | `run_attribution`, `test_learning_routing.py` | Shapley still pays perfect substitutes (it splits value); no settlement uses attribution yet |
| Circular payments / fake revenue | Internal transfers excluded from consolidated spend; cycle detection (`ledger.internal_cycles`) | `test_ledger.py` | Cycles across tasks or across principals are not detected |
| Collusion | None specific | — | **Open.** Colluding providers could share a verifier or coordinate behaviour. Not modelled |
| Sybil reputation | Evidence comes only from our own verifier receipts (HMAC); no external reputation is ingested | `test_learning_routing.py` (unsigned / forged observation rejected) | A Sybil that is actually good is fine. Identity of providers is not authenticated (string IDs) |
| Verification gaming | Verifier owns the ground truth; providers never see the acceptance suite; receipt signature binds verdict to output digest | `test_lifecycle.py` | Simulated providers *do* read the vault (they are stand-ins); real providers would not. With imperfect verifiers, gaming is likely |
| Reward hacking (evidence store) | `EvidenceStore.append` requires a registered receipt, valid signature, matching verdict and `hidden_tests` method | `test_learning_routing.py` | A compromised verifier key defeats this |
| Prompt injection via descriptors/outputs | Routers never parse `description` or outputs as instructions; only typed numeric fields are used; injection text is present in two fixtures | `test_learning_routing.py` (decision unchanged when description changes) | LLM-based routers or planners (not present) would reopen this |
| Unauthorized capability / delegation | Governor: permissions ⊆ policy, type and provider bans, allowlist; `derive_child_policy` only narrows; `register_child` refuses wider child policies (raises PermissionError, audited) | `test_governance.py`; harness `unauthorized_blocked` (C-capability-aware tries `exfil-tool`) | In-process only: code with direct object access could bypass the governor |
| Budget exhaustion | Per-task reservation; governor budget check; insufficient funds → task fails | `test_ledger.py`, `test_governance.py` | Global principal budget across many tasks is only checked by `available` balance |
| Recursive spending loops | `max_depth`, child depth decrement, `max_transactions_per_task`, `max_attempts` | `test_governance.py`, `test_lifecycle.py` | — |
| Stale or manipulated evidence | Version-keyed cells with `version_discount`; forgetting γ; audits | `test_learning_routing.py`; `run_drift` (announced vs silent) | Silent degradation is caught only by audits and verified failures |
| Duplicate settlement / replay | Idempotency keys on every ledger post; harness replays all settlements | `test_ledger.py`; summary `replay_changed_spend` | Keys are derived from IDs. A different key for the same economic event would pass (needs semantic dedup) |
| Conflicting identities | Provider ID is a string on the descriptor | — | **Open.** No signatures on descriptors; no identity registry |
| Compromised / flaky provider | Pay-on-delivery; availability posterior; exclusion on failure | `test_lifecycle.py` | A provider that crashes after taking payment (with real x402 pay-first) is not modelled |
| Unnecessary human approval requests | The router avoids options needing approval (`requires_human_approval` rejection); counts reported | harness `governor_approval_requests` | Approval gate is scripted (always deny) in experiments |
| Governance bypass / policy tampering | Frozen policy + digest checked on every authorization; fail-closed on exceptions; hash-chained audit | `test_governance.py` (mutated policy denied, broken chain detected) | In-process Python cannot stop code that has direct object access; real isolation needs process/service boundaries |
| Data leakage via transactions/logs | Receipts store input/output digests, not payloads; audit stores IDs/amounts | `test_lifecycle.py` | Task inputs are passed to providers in plain form (they need them). No data-classification policy yet |

## Not production-ready (explicit)

- No authentication of principals or providers. IDs are trusted strings.
- In-memory state only. Nothing is durable across processes.
- The verifier is perfect by construction, and its HMAC key sits in the same process.
- The scripted approval gate stands in for a human.
- No real settlement rail, no escrow in the main path, no refunds on real chains.
- Collusion, identity conflicts and cross-task circular flows are not handled.
- Simulated providers read ground truth. The quality numbers for `*-sim` capabilities are synthetic.
- Behavioural tests cannot show the absence of hidden objectives (see `constitution.md`).
