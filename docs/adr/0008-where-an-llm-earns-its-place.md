# ADR-0008: Where an LLM earns its place in this platform

* **Status:** Accepted
* **Date:** 2026-08-14
* **Supersedes nothing. Constrains ADR-0009 through ADR-0017.**

## Context

This platform was built without any generative AI, and most of it should stay
that way. It has a governed warehouse, 15 metric contracts, a data-quality gate
and a linear sentiment baseline — all deterministic, all inspectable, all cheap.
Adding a language model to a system like this is easy to do badly: the usual
result is a chat wrapper over a database that produces confident, unverifiable
numbers, and that would be strictly worse than what already exists.

So the question is not "how do we add AI". It is: **where does this system have
a capability gap that only a language model closes, and can that gap be closed
without weakening any guarantee the platform already provides?**

Two gaps survived that test. Several candidates did not.

## Decision

An LLM is used in exactly two places.

### 1. Natural language → SQL over the governed warehouse

**The gap.** The API exposes six pre-written analytical queries. Every new
business question requires an engineer to write SQL, review it, and ship it.
The warehouse can answer thousands of questions; the interface exposes six.

**Why a model is required.** Mapping "are we spending too much on shipping" onto
`freight_to_order_ratio` over `mart_order_experience` is semantic interpretation
over ambiguous language against a 25-model schema. There is no rule set for it.

**Why it is safe here.** The model never produces a number. It proposes a query;
a deterministic AST validator decides whether that query may run; the warehouse
computes the figures; and a second deterministic check confirms the prose only
cites figures that appeared in the result set. The model chooses *what to ask
the database*, which is the part that needs judgement, and nothing else.

### 2. Aspect-level analysis of reviews the lexicon cannot resolve

**The gap.** Named in `docs/roadmap.md` item 15, and visible in README F12
before any of this existed: the lexicon tagger assigns one theme per review, so
"produto ótimo, entrega péssima" — praise for one aspect, a complaint about
another — can only be labelled `ambiguous`. Per-aspect sentiment is structurally
impossible for a single-label classifier.

**Why it is affordable.** A deterministic router decides which reviews reach the
model. Measured on the full 99,224-review export: 6.79% escalate, 93.2% are
answered by code that was already there. The cost of the design is knowable
before it is paid, because the router is a pure function
(`scripts/benchmark.py triage-rate`).

## Candidates rejected

| Candidate | Why not |
| --- | --- |
| LLM-generated metric definitions | Metric contracts are the platform's single source of truth and are human-reviewed by design (ADR-0004). Generating them would destroy the property that makes every published number traceable. |
| LLM data-quality rules | The quality engine expresses declarative assertions that either pass or fail. A probabilistic quality gate is a contradiction. |
| Replacing the TF-IDF baseline with an LLM classifier | The baseline is fast, free, inspectable and already evaluated against a majority-class reference. Replacing it would cost money per review to do worse on the case it already handles — and the interesting case is not classification, it is aspect separation. |
| Conversational analytics ("chat with your data") | Multi-turn state, an unbounded question surface and no way to verify an answer against a previous turn. The single-question surface is verifiable end to end; a conversation is not. |
| LLM-written SQL models | Models are reviewed artefacts with declared grain and assertions. Generating them would move the review burden from a pull request to nowhere. |
| Summarising the analytical report | The report is generated from metric contracts with recorded caveats. An LLM summary would add a paraphrasing step whose only possible contribution is drift. |

## Consequences

**Positive.**

* The two AI features close gaps that were already documented as gaps, so the
  value is verifiable against the pre-existing roadmap rather than asserted.
* Every deterministic guarantee the platform had is intact. The metric
  contracts, the quality gate, the named queries and the parity suite are
  untouched, and the AI surface is additive.
* When the provider is unavailable, the system degrades to exactly what it was
  before: reviewed queries, and lexicon-tagged reviews.

**Negative.**

* Two more failure modes to operate (provider outage, malformed output) and a
  variable cost per request where there was none.
* The `/ai` surface carries weaker guarantees than `/queries`, and a reader who
  does not notice which endpoint produced a number could over-trust it. Mitigated
  by keeping the surfaces at separate prefixes and by returning provenance on
  every AI response — but not eliminated.
* Answer quality cannot be regression-tested for free. Three of four evaluation
  suites run in CI; the generation suite needs credentials and money.

**Neutral but worth stating.**

The honest framing of this system is not "an AI analytics platform". It is a
governed analytics platform with two narrow AI features, each wrapped in
deterministic controls. If the model were removed tomorrow, the platform would
still work and would still publish the same numbers.
