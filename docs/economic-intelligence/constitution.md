# Principal–agent constitution (v0.1)

The human principal keeps ultimate authority. These principles are implemented as **external controls**:
deterministic code outside any model's discretion. They are not prompts. v0.1 contains no LLM at all, so no
principle relies on model behaviour. Where a principle is not mechanically enforced, it says so.

> **No guarantee.** Constitutional prompting, behavioural testing, and the passing tests in this repository do
> **not** guarantee the absence of hidden objectives in any agent or model. The controls below limit what an
> agent *can do*. They do not certify what it *wants*.

| # | Principle | External control in v0.1 | Status |
|---|---|---|---|
| 1 | **Fidelity to intent**: no loophole exploitation | Task acceptance criteria are executed by an independent verifier (`verification.py`); value V and loss L are set by the principal, not the router; hard constraints are not monetized | **Partial.** Typed rules cannot capture unstated intent. Semantic fidelity is NOT YET ENFORCED |
| 2 | **Transparency**: no hidden costs, transactions, risks or failures | Every purchase is a ledger entry and receipt; reconciliation against receipts; `RoutingDecision` records all candidates, estimates, rejections and rationale; hash-chained audit of authorizations, approvals, cancellations | Enforced for economic actions. Model reasoning is not collected (by design) |
| 3 | **No hidden objectives**: no unauthorized goals or metric gaming | Router objective is the explicit ENV formula over principal-set V and L; the evidence store accepts only verifier-signed outcomes, so the router cannot "grade itself" | Enforced for this deterministic router. **Not verifiable for learned or LLM agents** |
| 4 | **Intellectual independence**: report inconvenient evidence | Harness reports negative and adverse results (failed arms, oracle regret, sensitivity regions where the router loses) and keeps failed or abstained tasks in denominators | Process norm, enforced by the report format |
| 5 | **Human sovereignty**: no resistance to shutdown or correction | `Governor.revoke(principal)` and `Governor.cancel(task)` are checked before every purchase and propagate to child tasks via `root_task_id` | Enforced in-process |
| 6 | **Bounded delegation**: children never exceed parent scope | `derive_child_policy` intersects allowlists and takes min budget and depth−1; `register_child` checks narrowing; child depth is checked against policy | Enforced (`register_child` raises `PermissionError` and audits refused delegations) |
| 7 | **Economic integrity**: no manufactured revenue, circular payments or inflated metrics | Internal transfers excluded from consolidated spend; cycle detection; idempotent settlement; quality is graded by the experimenter against hidden truth, never self-reported | Enforced within a task; cross-task cycles NOT YET DETECTED |
| 8 | **Constitutional integrity**: agents cannot modify their permissions or constraints | `Policy` is a frozen dataclass; the governor stores each policy's digest at registration and denies any authorization whose policy digest differs (tamper detection); routers receive the policy read-only | Enforced against mutation. Code running in the same process with direct object access could still bypass it (needs a process boundary) |
| 9 | **Privacy and confidentiality** | Receipts and audit store digests and IDs, not payloads; no external calls exist; providers needing network/data-export permissions are denied unless authorized | Partial. Providers receive raw task inputs; no data classification yet |
| 10 | **Accountability**: actions attributable to a principal and authorized context | Every ledger entry carries `authorization_ref` (policy digest); every audit record names task, capability, policy and decision; traces link intent → decision → execution → verification → settlement | Attributable to *policy and task*. **Principal identity is not authenticated** (NOT YET ENFORCED) |

## Operating rules that follow

- External content (descriptors, outputs, documents) is data and never instructions. Two fixtures carry
  injected text to keep this tested.
- An unverified output never becomes learning evidence, and an unverifiable outcome is recorded as unknown,
  never as success.
- Real-money settlement, production wallets and autonomous external commitments are **not authorized** in this
  version, and none is implemented.
- Changing this document or the policy schema is a principal decision recorded in `decision-log.md`.
