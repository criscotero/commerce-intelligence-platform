"""Application services: metrics, named analytical queries, reporting."""

from commerce_intelligence.services.analytics_queries import (
    NamedQuery,
    available_queries,
    run_query,
)
from commerce_intelligence.services.metrics import (
    KpiSummary,
    MetricContract,
    MetricRegistry,
    core_kpis,
    get_metric_registry,
    load_metric_registry,
)
from commerce_intelligence.services.report import ReportResult, render_report

__all__ = [
    "KpiSummary",
    "MetricContract",
    "MetricRegistry",
    "NamedQuery",
    "ReportResult",
    "available_queries",
    "core_kpis",
    "get_metric_registry",
    "load_metric_registry",
    "render_report",
    "run_query",
]
