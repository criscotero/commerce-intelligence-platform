"""End-to-end smoke tests through the public entry points.

Everything here goes through the CLI or the pipeline functions a user actually
invokes, over the fixture dataset, with no network and no external services.
This is the suite that answers "does a fresh clone work".
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from commerce_intelligence.cli.main import app
from commerce_intelligence.data.warehouse import DuckDBWarehouse, Warehouse
from commerce_intelligence.nlp.baseline import (
    SentimentBaseline,
    evaluate_baseline,
    train_baseline,
)
from commerce_intelligence.nlp.dataset import build_dataset, load_reviews_from_warehouse
from commerce_intelligence.nlp.labels import get_scheme
from commerce_intelligence.pipelines.analytics import build_and_test
from commerce_intelligence.pipelines.ingest import run_ingestion
from commerce_intelligence.services.report import render_report
from tests.conftest import DIRTY_DIR, MINI_DIR, NLP_CORPUS

pytestmark = pytest.mark.smoke

runner = CliRunner()


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rich sizes its tables to the terminal; pin it so assertions are stable."""
    monkeypatch.setenv("COLUMNS", "200")


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------
def test_full_pipeline_on_a_fresh_warehouse() -> None:
    """Ingest, build and assert from nothing, exactly as `make demo` does."""
    warehouse = DuckDBWarehouse(":memory:")
    try:
        ingestion = run_ingestion(warehouse, MINI_DIR)
        assert ingestion.total_rows == 100
        assert not ingestion.report.fatal

        report = build_and_test(warehouse)
        assert report.passed
        assert len(report.results) >= 90
    finally:
        warehouse.close()


def test_pipeline_refuses_to_load_broken_sources() -> None:
    """A fatal violation must stop the load, leaving the warehouse untouched."""
    from commerce_intelligence.data.quality import DataQualityError

    warehouse = DuckDBWarehouse(":memory:")
    try:
        with pytest.raises(DataQualityError) as excinfo:
            run_ingestion(warehouse, DIRTY_DIR)
        assert excinfo.value.report.fatal
        # Findings are still persisted so the failure is diagnosable.
        findings = warehouse.fetch_df("SELECT * FROM quality.source_findings")
        assert not findings.empty
        assert warehouse.list_tables("staging") == []
    finally:
        warehouse.close()


def test_report_is_rendered_with_its_interpretation_contract(
    built_warehouse: Warehouse, tmp_path
) -> None:
    result = render_report(built_warehouse, tmp_path / "report")
    assert result.markdown_path.is_file()
    assert len(result.csv_paths) >= 6

    text = result.markdown_path.read_text(encoding="utf-8")
    for required in ("Descriptive", "Correlation", "Causal", "GMV, not revenue", "Brazilian"):
        assert required in text, f"the report must state: {required}"
    assert "Core KPIs" in text

    for path in result.csv_paths:
        assert path.is_file() and path.stat().st_size > 0


# ---------------------------------------------------------------------------
# NLP
# ---------------------------------------------------------------------------
def test_sentiment_baseline_trains_and_beats_the_trivial_reference(nlp_corpus) -> None:
    dataset = build_dataset(nlp_corpus, scheme=get_scheme("three_class"), source="fixture")
    model = train_baseline(dataset)
    result, reference = evaluate_baseline(model, dataset)

    assert result.n_samples > 0
    assert set(result.labels) == {"negative", "neutral", "positive"}
    assert len(result.per_class) == 3
    assert result.macro_f1 > reference.macro_f1, (
        "the baseline must beat always-predicting-the-majority-class"
    )
    # A weak but non-trivial bar: this is a 54-row synthetic corpus, and
    # claiming more would misrepresent what the fixture can demonstrate.
    assert result.macro_f1 > 0.4


