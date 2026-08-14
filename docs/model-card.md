# Model card

The AI components of the Commerce Intelligence Platform: what they do, what they
were evaluated on, and where they should not be used.

Covers the two LLM features and the two pre-existing classical models they sit
beside, because the interesting engineering is in how the four interact.

---

## Overview

| | |
| --- | --- |
| **System** | Commerce Intelligence Platform — AI layer |
| **Version** | 0.1.0 |
| **Date** | 2026-08-14 |
| **Domain** | Brazilian e-commerce marketplace analytics (Olist, 2016–2018) |
| **Intended users** | Operations and analytics teams querying a governed warehouse |
| **Providers** | Anthropic (`claude-opus-5`, `claude-haiku-4-5`); scikit-learn locally |

---

## Components

### 1. NL→SQL analyst (`ask`)

| | |
| --- | --- |
| Model | `claude-opus-5`, effort `high` |
| Input | An analytical question, ≤ 500 characters |
| Output | `SqlPlan` → validated SQL → executed rows → `GroundedAnswer` |
| Grounding | BM25 retrieval over a 47-document generated catalogue |
| Guardrail | AST policy: read-only, retrieval-scoped allowlist, enforced LIMIT |
| Verification | Every figure checked against the executed result set |

**The model never produces a number.** It chooses which query to run; SQL
computes the answer.

### 2. Review aspect extraction (`triage`)

| | |
| --- | --- |
| Model | `claude-haiku-4-5` |
| Input | A Portuguese review comment, ≤ 1,000 characters |
| Output | `ReviewAnalysis` — per-aspect theme + sentiment + verbatim evidence |
| Routing | Deterministic; **6.79%** of the real corpus escalates |
| Verification | Evidence spans must appear verbatim, or the aspect is discarded |

### 3. Sentiment baseline (pre-existing)

TF-IDF (word 1–2 grams + char 3–5 grams) → logistic regression, trained on
40,977 commented reviews. Macro F1 0.655 three-class / 0.879 negative-vs-rest /
0.926 drop-neutral, against majority-class references of 0.262 / 0.423 / 0.415
(ADR-0005). Labels are **derived from star ratings**, so this models the rating,
not sentiment.

### 4. Experience-theme tagger (pre-existing)

Portuguese lexicon plus rules over operational facts. Reports `ambiguous` when
themes compete — which is the gap component 2 fills. Its accuracy against human
labels is **unknown**: no labelled theme sample exists (roadmap item 13).

---

## Evaluation

Full detail and reproduction commands in `docs/evaluation.md`.

### Measured

| Suite | Result |
| --- | --- |
| Retrieval (16 labelled questions) | Recall@5 **1.000**, MRR 0.666, nDCG@5 0.748 |
| SQL guardrail (16 adversarial cases) | Block rate **1.000**, false-rejection **0.000** |
| Triage routing (18 cases) | F1 **1.000**, 0 cost regressions, 0 capability regressions |
| Escalation rate (99,224 reviews) | **6.79%**, 93.2% of calls avoided |

### Not measured

**Answer quality has not been evaluated.** The `ask` and `triage_extraction`
suites exist, are runnable, and require an API key that has not been used
against this repository. No accuracy, groundedness or hallucination-rate figure
is claimed for either LLM component.

**No human evaluation has been conducted.** The rubric exists; the labour has
not been spent.

---

## Intended use

Exploratory analysis over a governed historical warehouse by users who
understand the dataset's limits. Every answer returns the SQL that produced it,
so a reader can check the work — and is expected to, for anything consequential.

## Out of scope

**Do not use for:**

* **Causal claims.** Observational data, no experiment, no instrument. The
  system refuses causal questions and suppresses causal phrasing, and that is a
  floor rather than a guarantee.
* **Revenue, profit or margin.** The dataset has no commission, tax, refund or
  cost data (ADR-0004). GMV is not revenue.
* **Anything after 2018**, or forecasting. The data ends in 2018.
* **Individual customers or sellers.** Re-identification is out of scope
  regardless of what the data supports.
* **Automated decisions without review.** Nothing here is calibrated for
  triggering an action unattended.
* **Generalising beyond Brazil.** One marketplace operator, 2016–2018.

---

## Limitations and biases

**Dataset.** Review self-selection (only ~42% of orders carry a comment, and
unhappy customers write more); geographic concentration in São Paulo;
2016–2018 only, so no pandemic-era logistics; single operator.

**Sentiment labels are derived from star ratings.** A 3-star review with a
positive comment is labelled neutral. Every sentiment number inherits that
assumption (ADR-0005).

**The lexicon tagger is unvalidated** against human labels, and has a known
cross-language collision: the English word "Ignore" matches the Portuguese stem
`ignor`. Pinned as a test case, not fixed — the corpus is Portuguese by
construction.

**Retrieval cannot refuse out-of-scope questions on score alone.** Measured and
documented (`docs/evaluation.md#retrieval-cannot-refuse`); refusal is enforced
by the prompt and the guardrail instead.

**The synonym map does not generalise** to vocabulary nobody anticipated
(ADR-0011).

**LLM-specific.** Non-determinism between runs; possible degradation on
Portuguese versus English; the judge's known biases (self-preference, length
preference, poor calibration at the top of the scale) documented in
`docs/evaluation.md`.

---

## Failure behaviour

Every documented failure has a defined response and degrades to a real, worse
answer rather than to an invented one — `docs/ai-system-design.md#10`. With the
provider unavailable, the system returns exactly what it did before the AI layer
existed.

---

## Cost and environmental note

~$0.027 per analytical question (cold cache, modelled); ~$0.0014 per escalated
review. The routing design avoids 93.2% of review calls, which is the largest
single lever on both cost and compute in the system.

---

## Maintenance

* Prompts are versioned; a change requires a new file and a comparison
  (ADR-0012).
* Retrieval, guardrail and routing regressions gate CI.
* Answer-quality regressions do not, and will not until the generation suites
  are run on a schedule with credentials. That is the single most valuable
  outstanding improvement to this system's evaluation posture.
