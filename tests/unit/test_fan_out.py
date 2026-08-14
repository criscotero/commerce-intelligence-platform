"""Regression tests against fan-out and monetary double-counting.

This is the most important test module in the repository.

Orders are one-to-many against items, payments and reviews. Joining any two of
those relations directly produces a cartesian product *within* each order, and
because the monetary columns live on those relations, the resulting sums are
silently multiplied. Nothing about the query looks wrong: it runs, it returns
rows, and it returns a bigger number - which is exactly why the defect survives
review and ends up in a slide.

Each test below first *demonstrates* the defect on the fixture data, asserting
the specific inflated value the naive query produces, and then asserts that the
shipped models produce the correct one. Demonstrating the wrong answer matters:
a test that only checks the right answer will keep passing if someone later
rewrites the model in a way that reintroduces the bug but happens to be
consistent with itself.

Fixture ground truth (see tests/fixtures/README.md):
    ORD_0001: 3 item lines, 2 payment rows.  GMV  350.00, payments  385.00
    ORD_0012: 3 item lines, 2 payment rows.  GMV  890.00, payments 1000.00
    Whole dataset:  GMV 2865.00 / valid 2765.00, payments 3232.00 / valid 3122.00
"""

from __future__ import annotations

import pytest

from commerce_intelligence.data.warehouse import Warehouse

pytestmark = pytest.mark.unit

TRAP_ORDERS = ("ORD_0001", "ORD_0012")


def _scalar(warehouse: Warehouse, sql: str) -> float:
    value = warehouse.fetch_scalar(sql)
    return float(value) if value is not None else 0.0


# ---------------------------------------------------------------------------
# The defect itself
# ---------------------------------------------------------------------------
def test_naive_item_payment_join_inflates_both_measures(built_warehouse: Warehouse) -> None:
    """Demonstrate the classic defect on ORD_0001: 3 items x 2 payments = 6 rows."""
    rows = _scalar(
        built_warehouse,
        """
        SELECT COUNT(*)
        FROM warehouse.fact_order_items AS i
        INNER JOIN warehouse.fact_payments AS p ON i.order_id = p.order_id
        WHERE i.order_id = 'ORD_0001'
        """,
    )
    assert rows == 6, "expected the naive join to produce items x payments rows"

    inflated_gmv = _scalar(
        built_warehouse,
        """
        SELECT SUM(i.item_price)
        FROM warehouse.fact_order_items AS i
        INNER JOIN warehouse.fact_payments AS p ON i.order_id = p.order_id
        WHERE i.order_id = 'ORD_0001'
        """,
    )
    inflated_payments = _scalar(
        built_warehouse,
        """
        SELECT SUM(p.payment_value)
        FROM warehouse.fact_order_items AS i
        INNER JOIN warehouse.fact_payments AS p ON i.order_id = p.order_id
        WHERE i.order_id = 'ORD_0001'
        """,
    )

    # GMV doubled by the 2 payment rows; payments tripled by the 3 item rows.
    assert inflated_gmv == pytest.approx(700.00), "GMV should be doubled by the payment fan-out"
    assert inflated_payments == pytest.approx(1155.00), "payments tripled by the item fan-out"


def test_correct_grains_are_not_inflated(built_warehouse: Warehouse) -> None:
    """Each fact aggregated at its own grain gives the true figure."""
    gmv = _scalar(
        built_warehouse,
        "SELECT SUM(item_price) FROM warehouse.fact_order_items WHERE order_id = 'ORD_0001'",
    )
    payments = _scalar(
        built_warehouse,
        "SELECT SUM(payment_value) FROM warehouse.fact_payments WHERE order_id = 'ORD_0001'",
    )
    assert gmv == pytest.approx(350.00)
    assert payments == pytest.approx(385.00)


@pytest.mark.parametrize("order_id", TRAP_ORDERS)
def test_mart_preserves_order_grain_for_trap_orders(
    built_warehouse: Warehouse, order_id: str
) -> None:
    """The mart holds exactly one row per order, even for the fan-out traps."""
    rows = _scalar(
        built_warehouse,
        f"SELECT COUNT(*) FROM marts.mart_order_experience WHERE order_id = '{order_id}'",
    )
    assert rows == 1


def test_mart_monetary_values_match_source_grains(built_warehouse: Warehouse) -> None:
    """The mart's rollups equal the independent per-grain sums, order by order."""
    mismatches = built_warehouse.fetch_df(
        """
        WITH item_truth AS (
            SELECT order_id, SUM(item_price) AS gmv, SUM(freight_value) AS freight
            FROM warehouse.fact_order_items GROUP BY order_id
        ),
        payment_truth AS (
            SELECT order_id, SUM(payment_value) AS payments
            FROM warehouse.fact_payments GROUP BY order_id
        )
        SELECT m.order_id
        FROM marts.mart_order_experience AS m
        LEFT JOIN item_truth    AS i ON m.order_id = i.order_id
        LEFT JOIN payment_truth AS p ON m.order_id = p.order_id
        WHERE m.gross_merchandise_value <> COALESCE(i.gmv, 0)
           OR m.freight_amount          <> COALESCE(i.freight, 0)
           OR COALESCE(m.payment_amount, 0) <> COALESCE(p.payments, 0)
        """
    )
    assert mismatches.empty, f"mart disagrees with source grain for {mismatches.to_dict('records')}"


# ---------------------------------------------------------------------------
# Row-count invariants: the standing guard against a future fan-out
# ---------------------------------------------------------------------------
def test_mart_row_count_equals_order_count(built_warehouse: Warehouse) -> None:
    """mart_order_experience must never gain rows relative to fact_orders.

    This single assertion catches any future edit that joins a one-to-many
    relation into the mart without aggregating it first.
    """
    orders = _scalar(built_warehouse, "SELECT COUNT(*) FROM warehouse.fact_orders")
    mart = _scalar(built_warehouse, "SELECT COUNT(*) FROM marts.mart_order_experience")
    assert mart == orders == 12


