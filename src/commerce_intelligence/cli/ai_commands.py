"""``commerce ai`` — the AI layer from the command line.

Mounted onto the existing CLI rather than shipped as a separate tool, because
the operational questions are the same ones: what does this system do, what did
it cost, and why did it answer that way.

Most of these commands make no API call at all. `catalogue`, `triage-rate`,
`evals` and `config` are pure inspection over deterministic code, and being able
to answer "what would this cost" and "why did retrieval pick that" for free is
most of what makes the system operable.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.syntax import Syntax
from rich.table import Table

console = Console()

ai_app = typer.Typer(
    name="ai",
    help="Question answering, review triage, retrieval inspection and evaluation.",
    no_args_is_help=True,
)


@ai_app.command("ask")
def ask(
    question: Annotated[str, typer.Argument(help="An analytical question about the warehouse.")],
    rows: Annotated[int, typer.Option("--rows", "-n", help="Row limit.")] = 20,
    show_sql: Annotated[bool, typer.Option("--sql/--no-sql")] = True,
) -> None:
    """Answer a natural-language question against the warehouse.

    Requires a built warehouse. Without COMMERCE_AI_API_KEY the stub transport
    responds, which exercises the pipeline but does not produce a real answer -
    the output says so rather than pretending otherwise.
    """
    from commerce_intelligence.ai.workflows.ask import AskWorkflow
    from commerce_intelligence.data.warehouse import open_warehouse

    with open_warehouse() as warehouse:
        result = asyncio.run(AskWorkflow(warehouse).run(question, row_limit=rows))

    colour = {"answered": "green", "degraded": "yellow", "refused": "yellow", "failed": "red"}
    console.print(
        f"[{colour.get(result.status, 'white')}]{result.status.upper()}[/] "
        f"[dim]{result.request_id} · {result.latency_ms:.0f}ms"
        + (f" · ~${result.estimated_cost_usd:.5f}" if result.estimated_cost_usd else "")
        + "[/dim]"
    )

    if result.refusal_reason:
        console.print(f"\n{result.refusal_reason}")
    if result.guardrail_violations:
        console.print("\n[red]Guardrail violations:[/red]")
        for violation in result.guardrail_violations:
            console.print(f"  · {violation}")
    if result.answer:
        console.print(f"\n{result.answer}")
    for caveat in result.caveats:
        console.print(f"[dim]  caveat: {caveat}[/dim]")
    for assumption in result.assumptions:
        console.print(f"[dim]  assumed: {assumption}[/dim]")

    if show_sql and result.sql:
        console.print()
        console.print(Syntax(result.sql, "sql", theme="ansi_dark", word_wrap=True))

    if result.rows:
        table = Table(
            title=f"{result.row_count} row(s)" + (" (truncated)" if result.truncated else "")
        )
        for column in result.rows[0]:
            table.add_column(column, overflow="fold")
        for row in result.rows[:rows]:
            table.add_row(*("" if v is None else str(v) for v in row.values()))
        console.print(table)

    if result.sources:
        console.print(f"\n[dim]Grounded on: {', '.join(result.sources)}[/dim]")


@ai_app.command("triage")
def triage(
    text: Annotated[str, typer.Argument(help="Review comment, in Portuguese.")],
    score: Annotated[int | None, typer.Option("--score", min=1, max=5)] = None,
) -> None:
    """Triage one review comment.

    Prints the routing decision first. When it says the review was resolved
    locally, no model was called and nothing was billed.
    """
    from commerce_intelligence.ai.workflows.triage import TriageWorkflow

    result = asyncio.run(TriageWorkflow().run_one(review_id="cli", text=text, review_score=score))

    verdict = (
        "[yellow]escalated[/yellow]" if result.escalated else "[green]resolved locally[/green]"
    )
    console.print(f"{verdict} [dim]({result.decision.reason})[/dim]")
    console.print(f"tagger theme: {result.tagger_theme}")
    if result.tagger_evidence:
        console.print(f"[dim]tagger evidence: {', '.join(result.tagger_evidence)}[/dim]")

    if not result.escalated:
        console.print("[dim]No model call was made.[/dim]")
        return

    if result.degraded:
        console.print(
            f"[yellow]Extraction unavailable ({result.error}); tagger output stands.[/yellow]"
        )
        return

    if result.aspects:
        table = Table("theme", "sentiment", "confidence", "evidence (verbatim)")
        for aspect in result.aspects:
            table.add_row(
                aspect.theme.value,
                aspect.sentiment.value,
                f"{aspect.confidence:.2f}",
                aspect.evidence_pt,
            )
        console.print(table)
    else:
        console.print("[dim]No aspects extracted.[/dim]")

    if result.contradicts_operational_facts:
        console.print("[yellow]Customer's claim disagrees with the delivery record.[/yellow]")
    if result.unresolved:
        console.print(f"[dim]unresolved: {result.unresolved}[/dim]")
    if result.dropped_ungrounded:
        console.print(
            f"[red]{len(result.dropped_ungrounded)} aspect(s) discarded: evidence not "
            f"found verbatim in the source.[/red]"
        )


@ai_app.command("catalogue")
def catalogue(
    query: Annotated[
        str | None, typer.Option("--query", "-q", help="Show what this retrieves.")
    ] = None,
    top_k: Annotated[int | None, typer.Option("--top-k")] = None,
) -> None:
    """Inspect the retrieval corpus, or what a query retrieves from it.

    Makes no API call. This is the first debugging step for a surprising
    answer: a bad answer over the wrong documents and a bad answer over the
    right ones have completely different causes.
    """
    from commerce_intelligence.ai.exceptions import NoRelevantContextError
    from commerce_intelligence.ai.retrieval.ingestion import build_catalogue
    from commerce_intelligence.ai.retrieval.query_expansion import explain
    from commerce_intelligence.ai.retrieval.retriever import get_retriever

    documents = build_catalogue()

    if query is None:
        counts: dict[str, int] = {}
        for document in documents:
            counts[document.kind] = counts.get(document.kind, 0) + 1
        console.print(f"[bold]{len(documents)} documents[/bold], generated from sql/ and configs/")
        for kind, count in sorted(counts.items()):
            console.print(f"  {kind:10} {count}")
        console.print(
            "\n[dim]The corpus is derived, not hand-maintained: change a .sql file "
            "and the document changes on the next process start.[/dim]"
        )
        return

    if expansions := explain(query):
        console.print(
            "[dim]query expanded: "
            + "; ".join(f"{k} -> {', '.join(v)}" for k, v in expansions.items())
            + "[/dim]"
        )

    try:
        result = get_retriever().retrieve(query, top_k=top_k)
    except NoRelevantContextError as exc:
        console.print(f"[yellow]REFUSED[/yellow] {exc}")
        raise typer.Exit(0) from None

    table = Table(title=f"Retrieved for: {query}")
    table.add_column("score", justify="right")
    table.add_column("document")
    table.add_column("title", overflow="fold")
    for scored in sorted(result.documents, key=lambda d: -d.score):
        table.add_row(
            "pinned" if scored.pinned else f"{scored.score:.3f}",
            scored.document.doc_id,
            scored.document.title,
        )
    console.print(table)
    console.print(f"context: {len(result.context)} chars, {result.latency_ms:.2f}ms")
    console.print(
        f"[dim]tables this authorises: {', '.join(sorted(result.allowed_relations))}[/dim]"
    )


@ai_app.command("triage-rate")
def triage_rate(
    corpus: Annotated[Path, typer.Option("--corpus", help="CSV with a review text column.")] = Path(
        "tests/fixtures/nlp/reviews_pt.csv"
    ),
) -> None:
    """Report what share of a corpus would reach the model, and what that costs.

    No API calls. The router is deterministic code, so the cost of a threshold
    change is knowable before it is paid.
    """
    import subprocess
    import sys

    # Delegates to the benchmark script rather than duplicating its cost model,
    # so the number quoted in the docs and the number printed here cannot drift.
    raise typer.Exit(
        subprocess.call(
            [sys.executable, "scripts/benchmark.py", "triage-rate", "--corpus", str(corpus)]
        )
    )


@ai_app.command("evals")
def evals(
    suite: Annotated[list[str] | None, typer.Option("--suite", "-s")] = None,
    strict: Annotated[bool, typer.Option("--strict", help="Exit non-zero on failure.")] = False,
) -> None:
    """Run the evaluation suites.

    The deterministic suites need no API key. Generation suites are reported as
    skipped without one, rather than stubbed.
    """
    import subprocess
    import sys

    command = [sys.executable, "scripts/run_evals.py"]
    for name in suite or []:
        command += ["--suite", name]
    if strict:
        command.append("--strict")
    raise typer.Exit(subprocess.call(command))


@ai_app.command("config")
def show_config(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show the effective AI configuration. Never prints the API key."""
    from commerce_intelligence.ai.config import (
        get_ai_settings,
        get_app_config,
        get_model_registry,
        get_retrieval_config,
    )
    from commerce_intelligence.ai.prompts import load_all

    registry = get_model_registry()
    payload = {
        "provider_configured": get_ai_settings().has_credentials,
        "models": {
            task: registry.resolve(task).model_dump(exclude={"reason"})
            for task in sorted(registry.tasks)
        },
        "prompts": {name: template.version for name, template in sorted(load_all().items())},
        "retrieval": get_retrieval_config().retrieval.model_dump(),
        "app": get_app_config().model_dump(),
    }

    if as_json:
        console.print_json(json.dumps(payload, default=str))
        return

    if not payload["provider_configured"]:
        console.print(
            "[yellow]No COMMERCE_AI_API_KEY: the stub transport is in use. "
            "Retrieval, guardrails, routing and the deterministic evals all work; "
            "generated answers do not.[/yellow]\n"
        )

    table = Table(title="Model routing")
    for column in ("task", "model", "effort", "max tokens", "timeout"):
        table.add_column(column)
    for task in sorted(registry.tasks):
        spec = registry.resolve(task)
        table.add_row(
            task,
            spec.model,
            spec.effort or "-",
            str(spec.max_output_tokens),
            f"{spec.timeout_seconds:.0f}s",
        )
    console.print(table)

    table = Table(title="Prompt versions")
    table.add_column("prompt")
    table.add_column("version")
    for name, template in sorted(load_all().items()):
        table.add_row(name, template.version)
    console.print(table)


@ai_app.command("boundaries")
def boundaries() -> None:
    """List the security invariants and where each one is enforced."""
    from commerce_intelligence.ai.security.policies import describe_boundaries

    table = Table(title="Enforced boundaries")
    table.add_column("invariant")
    table.add_column("statement", overflow="fold")
    table.add_column("enforced in", overflow="fold")
    for boundary in describe_boundaries():
        table.add_row(boundary.name, boundary.statement, boundary.enforced_in)
    console.print(table)
    console.print(
        "\n[dim]Every one of these is code the model cannot reach. None depends "
        "on a prompt saying the right thing.[/dim]"
    )
