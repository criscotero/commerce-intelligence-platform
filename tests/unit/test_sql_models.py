"""SQL model tree: header parsing, grain declarations, dependency ordering.

The parser refuses a model without a declared grain. That rule is what keeps the
warehouse honest, so it is tested directly rather than assumed.
"""

from __future__ import annotations

import pytest

from commerce_intelligence.config.paths import Layer
from commerce_intelligence.data.sql_models import (
    SqlModel,
    TestKind,
    discover_models,
    parse_model,
    topological_order,
)
from commerce_intelligence.pipelines.analytics import _assertion_sql

pytestmark = pytest.mark.unit

EXPECTED_FACTS = {"fact_orders", "fact_order_items", "fact_payments", "fact_reviews"}
EXPECTED_DIMS = {
    "dim_customer",
    "dim_seller",
    "dim_product",
    "dim_category",
    "dim_date",
    "dim_geography",
}


def test_every_model_declares_a_grain(models: list[SqlModel]) -> None:
    for model in models:
        assert model.grain.strip(), f"{model.relation} has no @grain"
        assert "one row per" in model.grain.lower(), (
            f"{model.relation} grain should be phrased 'one row per ...', got {model.grain!r}"
        )


def test_expected_dimensional_model_set_exists(models: list[SqlModel]) -> None:
    names = {m.name for m in models}
    assert names >= EXPECTED_FACTS
    assert names >= EXPECTED_DIMS


def test_fact_grains_match_the_documented_contract(models: list[SqlModel]) -> None:
    by_name = {m.name: m for m in models}
    assert by_name["fact_orders"].grain == "one row per order_id"
    assert by_name["fact_order_items"].grain == "one row per (order_id, order_item_id)"
    assert by_name["fact_payments"].grain == "one row per (order_id, payment_sequential)"
    assert by_name["fact_reviews"].grain == "one row per (review_id, order_id)"


def test_every_model_has_at_least_one_assertion(models: list[SqlModel]) -> None:
    for model in models:
        assert model.tests, f"{model.relation} declares no @test"


def test_every_fact_and_dimension_asserts_its_key(models: list[SqlModel]) -> None:
    """A uniqueness assertion on the key is the machine-checkable form of the grain."""
    for model in models:
        if model.layer is not Layer.WAREHOUSE:
            continue
        kinds = {t.kind for t in model.tests}
        assert TestKind.UNIQUE in kinds, f"{model.relation} does not assert uniqueness"


def test_facts_assert_referential_integrity(models: list[SqlModel]) -> None:
    by_name = {m.name: m for m in models}
    for fact in EXPECTED_FACTS - {"fact_orders"}:
        kinds = {t.kind for t in by_name[fact].tests}
        assert TestKind.RELATIONSHIP in kinds, f"{fact} does not assert a relationship"


def test_dependencies_resolve_to_known_relations(models: list[SqlModel]) -> None:
    known = {m.relation for m in models}
    layers = {layer.value for layer in Layer}
    for model in models:
        for dependency in model.depends_on:
            schema = dependency.split(".", 1)[0]
            assert dependency in known or schema in layers, (
                f"{model.relation} depends on unknown relation {dependency}"
            )


def test_build_order_places_dependencies_first(models: list[SqlModel]) -> None:
    positions = {m.relation: i for i, m in enumerate(models)}
    for model in models:
        for dependency in model.depends_on:
            if dependency in positions:
                assert positions[dependency] < positions[model.relation], (
                    f"{model.relation} is built before its dependency {dependency}"
                )


def test_layers_are_built_in_order(models: list[SqlModel]) -> None:
    seen_layers = [m.layer for m in models]
    order = {layer: i for i, layer in enumerate(Layer.build_order())}
    ranks = [order[layer] for layer in seen_layers]
    assert ranks == sorted(ranks), "models must be grouped by layer in build order"


def test_only_dim_date_is_parameterised(models: list[SqlModel]) -> None:
    parameterised = {m.name: m.placeholders for m in models if m.placeholders}
    assert set(parameterised) == {"dim_date"}
    assert parameterised["dim_date"] == {"date_start", "date_end"}


def test_render_rejects_missing_parameters(models: list[SqlModel]) -> None:
    dim_date = next(m for m in models if m.name == "dim_date")
    with pytest.raises(KeyError, match="missing SQL parameters"):
        dim_date.render({})


