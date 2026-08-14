"""PostgreSQL-specific tests: engine parity and the COPY loading path.

Skipped unless ``COMMERCE_WAREHOUSE_BACKEND=postgres``. The rest of the suite
already runs against whichever backend is selected, so these cover only what is
specific to having two engines at all: that the shared SQL produces the *same
numbers* on both, and that the PostgreSQL bulk-load path behaves like the DuckDB
one.

The parity check is what keeps ADR-0002's "one source of truth, two runtimes"
claim honest. Without it, the two engines could drift silently.
"""

from __future__ import annotations

import pytest

from commerce_intelligence.data.warehouse import DuckDBWarehouse, Warehouse
from commerce_intelligence.pipelines.analytics import build_models, run_assertions
from commerce_intelligence.pipelines.ingest import run_ingestion
from commerce_intelligence.services.metrics import core_kpis
from tests.conftest import MINI_DIR

pytestmark = [pytest.mark.integration, pytest.mark.postgres]


@pytest.fixture(scope="module")
def duckdb_reference(models) -> Warehouse:
    """An independently built DuckDB warehouse to compare PostgreSQL against."""
    warehouse = DuckDBWarehouse(":memory:")
    run_ingestion(warehouse, MINI_DIR)
    build_models(warehouse, models)
    return warehouse


def test_postgres_backend_is_actually_in_use(built_warehouse: Warehouse) -> None:
    assert built_warehouse.backend.value == "postgres"
    version = built_warehouse.fetch_scalar("SELECT version()")
    assert "PostgreSQL" in str(version)


def test_copy_load_preserves_row_counts(built_warehouse: Warehouse, registry) -> None:
    """The COPY path must land exactly the rows the CSV contains."""
    expected = {
        "raw_customers": 12,
        "raw_orders": 12,
        "raw_order_items": 18,
        "raw_order_payments": 15,
        "raw_order_reviews": 13,
        "raw_products": 7,
        "raw_sellers": 5,
        "raw_geolocation": 14,
        "raw_product_category_translation": 4,
    }
    for table, count in expected.items():
        assert built_warehouse.row_count("raw", table) == count


def test_copy_load_preserves_nulls_and_embedded_commas(built_warehouse: Warehouse) -> None:
    """Review text contains commas; empty timestamps must land as NULL, not ''."""
    row = built_warehouse.fetch_df(
        """
        SELECT review_comment_message FROM raw.raw_order_reviews WHERE review_id = 'REV_0001'
        """
    ).iloc[0]
    assert "," in str(row["review_comment_message"])

    nulls = built_warehouse.fetch_scalar(
        """
        SELECT COUNT(*) FROM raw.raw_orders
        WHERE order_delivered_customer_date IS NULL
        """
    )
    assert int(nulls) == 3  # ORD_0008, ORD_0009, ORD_0010


def test_leading_zeros_in_zip_prefixes_survive_the_load(built_warehouse: Warehouse) -> None:
    prefixes = built_warehouse.fetch_df(
        "SELECT DISTINCT customer_zip_code_prefix FROM staging.stg_customers"
    )
    assert "01310" in set(prefixes["customer_zip_code_prefix"])


def test_all_assertions_pass_on_postgres(built_warehouse: Warehouse) -> None:
    report = run_assertions(built_warehouse)
    assert report.passed, "\n".join(str(f) for f in report.failures)


def test_kpis_are_identical_across_engines(
    built_warehouse: Warehouse, duckdb_reference: Warehouse
) -> None:
    """Same SQL, same data, same numbers - on both engines."""
    postgres = core_kpis(built_warehouse, valid_orders_only=True).model_dump()
    duckdb = core_kpis(duckdb_reference, valid_orders_only=True).model_dump()
    for key, value in postgres.items():
        other = duckdb[key]
        if isinstance(value, float) and isinstance(other, float):
            assert value == pytest.approx(other, rel=1e-9), f"{key} differs across engines"
        else:
            assert value == other, f"{key} differs across engines"


@pytest.mark.parametrize(
    "relation",
    [
        "staging.stg_geolocation",
        "warehouse.dim_geography",
        "warehouse.fact_orders",
        "warehouse.fact_order_items",
        "marts.mart_order_experience",
        "marts.mart_seller_scorecard",
        "marts.mart_category_performance",
        "marts.mart_geography_delivery",
        "marts.mart_delivery_review_relationship",
    ],
)
def test_model_row_counts_are_identical_across_engines(
    built_warehouse: Warehouse, duckdb_reference: Warehouse, relation: str
) -> None:
    schema, table = relation.split(".")
    assert built_warehouse.row_count(schema, table) == duckdb_reference.row_count(schema, table)


def test_monetary_columns_have_the_same_python_type_on_both_engines(
    built_warehouse: Warehouse, duckdb_reference: Warehouse
) -> None:
    """Regression test for a real defect.

    The models use NUMERIC for money. psycopg returns those as ``Decimal`` while
    DuckDB returns ``float``, and Pydantic serialises ``Decimal`` to a JSON
    string - so ``GET /sellers/{id}`` returned `"2765.00"` on PostgreSQL and
    `2765.0` on DuckDB. Any consumer doing arithmetic on the response broke on
    exactly one of the two backends.
    """
    sql = """
        SELECT gross_merchandise_value, freight_amount, average_order_value
        FROM marts.mart_seller_scorecard ORDER BY seller_id
    """
    postgres = built_warehouse.fetch_df(sql)
    duckdb = duckdb_reference.fetch_df(sql)
    for column in postgres.columns:
        assert postgres[column].dtype == duckdb[column].dtype, (
            f"{column} has dtype {postgres[column].dtype} on PostgreSQL "
            f"but {duckdb[column].dtype} on DuckDB"
        )
        value = postgres[column].dropna().iloc[0]
        assert isinstance(value, float), f"{column} leaked a {type(value).__name__}"


def test_api_returns_json_numbers_not_strings(built_warehouse: Warehouse) -> None:
    """The consumer-visible half of the same defect."""
    from fastapi.testclient import TestClient

    from commerce_intelligence.api.app import app
    from commerce_intelligence.api.dependencies import get_warehouse

    app.dependency_overrides[get_warehouse] = lambda: built_warehouse
    try:
        with TestClient(app) as client:
            payload = client.get("/sellers/SELLER_AAA").json()
            assert isinstance(payload["gross_merchandise_value"], (int, float))
            summary = client.get("/metrics/summary").json()
            assert isinstance(summary["gross_merchandise_value"], (int, float))
    finally:
        app.dependency_overrides.clear()


def test_seller_scorecard_values_match_across_engines(
    built_warehouse: Warehouse, duckdb_reference: Warehouse
) -> None:
    columns = "seller_id, gross_merchandise_value, late_order_count, on_time_delivery_rate"
    order_by = " ORDER BY seller_id"
    postgres = built_warehouse.fetch_df(
        f"SELECT {columns} FROM marts.mart_seller_scorecard{order_by}"
    )
    duckdb = duckdb_reference.fetch_df(
        f"SELECT {columns} FROM marts.mart_seller_scorecard{order_by}"
    )
    assert postgres["seller_id"].tolist() == duckdb["seller_id"].tolist()
    for column in ("gross_merchandise_value", "late_order_count"):
        assert [float(v) for v in postgres[column]] == pytest.approx(
            [float(v) for v in duckdb[column]]
        )
