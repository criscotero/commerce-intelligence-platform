# ADR-0013: Model routing by task, in configuration

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

The system makes four kinds of model call with genuinely different
requirements. Authoring SQL against a 25-model star schema needs reasoning about
grain and fan-out, happens a few times per question, and a wrong answer is a
wrong business number. Extracting aspects from a 300-character review into a
closed schema is bounded work at roughly a thousand times the volume.

Using one model for both means either paying frontier prices for the bounded
task or accepting frontier-quality reasoning gaps on the one that needs it.

## Decision

**Every model call names a *task*; `configs/models.yml` maps tasks to models and
settings.** No module hardcodes a model id, a token ceiling or a timeout.

| Task | Model | Why |
| --- | --- | --- |
| `sql_authoring` | `claude-opus-5`, effort `high` | A wrong join does not fail loudly; it silently multiplies GMV. Correctness outranks cost. |
| `sql_repair` | `claude-opus-5`, effort `medium` | Narrow task: fix a named violation in SQL that already exists. |
| `review_extraction` | `claude-haiku-4-5` | Closed enum schema does the constraining, so capability is not the limiting factor. Volume is. |
| `answer_judge` | `claude-opus-5`, effort `medium` | Evaluation only. A weak judge produces numbers worse than having none. |

Each entry carries a mandatory `reason` field. A routing decision without a
recorded rationale is one nobody can revisit.

Routing is **deterministic and by task** — not model-chosen delegation. The code
knows which kind of work it is doing; asking a model to classify that would add
a call, a failure mode and a cost to re-derive something already known.

## Consequences

**Positive.** "Which model ran, at what settings, for how much" is a config
diff. Changing a model is a one-line change with no code edit. Cost per
operation is attributable per task (`scripts/benchmark.py cost`). The contract
tests assert that `review_extraction` routes to the cheap model, so a
misconfiguration fails CI rather than an invoice.

**Negative.** Four tasks means four things to keep tuned, and a config file can
drift from reality — mitigated by requiring every prompt's `task` to exist in
the registry, checked in `tests/ai/test_prompts.py`.

**Not yet done.** The `effort` values are considered starting points, not
measured optima. `scripts/benchmark.py --sweep effort` exists to compare them
against the golden set, and has not been run here because it requires
credentials. That is stated rather than papered over.
