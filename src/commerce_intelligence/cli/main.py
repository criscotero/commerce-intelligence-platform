"""``commerce`` command-line interface.

Every long-running operation in the platform is reachable from here, and the
Makefile targets are thin wrappers around these commands rather than a second
implementation.

    commerce data validate            # contracts only, no warehouse needed
    commerce warehouse init | load
    commerce analytics build | test
    commerce metrics summary
    commerce query list | run NAME
    commerce nlp train | evaluate | signals
    commerce report
    commerce demo                     # the whole thing, over the fixtures
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from commerce_intelligence import __version__
from commerce_intelligence.cli.ai_commands import ai_app
from commerce_intelligence.config.paths import Layer
from commerce_intelligence.config.settings import Backend, Settings, get_settings
from commerce_intelligence.data.contracts import Severity, get_registry
from commerce_intelligence.data.quality import DataQualityError, QualityReport
from commerce_intelligence.data.sql_models import discover_models
from commerce_intelligence.data.warehouse import Warehouse, open_warehouse
from commerce_intelligence.pipelines.analytics import (
    WarehouseAssertionError,
    build_models,
    run_assertions,
)
from commerce_intelligence.pipelines.ingest import run_ingestion, validate_only
from commerce_intelligence.services.analytics_queries import available_queries, run_query
from commerce_intelligence.services.metrics import core_kpis, get_metric_registry
from commerce_intelligence.services.report import render_report

console = Console()

app = typer.Typer(
    name="commerce",
    help="Operational and customer-experience intelligence over the Olist dataset.",
    no_args_is_help=True,
    add_completion=False,
)
data_app = typer.Typer(name="data", help="Source contracts and validation.", no_args_is_help=True)
warehouse_app = typer.Typer(name="warehouse", help="Schemas and raw loading.", no_args_is_help=True)
analytics_app = typer.Typer(
    name="analytics", help="Model build and assertions.", no_args_is_help=True
)
metrics_app = typer.Typer(name="metrics", help="Metric contracts and KPIs.", no_args_is_help=True)
query_app = typer.Typer(name="query", help="Named analytical queries.", no_args_is_help=True)
nlp_app = typer.Typer(name="nlp", help="Portuguese review-text models.", no_args_is_help=True)

app.add_typer(data_app)
app.add_typer(warehouse_app)
app.add_typer(analytics_app)
app.add_typer(metrics_app)
app.add_typer(query_app)
app.add_typer(nlp_app)
app.add_typer(ai_app)

BackendOption = Annotated[
    Backend | None,
    typer.Option("--backend", "-b", help="Override the configured warehouse backend."),
]
SourceOption = Annotated[
    Path | None,
    typer.Option("--source", "-s", help="Directory holding the Olist CSVs."),
]
StrictOption = Annotated[
    bool,
    typer.Option("--strict/--no-strict", help="Treat WARNING findings as blocking."),
]

FIXTURE_DIR = Path("tests/fixtures/olist_mini")
NLP_FIXTURE = Path("tests/fixtures/nlp/reviews_pt.csv")


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level.upper(),
        format="%(levelname)-8s %(name)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )


def _settings(backend: Backend | None) -> Settings:
    settings = get_settings().with_backend(backend)
    _configure_logging(settings.log_level)
    return settings


def _print_findings(report: QualityReport) -> None:
    if not report.findings:
        console.print("[green]No data quality findings.[/green]")
        return
    table = Table(title="Data quality findings", show_lines=False)
    table.add_column("Severity")
    table.add_column("Source")
    table.add_column("Rule")
    table.add_column("Rows", justify="right")
    table.add_column("Message")
    for finding in report.findings:
        colour = "red" if finding.severity is Severity.FATAL else "yellow"
        # Rule names carry the column in brackets - `not_null[customer_id]` -
        # which Rich would otherwise parse as a style tag and silently drop,
        # hiding exactly the detail the reader needs.
        table.add_row(
            f"[{colour}]{finding.severity.value}[/{colour}]",
            escape(finding.source),
            escape(finding.rule),
            str(finding.failing_rows),
            escape(finding.message),
        )
    console.print(table)


def _print_frame(frame: object, title: str) -> None:
    import pandas as pd

    assert isinstance(frame, pd.DataFrame)
    table = Table(title=title)
    for column in frame.columns:
        table.add_column(str(column), overflow="fold")
    for row in frame.itertuples(index=False):
        table.add_row(*["" if pd.isna(v) else str(v) for v in row])
    console.print(table)


# invoke_without_command lets `--version` run without a subcommand; Click
# otherwise fails with "Missing command." before the callback is reached.
@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Annotated[bool, typer.Option("--version", help="Show the version and exit.")] = False,
) -> None:
    """Commerce Intelligence Platform CLI."""
    if version:
        console.print(f"commerce-intelligence-platform {__version__}")
        raise typer.Exit
    if ctx.invoked_subcommand is None:
        console.print(ctx.get_help())
        raise typer.Exit


# ---------------------------------------------------------------------------
# data
# ---------------------------------------------------------------------------
@data_app.command("validate")
def data_validate(
    source: SourceOption = None,
    strict: StrictOption = False,
) -> None:
    """Validate source CSVs against their declared contracts. Touches no database."""
    settings = _settings(None)
    directory = source or settings.raw_dir
    if not directory.is_dir():
        console.print(
            f"[yellow]No source directory at {directory}; falling back to the fixtures.[/yellow]"
        )
        directory = FIXTURE_DIR
    result = validate_only(directory, strict=strict)
    _print_findings(result.report)
    console.print(f"[bold]{result.report.summary()}[/bold] over {directory}")
    if not result.report.passed(strict=strict):
        raise typer.Exit(code=1)


@data_app.command("triage")
def data_triage(
    source: SourceOption = None,
    min_share: Annotated[
        float,
        typer.Option(
            "--min-share",
            help="Highlight findings affecting at least this share of the source rows.",
        ),
    ] = 0.001,
) -> None:
    """Report every data-quality finding as a share of its source volume.

    Severity triage is a judgement about *prevalence*, not about whether a rule
    fires at all. Eight orders marked delivered with no timestamp out of 99,441
    is a quirk of the export; eight thousand is a broken extract. This command
    prints the denominator next to every finding so that call is made from
    evidence, and flags anything above `--min-share` as needing a decision.
    """
    settings = _settings(None)
    directory = source or settings.raw_dir
    if not directory.is_dir():
        console.print(f"[red]No source directory at {directory}.[/red]")
        raise typer.Exit(code=1)

    result = validate_only(directory, strict=False)
    report = result.report

    if not report.findings:
        console.print(f"[green]No findings over {directory}.[/green]")
        return

    table = Table(title=f"Data quality triage - {directory}")
    table.add_column("Severity")
    table.add_column("Source")
    table.add_column("Rule", overflow="fold")
    table.add_column("Failing", justify="right")
    table.add_column("Of", justify="right")
    table.add_column("Share", justify="right")
    table.add_column("Decide?", justify="center")

    for finding in sorted(
        report.findings, key=lambda f: -_share(f.failing_rows, report.row_counts.get(f.source, 0))
    ):
        total = report.row_counts.get(finding.source, 0)
        share = _share(finding.failing_rows, total)
        colour = "red" if finding.severity is Severity.FATAL else "yellow"
        table.add_row(
            f"[{colour}]{finding.severity.value}[/{colour}]",
            escape(finding.source),
            escape(finding.rule),
            f"{finding.failing_rows:,}",
            f"{total:,}" if total else "-",
            f"{share:.3%}" if total else "-",
            "[bold]yes[/bold]" if share >= min_share else "",
        )
    console.print(table)
    console.print(
        f"[bold]{report.summary()}[/bold] over {directory}\n"
        "[dim]Rules marked 'yes' affect enough rows that their severity is a real "
        "decision: record the reasoning in configs/sources.yml alongside any change.[/dim]"
    )


def _share(failing: int, total: int) -> float:
    return failing / total if total else 0.0


@data_app.command("contracts")
def data_contracts() -> None:
    """List the declared source contracts and their grains."""
    registry = get_registry()
    table = Table(title=f"Source contracts - {registry.dataset.name}")
    table.add_column("Source")
    table.add_column("File")
    table.add_column("Primary key")
    table.add_column("Cols", justify="right")
    table.add_column("Fan-out risk")
    for contract in registry.load_order():
        table.add_row(
            contract.name,
            contract.file,
            ", ".join(contract.primary_key) or "(none)",
            str(len(contract.columns)),
            contract.fan_out_risk or "-",
        )
    console.print(table)


# ---------------------------------------------------------------------------
# warehouse
# ---------------------------------------------------------------------------
@warehouse_app.command("init")
def warehouse_init(backend: BackendOption = None) -> None:
    """Create the warehouse layers. Idempotent."""
    settings = _settings(backend)
    with open_warehouse(settings) as warehouse:
        warehouse.create_schemas()
    console.print(
        f"[green]Created schemas[/green] {', '.join(layer.value for layer in Layer)} "
        f"on {settings.warehouse_backend.value}"
    )


@warehouse_app.command("load")
def warehouse_load(
    backend: BackendOption = None,
    source: SourceOption = None,
    strict: StrictOption = False,
) -> None:
    """Validate and load the source CSVs into the raw layer."""
    settings = _settings(backend)
    directory = source or settings.raw_dir
    if not directory.is_dir():
        console.print(
            f"[yellow]No source directory at {directory}; falling back to the fixtures.[/yellow]"
        )
        directory = FIXTURE_DIR
    with open_warehouse(settings) as warehouse:
        try:
            result = run_ingestion(warehouse, directory, strict=strict)
        except DataQualityError as exc:
            _print_findings(exc.report)
            console.print("[red]Load aborted: source validation failed.[/red]")
            raise typer.Exit(code=1) from exc
    _print_findings(result.report)
    console.print(
        f"[green]Loaded {result.total_rows} rows[/green] across "
        f"{len(result.loaded_rows)} raw tables on {settings.warehouse_backend.value}"
    )


@warehouse_app.command("tables")
def warehouse_tables(backend: BackendOption = None) -> None:
    """List the tables present in each layer."""
    settings = _settings(backend)
    table = Table(title=f"Warehouse contents ({settings.warehouse_backend.value})")
    table.add_column("Layer")
    table.add_column("Table")
    table.add_column("Rows", justify="right")
    with open_warehouse(settings) as warehouse:
        for layer in Layer:
            for name in warehouse.list_tables(layer):
                table.add_row(layer.value, name, f"{warehouse.row_count(layer, name):,}")
    console.print(table)


# ---------------------------------------------------------------------------
# analytics
# ---------------------------------------------------------------------------
@analytics_app.command("build")
def analytics_build(
    backend: BackendOption = None,
    select: Annotated[
        list[str] | None,
        typer.Option("--select", help="Build only these models (dependencies are not built)."),
    ] = None,
) -> None:
    """Materialise the staging, warehouse and mart layers in dependency order."""
    settings = _settings(backend)
    with open_warehouse(settings) as warehouse:
        result = build_models(warehouse, select=select)

    table = Table(title="Built models")
    table.add_column("Model", overflow="fold")
    table.add_column("Rows", justify="right")
    table.add_column("Seconds", justify="right")
    table.add_column("Share", justify="right")
    for relation, rows in result.rows_by_model.items():
        seconds = result.seconds_by_model.get(relation, 0.0)
        share = seconds / result.total_seconds if result.total_seconds else 0.0
        table.add_row(relation, f"{rows:,}", f"{seconds:.3f}", f"{share:.1%}")
    console.print(table)
    console.print(
        f"[green]Built {result.model_count} models in {result.total_seconds:.2f}s.[/green]"
    )

    # Surface the tail explicitly: the indexing decision should be driven by
    # which models actually dominate the build, not by which look expensive.
    if result.total_seconds >= 1.0:
        console.print("\n[bold]Slowest models[/bold]")
        for relation, seconds, rows in result.slowest(5):
            console.print(f"  {seconds:7.3f}s  {relation}  ({rows:,} rows)")


@analytics_app.command("test")
def analytics_test(
    backend: BackendOption = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show passing assertions.")
    ] = False,
) -> None:
    """Run every declared model assertion."""
    settings = _settings(backend)
    with open_warehouse(settings) as warehouse:
        report = run_assertions(warehouse)

    if verbose or report.failures:
        table = Table(title="Model assertions")
        table.add_column("Result")
        table.add_column("Model")
        table.add_column("Assertion")
        table.add_column("Failing", justify="right")
        for result in report.results:
            if not verbose and result.passed:
                continue
            table.add_row(
                "[green]pass[/green]" if result.passed else "[red]FAIL[/red]",
                result.relation,
                escape(f"{result.kind.value}: {result.argument}"),
                str(result.failing_rows),
            )
        console.print(table)

    style = "green" if report.passed else "red"
    console.print(f"[{style}]{report.summary()}[/{style}]")
    if not report.passed:
        raise typer.Exit(code=1)


@analytics_app.command("models")
def analytics_models() -> None:
    """Show the model DAG with each model's declared grain."""
    table = Table(title="SQL models (build order)")
    table.add_column("#", justify="right")
    # Fold rather than truncate: a model name shortened to "warehouse.fact_ord…"
    # is useless in the one place the DAG is meant to be readable.
    table.add_column("Model", overflow="fold")
    table.add_column("Grain", overflow="fold")
    table.add_column("Depends on", overflow="fold")
    table.add_column("Tests", justify="right")
    for index, model in enumerate(discover_models(), start=1):
        table.add_row(
            str(index),
            model.relation,
            model.grain,
            "\n".join(model.depends_on) or "-",
            str(len(model.tests)),
        )
    console.print(table)


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------
@metrics_app.command("summary")
def metrics_summary(
    backend: BackendOption = None,
    all_orders: Annotated[
        bool,
        typer.Option("--all-orders", help="Include canceled and unavailable orders."),
    ] = False,
) -> None:
    """Print the core KPI table."""
    settings = _settings(backend)
    with open_warehouse(settings) as warehouse:
        kpis = core_kpis(warehouse, valid_orders_only=not all_orders)

    table = Table(title=f"Core KPIs ({kpis.scope})")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    for name, value in kpis.model_dump().items():
        if name == "scope":
            continue
        rendered = (
            "n/a"
            if value is None
            else (f"{value:,.4f}" if isinstance(value, float) else f"{value:,}")
        )
        table.add_row(name, rendered)
    console.print(table)
    console.print(
        "[dim]GMV is merchandise value, not recognised revenue. "
        "GMV at risk is exposure, not loss. See ADR-0004.[/dim]"
    )


