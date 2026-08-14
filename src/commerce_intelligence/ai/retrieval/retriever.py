"""Query the catalogue, enforce the relevance floor, assemble the context block.

The floor is the part that matters. Without it, a question the warehouse cannot
answer ("what is our customer churn rate") still produces a top hit - just a
weakly-scoring one - and handing that to a model is how ungrounded answers get
manufactured. Refusing in code is strictly more reliable than adding "refuse if
the context is irrelevant" to a prompt and hoping.

Context ordering is ascending by score, so the strongest document sits closest
to the question at the end of the prompt.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from functools import lru_cache

from commerce_intelligence.ai.config import RetrievalConfig, get_retrieval_config
from commerce_intelligence.ai.exceptions import NoRelevantContextError
from commerce_intelligence.ai.observability.events import record_retrieval
from commerce_intelligence.ai.retrieval.indexing import BM25Index, build_index
from commerce_intelligence.ai.retrieval.ingestion import CatalogueDocument, build_catalogue
from commerce_intelligence.ai.retrieval.query_expansion import expand


@dataclass(frozen=True, slots=True)
class ScoredDocument:
    document: CatalogueDocument
    score: float
    # True when the document was pinned by `always_include` rather than earned
    # its place. Kept distinct so retrieval metrics are not inflated by
    # documents that were going to be there regardless.
    pinned: bool = False


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """What retrieval hands to a workflow."""

    query: str
    documents: tuple[ScoredDocument, ...]
    context: str
    truncated: bool
    latency_ms: float

    @property
    def document_ids(self) -> list[str]:
        """Ordered ids. Logged, and returned to the caller as the answer's sources."""
        return [d.document.doc_id for d in self.documents]

    @property
    def allowed_relations(self) -> frozenset[str]:
        """Relations the retrieved documents authorise.

        This is what the SQL guardrail uses as its table allowlist. Deriving the
        allowlist from what was actually retrieved - rather than from the whole
        warehouse - means a question about sellers cannot produce SQL that reads
        the reviews table, even if the model decides it would like to. Retrieval
        is a permission boundary here, not only a relevance one.
        """
        return frozenset(rel for d in self.documents for rel in d.document.relations)

    @property
    def top_score(self) -> float:
        earned = [d.score for d in self.documents if not d.pinned]
        return max(earned) if earned else 0.0


class CatalogueRetriever:
    """Retrieval over the schema catalogue."""

    def __init__(self, index: BM25Index, config: RetrievalConfig | None = None) -> None:
        self._index = index
        self._config = config or get_retrieval_config()

    def retrieve(
        self, query: str, *, request_id: str = "-", top_k: int | None = None
    ) -> RetrievalResult:
        """Search, filter, assemble.

        Raises:
            NoRelevantContextError: nothing scored above the relevance floor.
        """
        started = time.perf_counter()
        policy = self._config.retrieval
        k = top_k if top_k is not None else policy.top_k

        # Business vocabulary -> schema vocabulary, additively. The original
        # query is kept for logging and for the result object; only the search
        # sees the expansion.
        expanded = expand(query)

        # Over-fetch, then filter. Filtering after the cut would let a strong
        # result be displaced by a weak one that happened to rank inside k.
        candidates = self._index.search(expanded, limit=k * 3)
        selected = self._apply_floor(candidates, k)
        pinned = self._pinned(exclude={d.document.doc_id for d in selected})

        if not selected:
            latency_ms = (time.perf_counter() - started) * 1000
            record_retrieval(
                request_id=request_id,
                query_len=len(query),
                candidates=len(candidates),
                returned=0,
                top_score=candidates[0][1] if candidates else 0.0,
                document_ids=[],
                latency_ms=latency_ms,
            )
            raise NoRelevantContextError(
                "No catalogue document scored above the relevance floor. "
                "The warehouse most likely does not model what the question asks about."
            )

        ordered = self._order(selected + pinned)
        context, truncated = self._assemble(ordered)
        latency_ms = (time.perf_counter() - started) * 1000

        record_retrieval(
            request_id=request_id,
            query_len=len(query),
            candidates=len(candidates),
            returned=len(ordered),
            top_score=max((d.score for d in ordered if not d.pinned), default=0.0),
            document_ids=[d.document.doc_id for d in ordered],
            latency_ms=latency_ms,
        )
        return RetrievalResult(
            query=query,
            documents=tuple(ordered),
            context=context,
            truncated=truncated,
            latency_ms=latency_ms,
        )

    def _apply_floor(
        self, candidates: list[tuple[CatalogueDocument, float]], k: int
    ) -> list[ScoredDocument]:
        """Keep hits that clear both the relative and absolute floors.

        Two floors because each catches what the other misses. The relative one
        drops the long tail below a strong top hit. The absolute one catches the
        case where *everything* is weak but similarly weak - which is exactly
        the shape of an out-of-scope question, and which a purely relative floor
        would wave through.
        """
        if not candidates:
            return []
        policy = self._config.retrieval
        best = candidates[0][1]
        threshold = max(best * policy.min_score_ratio, policy.min_absolute_score)
        return [
            ScoredDocument(document=doc, score=score)
            for doc, score in candidates[:k]
            if score >= threshold
        ]

    def _pinned(self, *, exclude: set[str]) -> list[ScoredDocument]:
        """Documents from ``always_include`` not already selected."""
        out: list[ScoredDocument] = []
        for doc_id in self._config.retrieval.always_include:
            if doc_id in exclude:
                continue
            document = self._index.get(doc_id)
            if document is None:
                # A configured id that does not exist is a config bug, but it
                # must not take down a request. The health check in the CLI
                # reports it loudly instead.
                continue
            out.append(ScoredDocument(document=document, score=0.0, pinned=True))
        return out

    def _order(self, documents: list[ScoredDocument]) -> list[ScoredDocument]:
        ascending = self._config.context.order == "ascending_score"
        return sorted(documents, key=lambda d: d.score, reverse=not ascending)

    def _assemble(self, documents: list[ScoredDocument]) -> tuple[str, bool]:
        """Render to a delimited context block, respecting the character budget.

        Truncation drops whole documents from the weak end, never mid-document:
        half a schema description is worse than none, because a model that sees
        five of a table's twelve columns will confidently use the five.
        """
        budget = self._config.context.max_context_chars
        blocks: list[str] = []
        used = 0
        truncated = False

        # Iterate strongest-first when deciding what fits, then restore the
        # configured order for output - so truncation drops the least useful
        # document, not the one that happens to be rendered last.
        for scored in sorted(documents, key=lambda d: (not d.pinned, -d.score)):
            rendered = (
                f'<document id="{scored.document.doc_id}" kind="{scored.document.kind}">\n'
                f"{scored.document.render()}\n"
                f"</document>"
            )
            if used + len(rendered) > budget and blocks:
                truncated = True
                continue
            blocks.append(rendered)
            used += len(rendered)

        ordered_ids = [d.document.doc_id for d in documents]
        blocks.sort(key=lambda block: ordered_ids.index(block.split('"')[1]))
        return "\n\n".join(blocks), truncated


@lru_cache(maxsize=1)
def get_retriever() -> CatalogueRetriever:
    """Process-wide retriever over the generated catalogue.

    Cached because the index is derived from files that do not change while the
    process runs. `get_retriever.cache_clear()` is available to the tests.
    """
    return CatalogueRetriever(build_index(build_catalogue()))