def test_model_round_trips_through_disk(nlp_corpus, tmp_path) -> None:
    dataset = build_dataset(nlp_corpus, source="fixture")
    model = train_baseline(dataset)
    texts = dataset.test[dataset.text_column].tolist()
    before = model.predict(texts)

    path = model.save(tmp_path / "models")
    reloaded = SentimentBaseline.load(path)

    assert reloaded.predict(texts) == before, "a reloaded model must predict identically"
    assert reloaded.label_scheme == model.label_scheme


def test_preprocessing_is_bundled_in_the_pipeline(nlp_corpus) -> None:
    """Raw, un-normalised text must be accepted at inference time."""
    dataset = build_dataset(nlp_corpus, source="fixture")
    model = train_baseline(dataset)
    predictions = model.predict(
        ["PÉSSIMO!!! O produto atrasou 20 dias.", "Adorei, chegou super rápido :)"]
    )
    assert len(predictions) == 2
    assert all(p in dataset.classes for p in predictions)


def test_every_label_scheme_trains(nlp_corpus) -> None:
    for scheme_name in ("three_class", "binary_drop_neutral", "binary_negative_vs_rest"):
        dataset = build_dataset(nlp_corpus, scheme=get_scheme(scheme_name), source="fixture")
        model = train_baseline(dataset)
        result, _ = evaluate_baseline(model, dataset)
        assert result.label_scheme == scheme_name
        assert result.confusion_matrix


def test_nlp_runs_on_warehouse_review_text(built_warehouse: Warehouse) -> None:
    """The warehouse path is the one used in production, so it is smoke-tested too."""
    frame = load_reviews_from_warehouse(built_warehouse)
    assert not frame.empty
    assert "review_comment_message" in frame.columns
    assert "delivery_delay_days" in frame.columns, "delivery context must travel with the text"

    from commerce_intelligence.nlp.experience_signals import tag_reviews

    tagged = tag_reviews(frame)
    assert "predicted_experience_theme" in tagged.columns
    assert len(tagged) == len(frame)


def test_training_is_reproducible(nlp_corpus) -> None:
    """Same corpus, same seed, same predictions."""
    first = train_baseline(build_dataset(nlp_corpus, source="fixture"))
    second = train_baseline(build_dataset(nlp_corpus, source="fixture"))
    sample = ["produto atrasou muito", "chegou rapido e perfeito", "veio quebrado"]
    assert first.predict(sample) == second.predict(sample)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def test_cli_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "commerce-intelligence-platform" in result.stdout


def test_cli_data_validate_on_fixtures() -> None:
    result = runner.invoke(app, ["data", "validate", "--source", str(MINI_DIR)])
    assert result.exit_code == 0, result.stdout


def test_cli_data_validate_fails_on_broken_sources() -> None:
    result = runner.invoke(app, ["data", "validate", "--source", str(DIRTY_DIR)])
    assert result.exit_code == 1
    assert "fatal" in result.stdout


def test_cli_strict_mode_rejects_warnings() -> None:
    result = runner.invoke(app, ["data", "validate", "--source", str(MINI_DIR), "--strict"])
    assert result.exit_code == 1


def test_cli_contracts_and_models_are_listable() -> None:
    contracts = runner.invoke(app, ["data", "contracts"])
    assert contracts.exit_code == 0
    assert "order_items" in contracts.stdout

    models = runner.invoke(app, ["analytics", "models"])
    assert models.exit_code == 0
    assert "fact_orders" in models.stdout
    assert "one row per" in models.stdout


def test_cli_triage_reports_findings_as_a_share_of_source_volume() -> None:
    """Severity triage is a judgement about prevalence, so the denominator must show."""
    result = runner.invoke(app, ["data", "triage", "--source", str(DIRTY_DIR)])
    assert result.exit_code == 0, result.stdout
    assert "Failing" in result.stdout and "Share" in result.stdout
    assert "%" in result.stdout