@metrics_app.command("catalog")
def metrics_catalog() -> None:
    """List the metric contracts and their grains."""
    registry = get_metric_registry()
    table = Table(title=f"Metric catalogue (v{registry.version})")
    table.add_column("Metric")
    table.add_column("Grain")
    table.add_column("Source model")
    table.add_column("Unit")
    for metric in registry.metrics:
        table.add_row(metric.name, metric.grain, metric.source_model, metric.unit)
    console.print(table)


# ---------------------------------------------------------------------------
# query
# ---------------------------------------------------------------------------
@query_app.command("list")
def query_list() -> None:
    """List the named analytical queries and the questions they answer."""
    table = Table(title="Analytical queries")
    table.add_column("Name")
    table.add_column("Question", overflow="fold")
    for name, query in available_queries().items():
        table.add_row(name, query.question)
    console.print(table)


@query_app.command("run")
def query_run(
    name: Annotated[str, typer.Argument(help="Query name, as shown by `commerce query list`.")],
    backend: BackendOption = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Rows to display.")] = 15,
) -> None:
    """Run a named analytical query and print the result."""
    settings = _settings(backend)
    with open_warehouse(settings) as warehouse:
        try:
            frame = run_query(warehouse, name, limit=limit)
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
    _print_frame(frame, available_queries()[name].question or name)


