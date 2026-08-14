"""Metric contracts and the core KPI computation.

``configs/metrics.yml`` is the single definition of every published number. This
module parses it, exposes it for documentation and API consumers, and computes
the platform-level KPI summary from the warehouse.

The KPI query reads ``marts.mart_order_experience`` (order grain) rather than
joining facts itself. That is not a shortcut - it is the point. Every monetary
aggregate in this file is a plain aggregate over one row per order, so no
fan-out is possible in the metric layer no matter how the query is edited later.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from commerce_intelligence.config.paths import config_file
from commerce_intelligence.data.warehouse import Warehouse


class MetricContract(BaseModel):
    """One entry of the metrics catalogue."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    label: str
    business_definition: str
    technical_definition: str
    grain: str
    source_model: str
    unit: str
    format: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    edge_cases: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class MetricFilter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    description: str
    predicate: str


class MetricRegistry(BaseModel):
    """Parsed ``configs/metrics.yml``."""

    model_config = ConfigDict(frozen=True)

    version: int
    metrics: list[MetricContract]
    filters: dict[str, MetricFilter] = Field(default_factory=dict)

    def __getitem__(self, name: str) -> MetricContract:
        for metric in self.metrics:
            if metric.name == name:
                return metric
        raise KeyError(f"No metric named {name!r}")

    @property
    def names(self) -> list[str]:
        return [m.name for m in self.metrics]


def load_metric_registry(path: Path | None = None) -> MetricRegistry:
    """Parse a metric contract file (defaults to the packaged ``metrics.yml``)."""
    target = path or config_file("metrics.yml")
    return MetricRegistry.model_validate(yaml.safe_load(target.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def get_metric_registry() -> MetricRegistry:
    return load_metric_registry()


class KpiSummary(BaseModel):
    """Platform-level values for the core metric contracts."""

    model_config = ConfigDict(frozen=True)

    scope: str
    order_count: int
    customer_count: int
    item_count: int
    gross_merchandise_value: float
    freight_value: float
    payment_value: float
    average_order_value: float | None
    freight_to_order_ratio: float | None
    delivered_order_count: int
    late_order_count: int
    on_time_delivery_rate: float | None
    late_delivery_rate: float | None
    avg_estimated_delivery_days: float | None
    avg_actual_delivery_days: float | None
    avg_delivery_delay_days: float | None
    reviewed_order_count: int
    avg_review_score: float | None
    negative_review_rate: float | None
    gmv_at_risk: float
    gmv_at_risk_share: float | None


# Every aggregate below is over one row per order. `valid_order` is the shared
# filter defined in configs/metrics.yml.
_KPI_SQL = """
SELECT
    COUNT(*)                                                       AS order_count,
    COUNT(DISTINCT customer_unique_id)                             AS customer_count,
    SUM(item_count)                                                AS item_count,
    SUM(gross_merchandise_value)                                   AS gross_merchandise_value,
    SUM(freight_amount)                                            AS freight_value,
    SUM(COALESCE(payment_amount, 0))                               AS payment_value,
    SUM(gross_merchandise_value) / NULLIF(COUNT(*), 0)             AS average_order_value,
    SUM(freight_amount) / NULLIF(SUM(gross_merchandise_value), 0)  AS freight_to_order_ratio,
    COUNT(*) FILTER (WHERE is_delivered)                           AS delivered_order_count,
    COUNT(*) FILTER (WHERE is_late)                                AS late_order_count,
    CAST(COUNT(*) FILTER (WHERE is_on_time) AS NUMERIC(18, 6))
        / NULLIF(COUNT(*) FILTER (WHERE is_delivered), 0)          AS on_time_delivery_rate,
    AVG(CAST(estimated_delivery_days AS NUMERIC(18, 6)))           AS avg_estimated_delivery_days,
    AVG(CAST(actual_delivery_days AS NUMERIC(18, 6)))              AS avg_actual_delivery_days,
    AVG(CAST(delivery_delay_days AS NUMERIC(18, 6)))               AS avg_delivery_delay_days,
    COUNT(*) FILTER (WHERE review_count > 0)                       AS reviewed_order_count,
    AVG(CAST(avg_review_score AS NUMERIC(18, 6)))                  AS avg_review_score,
    CAST(COUNT(*) FILTER (WHERE has_negative_review) AS NUMERIC(18, 6))
        / NULLIF(COUNT(*) FILTER (WHERE review_count > 0), 0)      AS negative_review_rate,
    COALESCE(SUM(gross_merchandise_value) FILTER (WHERE is_experience_at_risk), 0) AS gmv_at_risk,
    SUM(gross_merchandise_value) FILTER (WHERE is_experience_at_risk)
        / NULLIF(SUM(gross_merchandise_value), 0)                  AS gmv_at_risk_share
FROM marts.mart_order_experience
{where_clause}
"""


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    try:
        result = float(value)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None
    return None if result != result else result  # filter NaN


def _to_int(value: Any) -> int:
    return 0 if value is None else int(value)


def core_kpis(warehouse: Warehouse, *, valid_orders_only: bool = True) -> KpiSummary:
    """Compute the platform-level KPI summary.

    ``valid_orders_only`` applies the shared `valid_order` filter (excluding
    canceled and unavailable orders). Both scopes are legitimate; which one is
    in force is returned in `scope` so a number is never shown without it.
    """
    where_clause = "WHERE is_valid_order" if valid_orders_only else ""
    row = warehouse.fetch_df(_KPI_SQL.format(where_clause=where_clause)).iloc[0]

    on_time = _to_float(row["on_time_delivery_rate"])
    return KpiSummary(
        scope="valid_orders" if valid_orders_only else "all_orders",
        order_count=_to_int(row["order_count"]),
        customer_count=_to_int(row["customer_count"]),
        item_count=_to_int(row["item_count"]),
        gross_merchandise_value=_to_float(row["gross_merchandise_value"]) or 0.0,
        freight_value=_to_float(row["freight_value"]) or 0.0,
        payment_value=_to_float(row["payment_value"]) or 0.0,
        average_order_value=_to_float(row["average_order_value"]),
        freight_to_order_ratio=_to_float(row["freight_to_order_ratio"]),
        delivered_order_count=_to_int(row["delivered_order_count"]),
        late_order_count=_to_int(row["late_order_count"]),
        on_time_delivery_rate=on_time,
        late_delivery_rate=None if on_time is None else 1.0 - on_time,
        avg_estimated_delivery_days=_to_float(row["avg_estimated_delivery_days"]),
        avg_actual_delivery_days=_to_float(row["avg_actual_delivery_days"]),
        avg_delivery_delay_days=_to_float(row["avg_delivery_delay_days"]),
        reviewed_order_count=_to_int(row["reviewed_order_count"]),
        avg_review_score=_to_float(row["avg_review_score"]),
        negative_review_rate=_to_float(row["negative_review_rate"]),
        gmv_at_risk=_to_float(row["gmv_at_risk"]) or 0.0,
        gmv_at_risk_share=_to_float(row["gmv_at_risk_share"]),
    )
