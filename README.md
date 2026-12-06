# Cognitive Efficiency Lab

**The frontier rewards model capability. We measure whether organizations convert it into value.**

As inference becomes a capability layer, the winning question is not "how much AI did we use?" It is: **how much validated value did we create per unit of machine cognition, human attention, cost, and risk?**

This lab builds the theory, math, tooling, and evidence base for answering that question.

---

## The stack

| Layer | Artifact | Status |
|---|---|---|
| Theory | [Working paper](paper/draft-1.md) — cognitive efficiency framework | Draft 1.1 |
| Math | Variables, units, and metric formulas | In paper §4 |
| Tool | [Cognitive Efficiency Evaluator](evaluator/) | Working CLI + passing tests |
| MVP | [Calculator with teeth](mvp/) | Standalone browser calculator |
| Case study | [GitHub issue triage](demos/github-issue-triage/) | Modeled, run through the tool |
| Demos | [Research synthesis](demos/research-synthesis/) · [video script](demos/demo-video-script.md) | Protocol ready |
| Benchmarks | [Domain benchmarks](benchmarks/) | Incoming |
| **Economic intelligence (new)** | [`economic_intelligence/`](economic_intelligence/) · [experiment](experiments/economic-routing/) · [findings](docs/economic-intelligence/findings.md) | v0.1: working router, ledger, governor, 47 tests, measured benchmark |
| Plan | [90-day roadmap](ROADMAP.md) | Live |

> **The tool agrees with the theory.** `python evaluator/test_evaluate.py` reproduces the paper's §6 worked example exactly (CE 33.3×, leverage $80/h, nonuse penalty $426.50). The framework isn't just prose — it computes.

---

## Extension: the economic intelligence layer (working name: Proof of Productivity)

Cognitive efficiency asks how well one workflow converts machine cognition into validated value. The extension
asks the next question: **when autonomous agents buy computational work from each other, can allocation improve
through accumulated, verified economic evidence?** Payment rails (x402 and similar) settle transactions. They do
not establish that productive value was created.

v0.1 is a small, fully local vertical slice: a principal submits a budgeted task. An economic router discovers
priced capabilities (honest, mediocre, deceptive, overpriced, flaky and unauthorized), picks a strategy, and
buys verification only when the expected loss justifies it. A deterministic verifier signs the outcome, a
double-entry ledger settles it, and the router learns only from signed evidence. No API keys, no blockchain, no real money.

**Measured on held-out tasks (synthetic market, perfect verifier, 5 seeds):** the learning economic router reaches
100% success at **−25.4% cost per verified success** vs the strongest static configuration; with bounded recursive
delegation, **−29.3%**, with zero harmful deliveries. Routers that trust supplier *claims* are worse than static
(they buy the trap seller every time). The advantage **reverses** when supplier prices converge or verification gets
expensive, and about 64% of the remaining gap to the oracle is verification spending. Details, CIs and negative
results: [findings](docs/economic-intelligence/findings.md) · [report](experiments/economic-routing/results/v0.1/report.md).

**v0.2 stress tests:**

- **Imperfect verification narrows the thesis.** When hidden tests only spot-check, a seller that corrupts one
  item gets through. At coverage ≤ 0.5, every learning router ships wrong outputs that static-pro never does. A
  router that prices false passes cuts that harm 3–15× and nearly holds at 0.75 coverage (2 harmful in 600).
- **Durable signed memory (SQLite, append-only, hash-chained)** cuts cost 12–24% against starting cold, but does
  not beat static-pro over 150-task sessions.
- **Escrow on verification** halves the trap seller's revenue while the router is learning, and changes nothing
  after.
- **Adapters bring in outside capabilities and payments without real money.** Archetype catalog entries can be
  seen but never paid. The x402 adapter only builds testnet payment objects and moves no funds.

```bash
pip install -e . --no-build-isolation && python -m pytest -q
python -m economic_intelligence.experiment      # reproduces results/v0.1, all studies, in ~100 s
python -m economic_intelligence.dashboard       # CSVs for the dashboard
```

Design docs: [architecture](docs/economic-intelligence/architecture.md) · [economic model](docs/economic-intelligence/economic-model.md) ·
[hypotheses](docs/economic-intelligence/hypotheses.md) · [threat model](docs/economic-intelligence/threat-model.md) ·
[constitution](docs/economic-intelligence/constitution.md) · [prior art (verified)](docs/economic-intelligence/research-landscape.md) ·
[integrations](docs/economic-intelligence/integrations.md) · [decision log](docs/economic-intelligence/decision-log.md) · [roadmap](docs/economic-intelligence/roadmap.md)

---

## Core thesis

Token consumption is not cognitive productivity.

