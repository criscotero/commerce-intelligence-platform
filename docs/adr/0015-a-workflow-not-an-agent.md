# ADR-0015: A fixed workflow, not an agent

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

The ask feature has the surface shape of an agent task: interpret a request,
consult a knowledge source, produce and run a query, interpret results, respond.
An agent loop with a `search_catalogue` tool and a `run_sql` tool would be the
conventional implementation and would demo well.

## Decision

**Both AI features are fixed pipelines. Neither has an agent loop.**

```
ask:     validate → retrieve → author → validate SQL → [repair once] → execute → synthesise → verify
triage:  tag (deterministic) → route (deterministic) → [extract] → verify spans
```

The reasoning: **the step sequence is known before the request arrives.** No
question changes whether it needs retrieval, whether its SQL needs validating,
or whether the result needs narrating. When the sequence is fixed, an agent loop
adds a model call whose only job is to re-derive a decision already encoded in
the code — plus the failure mode where that call gets it wrong, unboundedly, at
cost.

Where genuine branching exists it is deterministic and in code: repair fires on
a guardrail rejection, fallback on a typed provider failure, escalation on a
confidence threshold. Each is one `if` with a testable condition.

### Bounds, stated as numbers

| Bound | Value | Where |
| --- | --- | --- |
| Model calls per question | ≤ 3 (author, repair, synthesise) | structural |
| Repair attempts | 1 | `configs/app.yml` |
| Schema-validation retries per call | 1 | `llm/client.py` |
| Wall clock per question | 180 s | `configs/app.yml` |
| Rows returned | ≤ 500 | AST-imposed |
| Concurrent triage calls | 4 | `configs/app.yml` |

There is no loop a model can extend. The maximum spend for one question is
computable from this table.

## Alternatives considered

**A tool-calling agent** over `search_catalogue` / `validate_sql` / `run_sql`.
Rejected: it would let the model decide how many times to retry — the single
most common way these systems burn a budget on a question they were never going
to answer — and every tool would still need the same input validation, so the
guardrails would be unchanged while the control flow got less predictable.

**A planner-executor split.** Rejected as the same objection with more calls: a
planning step to produce a plan that is already known.

## Consequences

**Positive.** Latency and cost are bounded and predictable. The control flow is
readable top to bottom in one file. Every branch is unit-testable with a stub.
Nothing can loop.

**Negative.** Genuinely multi-step analysis — "find the worst region, then break
it down by category, then check whether that holds over time" — is out of reach.
The system answers one question at a time. That is a real capability ceiling,
accepted because the ceiling is *visible*: a multi-step question either gets
refused or gets answered for its first step, rather than being silently
half-attempted.

**Trigger to revisit.** If interactive follow-up questions become a requirement,
that is genuine open-ended tool use and the trade changes. It is not a
requirement today.
