"""Warehouse build and assertion integration tests.

These run against whichever engine ``COMMERCE_WAREHOUSE_BACKEND`` selects, so
the identical SQL is exercised on DuckDB and PostgreSQL without duplicated test
code.
"""

from __future__ import annotations

import pytest

from commerce_intelligence.config.paths import Layer
from commerce_intelligence.data.sql_models import SqlModel
from commerce_intelligence.data.warehouse import Warehouse
from commerce_intelligence.pipelines.analytics import build_models, run_assertions
from commerce_intelligence.pipelines.ingest import run_ingestion
from tests.conftest import MINI_DIR

pytestmark = pytest.mark.integration


def test_every_declared_assertion_passes(built_warehouse: Warehouse) -> None:
    report = run_assertions(built_warehouse)
    assert report.results, "no assertions were discovered"
    assert report.passed, "\n".join(str(f) for f in report.failures)


def test_assertion_coverage_is_substantial(built_warehouse: Warehouse) -> None:
    """A guard against assertions being quietly deleted from model headers."""
    report = run_assertions(built_warehouse)
    assert len(report.results) >= 90


def test_all_models_are_materialised(built_warehouse: Warehouse, models: list[SqlModel]) -> None:
    for model in models:
        assert built_warehouse.table_exists(model.layer, model.name), f"{model.relation} missing"


def test_raw_layer_holds_one_table_per_source(built_warehouse: Warehouse, registry) -> None:
    tables = set(built_warehouse.list_tables(Layer.RAW))
    expected = {contract.raw_table for contract in registry.load_order()}
    assert expected <= tables


def test_quality_findings_are_persisted(built_warehouse: Warehouse) -> None:
    """A failed load must be debuggable from the warehouse, not only from logs."""
    findings = built_warehouse.fetch_df("SELECT * FROM quality.source_findings")
    assert not findings.empty
    assert set(findings["severity"]) <= {"fatal", "warning"}


def test_declared_grains_hold_at_runtime(
    built_warehouse: Warehouse, models: list[SqlModel]
) -> None:
    """Cross-check every ``unique`` assertion against the materialised table.

    The assertion runner already does this; repeating it here means a change to
    the runner cannot make the grain checks silently vacuous.
    """
    from commerce_intelligence.data.sql_models import TestKind

    for model in models:
        for test in model.tests:
            if test.kind is not TestKind.UNIQUE:
                continue
            columns = ", ".join(c.strip() for c in test.argument.split(","))
            duplicates = built_warehouse.fetch_scalar(
                f"SELECT COUNT(*) FROM ("
                f"  SELECT {columns} FROM {model.relation}"
                f"  GROUP BY {columns} HAVING COUNT(*) > 1"
                f") AS d"
            )
            assert int(duplicates or 0) == 0, f"{model.relation} duplicates on ({columns})"


def test_build_is_idempotent(warehouse: Warehouse, models: list[SqlModel]) -> None:
    """Two builds over the same raw data must produce identical row counts."""
    run_ingestion(warehouse, MINI_DIR)
    first = build_models(warehouse, models)
    second = build_models(warehouse, models)
    assert first.rows_by_model == second.rows_by_model


def test_no_orphans_between_facts_and_dimensions(built_warehouse: Warehouse) -> None:
    checks = [
        ("warehouse.fact_orders", "customer_id", "warehouse.dim_customer", "customer_id"),
        ("warehouse.fact_order_items", "product_id", "warehouse.dim_product", "product_id"),
        ("warehouse.fact_order_items", "seller_id", "warehouse.dim_seller", "seller_id"),
        ("warehouse.fact_order_items", "order_id", "warehouse.fact_orders", "order_id"),
        ("warehouse.fact_payments", "order_id", "warehouse.fact_orders", "order_id"),
        ("warehouse.fact_reviews", "order_id", "warehouse.fact_orders", "order_id"),
        (
            "warehouse.dim_product",
            "product_category_name",
            "warehouse.dim_category",
            "product_category_name",
        ),
    ]
    for child, child_column, parent, parent_column in checks:
        orphans = built_warehouse.fetch_scalar(
            f"SELECT COUNT(*) FROM {child} AS c"
            f" LEFT JOIN {parent} AS p ON c.{child_column} = p.{parent_column}"
            f" WHERE c.{child_column} IS NOT NULL AND p.{parent_column} IS NULL"
        )
        assert int(orphans or 0) == 0, f"{child}.{child_column} has orphans against {parent}"