The relevant measure is **cognitive efficiency**: validated incremental value produced per unit of metered machine cognition consumed.

$$CE = \frac{\Delta V}{M}$$

Where:
- $\Delta V$ = validated incremental value (outcome improved vs. baseline)
- $M$ = metered machine cognition (dollars of inference cost, by default)

This is not ordinary ROI. ROI asks whether the whole sociotechnical process paid off. Cognitive efficiency isolates the machine-cognition input and asks how well it was converted — which surfaces the real binding constraint: **human–AI leverage** (expert attention and validation capacity), not token volume.

---

## Key metrics

| Metric | Formula | What it surfaces |
|---|---|---|
| Cognitive Efficiency | ΔV / M | Machine cognition → validated value conversion rate |
| Token ROI (machine) | ΔN / C_machine | Return per dollar of inference |
| Token ROI (total) | ΔN / C_AI | Return per dollar of full AI-attributed cost |
| Human–AI Leverage | ΔV / H | Validated value per hour of human supervision |
| Nonuse Penalty | ΔN when > 0 | Cost of not using AI where it would have helped |
| Overuse Penalty | C_AI − C*_AI | Excess cost without comparable incremental value |
| Outcome-Adjusted AI Value | V · q · d − C_risk | Value after accounting for validation and deployment |

---

## The instrumentation insight

The reason cognitive efficiency goes unmeasured is not conceptual. It is infrastructural.

Every knowledge-work domain has an implicit **behavioral validation signal** — the delta between what the AI produced and what the human ultimately submitted, sent, published, or acted on. This signal encodes $q$ (validation confidence) and $d$ (deployment rate) without surveys or rubrics.

| Domain | AI output | Behavioral signal |
|---|---|---|
| Code | Suggested completion | Accept / edit / revert |
| Documents | Paragraph or section | Kept verbatim / edited / deleted |
| Research | Claim with citation | Survived final draft / removed |
| Email | Draft reply | Sent as-is / edited / discarded |
| Proposals | Section of a bid | Included in submission / cut |
| Customer support | Suggested response | Sent / escalated / rewritten |
| Legal | Draft clause | Survived redline / struck |

The instrumentation layer — not the model — is the durable competitive asset.

---

## Read the paper

→ **[paper/draft-1.md](paper/draft-1.md)** — full working paper, Draft 1

Includes: notation and variables table · literature comparison table · worked numerical example (1,500-word brief, all six metrics) · empirical research designs · hypotheses · self-measuring appendix.

Editorial state: **[paper/editorial-notes.md](paper/editorial-notes.md)**

---

## The evaluator

→ **[evaluator/](evaluator/)**

A tool that takes an AI-assisted workflow run and returns a cognitive efficiency score and full metric breakdown. Input schema defined. Python implementation in progress.

**Try it:** fill out [evaluator/input-template.json](evaluator/input-template.json) with your own workflow data and run `python evaluator/evaluate.py --input your-file.json`. No dependencies — pure standard-library Python.

**Verify it:** `python evaluator/test_evaluate.py` checks the tool against the paper's worked example and the behavioral-log estimator.

## MVP calculator

→ **[mvp/calculator.html](mvp/calculator.html)**

A no-install browser calculator for rough AI usage projections. It asks natural questions — subscriptions, task volume, time saved, review burden, accepted-output rate, salary/revenue/value proxy — and returns a worth-it verdict, net value estimate, ROI, cognitive efficiency, and next action.

---

## Demos & case studies

→ **[demos/github-issue-triage/](demos/github-issue-triage/)** — flagship case study (modeled, run through the tool). Open-source issue triage on fully public data. Finding: Token ROI on compute is 151×, but on total cost including maintainer time it's 0.65× — the model is free, attention is everything.

→ **[demos/research-synthesis/](demos/research-synthesis/)** — AI-assisted literature review. Three-condition pilot comparing no AI, AI drafting only, and AI drafting + critique + human verification. Primary metric: validated claims per (dollar + human hour).

More demos incoming: scientific claim verification · meeting-to-decision synthesis · AI-assisted learning.

---

## Contributing

This is an open research project. No affiliation required.

Ways to contribute:

- **Run a pilot** — instrument a workflow against the [research-synthesis protocol](demos/research-synthesis/protocol.md) and submit your measurements
- **Verify a citation** — check a primary source from the [literature table](paper/draft-1.md#36-literature-comparison), add the correct effect size and DOI
- **Add a domain** — add a behavioral validation signal row for a domain not yet covered
- **Build an evaluator module** — implement a domain-specific $q$/$d$ estimator from behavioral logs
- **Open an issue** — challenge a hypothesis, propose a benchmark, flag a weak claim

See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## License

[MIT](LICENSE) — use freely, attribution appreciated.