def test_render_substitutes_parameters(models: list[SqlModel]) -> None:
    dim_date = next(m for m in models if m.name == "dim_date")
    rendered = dim_date.render({"date_start": "'2017-01-01'", "date_end": "'2017-12-31'"})
    assert "'2017-01-01'" in rendered
    assert "{{" not in rendered


# ---------------------------------------------------------------------------
# Parser rejections
# ---------------------------------------------------------------------------
def _write(tmp_path, layer: str, name: str, body: str):
    directory = tmp_path / layer
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.sql"
    path.write_text(body, encoding="utf-8")
    return path


def test_model_without_grain_is_rejected(tmp_path) -> None:
    path = _write(
        tmp_path,
        "staging",
        "stg_x",
        "/*\n@model stg_x\n@layer staging\n*/\nSELECT 1 AS a\n",
    )
    with pytest.raises(ValueError, match="missing required @grain"):
        parse_model(path)


def test_model_without_header_is_rejected(tmp_path) -> None:
    path = _write(tmp_path, "staging", "stg_x", "SELECT 1 AS a\n")
    with pytest.raises(ValueError, match="metadata header"):
        parse_model(path)


def test_model_name_must_match_filename(tmp_path) -> None:
    path = _write(
        tmp_path,
        "staging",
        "stg_x",
        "/*\n@model stg_y\n@layer staging\n@grain one row per a\n*/\nSELECT 1 AS a\n",
    )
    with pytest.raises(ValueError, match="file is named"):
        parse_model(path)


def test_layer_must_match_directory(tmp_path) -> None:
    path = _write(
        tmp_path,
        "staging",
        "stg_x",
        "/*\n@model stg_x\n@layer marts\n@grain one row per a\n*/\nSELECT 1 AS a\n",
    )
    with pytest.raises(ValueError, match="lives in directory"):
        parse_model(path)


def test_cyclic_dependencies_are_rejected(tmp_path) -> None:
    _write(
        tmp_path,
        "staging",
        "stg_a",
        "/*\n@model stg_a\n@layer staging\n@grain one row per a\n"
        "@depends_on staging.stg_b\n*/\nSELECT 1 AS a\n",
    )
    _write(
        tmp_path,
        "staging",
        "stg_b",
        "/*\n@model stg_b\n@layer staging\n@grain one row per b\n"
        "@depends_on staging.stg_a\n*/\nSELECT 1 AS b\n",
    )
    with pytest.raises(ValueError, match="Cyclic model dependency"):
        discover_models(tmp_path)


def test_unknown_assertion_kind_is_rejected(tmp_path) -> None:
    path = _write(
        tmp_path,
        "staging",
        "stg_x",
        "/*\n@model stg_x\n@layer staging\n@grain one row per a\n"
        "@test invented_check: a\n*/\nSELECT 1 AS a\n",
    )
    with pytest.raises(ValueError, match="unknown @test kind"):
        parse_model(path)


def test_topological_order_is_deterministic(models: list[SqlModel]) -> None:
    """Repeated ordering of the same set must not vary run to run."""
    first = [m.relation for m in topological_order(list(models))]
    second = [m.relation for m in topological_order(list(reversed(models)))]
    assert first == second


# ---------------------------------------------------------------------------
# Assertion SQL generation
# ---------------------------------------------------------------------------
def test_assertion_sql_rejects_unsafe_identifiers(models: list[SqlModel]) -> None:
    from commerce_intelligence.data.sql_models import ModelTest

    model = next(m for m in models if m.name == "fact_orders")
    with pytest.raises(ValueError, match="unsafe column name"):
        _assertion_sql(model, ModelTest(kind=TestKind.NOT_NULL, argument="a; DROP TABLE x"))


def test_row_count_assertion_requires_a_comparison(models: list[SqlModel]) -> None:
    from commerce_intelligence.data.sql_models import ModelTest

    model = next(m for m in models if m.name == "dim_date")
    with pytest.raises(ValueError, match="row_count expects"):
        _assertion_sql(model, ModelTest(kind=TestKind.ROW_COUNT, argument="lots"))


def test_accepted_values_assertion_casts_to_text(models: list[SqlModel]) -> None:
    """Integer and string domains must share one code path."""
    from commerce_intelligence.data.sql_models import ModelTest

    model = next(m for m in models if m.name == "fact_reviews")
    sql = _assertion_sql(
        model, ModelTest(kind=TestKind.ACCEPTED_VALUES, argument="review_score in (1|2|3)")
    )
    assert "CAST(review_score AS VARCHAR)" in sql
    assert "'1', '2', '3'" in sql
