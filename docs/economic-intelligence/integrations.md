# Integrations: adapters, settlement, trust boundaries

Thin adapters only. Nothing is forked or vendored. Sibling repositories are read-only
references.

## 1. Discovery: archetype capgraph → `CapabilityDescriptor` (`economic_intelligence/adapters/archetype.py`)

**Boundary.** archetype has no LICENSE, so none of its code is imported or copied. Its CLI runs as an
external program, and we parse the JSON it prints:

```
python -m src.archetype.capgraph.cli --data-dir D search "<query>" --json   # {query, capabilities, results[Result]}
python -m src.archetype.capgraph.cli --data-dir D show owner/name --json    # {repository, assertions, ...}
```

`Result` fields come from `archetype/src/archetype/capgraph/search.py`: `repo_id, full_name, url, score,
matched_capabilities[{capability, confidence, status, method, extracted_at, evidence}], verified, inferred,
limitations, why`. The Result-level `verified`/`inferred` lists hold *repository property* labels (license,
container, ...). Whether a capability was verified is the per-capability `status`.

**Sample.** `tests/fixtures/archetype_search_sample.json` and `archetype_show_sample.json` are **real CLI
output**. We built a temporary graph (in a scratch `--data-dir`) from archetype's own offline test fixtures
(`tests/archetype/capgraph/conftest.py`: `FakeSource`, `FIXTURES`, `add_registry`, then `extract_all` and
`resolve`, matching its `data_dir` pytest fixture). We then ran
`search "ocr scanned documents and pdf table extraction" -k 5 --json` and `show fixture/ocrbox --json`.
The repositories are synthetic (`fixture/*`). `fixture/ocrbox` deliberately contains a prompt-injection
README, and archetype flags it.

**Mapping.** All values are claims:

