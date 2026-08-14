# AI system design

How the AI layer works, what it guarantees, what it costs, and where it breaks.

The decisions behind it are in `docs/adr/0008`–`0017`; this document is the
operational picture. The organising idea, stated once:

> **The model chooses which question to ask the database. It never produces a
> number.** Figures are executed by SQL, and the prose that describes them is
> checked against the rows that came back.

---

## Contents

1. [Where AI is used, and where it is not](#1-where-ai-is-used-and-where-it-is-not)
2. [Architecture](#2-architecture)
3. [The ask workflow](#3-the-ask-workflow)
4. [The triage workflow](#4-the-triage-workflow)
5. [Model routing](#5-model-routing)
6. [Prompt architecture](#6-prompt-architecture)
7. [Structured outputs](#7-structured-outputs)
8. [Retrieval](#8-retrieval)
9. [Context management](#9-context-management)
10. [Reliability and failure behaviour](#10-reliability-and-failure-behaviour)
11. [Observability](#11-observability)
12. [Cost](#12-cost)
13. [Caching](#13-caching)
14. [Known limitations](#14-known-limitations)

---

## 1. Where AI is used, and where it is not

Two features, both closing a gap that was documented before the AI layer existed
(ADR-0008).

| Feature | The gap it closes | Why a model is required |
| --- | --- | --- |
| **Ask** — natural language → SQL | The API exposed 6 pre-written queries; every new question needed an engineer | Mapping "are we spending too much on shipping" onto `freight_to_order_ratio` is semantic interpretation over a 25-model schema. No rule set does it. |
| **Triage** — aspect-level review analysis | `roadmap.md` item 15 and README F12: a single-label tagger resolves "produto ótimo, entrega péssima" to `ambiguous` | Per-aspect sentiment is structurally impossible for a single-label classifier. |

Explicitly **not** using a model: metric definitions, data-quality rules,
authorization, monetary arithmetic, retry decisions, table permissions, row
limits, escalation routing, or any published KPI (ADR-0014).

---

## 2. Architecture

```mermaid
flowchart TB
    subgraph clients[" "]
        CLI["commerce ai ask"]
        HTTP["POST /ai/ask"]
    end

    CLI --> VAL
    HTTP --> VAL

    subgraph deterministic["Deterministic layer — no model involved"]
        VAL["Input validation<br/>length, control chars, fence delimiters"]
        RET["Retrieval — BM25 + synonyms<br/>47-document catalogue"]
        POL["SQL policy<br/>AST validation, allowlist, LIMIT"]
        VER["Answer verification<br/>figures checked against rows"]
    end

    subgraph probabilistic["Probabilistic layer — bounded, 3 calls max"]
        AUTH["Author SQL<br/>claude-opus-5"]
        REP["Repair once<br/>claude-opus-5"]
        SYN["Synthesise answer<br/>claude-opus-5"]
    end

    VAL -->|"reject → refuse, 0 tokens"| OUT
    VAL --> RET
    RET -->|"nothing relevant → refuse, 0 tokens"| OUT
    RET -->|"context + allowlist"| AUTH
    AUTH --> POL
    POL -->|"violations"| REP
    REP --> POL
    POL -->|"rejected twice → refuse"| OUT
    POL -->|"validated SQL"| EXEC

    EXEC[("Warehouse<br/>DuckDB / PostgreSQL<br/>read-only")] --> SYN
    SYN --> VER
    VER -->|"ungrounded → suppress prose, keep rows"| OUT
    VER --> OUT["Answer + SQL + rows<br/>+ sources + cost"]

    subgraph corpus["Catalogue — generated, never hand-written"]
        SQLM["sql/**.sql<br/>25 models"]
        MET["configs/metrics.yml<br/>15 contracts"]
        EX["sql/analytics/*.sql<br/>6 examples"]
    end
    SQLM --> RET
    MET --> RET
    EX --> RET

    OUT --> OBS["Structured logs + metrics<br/>tokens · cost · latency · sources"]
```

Package layout:

```
src/commerce_intelligence/ai/
├── config.py           typed access to configs/{app,models,retrieval}.yml
├── exceptions.py       one class per failure a caller branches on
├── prompts.py          versioned template registry, strict validation
├── llm/                the provider boundary
│   ├── client.py       LLMClient Protocol · AnthropicClient · StubClient
│   ├── models.py       LLMRequest / LLMResponse / TokenUsage
│   ├── schemas.py      every structured output contract
│   ├── structured_output.py   Pydantic → provider-acceptable JSON schema
│   └── routing.py      → config.ModelRegistry.resolve()
├── retrieval/          ingestion · indexing (BM25) · query_expansion · retriever
├── guardrails/         sql_policy (AST) · answer_policy (figures, spans)
├── workflows/          ask · triage
├── security/           validation · policies
├── observability/      logging (JSON) · metrics · events
└── evaluation/         datasets · metrics · evaluators · runners
```

`llm/client.py` is the only module that imports `anthropic` (ADR-0009).

---

## 3. The ask workflow

Fixed pipeline. Never an agent loop (ADR-0015).

| # | Step | Deterministic? | Can refuse? |
| --- | --- | --- | --- |
| 0 | Validate the question — length, control chars, fence delimiters | yes | yes, before any token |
| 1 | Retrieve catalogue context, derive the table allowlist | yes | yes, before any token |
| 2 | Author SQL (`claude-opus-5`) | **no** | yes, the model may decline |
| 3 | Validate SQL against the AST policy | yes | yes |
| 4 | Repair once with the specific violations | **no** | yes |
| 5 | Execute read-only, bounded | yes | fails |
| 6 | Synthesise prose (`claude-opus-5`) | **no** | degrades |
| 7 | Verify every figure against the returned rows | yes | suppresses prose |

**Maximum spend per question: 3 model calls.** There is no loop a model can
extend.

Outcomes returned to a caller:

| Status | Meaning |
| --- | --- |
| `answered` | SQL executed, figures verified |
| `refused` | Out of scope, guardrail-rejected, or the model declined. **A refusal is a correct outcome.** |
| `degraded` | Real but reduced: rows without prose, or a fallback to the named queries |
| `failed` | Valid SQL that would not execute, or the time budget was exceeded |

---

## 4. The triage workflow

```mermaid
flowchart LR
    R["Review"] --> TAG["Lexicon tagger<br/>(free, existing)"]
    TAG --> BASE["TF-IDF baseline<br/>(free, existing)"]
    BASE --> ROUTE{"should_escalate()<br/>pure function"}
    ROUTE -->|"93.2%"| DONE["Tagger's answer<br/>no model, no cost"]
    ROUTE -->|"6.79%"| LLM["Aspect extraction<br/>claude-haiku-4-5"]
    LLM --> SPAN{"Evidence verbatim<br/>in the source?"}
    SPAN -->|no| DROP["Aspect discarded"]
    SPAN -->|yes| KEEP["Per-aspect theme + sentiment"]
```

A review escalates when the cheap path is uncertain — the tagger reports
`ambiguous` or `weak`, the baseline's top-class probability is below 0.60, or
the customer is dissatisfied and **no lexicon stem matched at all** (an unhappy
review phrased in vocabulary the lexicon does not cover).

That third condition was added because the golden set caught its absence. The
original rule sent every complaint phrased outside the lexicon down the
"resolved locally" path with a theme of `none`.

**Span verification** is the cheapest real groundedness check in the system: the
model is asked to quote its evidence, and a quotation either appears in the
source text or it does not. String containment settles it — no judge, no
embedding similarity, no threshold. An aspect whose span is not found is
*discarded*, not surfaced with a warning, because a fabricated quotation is not
a lower-confidence finding.

---

## 5. Model routing

`configs/models.yml`. No module hardcodes a model id (ADR-0013).

| Task | Model | Effort | Rationale |
| --- | --- | --- | --- |
| `sql_authoring` | `claude-opus-5` | high | A wrong join does not fail loudly; it silently multiplies GMV |
| `sql_repair` | `claude-opus-5` | medium | Narrow: fix a named violation |
| `review_extraction` | `claude-haiku-4-5` | — | Closed enum schema constrains the task; volume is the driver |
| `answer_judge` | `claude-opus-5` | medium | Evaluation only. A weak judge is worse than none |

No `temperature`, `top_p`, `top_k` or `budget_tokens` anywhere: the frontier
models this routes to reject them. Steering is prompt and `effort`. The contract
tests assert this, so a reintroduced parameter fails CI rather than every
request.

---

## 6. Prompt architecture

Five versioned files under `prompts/` (ADR-0012). Frontmatter declares id,
version, task, inputs and output schema; the body is split into a stable,
cacheable `<<<SYSTEM>>>` half and a per-request `<<<USER>>>` half.

```
system  ── role, scope, rules, refusal conditions, output contract   [cacheable]
user    ── <catalogue> retrieved documents </catalogue>              [untrusted]
           <question> the user's question </question>                [untrusted]
```

The loader rejects, at load time: a placeholder that is not declared, a declared
input that is never used, and any placeholder in the system half.

`prompt_id` and `version` ride on every request, response, log line and
evaluation report.

---

## 7. Structured outputs

Nothing is parsed out of prose anywhere. Every machine-readable fact is a field
on a Pydantic model in `llm/schemas.py`, requested via
`output_config.format` and validated before it enters business logic.

| Schema | Used by | Notable field |
| --- | --- | --- |
| `SqlPlan` | authoring, repair | `tables_used` — checked against the parsed SQL, so a disagreement between the model's stated reasoning and its output is detectable |
| `GroundedAnswer` | synthesis | `is_causal_claim` — self-reported, and trusted as a positive signal only |
| `ReviewAnalysis` | triage | `evidence_pt` — must appear verbatim in the source |
| `JudgeVerdict` | evaluation | `unsupported_claims` — quoted spans, so a score is reviewable |

The provider's JSON-schema support is a strict subset, so
`structured_output.py` strips unsupported keywords (`minimum`, `maxLength`,
`pattern`, …) and pins `additionalProperties: false`. **The stripped constraints
are still enforced** — validation runs against the original Pydantic model on
the way in, which means they hold even for a stubbed or replayed response. A
contract test asserts that an out-of-range `confidence` still fails.

---

## 8. Retrieval

47 documents, **generated** from `sql/`, `configs/metrics.yml` and
`sql/analytics/` — so the corpus cannot drift from the schema it describes
(ADR-0011). One hand-written document: the join-grain guide, pinned into every
retrieval because the failure it prevents is silent.

BM25 with field boosting and a curated synonym map. Measured on 16 labelled
questions:

| Metric | Value |
| --- | --- |
| Recall@5 | **1.000** |
| MRR | 0.666 |
| nDCG@5 | 0.748 |
| Precision@5 | 0.200 |
| Refusal rate on out-of-scope | 1.000 |

Precision is low and deliberately not optimised: a missing document makes a
question unanswerable; an extra one costs a few hundred input tokens.

**Retrieval is a permission boundary.** The table allowlist handed to the SQL
guardrail is derived from what retrieval returned *for this question*, so a
question about sellers cannot produce a query that reads the reviews table.

---

## 9. Context management

There is no conversation state, and that is a design choice rather than an
omission: each question is independent, verifiable end to end, and cannot be
poisoned by an earlier turn.

What is managed:

| Kind | Bound | Mechanism |
| --- | --- | --- |
| Retrieved context | 12,000 chars | Drop whole documents from the weak end — never mid-document, because half a schema description is worse than none |
| Result rows in the synthesis prompt | 30 rows | Capped, and the cap is stated in the rendered text so the model does not describe the visible rows as the whole result |
| Review text | 1,000 chars | Truncated at a word boundary; the span check runs against the truncated text |
| Question | 500 chars | Rejected above it, before any token |

---

## 10. Reliability and failure behaviour

Every documented failure has a defined response.

| Failure | Response | Caller sees |
| --- | --- | --- |
| Provider unavailable / rate limited | Fall back to naming the reviewed queries, which need no model | `degraded` + reason |
| Malformed JSON from the model | One re-ask naming the specific validation error, then fail | `degraded` |
| Model refuses (`stop_reason: refusal`) | Surfaced, not retried; logged as security-relevant | `refused` |
| Generated SQL violates policy | One repair with the violations, then refuse | `refused` + violations |
| Valid SQL fails in the database | Reported with the SQL. Not retried — the repair loop is for policy violations, and widening it makes a bounded workflow unbounded | `failed` |
| Retrieval finds nothing relevant | Refuse before any token is spent | `refused` |
| Answer cites an unverifiable figure | Prose suppressed, rows returned | `degraded` |
| Context window exceeded | Distinguished from other 400s — it is the one the app could fix by retrieving less | `degraded` |
| Time budget exceeded | 504 | `failed` |
| Extraction fails during triage | Fall back to the tagger — exactly the behaviour before the model existed | `degraded` |

The SDK owns transport retries (it reads `retry-after`); this layer owns the
schema-validation retry, which is an application concern the SDK knows nothing
about. Nothing retries unboundedly.

---

## 11. Observability

Structured JSON logs with a request id bound in a `ContextVar` at the edge, so
one question is reconstructable across retrieval, both model calls and the
guardrail decision. `X-Request-ID` is honoured and echoed.

`GET /ai/metrics` exposes counters and P50/P95/P99 latencies (ADR-0017).

Three recording choices worth naming:

* **Failed calls are counted with their cost.** A validation failure still burned
  tokens; omitting them understates spend.
* **`cache_read` tokens are tracked separately.** A silent prompt-cache
  invalidation is invisible in latency and obvious in that number.
* **Retrieved document ids are logged in full.** Without them, "the model
  hallucinated" and "retrieval handed it the wrong table" are indistinguishable
  after the fact — and they have completely different fixes.

User content is **not** logged. Questions and review text are recorded as
lengths; the redaction list is `configs/app.yml → security.redact_log_fields`.

---

## 12. Cost

### Triage — measured, on the full 99,224-review export

```
uv run python scripts/benchmark.py triage-rate \
  --corpus data/raw/olist/olist_order_reviews_dataset.csv
```

| | |
| --- | --- |
| Reviews | 99,224 |
| Escalated to a model | **6,733 (6.79%)** |
| Resolved by existing code | 92,491 |
| Calls avoided by routing | **93.2%** |
| Projected cost, this corpus | **~$8.88** |
| Projected without routing | ~$130.80 |

The escalation share is a real measurement over the real corpus; the dollar
figures are that measurement priced against the list-price snapshot in
`configs/models.yml`, so treat them as an order of magnitude.

### Ask — modelled per operation

`uv run python scripts/benchmark.py cost`

| Operation | Model | ~in | ~out | ~USD |
| --- | --- | ---: | ---: | ---: |
| Author SQL | claude-opus-5 | 2,584 | 225 | $0.01854 |
| Repair SQL | claude-opus-5 | 2,180 | 225 | $0.01652 |
| Synthesise | claude-opus-5 | 1,046 | 125 | $0.00835 |
| Triage extract | claude-haiku-4-5 | 893 | 100 | $0.00139 |

A question costs roughly **$0.027** without a repair and **$0.043** with one.
These are cold-cache figures from a character/4 token heuristic — an estimate
for comparing designs, not a bill. Prompt caching is not modelled and would
reduce the input half substantially.

**No live-traffic cost has been measured**, because no live traffic has been
run.

---

## 13. Caching

The system prompt is marked `cache_control: ephemeral` and the volatile content
— retrieved catalogue, then the question — follows it. Ordering is enforced
structurally: a placeholder in the system half is a load-time error (ADR-0012),
so the cacheable prefix cannot become per-request by accident.

`cache_read_input_tokens` is recorded per call, which is the only reliable way
to know the cache is working. **It has not been observed in production**, since
no live traffic has been run.

Nothing else is cached. Retrieval takes ~0.1 ms, so caching it would add an
invalidation problem for no gain. Model responses are not cached: the same
question against a rebuilt warehouse must produce current figures.

---

## 14. Known limitations

Stated plainly, because a design document that only lists strengths is marketing.

1. **Answer quality is not measured.** The generation suites exist and are
   runnable, but require credentials and a spend. No answer-quality number is
   claimed anywhere in this repository, and CI cannot catch a prompt change that
   degrades generated SQL.
2. **Retrieval cannot refuse out-of-scope questions reliably.** Measured: "what
   was our profit margin" scores 5.93 while the in-scope "are we spending too
   much on shipping?" scores 3.60. The distributions overlap and no threshold
   separates them. Refusal is enforced downstream instead — by the prompt and by
   the guardrail rejecting invented tables — which is defence in depth, not a
   fix. See `docs/evaluation.md#retrieval-cannot-refuse`.
3. **The synonym map does not generalise.** It handles the terms someone thought
   of; embeddings would handle the ones nobody did (ADR-0011).
4. **Labelled sets are small** — 16 / 18 / 27 cases. Curated, not sampled. Read
   the numbers as "no known regression", not as population estimates.
5. **SQL execution timeout is application-level.** A cancelled coroutine
   abandons the connection, but DuckDB keeps executing in its thread. This
   protects the API's responsiveness, not the database's resources. A
   server-side statement timeout is the real fix and is PostgreSQL-only today.
6. **No authentication on any endpoint.** Pre-existing (roadmap item 21) and
   more consequential now that `/ai/ask` executes generated SQL. Required before
   anything is exposed beyond localhost.
7. **Metrics are per-process** and reset on restart (ADR-0017).
8. **One prompt version exists.** The A/B comparison machinery is built and
   untested against a real second version.
9. **The lexicon has a cross-language collision.** The English word "Ignore"
   matches the Portuguese stem `ignor`. Pinned as a known-limitation test case
   rather than fixed, since the corpus is Portuguese by construction.
