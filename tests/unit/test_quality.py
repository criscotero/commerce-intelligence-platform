"""Data quality engine tests.

Driven by ``tests/fixtures/olist_dirty/``, where every row violates something on
purpose. Each test names the specific defect it expects to be caught and at what
severity, so the warning/fatal split is itself under test rather than being a
convention that drifts.
"""

from __future__ import annotations

import pandas as pd
import pytest

from commerce_intelligence.data.contracts import Severity, SourceRegistry
from commerce_intelligence.data.quality import QualityEngine, validate_sources

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def clean_report(mini_frames, registry: SourceRegistry):
    return QualityEngine(registry).validate(mini_frames)


@pytest.fixture(scope="module")
def dirty_report(dirty_frames, registry: SourceRegistry):
    return QualityEngine(registry).validate(dirty_frames)


def _rules(report) -> set[str]:
    return {f.rule for f in report.findings}


def _finding(report, rule: str):
    return next((f for f in report.findings if f.rule == rule), None)


# ---------------------------------------------------------------------------
# Clean fixture
# ---------------------------------------------------------------------------
def test_clean_fixture_has_no_fatal_findings(clean_report) -> None:
    assert clean_report.fatal == []
    assert clean_report.passed(strict=False)


def test_clean_fixture_still_reports_known_warnings(clean_report) -> None:
    """The mini dataset intentionally contains every benign anomaly."""
    rules = _rules(clean_report)
    assert "delivered_orders_have_delivery_date" in rules  # ORD_0010
    assert "unknown_category_mapping" in rules  # artigos_de_festas
    assert "empty_comment_message" in rules  # REV_0009
    assert "range[geolocation_lng]" in rules  # the (0, 0) coordinate


def test_strict_mode_promotes_warnings_to_blocking(clean_report) -> None:
    assert clean_report.passed(strict=False)
    assert not clean_report.passed(strict=True)


# ---------------------------------------------------------------------------
# Dirty fixture: structural
# ---------------------------------------------------------------------------
def test_duplicate_primary_key_is_fatal(dirty_report) -> None:
    finding = _finding(dirty_report, "primary_key_unique")
    assert finding is not None and finding.severity is Severity.FATAL
    assert finding.failing_rows >= 2


def test_duplicate_unique_column_is_detected(dirty_report) -> None:
    finding = _finding(dirty_report, "unique[customer_id]")
    assert finding is not None and finding.severity is Severity.FATAL


def test_missing_required_id_is_fatal(dirty_report) -> None:
    """A blank customer_id in a NOT NULL column."""
    finding = _finding(dirty_report, "not_null[customer_id]")
    assert finding is not None and finding.severity is Severity.FATAL


def test_composite_key_duplicate_in_order_items(dirty_frames, registry) -> None:
    """ORD_D01 has order_item_id 1 twice - a composite key violation."""
    report = QualityEngine(registry).validate({"order_items": dirty_frames["order_items"]})
    finding = _finding(report, "primary_key_unique")
    assert finding is not None and finding.failing_rows == 2


# ---------------------------------------------------------------------------
# Dirty fixture: referential
# ---------------------------------------------------------------------------
def test_orphan_foreign_keys_are_fatal(dirty_report) -> None:
    for rule in ("foreign_key[customer_id]", "foreign_key[order_id]"):
        finding = _finding(dirty_report, rule)
        assert finding is not None, f"{rule} should be reported"
        assert finding.severity is Severity.FATAL


def test_orphan_product_reference_is_detected(dirty_report) -> None:
    finding = _finding(dirty_report, "foreign_key[product_id]")
    assert finding is not None
    assert "PROD_MISSING" in " ".join(finding.sample)


# ---------------------------------------------------------------------------
# Dirty fixture: values and dates
# ---------------------------------------------------------------------------
def test_negative_price_is_fatal(dirty_report) -> None:
    finding = _finding(dirty_report, "range[price]")
    assert finding is not None and finding.severity is Severity.FATAL


def test_negative_payment_value_is_fatal(dirty_report) -> None:
    """Caught by both the declared range and the named semantic rule."""
    assert _finding(dirty_report, "range[payment_value]") is not None
    finding = _finding(dirty_report, "payment_value_non_negative")
    assert finding is not None and finding.severity is Severity.FATAL