# ---------------------------------------------------------------------------
# nlp
# ---------------------------------------------------------------------------
def _load_review_frame(warehouse: Warehouse | None, corpus: Path | None) -> tuple[object, str]:
    from commerce_intelligence.nlp.dataset import (
        load_reviews_from_csv,
        load_reviews_from_warehouse,
    )

    if corpus is not None:
        return load_reviews_from_csv(corpus), str(corpus)
    if warehouse is not None:
        frame = load_reviews_from_warehouse(warehouse)
        if len(frame) > 0:
            return frame, "warehouse.fact_reviews"
        console.print(
            "[yellow]No commented reviews in the warehouse; using the fixture corpus.[/yellow]"
        )
    return load_reviews_from_csv(NLP_FIXTURE), str(NLP_FIXTURE)


@nlp_app.command("train")
def nlp_train(
    backend: BackendOption = None,
    corpus: Annotated[
        Path | None, typer.Option("--corpus", help="CSV corpus; defaults to the warehouse.")
    ] = None,
    scheme: Annotated[
        str,
        typer.Option(
            "--scheme",
            help="Label scheme: three_class | binary_drop_neutral | binary_negative_vs_rest.",
        ),
    ] = "three_class",
    from_warehouse: Annotated[
        bool,
        typer.Option("--from-warehouse/--no-warehouse", help="Read reviews from the warehouse."),
    ] = True,
) -> None:
    """Train the TF-IDF + logistic regression sentiment baseline."""
    from commerce_intelligence.nlp.baseline import train_baseline
    from commerce_intelligence.nlp.dataset import build_dataset
    from commerce_intelligence.nlp.labels import get_scheme

    settings = _settings(backend)
    if corpus is None and from_warehouse:
        with open_warehouse(settings) as warehouse:
            frame, source = _load_review_frame(warehouse, None)
    else:
        frame, source = _load_review_frame(None, corpus)

    dataset = build_dataset(frame, scheme=get_scheme(scheme), source=source)  # type: ignore[arg-type]
    model = train_baseline(dataset)
    path = model.save(settings.artifacts_dir / "models")

    console.print(f"[green]Trained[/green] on {model.training_rows} rows from {source}")
    console.print(
        f"Label scheme: [bold]{dataset.scheme.name}[/bold] - {dataset.scheme.description}"
    )
    console.print(f"Saved to {path}")


