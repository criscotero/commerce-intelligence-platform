# ADR-0007: A built-in SQL model runner instead of dbt (for now)

* **Status:** Accepted
* **Date:** 2026-08-11

## Context

dbt is the default answer for analytics engineering, and the brief explicitly
allows it — with the condition that it be used *intentionally rather than
ornamentally*. That condition is the whole decision.

What this project needs from a transformation framework:

1. dependency-ordered materialisation of ~25 models;
2. declared grain per model;
3. uniqueness / not-null / referential / accepted-value / expression assertions;
4. execution of identical SQL on PostgreSQL and DuckDB (ADR-0002);
5. deterministic, reproducible builds.

## Decision

**Use the built-in runner (`data/sql_models.py` + `pipelines/analytics.py`),
approximately 350 lines. Revisit dbt at the triggers listed below.**

### Why not dbt here

**The two-adapter problem.** ADR-0002 requires the same SQL on both engines.
dbt would mean `dbt-postgres` and `dbt-duckdb`, two profile targets, and
adapter-specific macro dispatch as soon as anything diverges — reintroducing the
exact divergence risk ADR-0002 exists to prevent, and adding a second place
where it could hide.

**Grain would remain a convention.** dbt has no first-class concept of grain.
It would live in a `schema.yml` description that nothing validates. The runner
*rejects a model without `@grain`* at parse time. That is the single most
valuable constraint in this codebase and dbt cannot enforce it.

**Metadata would separate from SQL.** dbt splits a model across `model.sql` and
`schema.yml`. Here, grain, lineage, description and assertions live in the same
file as the SELECT. One file to change, nothing to drift.

**Cost.** dbt-core plus two adapters is a substantial dependency tree, a
`profiles.yml` outside the repository, and a second CLI for a reviewer to learn —
in exchange for capabilities this project does not currently use: incremental
models, snapshots, seeds, exposures, packages, a docs server.

### What the runner gives up

Honestly, and this is not a short list:

* **The dbt docs site and DAG viewer.** Genuinely good; not replicated here.
  `commerce analytics models` prints the DAG as a table instead.
* **The package ecosystem** — `dbt_utils`, `dbt_expectations`, `codegen`.
* **Incremental materialisation and snapshots.** Not needed at 100k orders; the
  first thing that would be missed at 100M.
* **A hiring signal.** "Uses dbt" is legible on a CV in a way "wrote a runner"
  is not. That is a real cost, and not a good enough reason to adopt a tool that
  fits worse.
* **`ref()`-based lineage.** `@depends_on` is a string, validated against the
  discovered model set at build time — checked, but less elegant.

### Triggers to migrate

Any one of these makes dbt the better tool, and the models port with mechanical
effort (a header becomes a `schema.yml` block; `@depends_on x.y` becomes
`{{ ref('y') }}`):

1. A second engineer joins and would be productive in dbt immediately.
2. The warehouse consolidates onto one engine, removing the two-adapter problem.
3. Incremental models or snapshots become necessary.
4. Non-engineers need the dbt docs site to explore lineage.
5. The assertion vocabulary grows past what ~350 lines can carry — at which
   point this becomes a worse dbt rather than a smaller one.

## Consequences

* Assertion coverage is what we wrote: 104 assertions across 25 models.
* The runner is tested as a component (`tests/unit/test_sql_models.py`),
  including its rejection paths, because it is now our code to get wrong.
* Anyone who knows dbt will recognise the design immediately — that is
  deliberate, and it is what makes the migration path short.
