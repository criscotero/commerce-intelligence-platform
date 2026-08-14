"""Okapi BM25 with field boosting, over ~46 documents.

Implemented here rather than pulled from a library for two reasons that are
about this corpus specifically, not about avoiding dependencies for its own
sake:

  * **Field boosting.** A query naming `gmv` must rank the `gmv` metric contract
    above the eight models that mention gmv in a column list. Off-the-shelf BM25
    implementations score a document as one bag of words, which gets that
    ordering wrong. The weighting here is per field, from `configs/retrieval.yml`.
  * **Domain tokenisation.** `mart_order_experience` and `freight_to_order_ratio`
    must match a question saying "order experience" or "freight ratio". A
    generic tokeniser keeps them as single opaque terms and the match never
    happens.

The whole index is ~40 KB in memory and builds in milliseconds, which is what
makes ADR-0011's "no vector database" position defensible rather than merely
convenient.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass

from commerce_intelligence.ai.config import IndexConfig
from commerce_intelligence.ai.retrieval.ingestion import CatalogueDocument

# Split on anything that is not a word character. Underscores are kept at this
# stage so `mart_order_experience` survives as a term of its own, and are then
# split *additionally* into parts - the identifier and its words both index.
_TOKEN_RE = re.compile(r"[a-z0-9_]+")

# English and Portuguese function words. Portuguese matters because the metric
# labels and the example questions are English but the eventual review-side
# vocabulary is not, and one stopword list serving both keeps the tokeniser
# uniform across the package.
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "for",
        "to",
        "in",
        "on",
        "at",
        "by",
        "with",
        "from",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "what",
        "which",
        "who",
        "how",
        "many",
        "much",
        "do",
        "does",
        "did",
        "show",
        "me",
        "give",
        "list",
        "top",
        "best",
        "worst",
        "highest",
        "lowest",
        "most",
        "least",
        "per",
        "each",
        "all",
        "any",
        "not",
        "no",
        "more",
        "than",
        "then",
        "that",
        "this",
        "these",
        "those",
        "it",
        "its",
        "our",
        "we",
        "us",
        "have",
        "has",
        "had",
        "can",
        "could",
        "would",
        "should",
        "o",
        "os",
        "as",
        "um",
        "uma",
        "de",
        "do",
        "da",
        "dos",
        "das",
        "em",
        "no",
        "na",
        "nos",
        "nas",
        "para",
        "por",
        "com",
        "que",
        "qual",
        "quais",
        "quantos",
        "quantas",
        "e",
        "ou",
        "nao",
        "sim",
        "mais",
        "menos",
        "muito",
        "pouco",
        "todos",
        "todas",
        # Copulas and auxiliaries. Omitted in the first pass, which let "sao"
        # score as content in Portuguese queries.
        "sao",
        "ser",
        "foi",
        "foram",
        "era",
        "esta",
        "estao",
        "tem",
        "ter",
    ]
)

# SQL keywords, stripped from document *bodies* only. Without them, the
# example-query documents - which are mostly SQL - dominate the term statistics
# and every question retrieves every example.
#
# `order` is deliberately NOT in this list even though `ORDER BY` is SQL. It is
# the central noun of this dataset: orders, order_id, order_status,
# mart_order_experience, "one row per order". Stripping it from bodies cost real
# signal in exactly the grain statements that matter most, while the only thing
# it saved was the `BY`-adjacent half of an ORDER BY clause - and `by` is a
# stopword anyway. A collision between a SQL keyword and a domain noun is
# resolved in favour of the domain.
_SQL_KEYWORDS = frozenset(
    [
        "select",
        "from",
        "where",
        "group",
        "by",
        "having",
        "limit",
        "offset",
        "join",
        "left",
        "right",
        "inner",
        "outer",
        "full",
        "cross",
        "on",
        "as",
        "with",
        "union",
        "all",
        "distinct",
        "case",
        "when",
        "then",
        "else",
        "end",
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "cast",
        "coalesce",
        "nullif",
        "filter",
        "over",
        "partition",
        "and",
        "or",
        "not",
        "null",
        "is",
        "in",
        "between",
        "like",
        "asc",
        "desc",
        "create",
        "table",
        "schema",
    ]
)


def tokenize(text: str, *, strip_sql: bool = True) -> list[str]:
    """Lowercase, split, expand identifiers, drop stopwords.

    ``mart_order_experience`` yields ``["mart_order_experience", "mart",
    "order", "experience"]``: the full identifier so an exact mention scores
    strongly, and the parts so a natural-language phrasing matches at all.
    """
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text.lower()):
        if "_" in raw:
            tokens.append(raw)
            tokens.extend(part for part in raw.split("_") if part)
        else:
            tokens.append(raw)

    drop = _STOPWORDS | (_SQL_KEYWORDS if strip_sql else frozenset())
    # Single characters are noise here (table aliases, `n`, digits from LIMIT
    # clauses) and never carry meaning in this vocabulary.
    return [t for t in tokens if t not in drop and len(t) > 1]


@dataclass(frozen=True, slots=True)
class Posting:
    """One document's contribution to one term."""

    doc_index: int
    weighted_tf: float


