"""HTTP surface for the AI layer.

Mounted alongside the existing read-only endpoints rather than replacing them,
and the split is the point. `/queries/{name}` runs SQL a human wrote and
reviewed; `/ai/ask` runs SQL a model wrote and a validator approved. Those carry
different guarantees, so they stay different endpoints and the AI responses
carry provenance the deterministic ones do not need.

Every response includes ``request_id``, ``sources`` and ``degraded``, because a
caller integrating with this needs to know which answer they got and what it was
grounded on.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from commerce_intelligence.ai.config import get_ai_settings, get_app_config
from commerce_intelligence.ai.observability.metrics import get_metrics
from commerce_intelligence.ai.retrieval.retriever import get_retriever
from commerce_intelligence.ai.security.policies import describe_boundaries
from commerce_intelligence.ai.workflows.ask import AskResult, AskWorkflow
from commerce_intelligence.ai.workflows.triage import TriageWorkflow
from commerce_intelligence.api.dependencies import get_ask_workflow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai", tags=["ai"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class AskRequest(BaseModel):
    """A natural-language analytical question."""

    question: str = Field(
        description="An analytical question about the warehouse.",
        examples=["which 10 sellers have the highest GMV?"],
    )
    row_limit: int | None = Field(
        default=None,
        description="Rows to return. Clamped to the configured maximum.",
    )


class AskResponse(BaseModel):
    """The answer, the evidence, and how it was produced."""

    request_id: str
    status: str = Field(description="answered | refused | degraded | failed")
    question: str

    answer: str = Field(description="Empty when refused, or when verification suppressed it.")
    sql: str = Field(description="The validated statement that was executed. Empty on refusal.")
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool

    sources: list[str] = Field(description="Catalogue document ids the answer was grounded on.")
    metrics_cited: list[str]
    assumptions: list[str] = Field(description="Interpretation choices on an ambiguous question.")
    caveats: list[str]

    refusal_reason: str | None
    guardrail_violations: list[str]
    degraded: bool = Field(
        description="True when a fallback produced this. The answer is real but reduced."
    )
    repaired: bool = Field(
        description="True when the first generated query was rejected and retried."
    )

    latency_ms: float
    estimated_cost_usd: float | None

    @classmethod
    def from_result(cls, result: AskResult) -> AskResponse:
        return cls(
            request_id=result.request_id,
            status=result.status,
            question=result.question,
            answer=result.answer,
            sql=result.sql,
            rows=result.rows,
            row_count=result.row_count,
            truncated=result.truncated,
            sources=result.sources,
            metrics_cited=result.metrics_cited,
            assumptions=result.assumptions,
            caveats=result.caveats,
            refusal_reason=result.refusal_reason,
            guardrail_violations=result.guardrail_violations,
            degraded=result.degraded,
            repaired=result.repaired,
            latency_ms=round(result.latency_ms, 1),
            estimated_cost_usd=result.estimated_cost_usd,
        )


class TriageRequest(BaseModel):
    """One review to triage."""

    review_id: str = "adhoc"
    text: str
    review_score: int | None = Field(default=None, ge=1, le=5)
    is_late: bool | None = None
    delivery_delay_days: float | None = None


class TriageResponse(BaseModel):
    review_id: str
    escalated: bool = Field(description="False means no model was called and nothing was billed.")
    escalation_reason: str
    tagger_theme: str
    aspects: list[dict[str, Any]]
    overall_sentiment: str | None
    contradicts_operational_facts: bool
    unresolved: str | None
    dropped_ungrounded: list[str] = Field(
        description="Evidence spans not found verbatim in the source, and therefore discarded."
    )
    degraded: bool
    latency_ms: float
    estimated_cost_usd: float | None


class RetrievalResponse(BaseModel):
    """Retrieval output on its own, without a model call.

    Exposed because retrieval is the layer that most often explains a
    surprising answer, and being able to inspect it without spending a token is
    what makes the system debuggable in production.
    """

    query: str
    documents: list[dict[str, Any]]
    allowed_relations: list[str]
    context_chars: int
    truncated: bool
    latency_ms: float


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

AskWorkflowDep = Annotated[AskWorkflow, Depends(get_ask_workflow)]


@router.post("/ask", response_model=AskResponse)
async def ask(payload: AskRequest, workflow: AskWorkflowDep) -> AskResponse:
    """Answer a natural-language question against the warehouse.

    Returns 200 for every expected outcome, including refusals. A refusal is a
    correct answer to a question the data cannot support, not a client error -
    mapping it to a 4xx would tell an integrator to fix their request when
    there is nothing to fix.

    503 is reserved for the two cases where the *system* cannot serve: the
    warehouse has not been built, or the request exceeded its time budget.
    """
    result = await workflow.run(payload.question, row_limit=payload.row_limit)
    if result.status == "failed" and "budget" in (result.refusal_reason or ""):
        raise HTTPException(status_code=504, detail=result.refusal_reason)
    return AskResponse.from_result(result)


@router.post("/triage", response_model=TriageResponse)
async def triage(payload: TriageRequest) -> TriageResponse:
    """Triage one review comment.

    Note the `escalated` field: when it is False, no model was called and
    nothing was billed - the deterministic tagger answered. That is the common
    case, at 93.2% of the real corpus.
    """
    workflow = TriageWorkflow()
    result = await workflow.run_one(
        review_id=payload.review_id,
        text=payload.text,
        review_score=payload.review_score,
        is_late=payload.is_late,
        delivery_delay_days=payload.delivery_delay_days,
    )
    return TriageResponse(
        review_id=result.review_id,
        escalated=result.escalated,
        escalation_reason=result.decision.reason,
        tagger_theme=result.tagger_theme,
        aspects=[
            {
                "theme": a.theme.value,
                "sentiment": a.sentiment.value,
                "evidence_pt": a.evidence_pt,
                "confidence": a.confidence,
            }
            for a in result.aspects
        ],
        overall_sentiment=result.overall_sentiment,
        contradicts_operational_facts=result.contradicts_operational_facts,
        unresolved=result.unresolved,
        dropped_ungrounded=list(result.dropped_ungrounded),
        degraded=result.degraded,
        latency_ms=round(result.latency_ms, 1),
        estimated_cost_usd=result.estimated_cost_usd,
    )


@router.get("/retrieve", response_model=RetrievalResponse)
def retrieve(
    q: Annotated[str, Query(description="Question to retrieve context for.")],
    top_k: Annotated[int | None, Query(ge=1, le=20)] = None,
) -> RetrievalResponse:
    """Inspect retrieval without calling a model. Free, and the first debugging step."""
    from commerce_intelligence.ai.exceptions import NoRelevantContextError

    try:
        result = get_retriever().retrieve(q, top_k=top_k)
    except NoRelevantContextError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return RetrievalResponse(
        query=result.query,
        documents=[
            {
                "doc_id": d.document.doc_id,
                "kind": d.document.kind,
                "title": d.document.title,
                "score": round(d.score, 4),
                "pinned": d.pinned,
            }
            for d in sorted(result.documents, key=lambda d: -d.score)
        ],
        allowed_relations=sorted(result.allowed_relations),
        context_chars=len(result.context),
        truncated=result.truncated,
        latency_ms=round(result.latency_ms, 2),
    )


@router.get("/metrics")
def ai_metrics() -> dict[str, Any]:
    """Counters and latency percentiles for the AI layer.

    In-process and reset on restart. Enough to answer "is this getting slower,
    more expensive, or more error-prone" without adding a metrics backend the
    workload does not justify (ADR-0017).
    """
    return get_metrics().snapshot()


@router.get("/boundaries")
def boundaries() -> dict[str, Any]:
    """The security invariants and where each is enforced.

    Served from the same objects `docs/security.md` renders, so the documented
    list and the enforced list cannot drift.
    """
    return {
        "boundaries": [
            {"name": b.name, "statement": b.statement, "enforced_in": b.enforced_in}
            for b in describe_boundaries()
        ]
    }


@router.get("/config")
def ai_config() -> dict[str, Any]:
    """Effective AI configuration. Never includes the API key."""
    from commerce_intelligence.ai.config import get_model_registry, get_retrieval_config
    from commerce_intelligence.ai.prompts import load_all

    registry = get_model_registry()
    app_config = get_app_config()
    return {
        "provider_configured": get_ai_settings().has_credentials,
        "models": {
            task: {
                "model": registry.resolve(task).model,
                "effort": registry.resolve(task).effort,
                "reason": registry.resolve(task).reason,
            }
            for task in sorted(registry.tasks)
        },
        "prompts": {name: t.version for name, t in sorted(load_all().items())},
        "retrieval": {
            "top_k": get_retrieval_config().retrieval.top_k,
            "corpus_size": len(get_retriever()._index),
        },
        "policy": {
            "max_repair_attempts": app_config.ask.max_repair_attempts,
            "max_row_limit": app_config.ask.max_row_limit,
            "escalate_confidences": app_config.triage.escalate_confidences,
            "fallback_mode": app_config.fallback.mode,
        },
    }
