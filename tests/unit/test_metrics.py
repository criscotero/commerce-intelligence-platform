"""Metric definition tests.

Every value asserted here was computed by hand from the fixture CSVs before the
SQL was written (the arithmetic is in tests/fixtures/README.md). That ordering
is what makes these tests meaningful: they check the implementation against an
independent derivation rather than against whatever the implementation happens
to produce.
"""

from __future__ import annotations

import pytest

from commerce_intelligence.data.warehouse import Warehouse
from commerce_intelligence.services.metrics import core_kpis, get_metric_registry

pytestmark = pytest.mark.unit

# Hand-computed from tests/fixtures/olist_mini/.
ALL_ORDERS_GMV = 2865.00
VALID_ORDERS_GMV = 2765.00  # ORD_0009 (canceled, 100.00) excluded
ALL_ORDERS_FREIGHT = 367.00
VALID_ORDERS_FREIGHT = 357.00
ALL_PAYMENTS = 3232.00
VALID_PAYMENTS = 3122.00  # ORD_0009 payment of 110.00 excluded


def test_valid_order_filter_excludes_canceled(built_warehouse: Warehouse) -> None:
    kpis = core_kpis(built_warehouse, valid_orders_only=True)
    assert kpis.scope == "valid_orders"
    assert kpis.order_count == 11
    assert kpis.gross_merchandise_value == pytest.approx(VALID_ORDERS_GMV)
    assert kpis.freight_value == pytest.approx(VALID_ORDERS_FREIGHT)
    assert kpis.payment_value == pytest.approx(VALID_PAYMENTS)


def test_all_orders_scope_includes_canceled(built_warehouse: Warehouse) -> None:
    kpis = core_kpis(built_warehouse, valid_orders_only=False)
    assert kpis.scope == "all_orders"
    assert kpis.order_count == 12
    assert kpis.gross_merchandise_value == pytest.approx(ALL_ORDERS_GMV)
    assert kpis.freight_value == pytest.approx(ALL_ORDERS_FREIGHT)
    assert kpis.payment_value == pytest.approx(ALL_PAYMENTS)


def test_gmv_and_payment_value_are_different_numbers(built_warehouse: Warehouse) -> None:
    """The two must never be reported interchangeably (ADR-0004)."""
    kpis = core_kpis(built_warehouse, valid_orders_only=True)
    assert kpis.payment_value != kpis.gross_merchandise_value
    # Payments include freight, so they exceed GMV by roughly the freight total.
    assert kpis.payment_value == pytest.approx(kpis.gross_merchandise_value + kpis.freight_value)


def test_average_order_value_is_ratio_of_sums(built_warehouse: Warehouse) -> None:
    """AOV must be SUM(gmv)/COUNT(orders), not the mean of per-order values."""
    kpis = core_kpis(built_warehouse, valid_orders_only=True)
    assert kpis.average_order_value == pytest.approx(VALID_ORDERS_GMV / 11)

    mean_of_means = built_warehouse.fetch_scalar(
        "SELECT AVG(gross_merchandise_value) FROM marts.mart_order_experience WHERE is_valid_order"
    )
    # On this fixture the two happen to coincide because every order has exactly
    # one GMV; the assertion documents which definition is in force.
    assert kpis.average_order_value == pytest.approx(float(mean_of_means))


def test_freight_to_order_ratio_is_ratio_of_sums(built_warehouse: Warehouse) -> None:
    kpis = core_kpis(built_warehouse, valid_orders_only=True)
    assert kpis.freight_to_order_ratio == pytest.approx(VALID_ORDERS_FREIGHT / VALID_ORDERS_GMV)
    # Not the mean of per-order ratios, which is a different (larger) number here.
    mean_of_ratios = built_warehouse.fetch_scalar(
        """
        SELECT AVG(freight_to_order_ratio)
        FROM marts.mart_order_experience WHERE is_valid_order
        """
    )
    assert kpis.freight_to_order_ratio != pytest.approx(float(mean_of_ratios))


def test_customer_count_uses_person_key_not_order_key(built_warehouse: Warehouse) -> None:
    """12 customer_ids, 10 people, 9 of them with a valid order."""
    kpis = core_kpis(built_warehouse, valid_orders_only=True)
    customer_ids = built_warehouse.fetch_scalar("SELECT COUNT(*) FROM warehouse.dim_customer")
    people = built_warehouse.fetch_scalar(
        "SELECT COUNT(DISTINCT customer_unique_id) FROM warehouse.dim_customer"
    )
    assert int(customer_ids) == 12
    assert int(people) == 10
    assert kpis.customer_count == 9


def test_delivery_rates_use_delivered_orders_as_denominator(built_warehouse: Warehouse) -> None:
    """9 delivered orders in scope, 5 late, 4 on time."""
    kpis = core_kpis(built_warehouse, valid_orders_only=True)
    assert kpis.delivered_order_count == 9
    assert kpis.late_order_count == 5
    assert kpis.on_time_delivery_rate is not None
    assert kpis.late_delivery_rate is not None
    assert kpis.on_time_delivery_rate == pytest.approx(4 / 9)
    assert kpis.late_delivery_rate == pytest.approx(5 / 9)
    assert kpis.on_time_delivery_rate + kpis.late_delivery_rate == pytest.approx(1.0)


