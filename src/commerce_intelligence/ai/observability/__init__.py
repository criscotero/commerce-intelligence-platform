"""Structured logging, AI metrics and request correlation.

The question this package exists to answer is the one a reviewer asks about any
AI system: *how would you know, in production, that this got worse?*

Three pieces:

    logging.py  JSON log records with a request id on every line
    metrics.py  in-process counters and latency histograms, snapshot-able
    events.py   the one function the provider boundary calls per model request

There is no Prometheus client, no OpenTelemetry exporter and no tracing backend.
The metric surface is a plain in-process registry exposed at ``GET /ai/metrics``
in the shape a scraper expects, which is the smallest thing that makes the
system measurable without adding infrastructure the workload does not justify
(ADR-0017). The seam for swapping in a real exporter is
:func:`commerce_intelligence.ai.observability.metrics.get_metrics`.
"""

from __future__ import annotations

from commerce_intelligence.ai.observability.events import record_llm_call, record_workflow
from commerce_intelligence.ai.observability.logging import configure_logging, request_id_var
from commerce_intelligence.ai.observability.metrics import get_metrics

__all__ = [
    "configure_logging",
    "get_metrics",
    "record_llm_call",
    "record_workflow",
    "request_id_var",
]