def test_untranslated_category_is_kept_not_dropped(built_warehouse: Warehouse) -> None:
    """Dropping it would understate that category's GMV without any warning."""
    row = built_warehouse.fetch_df(
        """
        SELECT product_category_name, product_category_name_english, is_translated
        FROM warehouse.dim_category
        WHERE product_category_name = 'artigos_de_festas'
        """
    )
    assert len(row) == 1
    assert not bool(row.iloc[0]["is_translated"])
    assert row.iloc[0]["product_category_name_english"] == "artigos_de_festas"


def test_missing_category_becomes_a_reserved_member(built_warehouse: Warehouse) -> None:
    row = built_warehouse.fetch_df(
        """
        SELECT product_category_name_english, is_missing_at_source
        FROM warehouse.dim_category WHERE product_category_name = 'sem_categoria'
        """
    )
    assert len(row) == 1
    assert row.iloc[0]["product_category_name_english"] == "uncategorised"
    assert bool(row.iloc[0]["is_missing_at_source"])

    items = built_warehouse.fetch_scalar(
        """
        SELECT COUNT(*) FROM warehouse.fact_order_items
        WHERE product_category_name = 'sem_categoria'
        """
    )
    assert int(items) == 1, "the uncategorised product's item line must survive the join"


def test_date_spine_covers_the_loaded_period(built_warehouse: Warehouse) -> None:
    row = built_warehouse.fetch_df(
        "SELECT MIN(date_day) AS lo, MAX(date_day) AS hi, COUNT(*) AS n FROM warehouse.dim_date"
    ).iloc[0]
    orders = built_warehouse.fetch_df(
        """
        SELECT MIN(order_purchase_date) AS lo, MAX(order_delivered_date) AS hi
        FROM warehouse.fact_orders
        """
    ).iloc[0]
    assert str(row["lo"]) <= str(orders["lo"])
    assert str(row["hi"]) >= str(orders["hi"])
    assert int(row["n"]) > 300


def test_geography_regions_are_assigned(built_warehouse: Warehouse) -> None:
    unknown = built_warehouse.fetch_scalar(
        "SELECT COUNT(*) FROM warehouse.dim_geography WHERE region = 'Desconhecida'"
    )
    assert int(unknown) == 0, "every fixture state must map to an IBGE region"


def test_geolocation_centroid_excludes_out_of_bounds_points(built_warehouse: Warehouse) -> None:
    """The (0, 0) fixture row must not drag the São Paulo centroid toward Africa."""
    row = built_warehouse.fetch_df(
        "SELECT latitude, longitude, sample_points FROM staging.stg_geolocation "
        "WHERE zip_code_prefix = '01310'"
    ).iloc[0]
    assert int(row["sample_points"]) == 3, "the invalid coordinate must be excluded"
    assert -24.0 < float(row["latitude"]) < -23.0
    assert -47.0 < float(row["longitude"]) < -46.0


def test_analytical_queries_all_execute(built_warehouse: Warehouse) -> None:
    from commerce_intelligence.services.analytics_queries import available_queries, run_query

    queries = available_queries()
    assert len(queries) >= 6
    for name in queries:
        frame = run_query(built_warehouse, name)
        assert not frame.empty, f"{name} returned no rows against the fixture data"


def test_seller_scorecard_flags_disproportionate_lateness(built_warehouse: Warehouse) -> None:
    """The excess measure must be signed and centred, not just a rate."""
    frame = built_warehouse.fetch_df(
        """
        SELECT seller_id, gmv_share_of_platform, late_order_share_of_platform,
               late_contribution_excess
        FROM marts.mart_seller_scorecard
        WHERE late_contribution_excess IS NOT NULL
        """
    )
    assert not frame.empty
    for record in frame.to_dict("records"):
        expected = float(record["late_order_share_of_platform"] or 0) - float(
            record["gmv_share_of_platform"] or 0
        )
        assert float(record["late_contribution_excess"]) == pytest.approx(expected, abs=1e-5)