def test_platform_gmv_is_stable_across_layers(built_warehouse: Warehouse) -> None:
    """Total GMV is identical whether summed at item grain or at order grain."""
    from_items = _scalar(built_warehouse, "SELECT SUM(item_price) FROM warehouse.fact_order_items")
    from_mart = _scalar(
        built_warehouse, "SELECT SUM(gross_merchandise_value) FROM marts.mart_order_experience"
    )
    assert from_items == pytest.approx(2865.00)
    assert from_mart == pytest.approx(from_items)


def test_seller_scorecard_gmv_sums_to_platform_gmv(built_warehouse: Warehouse) -> None:
    """Per-seller GMV must partition platform GMV, not duplicate it.

    A multi-seller order (ORD_0001 spans two sellers) is the case where a naive
    per-seller aggregation double counts the whole order value for each seller.
    """
    scorecard_total = _scalar(
        built_warehouse, "SELECT SUM(gross_merchandise_value) FROM marts.mart_seller_scorecard"
    )
    valid_item_total = _scalar(
        built_warehouse,
        "SELECT SUM(item_price) FROM warehouse.fact_order_items WHERE is_valid_order",
    )
    assert scorecard_total == pytest.approx(valid_item_total) == pytest.approx(2765.00)


def test_category_performance_gmv_sums_to_platform_gmv(built_warehouse: Warehouse) -> None:
    """Category GMV partitions platform GMV; no item is counted twice or dropped."""
    category_total = _scalar(
        built_warehouse, "SELECT SUM(gross_merchandise_value) FROM marts.mart_category_performance"
    )
    assert category_total == pytest.approx(2765.00)


def test_geography_gmv_sums_to_platform_gmv(built_warehouse: Warehouse) -> None:
    """State-level GMV partitions platform GMV.

    This is the assertion that catches a raw geolocation join: the fixture zip
    prefix 01310 has four coordinate rows, so joining it unaggregated would
    quadruple São Paulo's GMV.
    """
    geography_total = _scalar(
        built_warehouse, "SELECT SUM(gross_merchandise_value) FROM marts.mart_geography_delivery"
    )
    assert geography_total == pytest.approx(2765.00)


def test_geolocation_is_collapsed_to_one_row_per_prefix(built_warehouse: Warehouse) -> None:
    """The staging model must remove the geolocation fan-out at the boundary."""
    raw_rows = _scalar(built_warehouse, "SELECT COUNT(*) FROM raw.raw_geolocation")
    staged_rows = _scalar(built_warehouse, "SELECT COUNT(*) FROM staging.stg_geolocation")
    duplicated_prefixes = _scalar(
        built_warehouse,
        """
        SELECT COUNT(*) FROM (
            SELECT zip_code_prefix FROM staging.stg_geolocation
            GROUP BY zip_code_prefix HAVING COUNT(*) > 1
        ) AS d
        """,
    )
    assert raw_rows == 14, "fixture holds repeated coordinate rows on purpose"
    assert staged_rows < raw_rows, "staging must collapse the coordinate samples"
    assert duplicated_prefixes == 0


def test_customer_dimension_join_does_not_multiply_orders(built_warehouse: Warehouse) -> None:
    """dim_customer is one row per customer_id, so fact_orders cannot gain rows."""
    duplicated = _scalar(
        built_warehouse,
        """
        SELECT COUNT(*) FROM (
            SELECT customer_id FROM warehouse.dim_customer
            GROUP BY customer_id HAVING COUNT(*) > 1
        ) AS d
        """,
    )
    joined = _scalar(
        built_warehouse,
        """
        SELECT COUNT(*)
        FROM warehouse.fact_orders AS o
        INNER JOIN warehouse.dim_customer AS c ON o.customer_id = c.customer_id
        """,
    )
    assert duplicated == 0
    assert joined == 12


def test_multiple_reviews_do_not_multiply_order_value(built_warehouse: Warehouse) -> None:
    """ORD_0004 has two reviews; its GMV must still be counted once."""
    review_rows = _scalar(
        built_warehouse, "SELECT COUNT(*) FROM warehouse.fact_reviews WHERE order_id = 'ORD_0004'"
    )
    naive_gmv = _scalar(
        built_warehouse,
        """
        SELECT SUM(i.item_price)
        FROM warehouse.fact_order_items AS i
        INNER JOIN warehouse.fact_reviews AS r ON i.order_id = r.order_id
        WHERE i.order_id = 'ORD_0004'
        """,
    )
    mart_gmv = _scalar(
        built_warehouse,
        "SELECT gross_merchandise_value FROM marts.mart_order_experience "
        "WHERE order_id = 'ORD_0004'",
    )
    assert review_rows == 2
    assert naive_gmv == pytest.approx(1000.00), "the review join doubles a 500.00 order"
    assert mart_gmv == pytest.approx(500.00)


def test_review_count_is_not_inflated_by_item_lines(built_warehouse: Warehouse) -> None:
    """Counting reviews after joining items counts item lines, not reviews."""
    naive = _scalar(
        built_warehouse,
        """
        SELECT COUNT(*)
        FROM warehouse.fact_reviews AS r
        INNER JOIN warehouse.fact_order_items AS i ON r.order_id = i.order_id
        WHERE r.order_id = 'ORD_0001'
        """,
    )
    correct = _scalar(
        built_warehouse,
        "SELECT review_count FROM marts.mart_order_experience WHERE order_id = 'ORD_0001'",
    )
    assert naive == 3, "one review times three item lines"
    assert correct == 1