@nlp_app.command("evaluate")
def nlp_evaluate(
    backend: BackendOption = None,
    corpus: Annotated[Path | None, typer.Option("--corpus")] = None,
    scheme: Annotated[str, typer.Option("--scheme")] = "three_class",
    from_warehouse: Annotated[bool, typer.Option("--from-warehouse/--no-warehouse")] = True,
    save: Annotated[bool, typer.Option("--save/--no-save", help="Write the metrics JSON.")] = True,
) -> None:
    """Train on the training split and report the full metric set on the held-out split."""
    from commerce_intelligence.nlp.baseline import evaluate_baseline, train_baseline
    from commerce_intelligence.nlp.dataset import build_dataset
    from commerce_intelligence.nlp.labels import get_scheme

    settings = _settings(backend)
    if corpus is None and from_warehouse:
        with open_warehouse(settings) as warehouse:
            frame, source = _load_review_frame(warehouse, None)
    else:
        frame, source = _load_review_frame(None, corpus)

    dataset = build_dataset(frame, scheme=get_scheme(scheme), source=source)  # type: ignore[arg-type]
    model = train_baseline(dataset)
    result, reference = evaluate_baseline(model, dataset)

    table = Table(title=f"{result.model_name} - {result.label_scheme} (n={result.n_samples})")
    table.add_column("Class")
    table.add_column("Precision", justify="right")
    table.add_column("Recall", justify="right")
    table.add_column("F1", justify="right")
    table.add_column("Support", justify="right")
    for metrics in result.per_class:
        table.add_row(
            metrics.label,
            f"{metrics.precision:.3f}",
            f"{metrics.recall:.3f}",
            f"{metrics.f1:.3f}",
            str(metrics.support),
        )
    console.print(table)
    console.print(f"[bold]model    [/bold] {result.headline()}")
    console.print(f"[dim]reference[/dim] {reference.headline()}")
    console.print("\n" + result.confusion_table())

    worst = result.worst_class()
    if worst is not None:
        console.print(f"\n[yellow]Lowest recall: {worst.label} ({worst.recall:.3f})[/yellow]")

    if save:
        path = result.save(settings.artifacts_dir / "evaluation" / f"sentiment_{scheme}.json")
        reference.save(settings.artifacts_dir / "evaluation" / f"majority_{scheme}.json")
        console.print(f"Saved metrics to {path}")


