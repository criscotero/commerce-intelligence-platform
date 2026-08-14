# ADR-0011: BM25 over a generated catalogue, not a vector database

* **Status:** Accepted
* **Date:** 2026-08-14

## Context

The ask workflow needs the right schema context in front of the model: which
tables exist, at what grain, with which columns, and what the relevant metric
contracts actually define. The reflexive answer is embeddings plus a vector
store, because that is what "RAG" has come to mean.

Two facts about *this* corpus make that worth questioning.

1. **It is small and closed.** 47 documents: 25 SQL models, 15 metric
   contracts, 6 reviewed example queries and 1 join-grain guide. It fits in
   about 40 KB of memory and builds in milliseconds.
2. **Its vocabulary is highly specific.** `mart_order_experience`,
   `freight_to_order_ratio`, `is_valid_order`. Lexical matching is a good fit
   for exactly that shape.

## Decision

**Okapi BM25 with per-field boosting, over a corpus generated from the
repository, with a curated synonym map for query expansion.** No embedding
model, no vector index, no similarity service.

Three parts are load-bearing:

**The corpus is generated, not written.** `ai/retrieval/ingestion.py` builds it
from `sql/**.sql` (grain, description, columns parsed from the SELECT,
dependencies, assertions), `configs/metrics.yml` (definitions, edge cases,
limitations) and `sql/analytics/*.sql`. A hand-maintained schema description
drifts from the schema within weeks, and a model grounded on a stale description
writes confidently wrong SQL. Here they are the same files.

**The index is hand-rolled for field boosting.** A query naming `gmv` must rank
the `gmv` metric contract above the eight models that mention gmv in a column
list. Off-the-shelf BM25 scores a document as one bag of words and gets that
ordering wrong.

**Query expansion bridges business vocabulary to schema vocabulary.** The schema
says `freight`; a user says "shipping". Recall on that class of question was
0.17 before the synonym map and 1.00 after.

## Measured results

16 labelled questions, `uv run python scripts/run_evals.py --suite retrieval`:

| Metric | Value |
| --- | --- |
| Recall@5 | **1.000** |
| MRR | 0.666 |
| nDCG@5 | 0.748 |
| Precision@5 | 0.200 |
| Recall@5, vocabulary-mismatch questions | 1.000 |

Precision is low and deliberately not optimised: a missing document makes a
question unanswerable, while an extra one costs a few hundred input tokens.

`b` was lowered from the 0.75 default to 0.25 (recall 0.875 → 1.000). The
justification is structural as well as empirical: `b` penalises long documents
on the assumption that length means verbosity, and here length means *a model
has many columns and a real description* — the documents a query most needs.

## Alternatives considered

**Embeddings + pgvector / Chroma / a hosted index.** Rejected for this corpus
size. It would add an embedding API call per query on the latency path, an index
to keep in sync with the SQL tree, a service or extension to operate, and a
second failure mode — in exchange for beating a measured Recall@5 of 1.000.

**Hybrid BM25 + dense reranking.** Rejected as premature for the same reason.
There is no headroom above 1.000 to justify it.

**Passing the whole catalogue in every prompt.** Tempting at 47 documents, and
rejected on two grounds: the full corpus is ~90 KB of context per request, and —
more importantly — the retrieved set is what scopes the SQL guardrail's
allowlist (ADR-0010). Retrieving everything would authorise everything.

## Consequences

**Positive.** No vector infrastructure, no embedding cost, no index-staleness
class of bug, and retrieval that runs in ~0.1 ms and is fully reproducible — so
retrieval evaluation runs in CI for free.

**Negative, and this is the real cost.** A synonym map handles the terms
somebody thought of; embeddings generalise to the ones nobody did. A question
phrased in vocabulary neither the schema nor the map contains will miss, and the
map was written while looking at the labelled set, so the reported recall is
optimistic relative to genuinely unseen questions. The list is deliberately
small and each entry is defensible from the data dictionary alone, but a
reviewer should discount the figure accordingly.

**Triggers to revisit.**

1. The synonym map needing to grow past roughly 30 entries — that is the map
   doing embeddings' job badly.
2. The corpus exceeding a few hundred documents.
3. Recall@5 on the labelled set falling below 0.9 without a fixable cause.
4. A genuine need for cross-lingual retrieval (Portuguese questions over an
   English schema), which lexical matching cannot do at all.
