"""Shared pytest fixtures.

The full warehouse is built once per session against the miniature dataset and
reused, because building it is the expensive part and every model is replaced
wholesale on each build, so tests cannot contaminate one another through it.

The same suite runs against PostgreSQL by setting
``COMMERCE_WAREHOUSE_BACKEND=postgres``: the fixtures resolve the backend from
settings, so the SQL is exercised on both engines with no duplicated test code.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest

from commerce_intelligence.config.settings import Backend, Settings
from commerce_intelligence.data.contracts import SourceRegistry, get_registry
from commerce_intelligence.data.loading import read_all_sources
from commerce_intelligence.data.sql_models import SqlModel, discover_models
from commerce_intelligence.data.warehouse import (
    DuckDBWarehouse,
    PostgresWarehouse,
    Warehouse,
)
from commerce_intelligence.pipelines.analytics import build_models
from commerce_intelligence.pipelines.ingest import run_ingestion

FIXTURE_ROOT = Path(__file__).parent / "fixtures"
MINI_DIR = FIXTURE_ROOT / "olist_mini"
DIRTY_DIR = FIXTURE_ROOT / "olist_dirty"
NLP_CORPUS = FIXTURE_ROOT / "nlp" / "reviews_pt.csv"


@pytest.fixture(scope="session")
def registry() -> SourceRegistry:
    return get_registry()


@pytest.fixture(scope="session")
def models() -> list[SqlModel]:
    return discover_models()


@pytest.fixture(scope="session")
def mini_frames(registry: SourceRegistry) -> dict[str, pd.DataFrame]:
    return read_all_sources(registry, MINI_DIR)


@pytest.fixture(scope="session")
def dirty_frames(registry: SourceRegistry) -> dict[str, pd.DataFrame]:
    return read_all_sources(registry, DIRTY_DIR)


@pytest.fixture(scope="session")
def backend() -> Backend:
    """Which engine this run exercises. Defaults to DuckDB for speed."""
    return Backend(os.environ.get("COMMERCE_WAREHOUSE_BACKEND", Backend.DUCKDB.value))


@pytest.fixture(scope="session")
def warehouse(backend: Backend) -> Iterator[Warehouse]:
    """A warehouse connection for the selected backend."""
    if backend is Backend.POSTGRES:
        settings = Settings(warehouse_backend=Backend.POSTGRES)
        engine: Warehouse = PostgresWarehouse(settings.postgres_dsn)
    else:
        engine = DuckDBWarehouse(":memory:")
    try:
        yield engine
    finally:
        engine.close()


@pytest.fixture(scope="session")
def built_warehouse(warehouse: Warehouse, models: list[SqlModel]) -> Warehouse:
    """Warehouse with the fixture data loaded and every model materialised."""
    run_ingestion(warehouse, MINI_DIR)
    build_models(warehouse, models)
    return warehouse


@pytest.fixture(scope="session")
def nlp_corpus() -> pd.DataFrame:
    return pd.read_csv(NLP_CORPUS)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip PostgreSQL-only tests unless that backend is selected."""
    if os.environ.get("COMMERCE_WAREHOUSE_BACKEND") == Backend.POSTGRES.value:
        return
    skip = pytest.mark.skip(reason="requires COMMERCE_WAREHOUSE_BACKEND=postgres")
    for item in items:
        if "postgres" in item.keywords:
            item.add_marker(skip)