@nlp_app.command("signals")
def nlp_signals(
    backend: BackendOption = None,
    corpus: Annotated[Path | None, typer.Option("--corpus")] = None,
    from_warehouse: Annotated[bool, typer.Option("--from-warehouse/--no-warehouse")] = True,
) -> None:
    """Tag reviews with predicted dissatisfaction themes and print the distribution."""
    from commerce_intelligence.nlp.experience_signals import summarise_signals, tag_reviews

    settings = _settings(backend)
    if corpus is None and from_warehouse:
        with open_warehouse(settings) as warehouse:
            frame, source = _load_review_frame(warehouse, None)
    else:
        frame, source = _load_review_frame(None, corpus)

    tagged = tag_reviews(frame)  # type: ignore[arg-type]
    summary = summarise_signals(
        tagged["predicted_experience_theme"].tolist(),
        tagged["predicted_theme_confidence"].tolist(),
    )

    table = Table(title=f"Predicted dissatisfaction signals ({source})")
    table.add_column("Theme")
    table.add_column("Reviews", justify="right")
    table.add_column("Share", justify="right")
    table.add_column("Corroborated by delivery data", justify="right")
    for theme, count in sorted(summary.counts.items(), key=lambda kv: -kv[1]):
        table.add_row(
            theme,
            str(count),
            f"{summary.share(theme):.1%}",
            str(summary.corroborated.get(theme, 0)),
        )
    console.print(table)
    console.print(
        "[dim]These are predicted signals from a documented lexicon heuristic, not "
        "customer-stated reasons and not causal attributions.[/dim]"
    )


