"""Shared FastAPI dependencies.

Extracted so the deterministic routes in ``app.py`` and the AI routes in
``ai_routes.py`` can share a warehouse connection without either importing the
other. Both are mounted onto the same application, and a router that reached
back into the app module to find its dependencies would be a cycle.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException

from commerce_intelligence.config.settings import Settings, get_settings
from commerce_intelligence.data.warehouse import Warehouse, build_warehouse

SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_warehouse(settings: SettingsDep) -> Iterator[Warehouse]:
    """Per-request warehouse connection, closed on the way out."""
    warehouse = build_warehouse(settings)
    try:
        yield warehouse
    finally:
        warehouse.close()


WarehouseDep = Annotated[Warehouse, Depends(get_warehouse)]


def require_built_warehouse(warehouse: WarehouseDep) -> Warehouse:
    """503 rather than a confusing SQL error when the marts do not exist yet.

    Applied to every endpoint that reads the mart layer. Without it, the first
    symptom of an unbuilt warehouse is a driver exception about a missing
    relation, which reads like a bug in the query rather than a missing build.
    """
    if not warehouse.table_exists("marts", "mart_order_experience"):
        raise HTTPException(
            status_code=503,
            detail=(
                "The warehouse has not been built. Run `commerce warehouse load` "
                "then `commerce analytics build`."
            ),
        )
    return warehouse


BuiltWarehouseDep = Annotated[Warehouse, Depends(require_built_warehouse)]


def get_ask_workflow(warehouse: BuiltWarehouseDep):  # type: ignore[no-untyped-def]
    """Build the ask workflow for one request.

    The warehouse connection is per-request; the LLM client, the retriever and
    the parsed config are process-wide and cached, so constructing this is
    cheap. Deliberately not cached itself - it holds a connection, and caching
    it would outlive the request that owns it.
    """
    from commerce_intelligence.ai.workflows.ask import AskWorkflow

    return AskWorkflow(warehouse)
