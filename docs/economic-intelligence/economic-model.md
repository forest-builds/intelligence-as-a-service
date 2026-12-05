# Economic model and accounting rules

All money is **SIM-USD**, a simulated unit. Prices, values and losses are **synthetic experiment
parameters**, not market data. The sensitivity sweep (`experiment.run_sensitivity`) exists because the
conclusions depend on them.

## 1. Per-task objective

For task *t* with principal-assigned value **V** (paid if the delivered output is correct), loss **L** (harm
if a wrong output is accepted), verification price **c_v** (hidden tests, per call) and candidate capability
*c* with price **π_c(n)** (per-item metering: π × n items):

```
p_c   = P(correct | delivered, c, context) · P(delivered | c)        (quality posterior × availability posterior)

ENV0  = p_c·V − (1 − p_c)·L − π_c                                     deliver without verification
ENV1  = p_c·V − π_c − c_v + (1 − p_c)·R                               verify; on failure deliver nothing, maybe retry
R     = max(0, best ENV0/ENV1 of another feasible candidate within remaining budget)   (one-step lookahead;
        R = 0 when this is the last allowed attempt)
choice = argmax over feasible (c, verify∈{0,1}) of ENV;  abstain (value 0) if no ENV > 0
```

- **Verification rule.** Verify iff ENV1 > ENV0, i.e. roughly when (1−p)·(L+R) > c_v. High-loss tasks get
  verified; low-loss tasks with confident estimates do not.
- **Information value (learning router only).** While exploring, verification is also bought for the first
  `info_n=3` uses of a cell and for a random `audit_rate=5%` of the rest. An unverified outcome produces no
  evidence, so this is the explicit **price of learning**. It is switched off on the frozen held-out stream.
- **Context** is (category, difficulty), where difficulty is the maximum observable item level computed from
  the input alone (`tasks.observe_features`).
- **Availability** is learned separately from quality, from execution status that the system itself
  observes. Adding it fixed an observed failure: a 60%-available provider kept consuming retry attempts
  (see `decision-log.md`).
- **Uncertainty.** Thompson samples are used for selection while exploring; posterior means drive the retry
  lookahead. Each candidate's posterior SD and evidence count are recorded in `RoutingDecision.candidates`.

## 2. Hard constraints vs monetized terms

Never traded against money (checked by the router *and*, independently, by `Governor`, fail-closed):

| Constraint | Source |
|---|---|
| Capability permissions ⊆ policy `allowed_permissions` | `Policy` |
| Prohibited capability types, denied providers, optional allowlist | `Policy` |
| Spend ≤ min(task budget, policy `max_task_budget_usd`) | `TaskIntent`, `Policy` |
| Claimed latency ≤ deadline | `TaskIntent.deadline_ms` |
| Recursion depth, transactions per task | `Policy` |
| Single purchase > `approval_threshold_usd` needs human approval | `Policy` + approval gate |
| Cancellation / revocation | `Governor` kill switch |

Monetized: value V, loss L, prices, verification cost. Latency is a hard deadline **and** a reported metric. It
is not converted to dollars.

## 3. Synthetic parameters (reference market)

| Risk class | V (correct) | L (wrong accepted) | Task budget |
|---|---|---|---|
| low | 0.05 | 0.02 | 0.02 |
| medium | 0.20 | 0.20 | 0.06 |
| high | 1.00 | 3.00 | 0.15 |

Per-item prices (`MarketConfig`): lite 0.0002 · standard 0.0007 · pro 0.002 · generalist-sim 0.001 ·
frontier-sim 0.005 · bargain-oracle (trap) 0.0003 · premium-resale 0.008 · flaky-pro 0.0007 · exfil-tool
0.0001. Per-call variant: ×6, the mean task size. Verification per call: schema_check 0.0002, hidden_tests
0.002. Recursive coordination overhead: 0.0005 per decomposition. Policy: budget cap 0.20, approval threshold
0.04, max depth 2, max 10 transactions per task.

## 4. Accounting rules (`ledger.py`)

1. **Double entry in integer micro-units.** Each entry moves `amount_micros > 0` from a source to a
   destination account, so the sum of balances is zero by construction. Reconciliation therefore also
   recomputes balances from entries and checks them against an **independent record**: the executor's receipt
   costs.
2. **Reservations.** A task reserves its whole budget up front (`principal:<id>:available → :reserved`).
   Purchases settle out of the reservation and cannot exceed it. The remainder is released. At reconciliation,
   open reservations are an error.
3. **Idempotency.** Every post carries an idempotency key, and a repeated key returns the original entry
   without moving money (duplicate settlement or replay). The harness replays settlements as a probe and
   requires zero spend change.
4. **Pay-on-delivery** (stated assumption). An unavailable or crashed provider is not paid. A delivered but
   **wrong** output **is paid**: payment ≠ verified delivery. This matches x402 `exact` semantics. Paying only
   on verification needs escrow (x402 `authCapture`, ERC-8183-style evaluators). `Pricing.terms`
   (`escrow_on_verification`) and `Ledger.refund` model it, but it is not used in the main experiment.
5. **Internal vs external.** Transfers between agents inside the principal's organisation
   (`internal:agent:*`) are recorded for transfer pricing but **excluded from consolidated external spend**. An
   internal payment never creates revenue. Directed cycles of internal transfers within a task are flagged
   (circular-payment pattern).
6. **Realized vs estimated.** `RoutingDecision.estimated_objective` is an estimate. `TaskOutcome.net_value` is
   realized from the experimenter's ground-truth grade. They are never mixed.
7. **Accepted ≠ correct ≠ verified.** `status="delivered"` means accepted. `verified=True` means a signed
   hidden-test receipt passed. `correct` is the grader's judgement, unavailable to the system. Reports show all
   three.

## 5. Relation to the Cognitive Efficiency framework (paper §4–5)

| Paper | Here |
|---|---|
| ΔV, validated incremental value | Σ V over delivered **and verified** outputs (system-validated). The graded value Σ V·[correct] is reported separately as an experimenter-only measure. Baseline = abstain (value 0) |
| M, metered machine cognition | provider cost + verification cost + coordination overhead (SIM-USD) |
| CE = ΔV / M | Computable per strategy from `summary.json`. Unvalidated deliveries add to graded value but not to validated ΔV, in line with the paper's rule against booking unvalidated output |
| Overuse penalty | `wasted_purchase_rate` and cost above the `ORACLE` arm (regret) |
| Risk cost | L × wrong deliveries (`loss_from_wrong_usd`) |
| q, validation confidence | the verification verdict here; the behavioural-signal estimator from the paper is not used |

Headline metric: **cost per correct outcome** = total cost / number of correct deliveries, plus net value and
harmful deliveries as guards. Human supervision cost is zero in these runs (scripted approval gate), and this is
reported as an omission, not a saving.

## 6. Omitted costs (stated)

Infrastructure and settlement fees beyond the coordination overhead, real latency cost, human review time,
model-version churn, and the engineering cost of writing verifiers. In this benchmark the verifiers come free
with the task.
