# ADR-0001: Overall architecture

* **Status:** Accepted
* **Date:** 2026-08-11
* **Supersedes:** —

## Context

The goal is an analytical *product* over the Olist Brazilian E-Commerce dataset:
something that answers operational questions repeatably, proves its own numbers,
and can be handed to another engineer. The failure mode to avoid is the usual
one — a folder of notebooks and ad-hoc SQL where every number is computed
slightly differently and nothing is checked.

The dataset itself shapes the design. It is nine CSVs of related entities with
several one-to-many relationships carrying money (order → items, order →
payments) and a free-text Brazilian Portuguese review column. Almost every
interesting question requires joining across those relationships, which is
precisely where monetary figures get silently multiplied.

## Decision

A layered warehouse with hard boundaries, built by a deterministic pipeline, and
verified by assertions that live next to the SQL they constrain.

```
Olist CSVs (never committed)
      │
      ▼
 contracts + data quality      configs/sources.yml, src/.../data/quality.py
      │        fatal → stop │ warning → record and continue
      ▼
 raw        text-typed landing tables, one per CSV, never edited in place
      ▼
 staging    typed, deduplicated, renamed; grain = source grain
      ▼
 warehouse  conformed dimensions and facts; every fact declares its grain
      ▼
 marts      question-shaped models; fan-out collapsed before any join
      │
      ├── revenue / GMV analytics
      ├── logistics and delivery analytics
      └── review NLP + experience signals
      ▼
 CLI · FastAPI · report
```

Five load-bearing choices:

1. **Layers are physical schemas**, not naming conventions. `raw`, `staging`,
   `warehouse`, `marts`, `quality` exist in the database, so lineage is visible
   in the catalogue and grants can differ per layer.

2. **A SQL model is a file with a metadata header.** Grain, dependencies,
   description and assertions live in the same file as the SELECT. Documentation
   that lives elsewhere drifts; this cannot.

3. **`@grain` is mandatory.** The parser rejects a model without one. Most
   double-counting defects trace back to a table whose grain nobody wrote down.

4. **Assertions are declarative and run against the built warehouse.**
   `unique`, `not_null`, `relationship`, `accepted_values`, `row_count` and
   `expression`. 104 of them currently run on every build.

5. **The whole platform runs on committed fixtures.** No Kaggle download, no
   network, no database required for `make demo`. CI exercises the real code
   path rather than a mocked one.

## Alternatives considered

**Notebooks plus a SQL folder.** Fastest to start; no way to assert a grain, no
dependency ordering, and every consumer re-derives the metrics. Rejected — this
is the outcome the project exists to avoid.

**An ORM-based model layer (SQLAlchemy declarative).** Good for transactional
applications. For analytics it hides the SQL, makes window functions and
`FILTER` clauses awkward, and would put the analytical logic somewhere a data
analyst cannot read. SQLAlchemy is used for connection management only.

**Pure-pandas transformations.** Would not scale past the 100k-order dataset,
and would move the joins — the risky part — into code that has no grain concept
at all. The database is the right place for set logic.

## Consequences

* A new model is one file: header, SELECT, assertions. Nothing else to register.
* The build is a full rebuild every time. Deterministic and simple; it will need
  revisiting if the dataset grows by orders of magnitude, which this one cannot.
* The custom model runner is ~350 lines we own and maintain. See ADR-0007 for
  why that is preferred to dbt *at this size*, and what would change the call.