| Descriptor field | Value |
|---|---|
| `capability_id` | `archetype:<full_name>` |
| `provider_id` | owner (before `/`) |
| `capability_type` | `tool` |
| `categories` | matched ontology capabilities (`ocr`, `pdf-table-extraction`, ...) |
| `claimed_quality` | `min(cap, conf × (0.75 + 0.25 × score/best_score))`. `conf` = max capability confidence (0.2 if lexical-only). `cap` = 0.9 if any capability is `verified`, 0.8 if all are inferred, 0.5 if archetype flagged prompt-injection signals |
| `provenance` | `archetype-capgraph:<method>` (e.g. `rules-v1.1`) or `archetype-capgraph:lexical` |
| `execution_mode` | `external` (new enum value: declared in an external catalog, not executable in-process) |
| `pricing` | 0 SIM-USD per call (archetype publishes no prices) |
| `availability` / `claimed_latency_ms` | 0.0 / 1 h sentinel (we cannot call it; unknown latency fails deadlines) |
| `description` | `why`, **UNTRUSTED**, whitespace-collapsed, truncated to 240 chars (archetype's `security.MAX_SNIPPET_CHARS`) |

**Never paid.** `register_discovered(registry, descs)` registers `ExternalProvider`s, whose `execute()` always
returns `unavailable`. It refuses to shadow an existing capability id. There are three independent guards:

1. Category mismatch: archetype capabilities do not match benchmark task categories, so `discover()` never
   returns them for benchmark tasks. A test checks that E-C-learning routing is identical with and without
   them.
2. `availability = 0`: claims-based routers multiply p by it, so the expected net value (ENV) is never
   positive.
3. `Executor` refuses any `execution_mode == external` capability before governance authorization. It counts
   the refusal as a denial and excludes the capability, so no receipt or ledger entry is ever created. This is
   tested with an adversarial descriptor that claims our category at quality 1.0 and price 0, and a
   claims-trusting router that selects it.

The description cannot steer routing. No router reads it, and a test shows identical candidate evaluations
for a benign description and an injection string.

## 2. Settlement backends (`economic_intelligence/settlement.py`)

`SettlementBackend` protocol: `authorize(task_id, payee, amount, idem_key)`, `capture(auth, amount)`,
`void(auth)`, `refund(capture)`. All are idempotent: repeating a call returns the original object and moves
no money.

* **`LedgerSettlement(ledger, principal)`** maps onto the simulated ledger: authorize = `reserve`, capture =
  `settle` plus release of the uncaptured remainder (one capture per authorization), void = `release`, refund =
  `refund`. `receipt_costs` feeds `Ledger.reconcile`.
* **`X402Settlement`** is a skeleton that builds x402 v2 message shapes and delegates I/O to an injected
  `transport`. It has no HTTP or chain code of its own.
  * **Refuses to construct** unless `network ∈ {base-sepolia / eip155:84532, avalanche-fuji / eip155:43113}`.
    These are the only networks the fork labels as testnets (spec v2 §11.1, `python/x402/mechanisms/evm/v1/constants.py`).
    It also requires an explicit, positive, finite `spend_cap_usd` per run. Authorizations beyond the cap are
    refused.
  * `exact`: authorize builds `PaymentRequirements {scheme, network, amount, asset, payTo, maxTimeoutSeconds,
    extra{name, version}}` and a signed `PaymentPayload {x402Version, resource, accepted, payload{signature,
    authorization{from,to,value,validAfter,validBefore,nonce}}, extensions}`. Nothing is sent at authorize.
    capture sends `/verify` then `/settle` (body `{x402Version, paymentPayload, paymentRequirements}`). void
    discards the payload. refund **raises**: exact has no way to return funds.
  * `authCapture` (two-phase, `autoCapture: false`) is the mapping for `escrow_on_verification`. authorize sends
    `/verify` + `/settle`, which locks the funds in escrow. capture/void/refund go to the transport as the
    `captureAuthorizer`'s escrow operations. The `extra` field carries `captureAuthorizer, captureDeadline,
    refundDeadline, feeRecipient, minFeeBps, maxFeeBps, autoCapture, assetTransferMethod`. The EIP-3009 `to` is
    the token collector, and the payload carries a `salt`. The signer is injected. For authCapture it must
    return the payer-agnostic PaymentInfo nonce, which needs keccak and EIP-712, deliberately not implemented
    here.
  * Fork files read: `specs/x402-specification-v2.md` (§5.1–5.4, §7.1–7.2, §11.1),
    `specs/schemes/exact/scheme_exact.md`, `specs/schemes/authCapture/scheme_authCapture.md`,
    `specs/schemes/authCapture/scheme_authCapture_evm.md`, `python/x402/mechanisms/evm/constants.py`,
    `python/x402/mechanisms/evm/v1/constants.py`.
  * 1 SIM-USD is mapped to 1 testnet USDC (6 decimals, the same as the ledger's micro-units). Testnet tokens
    have no value. The adapter does not handle real funds.

### What x402 does NOT guarantee

x402 verifies and settles **payments**. The facilitator checks the signature, amount, network, deadlines and
balance. It does **not** check that the resource was delivered, that it is correct, or that it is fit for
purpose. With `exact`, the seller is paid for a wrong answer, and nothing in the protocol gets the money back.
`authCapture` makes withholding possible (void before capture, refund before `refundDeadline`, client reclaim
after `captureDeadline`). The *decision* to capture still belongs to the captureAuthorizer, here driven by our
own verifier. Seller identity, reputation, disputes and output quality are outside x402. A compromised
captureAuthorizer or verifier can still pay for bad work.

## 3. Escrow terms in the executor (`execution.py`)

When `pricing.terms == "escrow_on_verification"` **and the router buys verification**, the provider price stays
held in the task reservation. It is captured (settled to the seller) only after a PASS. On FAIL the hold is
voided: the seller gets nothing, the execution receipt records cost 0, and the amount returns to the task's
remaining budget. If the router does not verify, there is no evidence to condition on, so the purchase is
**paid on delivery** (the same as `pay_per_call`). The `pay_per_call` path is byte-identical to before: the
quick experiment summary is unchanged.

`python -m economic_intelligence.escrow_study` runs the same streams with the E-C-learning router twice: once
with every seller on `pay_per_call` and once with every seller on `escrow_on_verification` (3 seeds, 400 dev +
200 eval). It reports principal cost per correct, trap-seller and other-seller revenue, captures and voids,
and ledger reconciliation. Limitation: the router is not escrow-aware (its ENV still charges the full price on
failure), so the study measures the settlement rule, not a re-optimized policy.

## 4. Trust boundaries (summary)

| Input | Trusted? | Where it can act |
|---|---|---|
| archetype JSON (catalog claims, `why` text) | No | Descriptor fields only. Never executed, priced or paid. Text never read by routing |
| Seller descriptors (claims) | No | Learning prior worth one pseudo-observation |
| Verifier receipts (HMAC-signed) | Yes (stated assumption) | Evidence, and escrow capture/void decisions |
| x402 facilitator responses | Partially | Only `isValid` / `success` / `network` are checked. They say nothing about output correctness |
| Transport / signer (injected) | Operator-supplied | Tests use fakes. No key material lives in this repo |