def test_unknown_payment_type_is_rejected(dirty_report) -> None:
    finding = _finding(dirty_report, "accepted_values[payment_type]")
    assert finding is not None and finding.severity is Severity.FATAL
    assert "pix" in " ".join(finding.sample)


def test_invalid_order_status_is_rejected(dirty_report) -> None:
    finding = _finding(dirty_report, "accepted_values[order_status]")
    assert finding is not None
    assert "entregue" in " ".join(finding.sample)


def test_malformed_review_score_is_fatal(dirty_report) -> None:
    """Scores of 7 and 0 are outside the 1-5 domain."""
    assert _finding(dirty_report, "accepted_values[review_score]") is not None
    finding = _finding(dirty_report, "review_score_in_range")
    assert finding is not None and finding.severity is Severity.FATAL
    assert finding.failing_rows == 2


def test_delivery_before_purchase_is_fatal(dirty_report) -> None:
    finding = _finding(dirty_report, "delivery_not_before_purchase")
    assert finding is not None and finding.severity is Severity.FATAL
    assert "ORD_D02" in " ".join(finding.sample)


def test_approval_before_purchase_is_a_warning(dirty_report) -> None:
    """Odd but survivable: ORD_D05 was approved before it was placed."""
    finding = _finding(dirty_report, "approval_not_before_purchase")
    assert finding is not None and finding.severity is Severity.WARNING


def test_review_answered_before_created_is_a_warning(dirty_report) -> None:
    finding = _finding(dirty_report, "review_answered_before_created")
    assert finding is not None and finding.severity is Severity.WARNING


def test_unknown_category_mapping_is_a_warning(dirty_report) -> None:
    finding = _finding(dirty_report, "unknown_category_mapping")
    assert finding is not None and finding.severity is Severity.WARNING
    assert "categoria_inexistente" in " ".join(finding.sample)


def test_out_of_range_coordinate_is_a_warning(dirty_report) -> None:
    """Staging filters these, so they must not stop the pipeline."""
    finding = _finding(dirty_report, "range[geolocation_lat]")
    assert finding is not None and finding.severity is Severity.WARNING


def test_dirty_fixture_does_not_pass(dirty_report) -> None:
    assert not dirty_report.passed(strict=False)
    assert len(dirty_report.fatal) >= 8


# ---------------------------------------------------------------------------
# Engine behaviour
# ---------------------------------------------------------------------------
def test_uncastable_value_is_reported_as_a_type_failure(registry: SourceRegistry) -> None:
    frame = pd.DataFrame(
        {
            "order_id": ["A", "B"],
            "payment_sequential": ["1", "not-a-number"],
            "payment_type": ["credit_card", "boleto"],
            "payment_installments": ["1", "1"],
            "payment_value": ["10.00", "20.00"],
        },
        dtype="string",
    )
    report = QualityEngine(registry).validate({"order_payments": frame})
    finding = _finding(report, "type_cast[payment_sequential]")
    assert finding is not None and finding.severity is Severity.FATAL


def test_missing_column_is_fatal(registry: SourceRegistry) -> None:
    frame = pd.DataFrame({"seller_id": ["S1"]}, dtype="string")
    report = QualityEngine(registry).validate({"sellers": frame})
    finding = _finding(report, "schema_missing_columns")
    assert finding is not None and finding.severity is Severity.FATAL


def test_unexpected_column_is_only_a_warning(registry: SourceRegistry, mini_frames) -> None:
    frame = mini_frames["sellers"].copy()
    frame["a_new_upstream_column"] = "x"
    report = QualityEngine(registry).validate({"sellers": frame})
    finding = _finding(report, "schema_unexpected_columns")
    assert finding is not None and finding.severity is Severity.WARNING


def test_report_serialises_for_persistence(dirty_report) -> None:
    frame = dirty_report.to_frame()
    assert list(frame.columns) == [
        "source_name",
        "rule_name",
        "severity",
        "message",
        "failing_rows",
        "sample_values",
    ]
    assert len(frame) == len(dirty_report.findings)


def test_validate_sources_logs_and_returns_report(mini_frames, registry) -> None:
    report = validate_sources(mini_frames, registry)
    assert report.row_counts["orders"] == 12
    assert report.passed(strict=False)
