# Research landscape: prior art, verification status, and the credible gap

Scan date: 2026-12-05. Scope: outcome verification, economic credit assignment, and cost/quality-aware
capability routing for autonomous agents.

## How this was checked (read first)

- **arxiv.org, export.arxiv.org and eips.ethereum.org were blocked** from this session's network. Paper
  metadata (titles, authors, dates, abstract numbers) comes from **web-search index snippets** of those
  pages and from mirrors (alphaxiv, MDPI, Microsoft Research). **No full PDFs were read.** Treat every
  number below as "abstract-level" until someone checks the full text.
- The EoM and RLM GitHub repositories were cloned (shallow) and inspected directly.
- Several official doc hosts were also blocked (docs.x402.org, docs.cdp.coinbase.com, ap2-protocol.org,
  docs.litellm.ai). For those, claims come from GitHub raw files or search snippets of the official pages.
- "Overlap" is a judgement against our design, not a code comparison.
- **[unverified]** marks claims not confirmed against a primary source.

## 1. Verified prior-art matrix

| # | Lead (as given) | Verified? | Actual title / authors / date | Verified contribution | Code | Limitations | Relevance (R=routing, V=verification, C=credit) | Overlap |
|---|---|---|---|---|---|---|---|---|
| 1 | Economy of Minds, 2606.02859 | Yes | "Economy of Minds: Emerging Multi-Agent Intelligence with Economic Interactions", Zhenting Qi + 15 co-authors, Jun 2026 (NeurIPS 2026 poster) | Agents are prompts over one frozen LLM. They bid for each action, pay each other, earn path rewards and go bankrupt. Abstract: math 15.9→57.0%, finance 45→60% | github.com/zhentingqi/EoM (MIT). **Ships only 3 adapters (cloudcast, researchworld, arch_dse_world), so the headline math/finance results cannot be reproduced from the repo** | Single frozen LLM; verifier or LLM judge as reward | R high, C high, V low | Strong conceptual overlap (auction routing, wealth as credit) |
| 2 | Recursive Language Models, 2512.24601 | Yes | "Recursive Language Models", Zhang, Kraska, Khattab (MIT), Dec 2025 / v2 Jan 2026 | REPL-based recursive self-calls for **long-context inference** (~100× context) | github.com/alexzhang13/rlm | **Not an economics or routing paper** | Decomposition only | Weak. **Do not cite as support for economic routing** |
| 3 | Decentralized LLM Workflows via Sequential Auctions, 2610.22201 | Yes (author list from one snippet: Gemp, …, Eisenstein; confirm) | Same title, cs.GT, Oct 2026 | Bidding networks compared under 1st-price, 2nd-price and Credit-Conserving Vickrey auctions; workflows emerge from price discovery | Not found | **Relies on a centralized assessor**; myopic agents; sequential steps | R high, C high | Closest mechanism-design baseline |
| 4 | Agent Exchange, 2507.03904 | Yes (title differs) | v1: "Agent Exchange: Shaping the Future of AI Agent Economics", Yang, Wen, Wang, Zhang, Jul 2025. ICLR 2026 version: "…An Auction Platform for AI Agent Marketplaces" | v1 is a **vision paper with no experiments**; the ICLR version reportedly adds experiments [unverified] | Not found | v1 not empirical | R medium | Architectural only |
| 5 | AI Agent Economics, 2608.03076 | Yes (longer title) | "AI Agent Economics: Can Autonomous Economic Behavior Emerge among AI Agents under Minimal External Conditions?", Zhang & Shang, Aug 2026 | 24 six-agent worlds; verified work plus scarcity produce transfers and loans | Not found | Emergent-behaviour simulation; no routing metric | Low–medium | Weak |
| 6 | Agent Money Benchmark, 2611.28610 | Yes | "Agent Money Benchmark: Can AI Agents Be Trusted to Spend Money?", BlockRunAI (vendor), Nov 2026 | 12 configs × (80 payment tasks with simulated sellers + 76 research questions); real USDC via x402 | Repo exists per search; not opened | One run per pair; vendor-authored; numbers differ between the 10- and 12-model releases | V high | Useful adversarial eval for the payment/verification layer |
| 7 | Can Trustless Agents Be Trusted?, 2606.26028 | Yes | "…An Empirical Study of the ERC-8004 Decentralized AI Agent Ecosystem", Xiong et al., Jun 2026 | Sybil-flagged reviewers are 73.5% / 59.2% / 90.6% of reviewers (ETH/BSC/Base); median cost to fake a reputation $0.0027–$0.055; no mainnet Validation Registry | Not checked | Heuristic Sybil labels; not peer-reviewed | V high (caution) | High: on-chain reputation is not a trustworthy signal |
| 8 | 402Pilot, 2608.01341 | Yes (only a full-title search found it) | "402Pilot: An x402 Decision Layer for Autonomous Agent Micropayments", Li et al., Aug 2026 | Budget-constrained sequential provider selection with bandit feedback; 402Pilot-Bench (823 tasks, 30 seeds) | github.com/MCCodeAI/402Pilot (not checked) | Frozen replay, not live | **R very high** | **Direct comparator** for our H1 |
| 9 | Verifiable agent economies, doi:10.3390/fi18100532 | Yes | "Can We Trust Autonomous Agents? A Formal Framework for Verifiable Agent Economies", Karim & Qu, Future Internet 18(10):532, Oct 2026 | Stakes + credentials + receipt-linked settlement | None | **Results come from a parameterized simulation, not real data** | V high | Receipt-linked settlement concept |
| 10 | Security of Autonomous LLM Agents in Agentic Commerce, 2604.15367 | Yes ("SoK:" prefix) | "SoK: Security of Autonomous LLM Agents in Agentic Commerce", Mao et al., Apr 2026 | Threat taxonomy across ERC-8004, AP2, x402, ACP, ERC-8183, MPP | N/A | Survey | Threat-model input | Background |
| 11 | Formal Analysis of Agent Payment Protocols, 2609.00060 | Yes ("A" prefix) | "A Formal Analysis of Agent Payment Protocols", Jiang et al., ~Aug 2026 | Tamarin models of x402/MPP/ACP/AP2; 40 previously undocumented consistency findings | Not checked | Abstract models; findings not necessarily exploits | Settlement layer | Low–medium |
| 12 | ERC-8004 | Yes (via snippets) | "ERC-8004: Trustless Agents", De Rossi, Crapis, Ellis; **Draft** | Identity, Reputation and Validation registries; Identity and Reputation deployed; **Validation not on mainnet** | erc-8004-contracts | Draft; reputation data Sybil-heavy (#7) | Identity plumbing | Not a source of trust on its own |
| B1 | RouteLLM | Yes | Ong et al., arXiv 2406.18665, ICLR 2025 | Strong/weak router learned from preference data | lm-sys/RouteLLM | Binary setting | R | Baseline |
| B2 | FrugalGPT | Partial (arXiv page not returned) | Chen, Zaharia, Zou, arXiv 2305.05176 | LLM cascade with a scorer; "up to 98%" figure **not checked** | — | — | R | Our Control B is a FrugalGPT-style cascade |
| B3 | Magentic Marketplace | Yes | Bansal et al., arXiv 2510.25779, Oct 2025 | Simulated two-sided agent market; manipulation and first-proposal biases | microsoft/multi-agent-marketplace | Synthetic | Eval environment | Possible harness |

## 2. The three circulated statistics: exact definitions

| Claim as circulated | Status | What the source actually says |
|---|---|---|
| "9 of 12 models fell for seller traps" | **Matches**, with conditions | Agent Money Benchmark (2611.28610): 9 of 12 *model configurations* fell for a trap **at least once**, against **simulated** sellers, with one evaluated run per model–task pair. The earlier 10-model release says "7 of 10". Cite the version. |
| "Estimated spending waste of 21–71%" | **Distorted** | Same paper: estimated waste of **$21.0 to $70.8 per $100**, ranging from the **best to the worst model**, under an **assumed equal split** of spending between two tracks. It is not a typical or average rate. Cite it as "$21.0–$70.8 per $100 estimated waste, assuming an equal track split". |
| "Coordinated reputation manipulation across blockchain ecosystems" | **Substance supported, wording not found** | 2606.26028: heuristic Sybil-flagged reviewers dominate ERC-8004 feedback on **3 EVM chains** (Ethereum, BSC, Base), and manipulation costs a few cents or less. "Coordinated" was not confirmed. "Ecosystems" means one standard on 3 chains. |

## 3. Competitive landscape (what exists today)

**Settlement and commerce**
- **x402** (now under the x402 Foundation / Linux Foundation). Schemes: `exact`, `upto` (a signed ceiling,
  settled at actual usage), `batch-settlement` (EVM escrow plus vouchers) and `authCapture` (merged May 2026:
  authorize/capture/void/refund on Commerce Payments escrow). The facilitator checks **payment validity, never
  service quality**. Refund triggering and disputes are left to the operator.
- **Virtuals ACP / ERC-8183 (Draft):** escrowed jobs. A designated **evaluator** alone completes the job
  (paying the provider) or rejects it (refunding the client). *How* the evaluator decides is out of scope.
- **AP2:** signed mandates prove *what the user authorized*, not whether the output was correct.
  **A2A:** interoperability; Agent Cards are self-declared.
- **Agent402** (Havok Holdings; AGPL server) is the **closest competitor**. It charges only after a successful
  answer, refunds charged failures, signs receipts, and runs a "smart order router" over x402 sellers proven by
  payments from several independent buyers. Its "success" means a non-error answer, not checked quality. Its
  routing signals are health and payment volume, not verified outcomes.
- **P402** (cost/quality/speed modes over x402; "quality" looks like a static tier [inference]).
  **Nevermined** (usage metering and billing). **Olas Mech marketplace** (pay per delivery, deadline take-over).
  **Agensi** (SKILL.md marketplace with security scans). None verifies outcome quality.

**Model routers:** LiteLLM (its adaptive router is a Thompson-sampling bandit fed by **user-satisfaction**
signals), OpenRouter (price/latency/throughput, with an auto router), Not Diamond and RouteLLM (offline learned
quality), Martian (predicted quality; method not public). They route **models**, not paid third-party services,
and do not use verified task outcomes.

**Evaluation and reputation:** Langfuse and Braintrust score traces but do not act on the scores. ERC-8004
reputation is cheap to game. Bittensor is the nearest precedent for verification-driven reward allocation, but
it works per subnet, with no per-task buyer escrow and no multi-agent trace attribution.

**Research only:** risk-priced verification (BAVAR preprint; VOI budget control 2605.05701; "When to Trust the
Cheap Check" 2602.17633; selective verification 2606.19808). Shapley and counterfactual credit over agent traces
(2511.10687, SHARP 2602.08335, CCPO 2603.21563, Causal Agent Replay 2606.08275). These target RL signals, not
payments. Automated failure attribution (Who&When, ICML 2025) finds the decisive error step with low accuracy.

## 4. Credible gap, and what is NOT novel

**Not novel (do not claim):**
- conditional or escrowed payment and refunds (x402 `authCapture`/`upto`, ERC-8183, Agent402)
- cost/quality model routing, including learned and online bandit routing (Not Diamond, RouteLLM, LiteLLM)
- routing across paid agent services (Agent402, P402)
- budget-constrained provider selection with bandit feedback (402Pilot)
- Shapley credit in multi-agent systems (academic)
- verification-driven rewards (Bittensor)
- Thompson sampling, Beta–Bernoulli posteriors, FrugalGPT-style cascades: all textbook

**Gap that appears unoccupied as one system (as of this scan):**
1. Verification spend chosen per task from the expected cost of error, (1−p)·L compared with c_v, together with
   the information value of verification for learning.
2. Verified outcomes with signed provenance feeding per-capability, per-context posteriors, used to choose
   among *priced external* capabilities under hard governance constraints.
3. Measured marginal contribution (counterfactual re-grading, Shapley) as the input to settlement, compared
   empirically against participation- and cost-based splits.
4. One evidence chain (receipt → verification → observation → ledger → audit) consumed by both routing and
   settlement.

Each piece has precedent. The defensible part, if any, is the combination plus the measured evidence. Agent402
could plausibly extend into items 2 and 4. Not checked: closed vendors' internal feedback loops, and x402
Bazaar / Agent.market listings.
