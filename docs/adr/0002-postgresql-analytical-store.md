# ADR-0002: PostgreSQL as the warehouse, DuckDB as a second runtime

* **Status:** Accepted
* **Date:** 2026-08-11

## Context

The platform needs an analytical store. Two candidates, with genuinely different
strengths:

* **PostgreSQL** — the reference database of record. Shared, concurrent,
  familiar to every data team, and the realistic target for anything that would
  actually be deployed.
* **DuckDB** — embedded, no server, columnar, very fast on this data volume.
  A contributor can clone the repository and have a working warehouse in
  seconds.

The brief warns specifically against maintaining two divergent sources of truth,
which is the real risk in using both.

## Decision

**PostgreSQL is the primary warehouse and the reference runtime. DuckDB is a
second runtime for the same models, not a second warehouse.**

The divergence risk is handled structurally, not by discipline:

1. **There is exactly one copy of the SQL.** `sql/staging/`, `sql/warehouse/`,
   `sql/marts/` are engine-agnostic and executed verbatim on both. There is no
   `sql/postgres/` and no `sql/duckdb/`.

2. **The models are written to the intersection of the two dialects.** Both
   engines support `FILTER (WHERE ...)`, window functions over aggregates,
   `WITH RECURSIVE`, `NUMERIC(p,s)`, `DATE - DATE → integer`, `LPAD`, `NULLIF`
   and `DATE_TRUNC` with identical semantics. Where they differ, the difference
   is confined to `data/warehouse.py`:

   | Operation | Handled by |
   | --- | --- |
   | Replace a table | `Warehouse.materialize` — drop-then-create, because `CREATE OR REPLACE TABLE` is DuckDB-only |
   | Bulk load | `PostgresWarehouse` uses psycopg `COPY`; `DuckDBWarehouse` registers the dataframe |
   | Numeric result types | `Warehouse.normalise_result` converts `Decimal` to `float` so both engines return identical Python types |

3. **A date spine is the only parameterised model.** `generate_series` differs
   in its column aliasing between the two engines, so `dim_date` uses a
   recursive CTE with bounds injected as `{{ date_start }}` / `{{ date_end }}`.

4. **Parity is tested, not assumed.** `tests/integration/test_postgres_parity.py`
   builds both engines from the same fixtures and asserts identical row counts,
   identical KPI values and identical Python types.

## Why not a single engine

*DuckDB only* would make the project trivially runnable but unrepresentative:
no concurrency story, no server to deploy, and reviewers reasonably read
"DuckDB only" as "never had to think about a real warehouse".

*PostgreSQL only* would mean a reviewer needs Docker running before anything
works at all, and would make the test suite an order of magnitude slower.

## Consequences

* Models are restricted to portable SQL. This has already cost one convenience
  (the `generate_series` date spine) and will occasionally cost others. The
  price is visible and bounded.
* Parity is a maintained property with a real cost. It has already paid for
  itself once: the parity suite caught monetary columns being returned as
  `Decimal` on PostgreSQL and `float` on DuckDB, which made the API return
  JSON strings on one backend and numbers on the other.
* Engine-specific tuning (PostgreSQL indexes, partitioning) is deferred. At
  100k orders neither engine needs it.

## Usage guidance

| Situation | Backend |
| --- | --- |
| First clone, `make demo`, local iteration | DuckDB (default) |
| Test suite, CI fast path | DuckDB |
| Reference results, API serving, anything shared | PostgreSQL |
| Reporting a number as authoritative | PostgreSQL |
