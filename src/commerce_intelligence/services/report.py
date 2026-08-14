"""Rendering the analytical report.

Produces a Markdown summary plus one CSV per analytical question under the
artifacts directory. Artifacts are git-ignored: a committed report goes stale
the moment a model changes, and a stale number in a repository is worse than no
number. The command that regenerates it is in the README instead.

The report deliberately carries its interpretation contract in the output
itself, so a table cannot be copied out of it without the caveat travelling too.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from commerce_intelligence.data.warehouse import Warehouse
from commerce_intelligence.services.analytics_queries import available_queries, run_query
from commerce_intelligence.services.metrics import KpiSummary, core_kpis

logger = logging.getLogger(__name__)

_INTERPRETATION_CONTRACT = """\
## How to read this report

| Claim type | What it means here |
| --- | --- |
| **Descriptive** | A count, sum or average of what the loaded data contains. Every table below is descriptive unless stated otherwise. |
| **Correlation** | Two quantities move together in this sample. Reported as association only. |
| **Prediction** | A model output on unseen data, always reported with its evaluation metrics and its trivial baseline. |
| **Causal** | Not supported by this dataset. There is no experiment, no assignment mechanism and no instrument, so no table in this report establishes that one thing causes another. |

Two terminology rules are enforced throughout:

* **GMV, not revenue.** The dataset contains item prices and customer payments.
  It contains no commission, tax, refund or chargeback data, so Olist's
  recognised revenue cannot be derived from it (ADR-0004).
* **GMV at risk is exposure, not loss.** It measures how much trade co-occurs
  with a late delivery or a poor review. It does not measure money that would
  otherwise have been retained.

This is Brazilian marketplace data from a single operator, 2016-2018. It is not
a sample of Latin American e-commerce and conclusions do not generalise beyond
this marketplace.
"""


@dataclass
class ReportResult:
    """Where the report was written and what it contains."""

    markdown_path: Path
    csv_paths: list[Path]
    kpis: KpiSummary

    @property
    def artifact_count(self) -> int:
        return len(self.csv_paths) + 1


def _format_kpi_table(kpis: KpiSummary) -> str:
    def money(value: float | None) -> str:
        return "n/a" if value is None else f"R$ {value:,.2f}"

    def rate(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.1%}"

    def days(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.1f}"

    rows = [
        ("Scope", kpis.scope),
        ("Orders", f"{kpis.order_count:,}"),
        ("Distinct customers (customer_unique_id)", f"{kpis.customer_count:,}"),
        ("Item lines", f"{kpis.item_count:,}"),
        ("GMV", money(kpis.gross_merchandise_value)),
        ("Freight charged", money(kpis.freight_value)),
        ("Payment value", money(kpis.payment_value)),
        ("Average order value", money(kpis.average_order_value)),
        ("Freight-to-order ratio", rate(kpis.freight_to_order_ratio)),
        ("Delivered orders", f"{kpis.delivered_order_count:,}"),
        ("Late orders", f"{kpis.late_order_count:,}"),
        ("On-time delivery rate", rate(kpis.on_time_delivery_rate)),
        ("Late delivery rate", rate(kpis.late_delivery_rate)),
        ("Avg promised delivery (days)", days(kpis.avg_estimated_delivery_days)),
        ("Avg actual delivery (days)", days(kpis.avg_actual_delivery_days)),
        ("Avg delivery delay (days, + = late)", days(kpis.avg_delivery_delay_days)),
        ("Reviewed orders", f"{kpis.reviewed_order_count:,}"),
        ("Avg review score", days(kpis.avg_review_score)),
        ("Negative review rate (1-2 stars)", rate(kpis.negative_review_rate)),
        ("GMV at risk (exposure)", money(kpis.gmv_at_risk)),
        ("GMV at risk, share of GMV", rate(kpis.gmv_at_risk_share)),
    ]
    body = "\n".join(f"| {name} | {value} |" for name, value in rows)
    return "| Metric | Value |\n| --- | ---: |\n" + body


def _frame_to_markdown(frame: pd.DataFrame, max_rows: int = 10) -> str:
    if frame.empty:
        return "_No rows._"
    shown = frame.head(max_rows)
    header = "| " + " | ".join(str(c) for c in shown.columns) + " |"
    divider = "| " + " | ".join("---" for _ in shown.columns) + " |"
    lines = [
        "| " + " | ".join("" if pd.isna(v) else str(v) for v in row) + " |"
        for row in shown.itertuples(index=False)
    ]
    note = (
        f"\n\n_Showing {max_rows} of {len(frame)} rows; the full result is in the CSV._"
        if len(frame) > max_rows
        else ""
    )
    return "\n".join([header, divider, *lines]) + note


def render_report(
    warehouse: Warehouse,
    output_dir: Path,
    *,
    top_n: int = 10,
) -> ReportResult:
    """Build the Markdown report and the per-question CSV extracts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    data_dir = output_dir / "tables"
    data_dir.mkdir(parents=True, exist_ok=True)

    kpis = core_kpis(warehouse, valid_orders_only=True)
    generated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")

    sections: list[str] = [
        "# Commerce Intelligence Report",
        "",
        f"_Generated {generated_at} from the {warehouse.backend.value} warehouse._",
        "",
        _INTERPRETATION_CONTRACT,
        "",
        "## Core KPIs",
        "",
        _format_kpi_table(kpis),
        "",
    ]

    csv_paths: list[Path] = []
    for name, query in available_queries().items():
        frame = run_query(warehouse, name)
        csv_path = data_dir / f"{name}.csv"
        frame.to_csv(csv_path, index=False)
        csv_paths.append(csv_path)
        sections.extend(
            [
                f"## {query.question or name}",
                "",
                f"`sql/analytics/{name}.sql` -> `tables/{name}.csv`",
                "",
                _frame_to_markdown(frame, max_rows=top_n),
                "",
            ]
        )
        logger.info("Wrote %s (%s rows)", csv_path, len(frame))

    markdown_path = output_dir / "report.md"
    markdown_path.write_text("\n".join(sections), encoding="utf-8")
    logger.info("Wrote %s", markdown_path)

    return ReportResult(markdown_path=markdown_path, csv_paths=csv_paths, kpis=kpis)
