"""Building the analytical layers and asserting their contracts.

The build is deterministic: models are materialised in topological order, each
one replaced wholesale, so two runs over the same raw data produce byte-identical
tables. Nothing is incremental, which is the right trade at this data volume and
removes an entire class of state-dependent bugs.

Assertions are generated from the ``@test`` declarations in the model headers.
They run *after* the build and report every failure rather than stopping at the
first, because a grain defect usually trips several assertions at once and the
full list is what identifies the cause.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from time import perf_counter

import pandas as pd

from commerce_intelligence.data.sql_models import ModelTest, SqlModel, TestKind, discover_models
from commerce_intelligence.data.warehouse import Warehouse

logger = logging.getLogger(__name__)

_RELATION_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$")
_COLUMN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ROW_COUNT_RE = re.compile(r"^(?P<op>>=|<=|>|<|=)\s*(?P<value>\d+)$")


@dataclass
class BuildResult:
    """Row counts and wall-clock timings produced by one build.

    Timings exist so that indexing and materialisation decisions are made from
    measurement rather than from intuition about which model "looks expensive".
    On the fixture dataset every model is sub-millisecond and the numbers are
    meaningless; they only become informative against the full export.
    """

    rows_by_model: dict[str, int] = field(default_factory=dict)
    seconds_by_model: dict[str, float] = field(default_factory=dict)

    @property
    def model_count(self) -> int:
        return len(self.rows_by_model)

    @property
    def total_seconds(self) -> float:
        return sum(self.seconds_by_model.values())

    def slowest(self, limit: int = 10) -> list[tuple[str, float, int]]:
        """The slowest models as ``(relation, seconds, rows)``, descending."""
        ranked = sorted(self.seconds_by_model.items(), key=lambda kv: -kv[1])
        return [
            (name, seconds, self.rows_by_model.get(name, 0)) for name, seconds in ranked[:limit]
        ]


@dataclass(frozen=True, slots=True)
class AssertionResult:
    """Outcome of one model assertion."""

    model: str
    relation: str
    kind: TestKind
    argument: str
    failing_rows: int

    @property
    def passed(self) -> bool:
        return self.failing_rows == 0

    def __str__(self) -> str:
        status = "PASS" if self.passed else f"FAIL ({self.failing_rows} rows)"
        return f"{status}  {self.relation}  {self.kind.value}: {self.argument}"


@dataclass
class AssertionReport:
    """All assertion outcomes for a run."""

    results: list[AssertionResult] = field(default_factory=list)

    @property
    def failures(self) -> list[AssertionResult]:
        return [r for r in self.results if not r.passed]

    @property
    def passed(self) -> bool:
        return not self.failures

    def summary(self) -> str:
        return f"{len(self.results)} assertion(s): {len(self.failures)} failed"


class WarehouseAssertionError(RuntimeError):
    """Raised when one or more warehouse assertions fail."""

    def __init__(self, report: AssertionReport) -> None:
        super().__init__(
            "Warehouse assertions failed:\n  " + "\n  ".join(str(r) for r in report.failures)
        )
        self.report = report


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
def build_models(
    warehouse: Warehouse,
    models: list[SqlModel] | None = None,
    *,
    select: list[str] | None = None,
) -> BuildResult:
    """Materialise every model in dependency order.

    ``select`` filters by model name but does not build dependencies for you;
    it exists for iterating on a single model against an already-built warehouse.
    """
    ordered = models if models is not None else discover_models()
    if select is not None:
        wanted = set(select)
        ordered = [m for m in ordered if m.name in wanted]

    warehouse.create_schemas()
    result = BuildResult()
    for model in ordered:
        sql = model.render(_resolve_params(warehouse, model))
        started = perf_counter()
        rows = warehouse.materialize(model.layer, model.name, sql)
        elapsed = perf_counter() - started
        result.rows_by_model[model.relation] = rows
        result.seconds_by_model[model.relation] = elapsed
        logger.info(
            "Built %s (%s rows, %.3fs) - grain: %s", model.relation, rows, elapsed, model.grain
        )
    return result


def _resolve_params(warehouse: Warehouse, model: SqlModel) -> dict[str, str]:
    """Compute the SQL parameters a model declares.

    Only the date spine is parameterised. Bounds are read from the warehouse so
    the calendar covers exactly the loaded data; values are formatted as quoted
    ISO dates and validated before substitution.
    """
    placeholders = model.placeholders
    if not placeholders:
        return {}
    if placeholders - {"date_start", "date_end"}:
        raise KeyError(
            f"{model.relation}: unsupported SQL parameters "
            f"{sorted(placeholders - {'date_start', 'date_end'})}"
        )

    bounds = warehouse.fetch_df(
        """
        SELECT
            MIN(CAST(order_purchase_timestamp AS DATE))          AS min_purchase,
            MAX(CAST(order_purchase_timestamp AS DATE))          AS max_purchase,
            MAX(order_estimated_delivery_date)                   AS max_estimated,
            MAX(CAST(order_delivered_customer_date AS DATE))     AS max_delivered
        FROM staging.stg_orders
        """
    )
    row = bounds.iloc[0]
    start = row["min_purchase"]
    if pd.isna(start):
        raise ValueError("Cannot build dim_date: staging.stg_orders has no purchase dates")

    upper_bounds = [
        _as_iso_date(value)
        for value in (row["max_purchase"], row["max_estimated"], row["max_delivered"])
        if not pd.isna(value)
    ]
    return {
        "date_start": f"'{_as_iso_date(start)}'",
        "date_end": f"'{max(upper_bounds)}'",
    }


def _as_iso_date(value: object) -> str:
    text = str(value)[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError(f"Expected an ISO date for the date spine bound, got {value!r}")
    return text


# ---------------------------------------------------------------------------
# Assertions
# ---------------------------------------------------------------------------
def run_assertions(
    warehouse: Warehouse,
    models: list[SqlModel] | None = None,
) -> AssertionReport:
    """Execute every declared model assertion and collect the outcomes."""
    ordered = models if models is not None else discover_models()
    report = AssertionReport()
    for model in ordered:
        for test in model.tests:
            failing = int(warehouse.fetch_scalar(_assertion_sql(model, test)) or 0)
            result = AssertionResult(
                model=model.name,
                relation=model.relation,
                kind=test.kind,
                argument=test.argument,
                failing_rows=failing,
            )
            report.results.append(result)
            logger.log(logging.ERROR if failing else logging.DEBUG, "%s", result)
    return report


def _split_columns(argument: str) -> list[str]:
    columns = [c.strip() for c in argument.split(",") if c.strip()]
    if not columns:
        raise ValueError(f"Assertion argument names no columns: {argument!r}")
    for column in columns:
        if not _COLUMN_RE.match(column):
            raise ValueError(f"Assertion references an unsafe column name: {column!r}")
    return columns


def _assertion_sql(model: SqlModel, test: ModelTest) -> str:
    """Render one assertion as a query returning the number of failing rows."""
    relation = model.relation

    if test.kind is TestKind.UNIQUE:
        columns = ", ".join(_split_columns(test.argument))
        return (
            f"SELECT COALESCE(SUM(duplicate_rows), 0) FROM ("
            f"  SELECT COUNT(*) AS duplicate_rows FROM {relation}"
            f"  GROUP BY {columns} HAVING COUNT(*) > 1"
            f") AS duplicates"
        )

    if test.kind is TestKind.NOT_NULL:
        predicate = " OR ".join(f"{c} IS NULL" for c in _split_columns(test.argument))
        return f"SELECT COUNT(*) FROM {relation} WHERE {predicate}"

    if test.kind is TestKind.RELATIONSHIP:
        child_column, _, parent_ref = (p.strip() for p in test.argument.partition("->"))
        if not _COLUMN_RE.match(child_column):
            raise ValueError(f"{relation}: unsafe relationship column {child_column!r}")
        parent_relation, _, parent_column = parent_ref.rpartition(".")
        if not _RELATION_RE.match(parent_relation) or not _COLUMN_RE.match(parent_column):
            raise ValueError(f"{relation}: malformed relationship target {parent_ref!r}")
        return (
            f"SELECT COUNT(*) FROM {relation} AS child"
            f" LEFT JOIN {parent_relation} AS parent"
            f"   ON child.{child_column} = parent.{parent_column}"
            f" WHERE child.{child_column} IS NOT NULL AND parent.{parent_column} IS NULL"
        )

    if test.kind is TestKind.ACCEPTED_VALUES:
        column, _, values_part = (p.strip() for p in test.argument.partition(" in "))
        if not _COLUMN_RE.match(column):
            raise ValueError(f"{relation}: unsafe accepted_values column {column!r}")
        values = [v.strip() for v in values_part.strip("() ").split("|") if v.strip()]
        if not values:
            raise ValueError(f"{relation}: accepted_values lists no values")
        # Compare as text so integer and string domains share one code path.
        rendered = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
        return (
            f"SELECT COUNT(*) FROM {relation}"
            f" WHERE {column} IS NOT NULL AND CAST({column} AS VARCHAR) NOT IN ({rendered})"
        )

    if test.kind is TestKind.ROW_COUNT:
        match = _ROW_COUNT_RE.match(test.argument.strip())
        if match is None:
            raise ValueError(f"{relation}: row_count expects e.g. '> 0', got {test.argument!r}")
        op, value = match.group("op"), match.group("value")
        return f"SELECT CASE WHEN COUNT(*) {op} {value} THEN 0 ELSE 1 END FROM {relation}"

    if test.kind is TestKind.EXPRESSION:
        # NULL-tolerant by design: rows where the expression evaluates to NULL
        # are not counted as failures. Expressions guard their own NULLs.
        return f"SELECT COUNT(*) FROM {relation} WHERE NOT ({test.argument})"

    raise ValueError(f"Unhandled assertion kind: {test.kind}")  # pragma: no cover


def build_and_test(warehouse: Warehouse, *, raise_on_failure: bool = True) -> AssertionReport:
    """Build every model then assert every contract. Used by the CLI and smoke tests."""
    models = discover_models()
    build_models(warehouse, models)
    report = run_assertions(warehouse, models)
    logger.info("Warehouse assertions: %s", report.summary())
    if raise_on_failure and not report.passed:
        raise WarehouseAssertionError(report)
    return report
