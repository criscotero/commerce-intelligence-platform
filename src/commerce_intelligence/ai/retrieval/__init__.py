"""Retrieval over the warehouse's own schema catalogue.

    ingestion.py  generates the corpus from sql/ and configs/metrics.yml
    indexing.py   BM25 with field boosting
    retriever.py  query, relevance floor, context assembly

There is no chunking module, and that is deliberate rather than an omission.
Chunking exists to cut documents that are too big to retrieve usefully; here the
documents *are* the natural units - one SQL model, one metric contract, one
example query - and each is a few hundred words with a self-contained meaning.
Splitting `mart_order_experience` in half would separate its grain statement
from its column list, which is precisely the pairing that prevents the fan-out
defect. The right chunk size for this corpus is "one document", so nothing
chunks it.

There is also no embeddings module and no vector store. ADR-0011 records why,
and `docs/evaluation.md` publishes the retrieval metrics that justify it.
"""

from __future__ import annotations

from commerce_intelligence.ai.retrieval.indexing import BM25Index, build_index
from commerce_intelligence.ai.retrieval.ingestion import CatalogueDocument, build_catalogue
from commerce_intelligence.ai.retrieval.retriever import (
    CatalogueRetriever,
    RetrievalResult,
    get_retriever,
)

__all__ = [
    "BM25Index",
    "CatalogueDocument",
    "CatalogueRetriever",
    "RetrievalResult",
    "build_catalogue",
    "build_index",
    "get_retriever",
]
