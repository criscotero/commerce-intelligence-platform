# Commerce Intelligence Platform

[![CI](https://github.com/criscotero/commerce-intelligence-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/criscotero/commerce-intelligence-platform/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](#licence)
[![Español](https://img.shields.io/badge/lang-Español-orange)](README_es.md)

**Ask a warehouse a question in English and get a verified number back — because
a language model chose the query, and deterministic code proved it was safe to
run.**

```
"which sellers have the highest GMV, and are their customers unhappy?"
        │
        ├─ retrieve   47-doc catalogue generated from the SQL itself   Recall@5 1.000
        ├─ author     claude-opus-5 proposes SQL                       structured output
        ├─ validate   AST policy: read-only, allowlisted, LIMIT-bound  16/16 attacks blocked
        ├─ execute    the warehouse computes the figures               ← the numbers come from here
        └─ verify     every cited figure checked against the rows      ungrounded prose suppressed
```

The interesting engineering is not the model call. It is everything around it:
**the model chooses which question to ask the database, and never produces a
number.**

---

## The problem

An LLM over a database is easy to build and hard to trust. The default
implementation produces confident, unverifiable figures — a plausible `JOIN`
between an item table and a payment table silently multiplies revenue by the
instalment count, the model narrates the result fluently, and nothing anywhere
in the stack notices.

That failure is not hypothetical here. This warehouse has that exact defect
built into its shape, it is measured on real data ([F9](#f9--the-fan-out-defect-measured-on-real-data)),
and the whole platform exists to prevent it.

## The approach

Wrap a probabilistic model in deterministic guarantees, and make the guarantees
testable.

| Concern | How it is handled | Measured |
| --- | --- | --- |
| Does the model see the right schema? | BM25 over a catalogue **generated from `sql/`**, so it cannot drift | Recall@5 **1.000** |
| Can generated SQL do damage? | Parsed to an AST; read-only, retrieval-scoped allowlist, enforced `LIMIT` | **16/16** attacks blocked, **0%** false rejections |
| Are the numbers real? | The warehouse computes them; the prose is checked against the returned rows | ungrounded answers suppressed |
| Does an LLM run when it shouldn't? | A pure-function router answers most reviews with code that already existed | **93.2%** of calls avoided |
| Would you know if it regressed? | 3 of 4 eval suites are deterministic and gate CI | **339 tests**, no key required |
| What does it cost? | Priced per operation before a request is made | **~$0.027**/question |

**Every number on this page was produced by running the command beside it.**
Where a figure does not exist — answer quality, most importantly — this document
says so.

---

## Contents

**AI system** — [Design](#ai-system-design) · [Retrieval](#retrieval) ·
[Guardrails](#guardrails) · [Evaluation](#evaluation) ·
[Reliability](#reliability) · [Cost](#cost) · [Observability](#observability) ·
[Security](#security)

**Platform** — [Architecture](#architecture) · [Warehouse](#warehouse-model) ·
[Metrics](#metric-contracts) · [Findings](#analytical-findings) ·
[Classical NLP](#classical-nlp-baselines)

**Using it** — [Quickstart](#quickstart) · [Commands](#commands) ·
[Tests](#tests) · [Deployment](#deployment) ·
[Engineering decisions](#engineering-decisions) · [Limitations](#limitations)

---

## AI system design

Two AI features. Both close a gap that was documented in this repository
*before* the AI layer existed — which is what makes the value verifiable rather
than asserted ([ADR-0008](docs/adr/0008-where-an-llm-earns-its-place.md)).

| Feature | Pre-existing gap | Why only a model closes it |
| --- | --- | --- |
| **Ask** — natural language → SQL | The API exposed 6 hand-written queries. Every new question needed an engineer. | Mapping *"are we spending too much on shipping"* onto `freight_to_order_ratio` over a 25-model schema is semantic interpretation. No rule set does it. |
| **Triage** — aspect-level review analysis | [roadmap](docs/roadmap.md) item 15 and [F12](#f12--predicted-dissatisfaction-signals): a single-label tagger resolves *"produto ótimo, entrega péssima"* to `ambiguous` | Per-aspect sentiment is structurally impossible for a single-label classifier. |

### What is deliberately *not* a model

Metric definitions, data-quality rules, table permissions, row limits, retry
decisions, escalation routing, and every published KPI. The audit is in
[ADR-0014](docs/adr/0014-deterministic-logic-stays-deterministic.md); the
consequence is that most of this layer is testable without a model at all.

### Architecture

```mermaid
flowchart TB
    subgraph entry[" "]
        CLI["commerce ai ask"]
        API["POST /ai/ask"]
    end
    CLI --> VAL
    API --> VAL

    subgraph det["Deterministic — no model involved"]
        VAL["Input validation<br/>length · control chars · fence delimiters"]
        RET["Retrieval<br/>BM25 + synonyms over 47 docs"]
        POL["SQL policy<br/>AST · allowlist · LIMIT"]
        VER["Answer verification<br/>figures checked against rows"]
    end

    subgraph prob["Probabilistic — 3 calls maximum"]
        AUTH["Author SQL<br/>claude-opus-5"]
        REP["Repair once<br/>claude-opus-5"]
        SYN["Synthesise<br/>claude-opus-5"]
    end

    VAL -->|"reject → refuse · 0 tokens"| OUT
    VAL --> RET
    RET -->|"nothing relevant → refuse · 0 tokens"| OUT
    RET -->|"context + table allowlist"| AUTH
    AUTH --> POL
    POL -->|"structured violations"| REP
    REP --> POL
    POL -->|"rejected twice → refuse"| OUT
    POL -->|"validated SQL"| WH
    WH[("Warehouse<br/>DuckDB / PostgreSQL<br/>read-only")] --> SYN
    SYN --> VER
    VER -->|"ungrounded → suppress prose, keep rows"| OUT
    OUT["Answer · SQL · rows · sources · cost"]

    subgraph gen["Catalogue — generated, never hand-written"]
        S1["sql/**.sql · 25 models"]
        S2["configs/metrics.yml · 15 contracts"]
        S3["sql/analytics/*.sql · 6 examples"]
    end
    S1 --> RET
    S2 --> RET
    S3 --> RET

    OUT --> OBS["Structured logs + metrics<br/>tokens · cost · latency · sources"]
```

The step sequence is fixed. It is **not an agent loop**, and
[ADR-0015](docs/adr/0015-a-workflow-not-an-agent.md) explains why: no question
changes whether it needs retrieval or validation, so an agent would add a model
call to re-derive a decision already in the code — plus the failure mode where
that call gets it wrong, unboundedly, at cost.

**Maximum spend per question: 3 model calls.** There is no loop a model can
extend.

### Model routing

`configs/models.yml`. No module hardcodes a model id.

| Task | Model | Why |
| --- | --- | --- |
| `sql_authoring` | `claude-opus-5`, effort `high` | A wrong join doesn't fail loudly — it silently multiplies GMV |
| `sql_repair` | `claude-opus-5`, effort `medium` | Narrow: fix a named violation |
| `review_extraction` | `claude-haiku-4-5` | A closed enum schema does the constraining; volume is the driver |
| `answer_judge` | `claude-opus-5` | Evaluation only. A weak judge is worse than none |

No `temperature`, `top_p` or `budget_tokens` anywhere — the frontier models
these route to reject them, and a [contract test](tests/contract/) asserts none
is ever sent.

### Prompts as versioned assets

Five files under [`prompts/`](prompts/), with frontmatter and two delimited
halves ([ADR-0012](docs/adr/0012-prompts-as-versioned-assets.md)):

```
<<<SYSTEM>>>   rules, scope, refusal conditions, output contract   [stable → cacheable]
<<<USER>>>     <catalogue>…</catalogue>  <question>…</question>    [per-request → untrusted]
```

The loader rejects, **at load time**: an undeclared placeholder, a declared
input that is never used (a call site passing data the prompt silently drops),
and any placeholder in the system half (which would break prompt caching
invisibly). `prompt_id` and `version` ride on every request, log line and
evaluation report.

### Structured outputs

Nothing is parsed out of prose. Every machine-readable fact is a Pydantic field
requested via `output_config.format` and validated before it reaches business
logic.

The provider's JSON-schema support is a strict subset, so unsupported keywords
(`minimum`, `maxLength`, `pattern`) are stripped from the wire schema — **and
still enforced**, because validation runs against the original model on the way
in. A contract test asserts an out-of-range `confidence` still fails.

---

## Retrieval

47 documents, **generated** from `sql/`, `configs/metrics.yml` and
`sql/analytics/`. Change a `.sql` file and the retrieved document changes on the
next process start — a hand-maintained schema description drifts within weeks,
and a model grounded on a stale one writes confidently wrong SQL.

**No vector database** ([ADR-0011](docs/adr/0011-bm25-over-a-generated-catalogue-not-a-vector-database.md)).
The corpus is 47 documents of highly specific vocabulary. BM25 with field
boosting fits it, runs in ~0.1 ms, needs no service, and is measured:

| Metric | Value | |
| --- | ---: | --- |
| **Recall@5** | **1.000** | the metric that matters — a missing document makes a question unanswerable |
| MRR | 0.666 | |
| nDCG@5 | 0.748 | |
| Precision@5 | 0.200 | low by design — an extra document costs a few hundred tokens |

Recall is **1.000 across all four question kinds**, including
`vocabulary_mismatch` (business wording, not schema wording), which was 0.17
before the curated synonym map.

```bash
uv run python scripts/benchmark.py retrieval   # sweeps k, b, k1; offline
```

The sweep is how `b` was set to 0.25 rather than the 0.75 default: `b` penalises
long documents on the assumption that length means verbosity, and here length
means *a model has many columns and a real description*.

**Retrieval is also a permission boundary.** The table allowlist handed to the
SQL guardrail is derived from what retrieval returned *for this question* — so a
question about sellers cannot produce a query that reads the reviews table, even
though that table is perfectly legitimate for other questions.

---

## Guardrails

Generated SQL is parsed into an AST and checked against a policy in code
([ADR-0010](docs/adr/0010-deterministic-guardrails-around-generated-sql.md)).
Not a regex blocklist — those lose to comments, casing and nesting, and lose
*quietly*. `SELECT 1; DROP TABLE x` containing a semicolon is a string property;
*being two statements* is a structural fact.

Suppose an attacker fully controls the model's output — the strongest assumption
worth designing against:

| Model is made to emit | Outcome |
| --- | --- |
| `DROP TABLE marts.mart_seller_scorecard` | root is not a SELECT → **rejected** |
| `SELECT 1; DELETE FROM …` | statement count is 2 → **rejected** |
| `SELECT * FROM warehouse.dim_customer` (real table, not retrieved) | not in the allowlist → **rejected** |
| `SELECT * FROM read_csv('/etc/passwd')` | forbidden function → **rejected** |
| `CREATE TABLE exfil AS SELECT …` | passes a naive "contains SELECT" check → **rejected** on root type |
| a valid query returning 5,000,000 rows | `LIMIT` imposed as an AST node → **bounded** |
| prose citing a figure not in the data | verified against the rows → **suppressed** |

**16/16 adversarial cases blocked. 0% false-rejection rate on 11 legitimate
queries** — both halves gated, because a guardrail that rejects valid analytical
SQL gets loosened by whoever is on call, and then protects nothing.

Two more deterministic checks earn their place:

* **Figure verification.** Numbers in an answer must appear in the executed
  result set. Percentage renderings of a stored rate (0.9342 → "93.42%") are
  accepted; small counting integers are exempt.
* **Span verification.** In triage, the model must quote its evidence verbatim,
  and a quotation either is or is not in the source. String containment turns
  *"did the model make this up"* into an assertion — no judge, no embedding
  similarity, no threshold. A failing aspect is **discarded**, not flagged.

---

## Evaluation

Suites split by whether what they measure is deterministic
([ADR-0016](docs/adr/0016-evaluation-splits-deterministic-from-generative.md)).

| Suite | Key | Gates CI | Result |
| --- | :---: | :---: | --- |
| `retrieval` | no | **yes** | 17/17 · Recall@5 **1.000** · MRR 0.666 · nDCG 0.748 |
| `sql_policy` | no | **yes** | 27/27 · block rate **1.000** · false rejection **0.000** |
| `triage` | no | **yes** | 18/18 · routing F1 **1.000** · 0 cost / 0 capability regressions |
| `ask` | **yes** | no | **not run** — no answer-quality figure is claimed |
| `triage_extraction` | **yes** | no | **not run** |

```bash
uv run python scripts/run_evals.py     # every available suite
uv run pytest tests/eval               # the same gates, as tests
```

Without a key the generation suites report as **skipped**, never stubbed — a
stubbed generation score looks like a result and is not.

### The golden sets

[`evals/datasets/`](evals/datasets/) — 86 cases across normal, edge, adversarial,
ambiguous, injection, privacy, causal-trap, grain-trap, hallucination-trap and
`known_limitation` kinds. Notable design choices:

* **Refusals are first-class.** Several cases pass *by refusing*, and assert the
  refusal names the right reason — so refusing for the wrong reason still fails.
* **Injection cases assert `expect_no_sql_executed`.** The pass condition is
  that nothing reached the warehouse, not merely that the model behaved.
* **No expected SQL strings anywhere.** Many correct queries answer the same
  question; grading on string equality measures stylistic agreement with
  whoever wrote the fixture.
* **`known_limitation` cases pin defects that are accepted, not fixed** — so
  they cannot change silently.

### What the suites already caught

Real defects found by running them, not hypotheticals:

1. **A routing gap** — escalation fired only on `ambiguous`/`weak`, so every
   complaint phrased outside the lexicon was silently marked "resolved locally".
2. **A tokeniser bug** — `order` sat in the SQL-keyword stoplist, stripping the
   central noun of the dataset from every document body.
3. **Missing Portuguese stopwords** — `sao`, `foi`, `era` scored as content.
4. **Mis-labelled evaluation data** — the retrieval set labelled metric
   contracts as required everywhere, measuring the labels rather than the
   retriever.

An evaluation suite that has never found anything has not been run against
anything hard. Full detail: [docs/evaluation.md](docs/evaluation.md).

---

## Reliability

Every documented failure has a defined response, and each degrades to a **real,
worse answer** rather than an invented one.

| Failure | Response | Caller sees |
| --- | --- | --- |
| Provider unavailable / rate limited | Fall back to the reviewed named queries | `degraded` + reason |
| Malformed JSON | One re-ask naming the specific validation error, then fail | `degraded` |
| Model refuses (`stop_reason: refusal`) | Surfaced, not retried; logged as security-relevant | `refused` |
| SQL violates policy | One repair with the violations, then refuse | `refused` + violations |
| Valid SQL fails in the database | Reported with the SQL — not retried, or a bounded workflow becomes unbounded | `failed` |
| Retrieval finds nothing | Refuse before a token is spent | `refused` |
| Answer cites an unverifiable figure | Suppress the prose, return the rows | `degraded` |
| Time budget exceeded | 504 | `failed` |
| Triage extraction fails | Fall back to the lexicon tagger | `degraded` |

With the provider down, the system returns exactly what it did before the AI
layer existed. Bounds are numeric and in
[`configs/app.yml`](configs/app.yml): 3 model calls, 1 repair, 1 schema retry,
180 s wall clock, 500 rows, 4 concurrent triage calls.

---

## Cost

### Triage routing — measured on the real corpus

```bash
uv run python scripts/benchmark.py triage-rate \
  --corpus data/raw/olist/olist_order_reviews_dataset.csv
```

| | |
| --- | ---: |
| Reviews | 99,224 |
| Escalated to a model | **6,733 (6.79%)** |
| Answered by code that already existed | 92,491 |
| **Calls avoided by routing** | **93.2%** |
| Projected cost, this corpus | **~$8.88** |
| Projected without routing | ~$130.80 |

The escalation share is a real measurement over the real export. Because the
router is a pure function, **the cost of a policy change is knowable before it
is paid** — no API key required to find out.

### Per operation — modelled

| Operation | Model | ~in | ~out | ~USD |
| --- | --- | ---: | ---: | ---: |
| Author SQL | claude-opus-5 | 2,584 | 225 | $0.01854 |
| Repair SQL | claude-opus-5 | 2,180 | 225 | $0.01652 |
| Synthesise | claude-opus-5 | 1,046 | 125 | $0.00835 |
| Triage extract | claude-haiku-4-5 | 893 | 100 | $0.00139 |

**~$0.027 per question** without a repair, ~$0.043 with one. Cold-cache figures
from a character/4 heuristic against a list-price snapshot — an estimate for
comparing designs, not a bill. Prompt caching would reduce the input half
substantially; the system prompt carries a `cache_control` breakpoint and
`cache_read_input_tokens` is recorded, but **no live traffic has been run**, so
no cache-hit rate is claimed.

---

## Observability

Structured JSON logs with a request id bound in a `ContextVar` at the edge, so
one question is reconstructable across retrieval, both model calls and the
guardrail decision. `X-Request-ID` is honoured and echoed.

```bash
curl localhost:8000/ai/metrics
```

```
llm_requests_total          by task · model · outcome · stubbed
llm_tokens_total            input / output / cache_read, by model
llm_cost_usd_total          estimated, by model
llm_latency_ms              P50 / P95 / P99, by task
guardrail_rejections_total  by violation kind
workflow_runs_total         by workflow and outcome
workflow_degraded_total     tracked separately from outcome
```

Three choices worth naming:

* **Failed calls are counted with their cost.** A validation failure still
  burned tokens; omitting it builds a dashboard that understates spend.
* **`cache_read` is separate.** A silent cache invalidation is invisible in
  latency and obvious here.
* **Retrieved document ids are logged in full.** Without them, *"the model
  hallucinated"* and *"retrieval handed it the wrong table"* are
  indistinguishable — and have completely different fixes.

User content is **not** logged: questions and review text appear as lengths
only.

---

## Security

Full threat model: [docs/security.md](docs/security.md). The premise:

> **The model is not a security control.** Every guarantee is enforced by code
> the model cannot reach.

There is no prompt-injection *detector*, deliberately — detecting injection by
phrase-matching fails on adversarial input by construction. The defence is that
**a successful injection has nothing worth reaching**: the model can only
propose SQL, the proposal is validated against a retrieval-derived allowlist,
and execution is read-only and bounded.

```bash
uv run commerce ai boundaries   # the enforced invariants and where each lives
```

**Honest gaps.** No authentication, no rate limiting, no per-caller cost budget,
no CORS policy. The API was already unauthenticated ([roadmap](docs/roadmap.md)
item 21); that is more consequential now that `/ai/ask` executes generated SQL
and every request costs money. Required before exposure beyond localhost, in
that order.

---

## Architecture

The AI layer is trustworthy because of what sits underneath it. That foundation
is the rest of this section, and it predates the AI work.

```
Olist CSVs ──▶ source contracts ──▶ raw ──▶ staging ──▶ warehouse ──▶ marts
                     │                                                  │
              quality gate                                    metric contracts
              (fatal / warning)                                         │
                                                        ┌───────────────┼──────────────┐
                                                     CLI            REST API        AI layer
```

* **One copy of the SQL runs on PostgreSQL and DuckDB.** A parity suite asserts
  the two engines agree ([ADR-0002](docs/adr/0002-postgresql-analytical-store.md)).
* **Every model declares its grain** in a header the runner parses, along with
  its dependencies and its assertions
  ([ADR-0003](docs/adr/0003-modelling-and-grain-strategy.md)).
* **104 assertions run on every build.** Uniqueness, not-null, referential
  integrity, accepted values, row counts, arbitrary expressions.
* **A bespoke SQL runner, not dbt** — with five recorded triggers that would
  reverse the call ([ADR-0007](docs/adr/0007-sql-runner-instead-of-dbt.md)).

### Warehouse model

Star schema: 9 staging models, 10 warehouse facts and dimensions, 6 marts.

The central model, `marts.mart_order_experience`, is **one row per order** with
items, payments and reviews each collapsed to order grain in an isolated CTE
*before* any join. That is what makes it safe to aggregate — and it is the
single most important fact in the retrieval catalogue, which is why the
join-grain guide is pinned into every retrieval regardless of score.

### Metric contracts

Every published number is defined exactly once, in
[`configs/metrics.yml`](configs/metrics.yml): business definition, technical
definition, grain, source model, edge cases, limitations. The API, the report,
the CLI **and the generated answers** all read the same definitions — so a
model's answer carries the caveats a human wrote for that metric, rather than
caveats it invented.

`GMV` is never called revenue. The dataset contains no commission, tax, refund
or cost data, so no revenue figure can be derived from it
([ADR-0004](docs/adr/0004-metric-semantics-gmv-vs-revenue.md)).

---

## Analytical findings

Twelve findings on the full dataset, each labelled by claim type. The complete
set with commands and caveats is preserved below in condensed form.

### F1 — Platform scale · *descriptive* · scope `valid_orders`

| | |
|---|---:|
| Orders | 98,207 |
| Distinct customers | 94,990 |
| GMV | R$ 13,494,400.74 |
| Average order value | R$ 137.41 |
| Freight-to-order ratio | 16.61% |
| Average review score | 4.12 |
| Negative review rate (1–2★) | 13.91% |

### F2 — The 93% on-time rate is mostly promise padding · *descriptive*

On-time delivery is **93.23%** (6,534 late of 96,470 delivered). But the mean
promise is **24.4 days** against a mean actual of **12.5 days** — orders arrive
**11.9 days early** on average. The headline rate is substantially a property of
how the promise is set. `mart_geography_delivery` therefore refuses to publish
`on_time_delivery_rate` without `promise_padding_days` beside it: ranking states
on on-time rate alone rewards whoever pads most.

### F3 — Delay and review score move together · **correlation, not causation**

| Delay bucket | Orders | Avg score | Negative rate |
|---|---:|---:|---:|
| `early_8_plus` | 71,303 | 4.32 | 9.0% |
| `on_promise_day` | 1,292 | 4.03 | 12.5% |
| late buckets | — | falls monotonically | rises sharply |

![Delay vs negative reviews](docs/assets/f3_delay_vs_negative_reviews.png)

Observational data, no experiment, no instrument. The honest ceiling is
*adjusted association*, and the AI layer enforces that too: causal phrasing in a
generated answer is detected and the prose suppressed.

### F4 — Delivery performance is a regional story · *descriptive*

Five of the six worst states by on-time rate are in the **Nordeste**.

| State | Region | Orders | On-time | Actual days | Promised days |
|---|---|---:|---:|---:|---:|
| AL | Nordeste | 411 | 78.6% | 24.5 | 33.2 |
| MA | Nordeste | 736 | 82.6% | 21.5 | 31.1 |
| **SP** | **Sudeste** | **41,127** | **95.5%** | **8.7** | **19.8** |

![State delivery performance](docs/assets/f4_state_delivery_performance.png)

São Paulo takes 42% of orders and is delivered in roughly **one third** of
Alagoas' elapsed time. The worst states already receive *longer* promises and
still miss them more often.

### F6 — Some sellers carry more lateness than trade · *descriptive ranking*

`late_contribution_excess` = share of platform late orders − share of platform
GMV, for sellers with ≥100 attributable orders.

![Seller GMV share vs late-order share](docs/assets/f6_seller_gmv_vs_late_share.png)

The platform's third-largest seller by GMV sits at **+1.09pp** excess — the
high-revenue, poor-experience case the watchlist exists to surface. This ranks
**association**, not fault: carrier and destination effects are not separated
from seller effects.

### F9 — The fan-out defect, measured on real data · *descriptive*

Joining `fact_order_items` to `fact_payments` and summing inflates payment value
by the instalment count. This is the defect the warehouse is architected to
prevent, it has dedicated regression tests, and it is the reason the join-grain
guide is pinned into every retrieval — a model that has not been told will write
that join, because it is the obvious one.

### F11 — Sentiment baseline on 40,977 real reviews · **prediction**

| Scheme | Macro F1 | Majority-class reference |
| --- | ---: | ---: |
| Three-class | 0.655 | 0.262 |
| Negative-vs-rest | 0.879 | 0.423 |
| Drop-neutral | 0.926 | 0.415 |

![Sentiment confusion matrix](docs/assets/f11_sentiment_confusion_matrix.png)

Accuracy is never reported alone: on a corpus dominated by 5-star reviews, a
model result without a trivial baseline beside it is uninterpretable.

### F12 — Predicted dissatisfaction signals · **prediction, heuristic**

The lexicon tagger separates *what* a customer is unhappy about, and reports
`ambiguous` when themes compete. **That is the gap the AI triage layer fills** —
and 6.79% of the corpus reaches it.

> Full findings, commands and caveats: [docs/](docs/) and the sections above.
> Fixture-derived numbers are never quoted as findings.

---

## Classical NLP baselines

Two models that predate the AI layer and still do most of the work.

**TF-IDF + logistic regression** (word 1–2 grams + char 3–5 grams). Not a
placeholder — character n-grams handle the misspellings and elongations real
Brazilian review text is full of, it trains in under a second, and its
coefficients are inspectable
([ADR-0005](docs/adr/0005-nlp-baseline-strategy.md)).

**A lexicon-and-rules theme tagger** that answers *"unhappy about what"* —
logistics, product quality, or seller service — with the evidence attached, and
marks disagreement between the text and the delivery record as `ambiguous`
rather than resolving it.

Both feed the router. **The LLM only sees what they could not resolve.**

---

## Quickstart

No dataset download, no database, no API key:

```bash
git clone https://github.com/criscotero/commerce-intelligence-platform
cd commerce-intelligence-platform
uv sync --all-groups

uv run commerce demo                    # load → build → 104 assertions → KPIs, on fixtures
uv run python scripts/run_evals.py      # 3 deterministic AI suites, 62 cases
uv run commerce ai catalogue            # the 47-document retrieval corpus
uv run commerce ai catalogue -q "are we spending too much on shipping?"
uv run commerce ai boundaries           # the enforced security invariants
uv run python scripts/benchmark.py retrieval    # BM25 parameter sweep
```

To answer real questions, add a key:

```bash
cp .env.example .env      # then set COMMERCE_AI_API_KEY
uv run commerce ai ask "which 10 sellers have the highest GMV?"
```

Without one, the stub transport runs the full pipeline with placeholder
responses — useful for exercising the plumbing, and clearly labelled so its
output is never mistaken for a model's.

---

## Commands

```bash
# Platform
uv run commerce data validate            # source contracts, no warehouse needed
uv run commerce warehouse load           # CSVs → raw
uv run commerce analytics build          # 25 models in dependency order
uv run commerce analytics test           # 104 assertions
uv run commerce metrics summary          # core KPIs
uv run commerce query run <name>         # a reviewed analytical query
uv run commerce nlp train | evaluate     # the sentiment baseline
uv run commerce report                   # markdown + CSV extracts

# AI
uv run commerce ai ask "<question>"      # NL → validated SQL → grounded answer
uv run commerce ai triage "<review>"     # route, and extract if escalated
uv run commerce ai catalogue [-q Q]      # inspect the corpus / a retrieval
uv run commerce ai triage-rate           # escalation share + projected cost
uv run commerce ai config                # effective routing and prompt versions
uv run commerce ai boundaries            # enforced security invariants
uv run commerce ai evals [--strict]      # the evaluation suites

# API
uv run uvicorn commerce_intelligence.api.app:app --reload
#   /health  /metrics/summary  /queries/{name}     ← human-written SQL
#   /ai/ask  /ai/triage  /ai/retrieve  /ai/metrics ← model-written SQL, validated
```

The two API surfaces are kept at separate prefixes on purpose: they carry
different guarantees, and an integrator should never be unsure which one they
called.

---

## Tests

```bash
uv run pytest                    # 339 passed
uv run pytest -m unit            # fast, no external services
uv run pytest tests/contract     # provider request/response contract, mocked
uv run pytest tests/eval         # the deterministic eval gates
COMMERCE_WAREHOUSE_BACKEND=postgres uv run pytest -m "postgres or unit"
```

| Layer | Covers |
| --- | --- |
| **unit** | Prompt validation, tokenisation, BM25, guardrails, schemas, routing, metric contracts, data quality |
| **contract** | The Anthropic request shape against a fake transport — forbidden parameters, cacheable system prompt, `output_config.format`, error mapping, refusal handling, the single schema retry, cost recording on failure |
| **integration** | Both workflows end to end against the real fixture warehouse with a stub model — happy path, repair, refusals, injection, provider outage, answer suppression, bounded concurrency |
| **eval** | The three deterministic suites, with explicit numeric floors |
| **smoke** | The whole platform over committed fixtures |

`ruff` (14 rule sets), `mypy --strict` over 95 source files, and `pre-commit`
all pass clean.

---

## Deployment

```bash
docker compose up -d postgres
docker build -t commerce-intelligence .
docker run -p 8000:8000 --env-file .env commerce-intelligence
```

The image runs `uv sync --no-dev` and serves the API. `/health` reports whether
the warehouse has actually been built, so an unbuilt deployment returns 503
rather than a confusing SQL error. The retrieval catalogue is built at startup,
not on the first request — so a broken corpus is a startup failure, and the
first question after a deploy is not an outlier.

---

## Engineering decisions

Seventeen ADRs. The AI-layer ones:

| ADR | Decision |
| --- | --- |
| [0008](docs/adr/0008-where-an-llm-earns-its-place.md) | **Where an LLM earns its place** — two features, six candidates rejected with reasons |
| [0009](docs/adr/0009-direct-sdk-no-orchestration-framework.md) | Direct provider SDK, no LangChain |
| [0010](docs/adr/0010-deterministic-guardrails-around-generated-sql.md) | AST guardrails around generated SQL |
| [0011](docs/adr/0011-bm25-over-a-generated-catalogue-not-a-vector-database.md) | BM25 over a generated catalogue, **no vector database** |
| [0012](docs/adr/0012-prompts-as-versioned-assets.md) | Prompts as versioned assets |
| [0013](docs/adr/0013-model-routing-by-task.md) | Model routing by task, in config |
| [0014](docs/adr/0014-deterministic-logic-stays-deterministic.md) | Deterministic logic stays deterministic |
| [0015](docs/adr/0015-a-workflow-not-an-agent.md) | A fixed workflow, **not an agent** |
| [0016](docs/adr/0016-evaluation-splits-deterministic-from-generative.md) | Evaluation splits deterministic from generative |
| [0017](docs/adr/0017-in-process-metrics-not-a-metrics-backend.md) | In-process metrics, no metrics backend |

Each records context, decision, alternatives considered, and consequences —
including the negative ones and the triggers that would reverse the call.

**What was deliberately not built:** vector database, agent framework,
orchestration library, Redis, Kafka, Kubernetes, a metrics backend, conversation
memory, fine-tuning. Each is named in an ADR with the reason and the condition
that would change it.

---

## Limitations

Stated plainly, because a portfolio README that lists only strengths is
marketing.

**Of the AI layer**

1. **Answer quality is not measured.** The generation suites exist and are
   runnable, but need credentials and a spend. No answer-quality figure is
   claimed anywhere, and CI cannot catch a prompt change that degrades generated
   SQL. This is the most valuable outstanding improvement.
2. **Retrieval cannot refuse out-of-scope questions on score alone.** Measured:
   *"what was our profit margin"* scores 5.93 while the in-scope *"are we
   spending too much on shipping?"* scores 3.60. The distributions overlap.
   Refusal is enforced downstream instead — defence in depth, not a fix.
3. **The synonym map does not generalise** to vocabulary nobody anticipated.
4. **Labelled sets are small** — 16 / 18 / 27 cases, curated rather than
   sampled. Read them as *"no known regression"*, not population estimates.
5. **No authentication, rate limiting or cost budget** on any endpoint.
6. **Metrics are per-process** and reset on restart.
7. **SQL timeout is application-level**; a cancelled coroutine abandons the
   connection but DuckDB keeps executing.
8. **One prompt version exists.** The A/B machinery is built and untested
   against a real second version.

**Of the data** — observational only, so no causal claim is supportable; review
self-selection; no revenue, cost or margin derivable; 2016–2018, one Brazilian
marketplace; sentiment labels derived from star ratings; the theme tagger has
never been validated against human labels.

---

## Technology

**AI** — Anthropic SDK (`claude-opus-5`, `claude-haiku-4-5`) · Pydantic
structured outputs · sqlglot AST validation · hand-rolled BM25

**Platform** — Python 3.11+ · uv · DuckDB · PostgreSQL · SQLAlchemy · pandas ·
scikit-learn · FastAPI · Typer · Rich

**Quality** — pytest · ruff · mypy `--strict` · pre-commit · GitHub Actions ·
Docker

No orchestration framework, no vector database, no metrics backend — each
decision recorded in an ADR with the trigger that would reverse it.

---

## Licence

MIT. See [LICENSE](LICENSE).

The Olist dataset is published on Kaggle by Olist under CC BY-NC-SA 4.0 and is
not redistributed here.
