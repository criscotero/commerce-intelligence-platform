"""Read-only HTTP interface over the built warehouse.

Two surfaces, mounted together and deliberately kept distinct:

**The deterministic surface** (this module). It does not accept SQL: it exposes
the metric contracts, the named analytical queries and the seller scorecard, all
defined in reviewed files in this repository. The query surface is finite, every
published number is tied to a metric contract, and SQL injection is impossible by
construction - there is no path from a request parameter into a query body.

**The AI surface** (``ai_routes``, mounted under ``/ai``). It accepts a natural-
language question and executes SQL a model wrote. That is a materially different
guarantee, which is why it is a different prefix rather than an extra parameter
on these endpoints: an integrator should never be unsure which one they called.
The generated statement is validated against an AST policy before execution and
the response carries its sources, its cost and whether it was degraded.

Both surfaces read the same warehouse through the same dependency, and neither
can write to it.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, Field

from commerce_intelligence import __version__
from commerce_intelligence.ai.config import get_ai_settings
from commerce_intelligence.ai.llm.models import new_request_id
from commerce_intelligence.ai.observability.logging import configure_logging, request_id_var
from commerce_intelligence.ai.retrieval.retriever import get_retriever
from commerce_intelligence.api.ai_routes import router as ai_router
from commerce_intelligence.api.dependencies import WarehouseDep
from commerce_intelligence.config.settings import Settings, get_settings
from commerce_intelligence.data.warehouse import Warehouse
from commerce_intelligence.services.analytics_queries import available_queries, run_query
from commerce_intelligence.services.metrics import (
    KpiSummary,
    MetricContract,
    core_kpis,
    get_metric_registry,
)

logger = logging.getLogger(__name__)

MAX_ROWS = 500


@asynccontextmanager
async def lifespan(app: FastAPI) -> Any:  # noqa: ARG001 - signature fixed by FastAPI
    """Startup logging and a warm catalogue.

    The retrieval index is built here rather than on the first ``/ai`` request.
    It parses 25 SQL files, and paying that on a user-facing request makes the
    first question of every deploy an outlier - and makes a broken corpus a
    runtime 500 instead of a startup failure.
    """
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info(
        "starting",
        extra={
            "event": "startup",
            "backend": settings.warehouse_backend.value,
            "version": __version__,
            "ai_provider_configured": get_ai_settings().has_credentials,
        },
    )
    try:
        corpus = len(get_retriever()._index)
        logger.info("catalogue ready", extra={"event": "startup", "documents": corpus})
    except Exception:
        # The deterministic endpoints do not need the catalogue. A corpus that
        # cannot be built should degrade the AI surface, not refuse to serve
        # metrics that have nothing to do with it.
        logger.exception("retrieval catalogue could not be built; /ai will fail")
    yield


app = FastAPI(
    title="Commerce Intelligence Platform",
    version=__version__,
    summary="Operational and customer-experience intelligence over the Olist Brazilian dataset.",
    description=(
        "Read-only access to the metric catalogue, the core KPIs and the reviewed "
        "analytical queries. All monetary figures are GMV or customer payment "
        "value, never recognised revenue (ADR-0004).\n\n"
        "The `/ai` endpoints answer natural-language questions by generating SQL, "
        "validating it against an execution policy, and executing it read-only. "
        "Those responses carry their retrieved sources and estimated cost."
    ),
    lifespan=lifespan,
)

app.include_router(ai_router)


@app.middleware("http")
async def bind_request_id(request: Request, call_next: Any) -> Any:
    """Bind a request id for the whole request, and echo it on the way out.

    Every log line emitted underneath this - retrieval, model calls, guardrail
    decisions - is stamped with it, which is what makes one user question
    reconstructable from a log aggregator. An inbound ``X-Request-ID`` is
    honoured so a correlation id survives a proxy in front of this service.
    """
    request_id = request.headers.get("X-Request-ID") or new_request_id()
    token = request_id_var.set(request_id)
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = request_id
    return response


class HealthResponse(BaseModel):
    status: str
    version: str
    backend: str
    warehouse_ready: bool = Field(
        description="True when the mart layer has been built and is queryable."
    )


class QueryDescriptor(BaseModel):
    name: str
    question: str


class QueryResponse(BaseModel):
    name: str
    question: str
    row_count: int
    rows: list[dict[str, Any]]
    caveat: str = Field(
        default=(
            "Descriptive result over observational data. Associations are not causal "
            "claims; GMV at risk is exposure, not lost revenue."
        )
    )


@app.get("/health", response_model=HealthResponse, tags=["meta"])
def health(
    warehouse: WarehouseDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> HealthResponse:
    """Liveness plus a check that the warehouse has actually been built."""
    try:
        ready = warehouse.table_exists("marts", "mart_order_experience")
    except Exception:
        ready = False
    return HealthResponse(
        status="ok",
        version=__version__,
        backend=settings.warehouse_backend.value,
        warehouse_ready=ready,
    )


@app.get("/metrics/catalog", response_model=list[MetricContract], tags=["metrics"])
def metric_catalog() -> list[MetricContract]:
    """The metric contracts: definition, grain, source model, edge cases, limits."""
    return get_metric_registry().metrics


@app.get("/metrics/summary", response_model=KpiSummary, tags=["metrics"])
def metric_summary(
    warehouse: WarehouseDep,
    valid_orders_only: Annotated[
        bool, Query(description="Exclude canceled and unavailable orders.")
    ] = True,
) -> KpiSummary:
    """Platform-level values for the core metric contracts."""
    _require_warehouse(warehouse)
    return core_kpis(warehouse, valid_orders_only=valid_orders_only)


@app.get("/queries", response_model=list[QueryDescriptor], tags=["analytics"])
def list_queries() -> list[QueryDescriptor]:
    """The reviewed analytical queries and the business questions they answer."""
    return [
        QueryDescriptor(name=name, question=query.question)
        for name, query in available_queries().items()
    ]


@app.get("/queries/{name}", response_model=QueryResponse, tags=["analytics"])
def execute_query(
    name: str,
    warehouse: WarehouseDep,
    limit: Annotated[int, Query(ge=1, le=MAX_ROWS)] = 50,
) -> QueryResponse:
    """Run one of the named analytical queries.

    ``name`` is resolved against the fixed set of files in ``sql/analytics/``;
    an unknown name is a 404, never an attempt to execute the string.
    """
    _require_warehouse(warehouse)
    queries = available_queries()
    if name not in queries:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown query {name!r}. Available: {sorted(queries)}",
        )
    frame = run_query(warehouse, name, limit=limit)
    return QueryResponse(
        name=name,
        question=queries[name].question,
        row_count=len(frame),
        rows=frame.astype(object).where(frame.notna(), None).to_dict(orient="records"),
    )


@app.get("/sellers/{seller_id}", tags=["analytics"])
def seller_scorecard(seller_id: str, warehouse: WarehouseDep) -> dict[str, Any]:
    """Operational scorecard for one seller.

    The identifier is bound as a parameter-free lookup against the already-built
    scorecard mart via a filtered fetch, so no request value is concatenated
    into SQL.
    """
    _require_warehouse(warehouse)
    frame = warehouse.fetch_df("SELECT * FROM marts.mart_seller_scorecard")
    match = frame[frame["seller_id"] == seller_id]
    if match.empty:
        raise HTTPException(status_code=404, detail=f"No seller {seller_id!r} in the scorecard")
    row = match.astype(object).where(match.notna(), None).to_dict(orient="records")[0]
    record: dict[str, Any] = {str(key): value for key, value in row.items()}
    record["caveat"] = (
        "Delivery and review measures are attributed over single-seller orders only; "
        "see single_seller_order_count for the support behind them."
    )
    return record


def _require_warehouse(warehouse: Warehouse) -> None:
    """503 rather than a confusing SQL error when the warehouse has not been built."""
    if not warehouse.table_exists("marts", "mart_order_experience"):
        raise HTTPException(
            status_code=503,
            detail=(
                "The warehouse has not been built. Run `commerce warehouse load` "
                "then `commerce analytics build`."
            ),
        )
