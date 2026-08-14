#!/usr/bin/env python
"""Run the evaluation suites.

    uv run python scripts/run_evals.py                    # every suite
    uv run python scripts/run_evals.py --suite retrieval  # one suite
    uv run python scripts/run_evals.py --json out.json    # machine-readable
    uv run python scripts/run_evals.py --strict           # non-zero exit on failure

The three deterministic suites - retrieval, sql_policy, triage - need no API key
and run in CI on every push. `ask` and `triage_extraction` measure model output;
without credentials they are reported as skipped rather than stubbed, because a
stubbed generation score is a number that looks like a result and is not.

Exit codes: 0 all good, 1 a suite failed (with --strict), 2 a usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table

from commerce_intelligence.ai.config import get_ai_settings
from commerce_intelligence.ai.evaluation.datasets import available_suites
from commerce_intelligence.ai.evaluation.runners import EvalReport, run_suite
from commerce_intelligence.ai.observability.logging import configure_logging

console = Console()

DETERMINISTIC = ("retrieval", "sql_policy", "triage")
LIVE = ("ask", "triage_extraction")


def _build_ask_workflow():  # type: ignore[no-untyped-def]
    """Construct the ask workflow against the configured warehouse.

    Imported lazily: the deterministic suites do not need a warehouse, and
    requiring one to run them would make the CI job depend on a built database.
    """
    from commerce_intelligence.ai.workflows.ask import AskWorkflow
    from commerce_intelligence.data.warehouse import build_warehouse

    return AskWorkflow(build_warehouse())


def _build_triage_workflow():  # type: ignore[no-untyped-def]
    from commerce_intelligence.ai.workflows.triage import TriageWorkflow

    return TriageWorkflow()


def _render(report: EvalReport) -> None:
    if report.skipped and not report.total:
        console.print(
            f"[yellow]SKIP[/yellow] {report.suite}: {report.skipped} case(s) - "
            f"{report.metrics.get('skipped_reason', 'skipped')}"
        )
        return

    status = "[green]PASS[/green]" if report.ok else "[red]FAIL[/red]"
    console.print(
        f"\n{status} [bold]{report.suite}[/bold]  "
        f"{report.passed}/{report.total} cases  ({report.pass_rate:.0%})"
    )

    if report.metrics:
        table = Table(show_header=False, box=None, padding=(0, 2, 0, 2))
        for key, value in report.metrics.items():
            if isinstance(value, dict):
                table.add_row(key, json.dumps(value, sort_keys=True))
            elif value is not None:
                table.add_row(key, str(value))
        console.print(table)

    for case in report.failures:
        console.print(f"  [red]x[/red] {case.case_id} [dim]({case.kind})[/dim]")
        for reason in case.reasons:
            console.print(f"      {reason}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--suite",
        action="append",
        choices=[*DETERMINISTIC, *LIVE],
        help="Suite to run. Repeatable. Default: all.",
    )
    parser.add_argument("--json", type=Path, help="Write the full report here.")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any suite fails. Used by CI.",
    )
    parser.add_argument("--top-k", type=int, help="Override retrieval top-k (for sweeps).")
    parser.add_argument("--log-level", default="WARNING")
    args = parser.parse_args()

    configure_logging(args.log_level, json_output=False)

    suites = args.suite or [*DETERMINISTIC, *LIVE]
    if not set(suites) & set(available_suites()) and not set(suites) & {"triage_extraction"}:
        console.print(f"[red]No matching suites. Available: {available_suites()}[/red]")
        return 2

    live_enabled = get_ai_settings().has_credentials
    if set(suites) & set(LIVE) and not live_enabled:
        console.print(
            "[yellow]COMMERCE_AI_API_KEY is not set: generation suites will be "
            "reported as skipped.[/yellow]"
        )

    reports: list[EvalReport] = []
    for name in suites:
        workflow = None
        if name in LIVE and live_enabled:
            try:
                workflow = _build_ask_workflow() if name == "ask" else _build_triage_workflow()
            except Exception as exc:
                console.print(f"[red]Could not build the {name} workflow: {exc}[/red]")
                continue
        report = run_suite(name, workflow=workflow, top_k=args.top_k)
        reports.append(report)
        _render(report)

    total_failed = sum(r.failed for r in reports)
    total_passed = sum(r.passed for r in reports)
    total_skipped = sum(r.skipped for r in reports)
    console.print(
        f"\n[bold]{total_passed} passed, {total_failed} failed, "
        f"{total_skipped} skipped[/bold] across {len(reports)} suite(s)"
    )

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps([r.as_dict() for r in reports], indent=2, default=str),
            encoding="utf-8",
        )
        console.print(f"Report written to {args.json}")

    return 1 if (args.strict and total_failed) else 0


if __name__ == "__main__":
    sys.exit(main())
