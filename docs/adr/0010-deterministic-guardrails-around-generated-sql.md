# ADR-0010: Deterministic guardrails around generated SQL

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

The ask workflow executes SQL that a language model wrote. That is only
acceptable if there is a control which holds when the model is wrong, confused,
or actively steered by a hostile input — and the control cannot be the model
itself. A prompt saying "only write SELECT statements" is a request, not a
guarantee, and an attacker's input reaches the same prompt.

## Decision

**Every generated statement is parsed into an abstract syntax tree and checked
against a policy in code before it can execute.** The policy, in
`ai/guardrails/sql_policy.py`:

1. Exactly one statement.
2. Root must be `SELECT` / `WITH … SELECT`; no DDL or DML node anywhere in the
   tree.
3. Every table reference must be schema-qualified and present in an allowlist
   **derived from what retrieval returned for this specific question** — not
   from the whole warehouse.
4. Filesystem and catalogue functions (`read_csv`, `read_parquet`,
   `pg_read_file`, …) cannot be called.
5. A `LIMIT` is imposed by inserting a node into the tree and re-rendering.

A rejection produces structured, specific violations. Those go back to the model
for **one** repair attempt (ADR-0015); a second rejection refuses the request.

### Why an AST rather than a blocklist

A regex blocklist of dangerous words loses to comments (`SEL/**/ECT`), casing,
unicode homoglyphs, string concatenation and nesting — and loses *quietly*.
`SELECT 1; DROP TABLE x` contains a semicolon, but "contains a semicolon" is a
string property; "is two statements" is a structural fact. Working on parsed
structure makes the check about what the query *is*, not about how it is spelled.

### Why the allowlist comes from retrieval

This is the part that is easy to get wrong and worth stating separately.
Scoping the allowlist to the retrieved set makes **retrieval a permission
boundary, not only a relevance one**: a question about sellers cannot produce a
query that reads the reviews table, even if the model decides it would like to,
and even if the reviews table is perfectly legitimate for some other question.
When retrieval returns nothing, the allowlist is empty and nothing can execute.

## Alternatives considered

**A read-only database user.** Complementary, not a substitute, and adopted
where the backend supports it. It stops writes; it does not stop
`SELECT * FROM read_csv('/etc/passwd')`, which is a perfectly valid read-only
statement on DuckDB, nor does it scope which tables a question may touch.

**Asking a second model to review the SQL.** Rejected. A second model has no
better access to the truth than the first, is subject to the same injected
instructions, and turns a deterministic check into a probabilistic one that also
costs money.

**Templated queries with slot filling.** Rejected: it collapses back to the
fixed-query surface the feature exists to move beyond. The value is answering
questions nobody templated.

## Consequences

**Positive.**

* The security claim is testable and tested. 16 adversarial cases in
  `evals/datasets/sql_policy.yml` run in CI on every push; the current block
  rate is 16/16 with a 0% false-rejection rate on 11 legitimate queries.
* Both halves are measured. A guardrail that rejects valid analytical SQL gets
  loosened by whoever is on call, so the false-rejection rate is a gate too.
* Violations are specific enough to repair from, which is why one retry is
  usually enough and a loop is not needed.

**Negative.**

* Legitimate SQL the policy has not anticipated is rejected. Window functions,
  CTEs and subqueries are covered; an exotic construct would need a case added.
* Retrieval-scoped allowlisting means a question that genuinely needs a table
  retrieval missed is refused rather than answered. That is the intended
  trade — a wrong refusal is recoverable, a wrong number is not — but it makes
  retrieval recall a correctness property, which is why it is measured
  separately (ADR-0011).
* The AST is DuckDB-dialect-parsed. A PostgreSQL-only construct could parse
  differently; the two agree on everything the models emit today.