# ---------------------------------------------------------------------------
# report / demo
# ---------------------------------------------------------------------------
@app.command("report")
def report(
    backend: BackendOption = None,
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    """Render the analytical report and per-question CSV extracts."""
    settings = _settings(backend)
    target = output or settings.artifacts_dir / "report"
    with open_warehouse(settings) as warehouse:
        result = render_report(warehouse, target)
    console.print(f"[green]Wrote {result.artifact_count} artifacts[/green] to {target}")
    console.print(f"Report: {result.markdown_path}")


@app.command("demo")
def demo(
    backend: BackendOption = Backend.DUCKDB,
    source: SourceOption = None,
) -> None:
    """Run the whole platform over the fixtures: load, build, assert, summarise.

    This is the command a reviewer can run immediately after cloning, with no
    Kaggle download and no database to start.
    """
    settings = _settings(backend)
    directory = source or FIXTURE_DIR

    with open_warehouse(settings) as warehouse:
        console.rule("1/4  Ingest")
        ingestion = run_ingestion(warehouse, directory)
        _print_findings(ingestion.report)
        console.print(f"Loaded {ingestion.total_rows} rows into the raw layer.")

        console.rule("2/4  Build")
        build = build_models(warehouse)
        console.print(f"Built {build.model_count} models.")

        console.rule("3/4  Assert")
        assertions = run_assertions(warehouse)
        style = "green" if assertions.passed else "red"
        console.print(f"[{style}]{assertions.summary()}[/{style}]")
        for failure in assertions.failures:
            console.print(f"  [red]{failure}[/red]")

        console.rule("4/4  Metrics")
        kpis = core_kpis(warehouse)
        table = Table(title=f"Core KPIs ({kpis.scope})")
        table.add_column("Metric")
        table.add_column("Value", justify="right")
        for name, value in kpis.model_dump().items():
            if name == "scope":
                continue
            rendered = (
                "n/a"
                if value is None
                else (f"{value:,.4f}" if isinstance(value, float) else f"{value:,}")
            )
            table.add_row(name, rendered)
        console.print(table)

    if not assertions.passed:
        raise WarehouseAssertionError(assertions)


if __name__ == "__main__":  # pragma: no cover
    app()
