# Architecture overview

## The thesis

```
orders + sellers + products + payments + delivery performance + reviews
                              ↓
                   operational intelligence
```

Each of those entities is individually uninteresting. The value is in the join —
and the join is exactly where monetary figures get silently multiplied. The
architecture is organised around making that join safe, repeatable and checkable.

## System diagram

```
┌──────────────────────────────────────────────────────────────────────────┐
│  SOURCE                                                                  │
│  9 Olist CSVs · Brazil · 2016-2018 · never committed                     │
│  tests/fixtures/olist_mini/ provides a runnable 100-row substitute       │
└────────────────────────────────┬─────────────────────────────────────────┘
                                 │  read as text (no type inference)
                                 ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  CONTRACTS + DATA QUALITY          configs/sources.yml                   │
│  schema · primary keys · nullability · types · accepted values ·         │
│  ranges · foreign keys · named semantic rules                            │
│                                                                          │
│      FATAL  ──▶ abort, nothing loaded, findings persisted                │
│      WARNING ─▶ record row counts, continue                              │
└────────────────────────────────┬─────────────────────────────────────────┘
                                 ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  raw          9 text-typed landing tables, 1:1 with the CSVs             │
└────────────────────────────────┬─────────────────────────────────────────┘
                                 ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  staging      9 models · typed, trimmed, deduplicated, renamed           │
│               grain = source grain                                       │
│               stg_geolocation collapses the coordinate fan-out here      │
└────────────────────────────────┬─────────────────────────────────────────┘
                                 ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  warehouse    6 dimensions + 4 facts · every fact declares its grain     │
│               fact_orders carries NO money, by design                    │
└────────────────────────────────┬─────────────────────────────────────────┘
                                 ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  marts        6 question-shaped models                                   │
│               one-to-many relations pre-aggregated before any join       │
│                                                                          │
│   ┌───────────────────┬────────────────────┬───────────────────────┐    │
│   │ GMV / commercial  │ Logistics          │ Review NLP            │    │
│   │ seller scorecard  │ geography delivery  │ sentiment baseline   │    │
│   │ category perf.    │ delay buckets       │ experience signals   │    │
│   └───────────────────┴────────────────────┴───────────────────────┘    │
│                                 ▼                                        │
│              Customer Experience Intelligence layer                      │
│              mart_order_experience · mart_seller_category_watchlist      │
└────────────────────────────────┬─────────────────────────────────────────┘
                                 ▼
        ┌────────────────┬────────────────┬────────────────┐
        │  CLI           │  FastAPI       │  Report        │
        │  commerce ...  │  read-only     │  Markdown+CSV  │
        └────────────────┴────────────────┴────────────────┘
```

## Layers

| Layer | Schema | Contents | Rule |
| --- | --- | --- | --- |
| Landing | `raw` | 9 tables, all `TEXT` | Never edited in place. Casting happens in staging, where a failure names a model. |
| Staging | `staging` | 9 models | Grain equals source grain. One exception: `stg_geolocation` aggregates, and that is the whole point of it. |
| Warehouse | `warehouse` | 6 dims, 4 facts | Every fact declares and asserts its grain. |
| Marts | `marts` | 6 models | Fan-out collapsed before any join. |
| Quality | `quality` | Findings | Every validation run persisted, including failed ones. |

## Runtime

Two engines execute **the same SQL files** (ADR-0002): PostgreSQL is the
reference warehouse, DuckDB the zero-setup local runtime. Parity is tested, not
assumed — `tests/integration/test_postgres_parity.py` asserts identical row
counts, KPI values and Python types across both.

Engine differences are confined to three methods in `data/warehouse.py`:
table replacement, bulk loading, and numeric type normalisation.

## Determinism

The build is a full rebuild. Every model is dropped and recreated in topological
order, so two runs over the same raw data produce identical tables — asserted by
`test_build_is_idempotent`. Ordering that could otherwise vary with scan order
is pinned explicitly: modal city selection breaks ties alphabetically, primary
payment type breaks ties by name, review deduplication orders by answer
timestamp then score.

## Measured performance, and why there are no indexes

Measured 2026-08-11 on the full export (1,550,922 source rows), PostgreSQL 16 in
Docker. Reproduce with `commerce warehouse load` then `commerce analytics build`,
which reports per-model timings.

| Stage | Wall clock |
| --- | ---: |
| Load 1,550,922 rows (psycopg `COPY`) | 40.5 s |
| Build 25 models — **cold cache** | 50.6 s |
| Build 25 models — warm, 4 further runs | 19.5 / 30.9 / 26.1 / 29.9 s |
| Run 104 assertions | 5.6 s |

