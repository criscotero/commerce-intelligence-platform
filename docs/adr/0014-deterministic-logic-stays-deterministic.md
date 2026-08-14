# ADR-0014: Deterministic logic stays deterministic

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

The failure mode of an LLM-enabled system is not usually the model being bad at
its job. It is the model being handed jobs that were never probabilistic — a
threshold check, a permission decision, a retry count — because once a model is
in the codebase it becomes the path of least resistance for every branch.

## Decision

**Every decision in the AI layer is code unless it requires interpreting
ambiguous natural language.** Audited call by call:

| Decision | Where it lives | Why |
| --- | --- | --- |
| Which reviews reach a model | `should_escalate`, a pure function | Thresholds over two classifier outputs. Also what makes cost knowable in advance. |
| Whether generated SQL may run | AST policy (ADR-0010) | A security control cannot be probabilistic. |
| Which tables a query may read | Allowlist from the retrieval result | Ditto, and it is set-membership. |
| Row limit | AST rewrite | Arithmetic. |
| Whether to retry | `max_repair_attempts` in config | A counter. |
| Whether to fall back | Exception type | Branching on a typed failure. |
| Whether an answer cites real figures | Set membership over the result set | The ground truth is right there. |
| Whether quoted evidence is real | String containment | A quotation either is or is not in the source. |
| Whether context is relevant enough | Score floor | A comparison. |

The model is asked to do four things, all of them genuinely linguistic:
interpret an ambiguous question into a query plan, correct a named violation,
narrate a result set, and separate the aspects in a mixed-sentiment review.

### The consequence worth naming

The numbers this system reports are **not generated**. They are executed. The
model chooses which question to ask the database; SQL computes the answer; a
deterministic check confirms the prose only cites figures that appeared in the
result. There is no path by which a model's arithmetic reaches a user.

## Consequences

**Positive.** Most of the AI layer is testable without a model, which is why 339
tests and three of four evaluation suites run offline. Every guardrail holds
under adversarial input because none of them asks the model's permission. Cost
is bounded by construction: no model call can cause another.

**Negative.** More code than "ask the model to decide" — the router, the SQL
policy and the answer verifier are each a real module with real tests. And the
deterministic paths have their own failure modes: the escalation thresholds are
a judgement encoded as numbers, and a badly chosen one is a silent capability
gap rather than a visible error. The golden set exists to catch exactly that,
and it has caught one already (`tests/eval`, `capability_regressions`).
