"""Source contract parsing and the assumptions encoded in it."""

from __future__ import annotations

import pytest
import yaml

from commerce_intelligence.data.contracts import (
    ColumnType,
    Severity,
    SourceRegistry,
    load_registry,
)

pytestmark = pytest.mark.unit

EXPECTED_SOURCES = {
    "customers",
    "geolocation",
    "orders",
    "order_items",
    "order_payments",
    "order_reviews",
    "products",
    "sellers",
    "product_category_translation",
}


def test_registry_declares_every_olist_entity(registry: SourceRegistry) -> None:
    assert set(registry.names) == EXPECTED_SOURCES


def test_dataset_is_described_as_brazilian(registry: SourceRegistry) -> None:
    """The scope claim must stay accurate; this dataset is one Brazilian marketplace."""
    assert registry.dataset.geography == "Brazil"
    assert not registry.dataset.distributed_with_repo


def test_primary_keys_match_the_real_olist_grains(registry: SourceRegistry) -> None:
    """These composite keys are the ones people get wrong."""
    assert registry["orders"].primary_key == ["order_id"]
    assert registry["order_items"].primary_key == ["order_id", "order_item_id"]
    assert registry["order_payments"].primary_key == ["order_id", "payment_sequential"]
    assert registry["order_reviews"].primary_key == ["review_id", "order_id"]
    assert registry["customers"].primary_key == ["customer_id"]


def test_geolocation_declares_no_primary_key_and_high_fan_out_risk(
    registry: SourceRegistry,
) -> None:
    geolocation = registry["geolocation"]
    assert geolocation.primary_key == []
    assert geolocation.fan_out_risk == "high"


def test_one_to_many_sources_are_flagged_as_fan_out_risks(registry: SourceRegistry) -> None:
    for name in ("order_items", "order_payments", "geolocation"):
        assert registry[name].fan_out_risk == "high", f"{name} must be flagged"


def test_foreign_keys_resolve_to_declared_columns(registry: SourceRegistry) -> None:
    """Validated at parse time; this asserts the wiring is actually present."""
    order_item_fks = {fk.column: fk.references for fk in registry["order_items"].foreign_keys}
    assert order_item_fks == {
        "order_id": "orders.order_id",
        "product_id": "products.product_id",
        "seller_id": "sellers.seller_id",
    }


def test_load_order_places_parents_before_children(registry: SourceRegistry) -> None:
    order = [contract.name for contract in registry.load_order()]
    assert order.index("customers") < order.index("orders")
    assert order.index("orders") < order.index("order_items")
    assert order.index("products") < order.index("order_items")
    assert order.index("sellers") < order.index("order_items")
    assert order.index("orders") < order.index("order_payments")
    assert order.index("orders") < order.index("order_reviews")


def test_monetary_columns_forbid_negatives(registry: SourceRegistry) -> None:
    assert registry["order_items"].columns["price"].min == 0.0
    assert registry["order_items"].columns["freight_value"].min == 0.0
    assert registry["order_payments"].columns["payment_value"].min == 0.0


def test_review_score_domain_is_declared(registry: SourceRegistry) -> None:
    assert registry["order_reviews"].columns["review_score"].accepted_values == [1, 2, 3, 4, 5]


def test_zip_prefixes_are_padded_to_five_digits(registry: SourceRegistry) -> None:
    """Leading zeros are destroyed by numeric inference and break geography joins."""
    for source, column in (
        ("customers", "customer_zip_code_prefix"),
        ("sellers", "seller_zip_code_prefix"),
        ("geolocation", "geolocation_zip_code_prefix"),
    ):
        spec = registry[source].columns[column]
        assert spec.pad_zeros == 5
        assert spec.type is ColumnType.STRING


def _severity(registry: SourceRegistry, source: str, rule_name: str) -> Severity:
    """Look up a declared rule's severity, failing loudly if the rule is absent."""
    rule = registry[source].rule(rule_name)
    assert rule is not None, f"{source} does not declare the rule {rule_name!r}"
    return rule.severity


def test_known_benign_anomalies_are_warnings_not_fatals(registry: SourceRegistry) -> None:
    """These occur in the real export; treating them as fatal makes it unloadable."""
    warning_rules = [
        ("orders", "delivered_orders_have_delivery_date"),
        ("order_payments", "zero_value_payment"),
        ("products", "unknown_category_mapping"),
        ("order_reviews", "empty_comment_message"),
    ]
    for source, rule_name in warning_rules:
        assert _severity(registry, source, rule_name) is Severity.WARNING


def test_integrity_breaking_conditions_are_fatal(registry: SourceRegistry) -> None:
    fatal_rules = [
        ("orders", "delivery_not_before_purchase"),
        ("order_payments", "payment_value_non_negative"),
        ("order_reviews", "review_score_in_range"),
    ]
    for source, rule_name in fatal_rules:
        assert _severity(registry, source, rule_name) is Severity.FATAL
    for fk in registry["order_items"].foreign_keys:
        assert fk.severity is Severity.FATAL


def test_customer_id_semantics_are_documented(registry: SourceRegistry) -> None:
    """The customer_id / customer_unique_id distinction must be written down."""
    description = registry["customers"].description.lower()
    assert "customer_unique_id" in description
    assert "not a person" in description or "order-scoped" in description


def test_unknown_column_in_contract_is_rejected(tmp_path) -> None:
    payload = {
        "dataset": {
            "name": "t",
            "publisher": "t",
            "source_url": "t",
            "license": "t",
            "geography": "Brazil",
            "period": "t",
        },
        "sources": {
            "a": {
                "file": "a.csv",
                "raw_table": "raw_a",
                "primary_key": ["missing_column"],
                "columns": {"id": {"type": "string"}},
            }
        },
    }
    path = tmp_path / "sources.yml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="primary key references unknown columns"):
        load_registry(path)


def test_unresolvable_foreign_key_is_rejected(tmp_path) -> None:
    payload = {
        "dataset": {
            "name": "t",
            "publisher": "t",
            "source_url": "t",
            "license": "t",
            "geography": "Brazil",
            "period": "t",
        },
        "sources": {
            "a": {
                "file": "a.csv",
                "raw_table": "raw_a",
                "columns": {"id": {"type": "string"}},
                "foreign_keys": [{"column": "id", "references": "nowhere.id"}],
            }
        },
    }
    path = tmp_path / "sources.yml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown source"):
        load_registry(path)