**Build time is not a stable number on this hardware.** The first build after a
load runs against a cold buffer cache and takes 50.6 s; repeated builds range
from 19.5 s to 30.9 s — a 2.6× spread with no code change between them. Any
optimisation claiming less than roughly a 2× improvement cannot be
distinguished from that variance here.

Slowest models on the cold run: `stg_geolocation` 10.4 s (20.6%),
`fact_order_items` 4.8 s, `mart_order_experience` 4.6 s, `stg_order_reviews`
4.1 s, `stg_order_items` 3.9 s.

**No indexes were added, because measurement does not justify any.** The
reasoning, in the order it was established:

1. **Every model reads its entire upstream table.** This is a full rebuild with
   no selective predicates. Indexes accelerate selective lookups; there are none
   here.
2. **`EXPLAIN ANALYZE` confirms the planner agrees.** The heavy models resolve to
   parallel sequential scans feeding hash joins and hash/group aggregates — not
   nested loops, which are the shape an index would rescue.
3. **The SELECTs are already a minority of each model's time.**
   `fact_order_items` executes in 217 ms but its build step takes 4.8 s; the
   difference is `CREATE TABLE` write cost, which an index would *increase*,
   since each index has to be built too.
4. **`stg_geolocation`, the single slowest model, aggregates all 1,000,163 rows
   to 19,011.** It must read every row by definition.

One genuine signal did surface: `mart_order_experience` spilled five sorts to
disk (~37 MB) at the default 4 MB `work_mem`. Raising `work_mem` to 64 MB
eliminated the spills entirely (13 → 0). It was still not adopted, because
repeated measurement (n=5, medians) showed the wall-clock effect was **smaller
than the run-to-run noise**:

| Model | 4 MB median | 64 MB median | Delta | Observed spread |
| --- | ---: | ---: | ---: | --- |
| `stg_geolocation` | 2.308 s | 2.322 s | +0.6% | 1.94 – 3.89 s |
| `mart_order_experience` | 2.746 s | 2.451 s | −10.8% | 1.40 – 3.27 s |
| `mart_seller_scorecard` | 0.550 s | 0.498 s | −9.4% | 0.41 – 0.88 s |

A −10.8% median difference inside a range that spans 2.3× is not a result, and
the whole-build variance above (19.5–50.6 s) is larger still. The honest
conclusion is that a sub-minute full rebuild is not a bottleneck at this volume,
and tuning it here would be optimising noise. Both `work_mem` and indexing
become worth revisiting if the dataset grows by an order of magnitude or the
build moves onto a latency budget — neither is true today.

If this is ever revisited, measure on a quiet machine with a pinned buffer cache
and use the `EXPLAIN (ANALYZE)` execution times rather than wall clock: those
were stable (`stg_geolocation` 1.67 s, `mart_order_experience` 1.40 s,
`fact_order_items` 0.22 s) and they isolate query cost from write cost.

## Where the safety actually lives

| Risk | Control | Enforced by |
| --- | --- | --- |
| Revenue double-counting | Facts stay at source grain; marts pre-aggregate | `tests/unit/test_fan_out.py` — 13 tests that first reproduce each defect |
| Undeclared grain | Parser rejects a model without `@grain` | `test_model_without_grain_is_rejected` |
| Grain drift | `unique` assertion on every warehouse model key | 104 assertions per build |
| Orphaned references | `relationship` assertions + source FK contracts | `test_no_orphans_between_facts_and_dimensions` |
| Bad source data | Contracts with fatal/warning severity | `tests/unit/test_quality.py` against a deliberately broken fixture |
| Engine divergence | One SQL tree, parity suite | `tests/integration/test_postgres_parity.py` |
| Metric drift | `configs/metrics.yml` as the single definition | `tests/unit/test_metrics.py` against hand-computed totals |
| Causal overreach | Interpretation contract in query headers, report, API | `test_report_is_rendered_with_its_interpretation_contract` |
| Committed datasets | `.gitignore` + a pre-commit path guard | `scripts/check_no_raw_data.py`, run in CI over all tracked files |

## Package layout

```
src/commerce_intelligence/
├── api/          FastAPI read-only interface
├── cli/          Typer CLI (every operation reachable from here)
├── config/       settings, layer names, packaged-resource paths
├── data/         contracts, loading, quality, SQL model parser, warehouse
├── evaluation/   classification metrics and the trivial baseline
├── nlp/          preprocessing, labels, dataset, TF-IDF baseline, signals
├── pipelines/    ingest, build, assert
└── services/     metrics, named queries, report rendering
```

The dependency direction is strictly one way: `api`/`cli` → `services`/`pipelines`
→ `data`/`nlp`/`evaluation` → `config`. Nothing in `data` imports from `services`.
