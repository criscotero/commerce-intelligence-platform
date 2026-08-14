"""The recording functions the rest of the AI layer calls.

Keeping emission in one module means the field names in logs and the label names
in metrics cannot drift apart, and it gives a single place to check that no user
content is being recorded. Every function here takes already-assembled objects
and returns ``None``: recording must never be able to fail a request, so these
deliberately do no work that can raise.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from commerce_intelligence.ai.observability.metrics import get_metrics

if TYPE_CHECKING:
    # Import-time only. The provider boundary imports this module, and this
    # module describes what that boundary produces, so a runtime import here
    # would close a cycle: llm.client -> observability.events -> llm.models ->
    # (package init) llm.client. Nothing below needs the class at runtime - it
    # only reads attributes off an instance - so the annotation is enough.
    from commerce_intelligence.ai.llm.models import LLMResponse

logger = logging.getLogger("commerce_intelligence.ai")


def record_llm_call(response: LLMResponse, metadata: dict[str, str] | None = None) -> None:
    """Log and count one model call, successful or failed.

    Called from the provider boundary on both paths. Failed calls are recorded
    with their error category and their token usage, because a validation
    failure still burned tokens and a cost dashboard that omits them lies.
    """
    meta = metadata or {}
    outcome = meta.get("error_category", "ok")
    metrics = get_metrics()

    metrics.increment(
        "llm_requests_total",
        task=response.task,
        model=response.model,
        outcome=outcome,
        stubbed=str(response.stubbed).lower(),
    )
    metrics.increment(
        "llm_tokens_total", response.usage.input_tokens, model=response.model, kind="input"
    )
    metrics.increment(
        "llm_tokens_total", response.usage.output_tokens, model=response.model, kind="output"
    )
    metrics.increment(
        "llm_tokens_total",
        response.usage.cache_read_input_tokens,
        model=response.model,
        kind="cache_read",
    )
    if response.estimated_cost_usd is not None:
        metrics.increment("llm_cost_usd_total", response.estimated_cost_usd, model=response.model)
    if response.retry_count:
        metrics.increment(
            "llm_retries_total", response.retry_count, task=response.task, kind="schema_validation"
        )
    metrics.observe("llm_latency_ms", response.latency_ms, task=response.task, model=response.model)

    logger.info(
        "llm call",
        extra={
            "event": "llm_call",
            "request_id": response.request_id,
            "task": response.task,
            "model": response.model,
            "provider": response.provider,
            "prompt_id": response.prompt_id,
            "prompt_version": response.prompt_version,
            "outcome": outcome,
            "latency_ms": round(response.latency_ms, 1),
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "cache_read_tokens": response.usage.cache_read_input_tokens,
            "estimated_cost_usd": response.estimated_cost_usd,
            "retry_count": response.retry_count,
            "stop_reason": response.stop_reason,
            "stubbed": response.stubbed,
            **{k: v for k, v in meta.items() if k != "error_category"},
        },
    )


def record_retrieval(
    *,
    request_id: str,
    query_len: int,
    candidates: int,
    returned: int,
    top_score: float,
    document_ids: list[str],
    latency_ms: float,
) -> None:
    """Record one retrieval.

    ``document_ids`` is logged in full and on purpose: it is what makes a bad
    answer diagnosable after the fact. Without it, "the model hallucinated" and
    "retrieval handed the model the wrong table" are indistinguishable in a log,
    and they have completely different fixes. The query itself is logged only as
    a length - the redaction policy covers the content.
    """
    metrics = get_metrics()
    metrics.observe("retrieval_latency_ms", latency_ms)
    metrics.increment("retrieval_requests_total", outcome="ok" if returned else "empty")

    logger.info(
        "retrieval",
        extra={
            "event": "retrieval",
            "request_id": request_id,
            "query_len": query_len,
            "candidates": candidates,
            "returned": returned,
            "top_score": round(top_score, 4),
            "document_ids": document_ids,
            "latency_ms": round(latency_ms, 1),
        },
    )


def record_guardrail(*, request_id: str, decision: str, violations: list[str]) -> None:
    """Record a guardrail decision.

    Rejections are counted by violation kind rather than as one lump, because
    "the model keeps writing DML" and "the model keeps referencing a table that
    does not exist" call for different prompt fixes.
    """
    metrics = get_metrics()
    metrics.increment("guardrail_decisions_total", decision=decision)
    for violation in violations:
        metrics.increment("guardrail_rejections_total", kind=violation.split(":", 1)[0])

    level = logging.WARNING if decision == "rejected" else logging.INFO
    logger.log(
        level,
        "guardrail %s",
        decision,
        extra={
            "event": "guardrail",
            "request_id": request_id,
            "decision": decision,
            "violations": violations,
        },
    )


def record_workflow(
    *,
    request_id: str,
    workflow: str,
    outcome: str,
    latency_ms: float,
    degraded: bool = False,
    detail: dict[str, str | int | float | bool | None] | None = None,
) -> None:
    """Record the outcome of one whole workflow run.

    ``degraded`` is tracked separately from ``outcome`` because a degraded
    success is still a success to the caller and still an incident to an
    operator. Collapsing the two hides exactly the signal that says the model
    provider is having a bad afternoon.
    """
    metrics = get_metrics()
    metrics.increment("workflow_runs_total", workflow=workflow, outcome=outcome)
    if degraded:
        metrics.increment("workflow_degraded_total", workflow=workflow)
    metrics.observe("workflow_latency_ms", latency_ms, workflow=workflow)

    logger.info(
        "workflow %s",
        outcome,
        extra={
            "event": "workflow",
            "request_id": request_id,
            "workflow": workflow,
            "outcome": outcome,
            "degraded": degraded,
            "latency_ms": round(latency_ms, 1),
            **(detail or {}),
        },
    )