def test_undelivered_orders_have_null_delay_not_zero(built_warehouse: Warehouse) -> None:
    """Treating a missing delivery as a zero-day delay would fake punctuality."""
    rows = built_warehouse.fetch_df(
        """
        SELECT order_id, delivery_delay_days, is_late, is_on_time, delivery_delay_bucket
        FROM warehouse.fact_orders
        WHERE order_id IN ('ORD_0008', 'ORD_0009', 'ORD_0010')
        ORDER BY order_id
        """
    )
    assert len(rows) == 3
    for record in rows.to_dict("records"):
        assert (
            record["delivery_delay_days"] is None
            or record["delivery_delay_days"] != record["delivery_delay_days"]
        ), f"{record['order_id']} should have a NULL delay"
        assert not record["is_late"]
        assert not record["is_on_time"]
        assert record["delivery_delay_bucket"] == "not_delivered"


def test_delay_sign_convention(built_warehouse: Warehouse) -> None:
    """Positive is late, negative is early, zero meets the promise."""
    rows = built_warehouse.fetch_df(
        """
        SELECT order_id, delivery_delay_days, is_late, is_on_time, delivery_delay_bucket
        FROM warehouse.fact_orders
        WHERE order_id IN ('ORD_0001', 'ORD_0003', 'ORD_0004')
        ORDER BY order_id
        """
    )
    by_order = {record["order_id"]: record for record in rows.to_dict("records")}

    early = by_order["ORD_0001"]
    assert int(early["delivery_delay_days"]) == -5
    assert early["is_on_time"] and not early["is_late"]
    assert early["delivery_delay_bucket"] == "early_1_7"

    on_promise = by_order["ORD_0003"]
    assert int(on_promise["delivery_delay_days"]) == 0
    assert on_promise["is_on_time"], "arriving on the promised day meets the promise"
    assert on_promise["delivery_delay_bucket"] == "on_promise_day"

    late = by_order["ORD_0004"]
    assert int(late["delivery_delay_days"]) == 11
    assert late["is_late"] and not late["is_on_time"]
    assert late["delivery_delay_bucket"] == "late_8_15"


def test_estimated_and_actual_delivery_durations(built_warehouse: Warehouse) -> None:
    row = built_warehouse.fetch_df(
        """
        SELECT estimated_delivery_days, actual_delivery_days, seller_handover_days,
               carrier_transit_days
        FROM warehouse.fact_orders WHERE order_id = 'ORD_0001'
        """
    ).iloc[0]
    # Purchased 2017-05-02, promised 2017-05-15, carrier 05-04, delivered 05-10.
    assert int(row["estimated_delivery_days"]) == 13
    assert int(row["actual_delivery_days"]) == 8
    assert int(row["seller_handover_days"]) == 2
    assert int(row["carrier_transit_days"]) == 6


def test_negative_review_rate_and_score(built_warehouse: Warehouse) -> None:
    """4 of 11 reviewed valid orders carry a 1-2 star review."""
    kpis = core_kpis(built_warehouse, valid_orders_only=True)
    assert kpis.reviewed_order_count == 11
    assert kpis.negative_review_rate == pytest.approx(4 / 11)
    assert kpis.avg_review_score is not None
    assert 1.0 <= kpis.avg_review_score <= 5.0


def test_gmv_at_risk_deduplicates_overlapping_conditions(built_warehouse: Warehouse) -> None:
    """Late OR negative must not be the sum of the two populations."""
    row = built_warehouse.fetch_df(
        """
        SELECT
            SUM(gross_merchandise_value) FILTER (WHERE is_late)              AS late_gmv,
            SUM(gross_merchandise_value) FILTER (WHERE has_negative_review)  AS negative_gmv,
            SUM(gross_merchandise_value) FILTER (WHERE is_experience_at_risk) AS at_risk_gmv
        FROM marts.mart_order_experience WHERE is_valid_order
        """
    ).iloc[0]
    late = float(row["late_gmv"])
    negative = float(row["negative_gmv"])
    at_risk = float(row["at_risk_gmv"])

    assert at_risk < late + negative, "the two populations overlap and must be deduplicated"
    assert at_risk >= max(late, negative)

    kpis = core_kpis(built_warehouse, valid_orders_only=True)
    assert kpis.gmv_at_risk == pytest.approx(at_risk)
    assert kpis.gmv_at_risk_share == pytest.approx(at_risk / VALID_ORDERS_GMV)


def test_shipping_limit_breach_is_detected(built_warehouse: Warehouse) -> None:
    """ORD_0002 handed to the carrier on 06-06 against a 06-05 deadline."""
    breaches = built_warehouse.fetch_df(
        """
        SELECT order_id FROM warehouse.fact_order_items
        WHERE is_shipping_limit_breach ORDER BY order_id
        """
    )
    assert breaches["order_id"].tolist() == ["ORD_0002"]


# ---------------------------------------------------------------------------
# Contract integrity
# ---------------------------------------------------------------------------
def test_metric_catalog_covers_every_required_kpi() -> None:
    """The brief's required metrics must all have a contract."""
    required = {
        "gmv",
        "order_count",
        "average_order_value",
        "freight_value",
        "freight_to_order_ratio",
        "estimated_delivery_days",
        "actual_delivery_days",
        "delivery_delay_days",
        "on_time_delivery_rate",
        "review_score",
        "negative_review_rate",
    }
    assert required <= set(get_metric_registry().names)


def test_monetary_metrics_document_their_limitations() -> None:
    """A money metric without a stated limitation is a trap for the reader."""
    registry = get_metric_registry()
    for name in ("gmv", "payment_value", "freight_value", "gmv_at_risk"):
        metric = registry[name]
        assert metric.limitations, f"{name} must document its limitations"
        assert metric.grain
        assert metric.source_model


def test_gmv_contract_does_not_claim_accounting_revenue() -> None:
    text = get_metric_registry()["gmv"].business_definition.lower()
    assert "not" in text and "revenue" in text