class BM25Index:
    """A built index. Immutable once constructed."""

    def __init__(self, documents: tuple[CatalogueDocument, ...], config: IndexConfig) -> None:
        self._documents = documents
        self._config = config
        self._postings: dict[str, list[Posting]] = defaultdict(list)
        self._doc_lengths: list[float] = []
        self._by_id = {doc.doc_id: i for i, doc in enumerate(documents)}

        for index, document in enumerate(documents):
            weighted = self._weighted_terms(document)
            self._doc_lengths.append(sum(weighted.values()))
            for term, tf in weighted.items():
                self._postings[term].append(Posting(index, tf))

        self._avg_length = (
            sum(self._doc_lengths) / len(self._doc_lengths) if self._doc_lengths else 0.0
        )
        # Precomputed: IDF depends only on the corpus, and recomputing a log per
        # term per query is pure waste when the corpus never changes.
        n = len(documents)
        self._idf = {
            term: math.log(1 + (n - len(postings) + 0.5) / (len(postings) + 0.5))
            for term, postings in self._postings.items()
        }

    def _weighted_terms(self, document: CatalogueDocument) -> dict[str, float]:
        """Term frequencies with per-field boosts applied.

        A term appearing in the document's `name` counts as `field_weights.name`
        occurrences. That is the standard way to express field boosting inside a
        single-field BM25 rather than running one scorer per field and combining
        - simpler, and with this vocabulary the results are indistinguishable.
        """
        weights = self._config.field_weights
        strip = self._config.strip_sql_keywords
        counts: dict[str, float] = defaultdict(float)

        for field_name, text in (
            ("name", document.name),
            ("title", document.title),
            ("keywords", " ".join(document.keywords)),
            ("body", document.body),
        ):
            weight = weights.get(field_name, 1.0)
            # Never strip SQL keywords from short identifier fields: a metric
            # legitimately named `order_count` would lose half of itself.
            strip_here = strip and field_name == "body"
            for token in tokenize(text, strip_sql=strip_here):
                counts[token] += weight

        return dict(counts)

    def search(self, query: str, *, limit: int) -> list[tuple[CatalogueDocument, float]]:
        """Score every document that shares a term with the query.

        Returns ``(document, score)`` sorted by score descending, ties broken by
        ``doc_id`` so results are deterministic run to run - which matters
        because the evaluation numbers must be reproducible.
        """
        terms = tokenize(query, strip_sql=False)
        if not terms:
            return []

        k1 = self._config.k1
        b = self._config.b
        scores: dict[int, float] = defaultdict(float)

        for term in terms:
            postings = self._postings.get(term)
            if not postings:
                continue
            idf = self._idf[term]
            for posting in postings:
                length_norm = (
                    1 - b + b * (self._doc_lengths[posting.doc_index] / self._avg_length)
                    if self._avg_length
                    else 1.0
                )
                tf = posting.weighted_tf
                scores[posting.doc_index] += idf * (tf * (k1 + 1)) / (tf + k1 * length_norm)

        ranked = sorted(
            scores.items(),
            key=lambda item: (-item[1], self._documents[item[0]].doc_id),
        )
        return [(self._documents[i], score) for i, score in ranked[:limit]]

    def get(self, doc_id: str) -> CatalogueDocument | None:
        """Fetch by id. Used to honour ``always_include``."""
        index = self._by_id.get(doc_id)
        return self._documents[index] if index is not None else None

    @property
    def documents(self) -> tuple[CatalogueDocument, ...]:
        return self._documents

    def __len__(self) -> int:
        return len(self._documents)


def build_index(
    documents: tuple[CatalogueDocument, ...], config: IndexConfig | None = None
) -> BM25Index:
    """Build an index over ``documents``."""
    from commerce_intelligence.ai.config import get_retrieval_config

    return BM25Index(documents, config or get_retrieval_config().index)
