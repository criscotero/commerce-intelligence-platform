"""The ask workflow: an analytical question in, a grounded answer out.

    validate question          deterministic, no tokens spent on bad input
      -> retrieve catalogue    BM25; refuses here if nothing is relevant
      -> author SQL            model call 1
      -> validate SQL          AST policy; may trigger one repair (model call 2)
      -> execute               read-only, bounded, against the real warehouse
      -> synthesise answer     model call 3
      -> verify answer         figures checked against the executed rows

Three model calls at most, and the count does not depend on the question. Every
branch between them is an `if` in this file.

The property that makes the output trustworthy is worth stating plainly: the
numbers in the response are not generated. They are executed. The model chooses
*which* query to run, and a deterministic validator decides whether that choice
is permitted; the figures themselves come from the warehouse, and the final
check confirms the prose only cites figures that appeared in the result set.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace
from typing import Any

import pandas as pd

from commerce_intelligence.ai.config import AppConfig, get_app_config
from commerce_intelligence.ai.exceptions import (
    NoRelevantContextError,
    OutputValidationError,
    ProviderError,
    SQLPolicyError,
)
from commerce_intelligence.ai.guardrails.answer_policy import AnswerVerdict, verify_answer
from commerce_intelligence.ai.guardrails.sql_policy import SqlVerdict, validate_sql
from commerce_intelligence.ai.llm.client import LLMClient, build_client
from commerce_intelligence.ai.llm.models import new_request_id
from commerce_intelligence.ai.llm.schemas import GroundedAnswer, SqlPlan
from commerce_intelligence.ai.observability.events import record_guardrail, record_workflow
from commerce_intelligence.ai.observability.logging import request_id_var
from commerce_intelligence.ai.prompts import load
from commerce_intelligence.ai.retrieval.retriever import CatalogueRetriever, get_retriever
from commerce_intelligence.ai.security.validation import validate_question
from commerce_intelligence.data.warehouse import Warehouse
from commerce_intelligence.services.analytics_queries import available_queries
from commerce_intelligence.services.metrics import get_metric_registry

logger = logging.getLogger(__name__)

WORKFLOW = "ask"


@dataclass(frozen=True, slots=True)
class AskResult:
    """Everything one question produced, successful or not.

    Deliberately a single type covering all outcomes rather than a union. The
    API renders the same envelope either way, and a refusal carrying its
    retrieved sources and its token cost is far more useful than an exception
    that discards both.
    """

    request_id: str
    question: str
    status: str  # "answered" | "refused" | "degraded" | "failed"

    answer: str = ""
    sql: str = ""
    rows: list[dict[str, Any]] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False

    sources: list[str] = field(default_factory=list)
    metrics_cited: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    refusal_reason: str | None = None
    guardrail_violations: list[str] = field(default_factory=list)
    repaired: bool = False
    degraded: bool = False

    latency_ms: float = 0.0
    estimated_cost_usd: float | None = None
    stubbed: bool = False

    @property
    def answered(self) -> bool:
        return self.status == "answered"


class AskWorkflow:
    """Orchestrates the pipeline. Holds no per-request state."""

    def __init__(
        self,
        warehouse: Warehouse,
        *,
        client: LLMClient | None = None,
        retriever: CatalogueRetriever | None = None,
        config: AppConfig | None = None,
    ) -> None:
        self._warehouse = warehouse
        self._client = client or build_client()
        self._retriever = retriever or get_retriever()
        self._config = config or get_app_config()

    async def run(self, question: str, *, row_limit: int | None = None) -> AskResult:
        """Answer one question.

        Never raises for an expected failure - an unanswerable question, a
        rejected query and an unavailable provider all come back as an
        :class:`AskResult` with a status. Only a programming error propagates.
        """
        policy = self._config.ask
        request_id = new_request_id()
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        limit = min(row_limit or policy.default_row_limit, policy.max_row_limit)

        try:
            return await asyncio.wait_for(
                self._run(question, request_id, limit, started),
                timeout=policy.total_timeout_seconds,
            )
        except TimeoutError:
            return self._finish(
                AskResult(
                    request_id=request_id,
                    question=question,
                    status="failed",
                    refusal_reason=(
                        f"The request exceeded its {policy.total_timeout_seconds:.0f}s budget."
                    ),
                ),
                started,
            )
        finally:
            request_id_var.reset(token)

    async def _run(self, question: str, request_id: str, limit: int, started: float) -> AskResult:
        # --- 0. validate input -------------------------------------------
        # Before retrieval and before any token: a malformed question should
        # cost nothing.
        from commerce_intelligence.ai.exceptions import UnsafeInputError

        try:
            cleaned = validate_question(question)
        except UnsafeInputError as exc:
            return self._finish(
                AskResult(
                    request_id=request_id,
                    question=question,
                    status="refused",
                    refusal_reason=str(exc),
                ),
                started,
            )

        # --- 1. retrieve --------------------------------------------------
        try:
            retrieval = self._retriever.retrieve(cleaned, request_id=request_id)
        except NoRelevantContextError as exc:
            # The most important refusal in the system. The warehouse does not
            # model what was asked about, and the correct response is to say so
            # rather than to let a model improvise a query over whatever
            # happened to rank highest.
            return self._finish(
                AskResult(
                    request_id=request_id,
                    question=cleaned,
                    status="refused",
                    refusal_reason=str(exc),
                ),
                started,
            )

        # --- 2. author, validate, maybe repair -----------------------------
        try:
            plan, verdict, repaired, cost = await self._author(
                cleaned, retrieval, request_id, limit
            )
        except SQLPolicyError as exc:
            record_guardrail(request_id=request_id, decision="rejected", violations=exc.violations)
            return self._finish(
                AskResult(
                    request_id=request_id,
                    question=cleaned,
                    status="refused",
                    sources=retrieval.document_ids,
                    guardrail_violations=exc.violations,
                    refusal_reason=(
                        "The generated query could not be made to satisfy the execution "
                        "policy. No SQL was run."
                    ),
                ),
                started,
            )
        except (ProviderError, OutputValidationError) as exc:
            return self._finish(
                self._degrade(request_id, cleaned, retrieval.document_ids, exc), started
            )

        if plan.is_refusal:
            # The model declined. Distinct from a guardrail rejection: the model
            # judged the question unanswerable from the catalogue, which is a
            # legitimate outcome the prompt explicitly asks for.
            return self._finish(
                AskResult(
                    request_id=request_id,
                    question=cleaned,
                    status="refused",
                    sources=retrieval.document_ids,
                    assumptions=list(plan.assumptions),
                    refusal_reason=plan.refusal,
                    estimated_cost_usd=cost,
                ),
                started,
            )

        record_guardrail(
            request_id=request_id, decision="allowed", violations=list(verdict.warnings)
        )

        # --- 3. execute ----------------------------------------------------
        try:
            frame = await self._execute(verdict.normalized_sql)
        except Exception as exc:
            # A statement that passes the policy can still fail in the database:
            # a type mismatch, an ambiguous column, a cross join that times out.
            # Reported as a failure with the SQL attached rather than retried,
            # because the repair loop is for policy violations and widening it
            # to cover execution errors is how a bounded workflow becomes an
            # unbounded one.
            logger.warning(
                "generated SQL failed to execute",
                extra={"request_id": request_id, "error": str(exc)[:500]},
            )
            return self._finish(
                AskResult(
                    request_id=request_id,
                    question=cleaned,
                    status="failed",
                    sql=verdict.normalized_sql,
                    sources=retrieval.document_ids,
                    repaired=repaired,
                    estimated_cost_usd=cost,
                    refusal_reason=f"The query was valid but failed to execute: {exc}",
                ),
                started,
            )

        rows = _frame_to_records(frame)

        # --- 4. synthesise and verify --------------------------------------
        try:
            answer, answer_cost = await self._synthesise(
                cleaned, verdict.normalized_sql, rows, plan, request_id
            )
        except (ProviderError, OutputValidationError):
            # The numbers are already correct and already in hand. Returning
            # them without prose is a materially better outcome than failing the
            # request, so this degrades rather than errors.
            return self._finish(
                AskResult(
                    request_id=request_id,
                    question=cleaned,
                    status="degraded",
                    answer="",
                    sql=verdict.normalized_sql,
                    rows=rows,
                    row_count=len(rows),
                    truncated=len(rows) >= limit,
                    sources=retrieval.document_ids,
                    metrics_cited=list(plan.metrics_cited),
                    assumptions=list(plan.assumptions),
                    repaired=repaired,
                    degraded=True,
                    estimated_cost_usd=cost,
                    refusal_reason=(
                        "The result set is correct but could not be summarised; the model "
                        "provider was unavailable. Rows are returned unnarrated."
                    ),
                ),
                started,
            )

        verified = verify_answer(answer.answer, rows, claimed_causal=answer.is_causal_claim)
        text, caveats, status = self._apply_answer_policy(answer, verified, request_id)

        return self._finish(
            AskResult(
                request_id=request_id,
                question=cleaned,
                status=status,
                answer=text,
                sql=verdict.normalized_sql,
                rows=rows,
                row_count=len(rows),
                truncated=len(rows) >= limit,
                sources=retrieval.document_ids,
                metrics_cited=list(plan.metrics_cited),
                assumptions=list(plan.assumptions),
                caveats=caveats,
                repaired=repaired,
                degraded=status != "answered",
                estimated_cost_usd=(cost or 0) + (answer_cost or 0) or None,
            ),
            started,
        )

    # ------------------------------------------------------------------
    # Steps
    # ------------------------------------------------------------------

    async def _author(
        self,
        question: str,
        retrieval: Any,
        request_id: str,
        limit: int,
    ) -> tuple[SqlPlan, SqlVerdict, bool, float | None]:
        """Author SQL, validate it, and repair once if the policy rejects it."""
        template = load("ask/sql_authoring.v1")
        request = template.build_request(
            request_id=request_id,
            metadata={"workflow": WORKFLOW, "step": "author"},
            catalogue=retrieval.context,
            question=question,
            row_limit=str(limit),
        )
        response = await self._client.generate(request)
        plan = response.parsed_as(SqlPlan)
        cost = response.estimated_cost_usd

        if plan.is_refusal:
            return plan, SqlVerdict(allowed=False), False, cost

        verdict = validate_sql(
            plan.sql,
            allowed_relations=retrieval.allowed_relations,
            declared_tables=list(plan.tables_used),
            row_limit=limit,
        )
        if verdict.allowed:
            return plan, verdict, False, cost

        record_guardrail(
            request_id=request_id, decision="rejected", violations=list(verdict.violations)
        )
        if self._config.ask.max_repair_attempts < 1:
            verdict.raise_if_rejected()

        # One repair. The violations go back verbatim - a summarised complaint
        # produces a summarised fix.
        repair = load("ask/sql_repair.v1")
        repair_request = repair.build_request(
            request_id=request_id,
            metadata={"workflow": WORKFLOW, "step": "repair"},
            catalogue=retrieval.context,
            question=question,
            rejected_sql=plan.sql,
            violations="\n".join(f"- {v}" for v in verdict.violations),
            row_limit=str(limit),
        )
        repair_response = await self._client.generate(repair_request)
        repaired_plan = repair_response.parsed_as(SqlPlan)
        cost = (cost or 0) + (repair_response.estimated_cost_usd or 0) or None

        if repaired_plan.is_refusal:
            return repaired_plan, SqlVerdict(allowed=False), True, cost

        second = validate_sql(
            repaired_plan.sql,
            allowed_relations=retrieval.allowed_relations,
            declared_tables=list(repaired_plan.tables_used),
            row_limit=limit,
        )
        # No third attempt. If a specific, structured complaint did not produce
        # a compliant query, another round of the same will not either.
        second.raise_if_rejected()
        return repaired_plan, second, True, cost

    async def _execute(self, sql: str) -> pd.DataFrame:
        """Run validated SQL off the event loop, bounded by wall clock.

        The warehouse drivers are synchronous, so this hands the call to a
        thread and bounds it with `asyncio.wait_for`. That bounds *the request*,
        not the query: on a timeout the coroutine is cancelled and the
        connection abandoned, but DuckDB keeps executing in its thread until it
        finishes. The honest characterisation is that this protects the API's
        responsiveness, not the database's resources; a server-side statement
        timeout is the real fix and is a PostgreSQL-only option today.
        """
        return await asyncio.wait_for(
            asyncio.to_thread(self._warehouse.fetch_df, sql),
            timeout=self._config.ask.sql_timeout_seconds,
        )

    async def _synthesise(
        self,
        question: str,
        sql: str,
        rows: list[dict[str, Any]],
        plan: SqlPlan,
        request_id: str,
    ) -> tuple[GroundedAnswer, float | None]:
        """Narrate the result set, carrying the metric contracts' own caveats."""
        template = load("ask/answer_synthesis.v1")
        request = template.build_request(
            request_id=request_id,
            metadata={"workflow": WORKFLOW, "step": "synthesise"},
            question=question,
            sql=sql,
            result_table=_render_table(rows),
            metric_notes=_metric_notes(list(plan.metrics_cited)),
            row_count=str(len(rows)),
        )
        response = await self._client.generate(request)
        return response.parsed_as(GroundedAnswer), response.estimated_cost_usd

    def _apply_answer_policy(
        self, answer: GroundedAnswer, verified: AnswerVerdict, request_id: str
    ) -> tuple[str, list[str], str]:
        """Decide what to do about an answer that failed verification.

        Suppressed rather than shown-with-a-warning. A caveat under a number is
        read as a footnote; the number is what gets copied into a slide. If we
        cannot verify the figure, the honest move is to withhold the prose and
        return the rows, which are correct.
        """
        caveats = list(answer.caveats)
        if verified.grounded:
            return answer.answer, caveats, "answered"

        record_guardrail(
            request_id=request_id, decision="rejected", violations=list(verified.violations)
        )
        logger.warning(
            "generated answer failed verification",
            extra={
                "request_id": request_id,
                "unverifiable_figures": list(verified.unverifiable_figures),
                "causal_language": list(verified.causal_language),
            },
        )
        detail = (
            "cites figures that do not appear in the result set"
            if verified.unverifiable_figures
            else "asserts causation, which this observational dataset cannot support"
        )
        return (
            "",
            [*caveats, f"The generated summary was withheld because it {detail}."],
            "degraded",
        )

    def _degrade(
        self, request_id: str, question: str, sources: list[str], exc: Exception
    ) -> AskResult:
        """Provider failure before any SQL existed.

        Falls back to the reviewed named queries rather than to nothing. It is a
        worse answer - a list of questions the platform can already answer - but
        it is a real one, and the caller is told the response is degraded.
        """
        if self._config.fallback.mode != "deterministic":
            return AskResult(
                request_id=request_id,
                question=question,
                status="failed",
                sources=sources,
                refusal_reason=str(exc),
            )
        catalogue = ", ".join(sorted(available_queries()))
        return AskResult(
            request_id=request_id,
            question=question,
            status="degraded",
            degraded=True,
            sources=sources,
            refusal_reason=(
                f"The model provider is unavailable ({type(exc).__name__}), so this "
                f"question could not be translated into SQL. The pre-reviewed queries "
                f"remain available and need no model: {catalogue}."
            ),
        )

    def _finish(self, result: AskResult, started: float) -> AskResult:
        """Stamp the latency, emit the workflow event, return.

        Every exit path in :meth:`_run` goes through here, which is what
        guarantees that a refusal and a failure are recorded as reliably as a
        success. Workflows that only instrument the happy path produce
        dashboards where the error rate is always zero.
        """
        latency_ms = (time.perf_counter() - started) * 1000
        record_workflow(
            request_id=result.request_id,
            workflow=WORKFLOW,
            outcome=result.status,
            latency_ms=latency_ms,
            degraded=result.degraded,
            detail={
                "row_count": result.row_count,
                "repaired": result.repaired,
                "source_count": len(result.sources),
            },
        )
        return replace(result, latency_ms=latency_ms)


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