def test_cli_rule_names_survive_rich_markup() -> None:
    """Regression: Rich parsed `not_null[customer_id]` as a style tag and ate it.

    The bracketed part names the column the rule fired on - the single most
    useful field when triaging - so losing it silently made the output worse
    than useless.
    """
    result = runner.invoke(app, ["data", "triage", "--source", str(DIRTY_DIR)])
    assert "not_null[customer_id]" in result.stdout
    assert "accepted_values[payment_type]" in result.stdout
    assert "foreign_key[order_id]" in result.stdout


def test_cli_build_reports_per_model_timings() -> None:
    """Indexing decisions must be driven by measurement, so the build must measure."""
    result = runner.invoke(app, ["analytics", "models"])
    assert result.exit_code == 0

    warehouse = DuckDBWarehouse(":memory:")
    try:
        run_ingestion(warehouse, MINI_DIR)
        from commerce_intelligence.pipelines.analytics import build_models

        build = build_models(warehouse)
        assert build.seconds_by_model, "the build must record per-model timings"
        assert set(build.seconds_by_model) == set(build.rows_by_model)
        assert all(seconds >= 0 for seconds in build.seconds_by_model.values())
        assert build.total_seconds == pytest.approx(sum(build.seconds_by_model.values()))

        slowest = build.slowest(3)
        assert len(slowest) == 3
        assert [entry[1] for entry in slowest] == sorted(
            (entry[1] for entry in slowest), reverse=True
        )
    finally:
        warehouse.close()


def test_cli_metrics_catalog_lists_contracts() -> None:
    result = runner.invoke(app, ["metrics", "catalog"])
    assert result.exit_code == 0
    assert "gmv" in result.stdout


def test_cli_query_list_shows_questions() -> None:
    result = runner.invoke(app, ["query", "list"])
    assert result.exit_code == 0
    assert "seller" in result.stdout.lower()


def test_cli_demo_runs_the_whole_platform(tmp_path, monkeypatch) -> None:
    """The command a reviewer runs first must work from a clean state."""
    monkeypatch.setenv("COMMERCE_DUCKDB_PATH", str(tmp_path / "demo.duckdb"))
    monkeypatch.setenv("COMMERCE_WAREHOUSE_BACKEND", "duckdb")
    from commerce_intelligence.config.settings import get_settings

    get_settings.cache_clear()
    try:
        result = runner.invoke(app, ["demo", "--source", str(MINI_DIR)])
        assert result.exit_code == 0, result.stdout
        assert "0 failed" in result.stdout
        assert "gross_merchandise_value" in result.stdout
    finally:
        get_settings.cache_clear()


def test_cli_nlp_evaluate_reports_the_full_metric_set(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("COMMERCE_ARTIFACTS_DIR", str(tmp_path))
    from commerce_intelligence.config.settings import get_settings

    get_settings.cache_clear()
    try:
        result = runner.invoke(
            app,
            ["nlp", "evaluate", "--corpus", str(NLP_CORPUS), "--no-warehouse"],
        )
        assert result.exit_code == 0, result.stdout
        for metric in ("accuracy", "macro_f1", "weighted_f1"):
            assert metric in result.stdout
        assert "Precision" in result.stdout and "Recall" in result.stdout
        assert "true \\ pred" in result.stdout

        payload = json.loads(
            (tmp_path / "evaluation" / "sentiment_three_class.json").read_text(encoding="utf-8")
        )
        assert payload["macro_f1"] > 0
        assert payload["confusion_matrix"]
    finally:
        get_settings.cache_clear()


def test_cli_nlp_signals_labels_output_as_predictions(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("COMMERCE_ARTIFACTS_DIR", str(tmp_path))
    from commerce_intelligence.config.settings import get_settings

    get_settings.cache_clear()
    try:
        result = runner.invoke(
            app, ["nlp", "signals", "--corpus", str(NLP_CORPUS), "--no-warehouse"]
        )
        assert result.exit_code == 0, result.stdout
        assert "predicted signals" in result.stdout.lower()
        assert "not" in result.stdout.lower() and "causal" in result.stdout.lower()
    finally:
        get_settings.cache_clear()
