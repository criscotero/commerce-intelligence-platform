"""In-process AI metrics: counters, sums and latency percentiles.

Deliberately small. A Prometheus client library would add a dependency and a
scrape endpoint contract for a workload that, at this scale, is better served by
a dict behind a lock and a JSON snapshot. What matters for the portfolio claim
is not which library is used but that the right *things* are counted:

    llm_requests_total          by task, model and outcome
    llm_tokens_total            input / output / cached, by model
    llm_cost_usd_total          estimated, by model
    llm_latency_ms              P50 / P95 / P99, by task
    llm_retries_total           schema-validation retries, by task
    guardrail_rejections_total  by violation kind
    retrieval_latency_ms        P50 / P95 / P99
    workflow_runs_total         by workflow and outcome, including fallbacks

The seam for a real exporter is :func:`get_metrics`: swap the registry class and
every call site keeps working.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any

# Latency samples retained per series. A bounded reservoir keeps memory flat in
# a long-lived process; percentiles over the most recent window are what an
# operator actually wants anyway, since a P99 polluted by yesterday's incident
# is not actionable.
_MAX_SAMPLES = 1024


def _label_key(labels: dict[str, str]) -> str:
    """Stable string key for a label set. Sorted so ordering never forks a series."""
    return ",".join(f"{k}={v}" for k, v in sorted(labels.items()))


class MetricRegistry:
    """Thread-safe counters, sums and latency reservoirs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        self._latencies: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))

    def increment(self, name: str, value: float = 1.0, **labels: str) -> None:
        """Add to a counter. Also used for sums (tokens, cost)."""
        with self._lock:
            self._counters[name][_label_key(labels)] += value

    def observe(self, name: str, value_ms: float, **labels: str) -> None:
        """Record a latency sample."""
        with self._lock:
            samples = self._latencies[name][_label_key(labels)]
            samples.append(value_ms)
            if len(samples) > _MAX_SAMPLES:
                # Drop the oldest half rather than one at a time: amortises the
                # list copy instead of paying it on every observation past the
                # cap, which would make the hot path O(n).
                del samples[: _MAX_SAMPLES // 2]

    def snapshot(self) -> dict[str, Any]:
        """A JSON-serialisable view of everything recorded so far."""
        with self._lock:
            counters = {name: dict(series) for name, series in self._counters.items() if series}
            latencies = {
                name: {
                    labels: _percentiles(samples) for labels, samples in series.items() if samples
                }
                for name, series in self._latencies.items()
            }
        return {
            "counters": counters,
            "latency_ms": {name: series for name, series in latencies.items() if series},
        }

    def reset(self) -> None:
        """Clear everything. Used between test cases and between eval runs."""
        with self._lock:
            self._counters.clear()
            self._latencies.clear()


def _percentiles(samples: list[float]) -> dict[str, float]:
    """P50/P95/P99 plus count and mean, from a sorted copy.

    Nearest-rank rather than interpolated: with reservoirs this small,
    interpolation implies a precision the sample size does not support.
    """
    ordered = sorted(samples)
    n = len(ordered)

    def pct(p: float) -> float:
        idx = min(n - 1, max(0, round(p * n) - 1))
        return round(ordered[idx], 2)

    return {
        "count": n,
        "mean": round(sum(ordered) / n, 2),
        "p50": pct(0.50),
        "p95": pct(0.95),
        "p99": pct(0.99),
    }


_REGISTRY = MetricRegistry()


def get_metrics() -> MetricRegistry:
    """The process-wide registry.

    A module-level singleton is a considered choice, not an oversight: metrics
    are inherently process-global, and threading a registry through every
    workflow signature would buy testability that :meth:`MetricRegistry.reset`
    already provides.
    """
    return _REGISTRY