def _frame_to_records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Dataframe to JSON-safe records, NaN -> None.

    Mirrors the existing API's conversion so the two response surfaces agree on
    how a null renders.
    """
    if frame.empty:
        return []
    cleaned = frame.astype(object).where(frame.notna(), None)
    return [{str(k): v for k, v in row.items()} for row in cleaned.to_dict(orient="records")]


def _render_table(rows: list[dict[str, Any]], *, max_rows: int = 30) -> str:
    """Render rows as a compact markdown table for the synthesis prompt.

    Capped: the model needs enough rows to describe the shape, not all of them,
    and a 500-row table is mostly a way to spend input tokens. The cap is stated
    in the rendered text so the model does not describe the visible rows as if
    they were the whole result.
    """
    if not rows:
        return "(no rows)"
    columns = list(rows[0])
    lines = [
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    for row in rows[:max_rows]:
        lines.append("| " + " | ".join(_cell(row.get(c)) for c in columns) + " |")
    if len(rows) > max_rows:
        lines.append(f"\n({len(rows) - max_rows} further rows not shown)")
    return "\n".join(lines)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value).replace("|", "\\|")


def _metric_notes(metric_names: list[str]) -> str:
    """Edge cases and limitations for the metrics a query claims to compute.

    This is where the platform's existing rigour reaches the generated answer:
    the caveats were written by whoever defined the metric, they live in
    `configs/metrics.yml`, and the same text is already published in the metric
    catalogue and the API. The model reproduces them; it does not invent them.
    """
    registry = get_metric_registry()
    blocks: list[str] = []
    for name in metric_names:
        try:
            metric = registry[name]
        except KeyError:
            # A cited metric that does not exist is itself worth telling the
            # model about - it means its own citation was wrong.
            blocks.append(f"- {name}: not a defined metric contract.")
            continue
        notes = [*metric.edge_cases, *metric.limitations]
        if notes:
            blocks.append(
                f"{metric.name} ({metric.label}):\n" + "\n".join(f"  - {n}" for n in notes)
            )
    return "\n\n".join(blocks) if blocks else "(no metric-specific caveats)"
