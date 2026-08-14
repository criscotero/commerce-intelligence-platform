"""Data quality engine for the source layer.

Runs the expectations declared in ``configs/sources.yml`` against the landed
dataframes *before* anything reaches the warehouse, and classifies every finding
as fatal or warning.

The distinction is deliberate and load-bearing. The real Olist export contains
known, harmless anomalies - orders marked delivered with no delivery timestamp,
zero-value payments settled entirely by voucher, product categories with no
English translation, reviews with no comment. Treating those as failures would
make the pipeline unrunnable on the real data; ignoring them would hide genuine
regressions. So they are recorded as warnings with row counts, while anything
that breaks a key, a reference, a monetary sign or a physical ordering of events
is fatal and stops the run.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from commerce_intelligence.data.contracts import (
    ColumnType,
    Severity,
    SourceContract,
    SourceRegistry,
)

logger = logging.getLogger(__name__)

_SAMPLE_SIZE = 5


@dataclass(frozen=True, slots=True)
class QualityFinding:
    """One violated expectation."""

    source: str
    rule: str
    severity: Severity
    message: str
    failing_rows: int
    sample: tuple[str, ...] = ()

    def __str__(self) -> str:
        sample = f" e.g. {', '.join(self.sample)}" if self.sample else ""
        return (
            f"[{self.severity.value.upper()}] {self.source}.{self.rule}: "
            f"{self.message} ({self.failing_rows} rows){sample}"
        )


@dataclass
class QualityReport:
    """Aggregated findings for a validation run."""

    findings: list[QualityFinding] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)

    def add(self, finding: QualityFinding) -> None:
        self.findings.append(finding)

    @property
    def fatal(self) -> list[QualityFinding]:
        return [f for f in self.findings if f.severity is Severity.FATAL]

    @property
    def warnings(self) -> list[QualityFinding]:
        return [f for f in self.findings if f.severity is Severity.WARNING]

    def passed(self, *, strict: bool = False) -> bool:
        """True when the data may proceed to the warehouse.

        With ``strict`` set, warnings are promoted to blockers - the mode CI
        uses against the fixtures, where every anomaly is intentional and known.
        """
        return not self.fatal and (not strict or not self.warnings)

    def to_frame(self) -> pd.DataFrame:
        """Findings as a dataframe, for persisting to the ``quality`` schema."""
        return pd.DataFrame(
            [
                {
                    "source_name": f.source,
                    "rule_name": f.rule,
                    "severity": f.severity.value,
                    "message": f.message,
                    "failing_rows": f.failing_rows,
                    "sample_values": " | ".join(f.sample),
                }
                for f in self.findings
            ],
            columns=[
                "source_name",
                "rule_name",
                "severity",
                "message",
                "failing_rows",
                "sample_values",
            ],
        )

    def summary(self) -> str:
        return (
            f"{len(self.findings)} finding(s): "
            f"{len(self.fatal)} fatal, {len(self.warnings)} warning"
        )


def _as_datetime(frame: pd.DataFrame, column: str) -> pd.Series:
    """Parse a column as datetimes, yielding all-NaT when the column is absent.

    A missing column is already reported as a fatal schema finding; the semantic
    rules should degrade to "nothing to check" rather than raise on top of it.
    """
    if column not in frame.columns:
        return pd.Series(pd.NaT, index=frame.index)
    return pd.to_datetime(frame[column], errors="coerce")


def _sample(values: pd.Series) -> tuple[str, ...]:
    return tuple(str(v) for v in values.head(_SAMPLE_SIZE).tolist())


def _castable(series: pd.Series, column_type: ColumnType) -> pd.Series:
    """Boolean mask of values that CANNOT be cast to the declared type.

    NULLs are never reported here; nullability is a separate expectation.
    """
    present = series.notna() & (series.astype("string").str.strip() != "")
    if not present.any():
        return pd.Series(False, index=series.index)

    candidate = series.where(present)
    if column_type in (ColumnType.INTEGER, ColumnType.FLOAT):
        converted = pd.to_numeric(candidate, errors="coerce")
        bad = present & converted.isna()
        if column_type is ColumnType.INTEGER:
            # 3.0 is an acceptable integer; 3.5 is not.
            fractional = converted.notna() & (converted % 1 != 0)
            bad = bad | (present & fractional)
        return bad
    if column_type in (ColumnType.TIMESTAMP, ColumnType.DATE):
        converted_dt = pd.to_datetime(candidate, errors="coerce", format="mixed")
        return present & converted_dt.isna()
    return pd.Series(False, index=series.index)


class QualityEngine:
    """Evaluates source contracts and named semantic rules."""

    def __init__(self, registry: SourceRegistry) -> None:
        self._registry = registry

    def validate(self, frames: Mapping[str, pd.DataFrame]) -> QualityReport:
        """Validate every supplied source frame against its contract."""
        report = QualityReport()
        for name, frame in frames.items():
            contract = self._registry.sources.get(name)
            if contract is None:
                report.add(
                    QualityFinding(
                        source=name,
                        rule="unknown_source",
                        severity=Severity.WARNING,
                        message="No contract declared for this source; skipped.",
                        failing_rows=0,
                    )
                )
                continue
            report.row_counts[name] = len(frame)
            self._check_schema(contract, frame, report)
            self._check_row_count(contract, frame, report)
            self._check_columns(contract, frame, report)
            self._check_primary_key(contract, frame, report)
        self._check_foreign_keys(frames, report)
        self._check_semantic_rules(frames, report)
        return report

    # -- structural -------------------------------------------------------
    def _check_schema(
        self, contract: SourceContract, frame: pd.DataFrame, report: QualityReport
    ) -> None:
        missing = [c for c in contract.column_names if c not in frame.columns]
        if missing:
            report.add(
                QualityFinding(
                    source=contract.name,
                    rule="schema_missing_columns",
                    severity=Severity.FATAL,
                    message=f"Declared columns absent from the file: {missing}",
                    failing_rows=len(frame),
                )
            )
        extra = [c for c in frame.columns if c not in contract.columns]
        if extra:
            report.add(
                QualityFinding(
                    source=contract.name,
                    rule="schema_unexpected_columns",
                    severity=Severity.WARNING,
                    message=f"File carries undeclared columns, ignored downstream: {extra}",
                    failing_rows=0,
                )
            )

    def _check_row_count(
        self, contract: SourceContract, frame: pd.DataFrame, report: QualityReport
    ) -> None:
        expectation = contract.row_count_expectation
        if expectation is None:
            return
        if len(frame) < expectation.min or (
            expectation.max is not None and len(frame) > expectation.max
        ):
            report.add(
                QualityFinding(
                    source=contract.name,
                    rule="row_count_out_of_range",
                    severity=Severity.WARNING,
                    message=(
                        f"Row count {len(frame)} outside the expected range "
                        f"[{expectation.min}, {expectation.max}]"
                    ),
                    failing_rows=len(frame),
                )
            )

    def _check_columns(
        self, contract: SourceContract, frame: pd.DataFrame, report: QualityReport
    ) -> None:
        for column, spec in contract.columns.items():
            if column not in frame.columns:
                continue  # already reported as a fatal schema finding
            series = frame[column]

            if not spec.nullable:
                blank = series.isna() | (series.astype("string").str.strip() == "")
                if blank.any():
                    report.add(
                        QualityFinding(
                            source=contract.name,
                            rule=f"not_null[{column}]",
                            severity=Severity.FATAL,
                            message=f"Column '{column}' is declared NOT NULL but has blanks",
                            failing_rows=int(blank.sum()),
                        )
                    )

            uncastable = _castable(series, spec.type)
            if uncastable.any():
                report.add(
                    QualityFinding(
                        source=contract.name,
                        rule=f"type_cast[{column}]",
                        severity=Severity.FATAL,
                        message=f"Values in '{column}' cannot be read as {spec.type.value}",
                        failing_rows=int(uncastable.sum()),
                        sample=_sample(series[uncastable]),
                    )
                )

            if spec.unique:
                present = series[series.notna()]
                duplicated = present.duplicated(keep=False)
                if duplicated.any():
                    report.add(
                        QualityFinding(
                            source=contract.name,
                            rule=f"unique[{column}]",
                            severity=Severity.FATAL,
                            message=f"Column '{column}' is declared unique but repeats",
                            failing_rows=int(duplicated.sum()),
                            sample=_sample(present[duplicated].drop_duplicates()),
                        )
                    )

            if spec.accepted_values is not None:
                allowed = {str(v) for v in spec.accepted_values}
                normalised = series.astype("string").str.strip()
                offending = normalised.notna() & ~normalised.isin(allowed)
                if offending.any():
                    report.add(
                        QualityFinding(
                            source=contract.name,
                            rule=f"accepted_values[{column}]",
                            severity=spec.severity,
                            message=f"Column '{column}' holds values outside {sorted(allowed)}",
                            failing_rows=int(offending.sum()),
                            sample=_sample(normalised[offending].drop_duplicates()),
                        )
                    )

            if spec.min is not None or spec.max is not None:
                numeric = pd.to_numeric(series, errors="coerce")
                out_of_range = pd.Series(False, index=series.index)
                if spec.min is not None:
                    out_of_range |= numeric.notna() & (numeric < spec.min)
                if spec.max is not None:
                    out_of_range |= numeric.notna() & (numeric > spec.max)
                if out_of_range.any():
                    report.add(
                        QualityFinding(
                            source=contract.name,
                            rule=f"range[{column}]",
                            severity=spec.severity,
                            message=(
                                f"Column '{column}' outside the allowed range "
                                f"[{spec.min}, {spec.max}]"
                            ),
                            failing_rows=int(out_of_range.sum()),
                            sample=_sample(series[out_of_range]),
                        )
                    )

            if spec.max_length is not None:
                too_long = series.astype("string").str.strip().str.len() > spec.max_length
                if too_long.fillna(False).any():
                    report.add(
                        QualityFinding(
                            source=contract.name,
                            rule=f"max_length[{column}]",
                            severity=Severity.WARNING,
                            message=f"Column '{column}' exceeds {spec.max_length} characters",
                            failing_rows=int(too_long.fillna(False).sum()),
                            sample=_sample(series[too_long.fillna(False)]),
                        )
                    )

    def _check_primary_key(
        self, contract: SourceContract, frame: pd.DataFrame, report: QualityReport
    ) -> None:
        key = contract.primary_key
        if not key or any(c not in frame.columns for c in key):
            return
        key_frame = frame[key].astype("string")

        null_key = key_frame.isna().any(axis=1)
        if null_key.any():
            report.add(
                QualityFinding(
                    source=contract.name,
                    rule="primary_key_not_null",
                    severity=Severity.FATAL,
                    message=f"Primary key {key} contains NULLs",
                    failing_rows=int(null_key.sum()),
                )
            )

        duplicated = key_frame.duplicated(keep=False)
        if duplicated.any():
            offenders = key_frame[duplicated].drop_duplicates()
            report.add(
                QualityFinding(
                    source=contract.name,
                    rule="primary_key_unique",
                    severity=Severity.FATAL,
                    message=f"Primary key {key} is not unique",
                    failing_rows=int(duplicated.sum()),
                    sample=tuple(
                        " | ".join(str(v) for v in row)
                        for row in offenders.head(_SAMPLE_SIZE).to_numpy()
                    ),
                )
            )

    # -- referential ------------------------------------------------------
    def _check_foreign_keys(
        self, frames: Mapping[str, pd.DataFrame], report: QualityReport
    ) -> None:
        for name, frame in frames.items():
            contract = self._registry.sources.get(name)
            if contract is None:
                continue
            for fk in contract.foreign_keys:
                parent_frame = frames.get(fk.parent_source)
                if parent_frame is None:
                    report.add(
                        QualityFinding(
                            source=name,
                            rule=f"foreign_key[{fk.column}]",
                            severity=Severity.WARNING,
                            message=(
                                f"Parent source '{fk.parent_source}' was not supplied; "
                                "referential integrity not checked."
                            ),
                            failing_rows=0,
                        )
                    )
                    continue
                if fk.column not in frame.columns or fk.parent_column not in parent_frame.columns:
                    continue
                child = frame[fk.column].astype("string").str.strip()
                parent = set(parent_frame[fk.parent_column].astype("string").str.strip().dropna())
                orphaned = child.notna() & ~child.isin(parent)
                if orphaned.any():
                    report.add(
                        QualityFinding(
                            source=name,
                            rule=f"foreign_key[{fk.column}]",
                            severity=fk.severity,
                            message=f"Values not present in {fk.references}",
                            failing_rows=int(orphaned.sum()),
                            sample=_sample(child[orphaned].drop_duplicates()),
                        )
                    )

    # -- semantic ---------------------------------------------------------
    def _check_semantic_rules(
        self, frames: Mapping[str, pd.DataFrame], report: QualityReport
    ) -> None:
        self._check_order_rules(frames, report)
        self._check_payment_rules(frames, report)
        self._check_review_rules(frames, report)
        self._check_category_rules(frames, report)

    def _emit(
        self,
        report: QualityReport,
        source: str,
        rule_name: str,
        mask: pd.Series,
        message: str,
        default_severity: Severity,
        sample_from: pd.Series | None = None,
    ) -> None:
        """Record a named rule, taking its severity from the contract if declared."""
        failing = int(mask.fillna(False).sum())
        if failing == 0:
            return
        contract = self._registry.sources.get(source)
        declared = contract.rule(rule_name) if contract else None
        severity = declared.severity if declared else default_severity
        report.add(
            QualityFinding(
                source=source,
                rule=rule_name,
                severity=severity,
                message=message,
                failing_rows=failing,
                sample=_sample(sample_from[mask.fillna(False)]) if sample_from is not None else (),
            )
        )

    def _check_order_rules(self, frames: Mapping[str, pd.DataFrame], report: QualityReport) -> None:
        orders = frames.get("orders")
        if orders is None:
            return
        purchase = _as_datetime(orders, "order_purchase_timestamp")
        delivered = _as_datetime(orders, "order_delivered_customer_date")
        approved = _as_datetime(orders, "order_approved_at")
        status = orders["order_status"].astype("string").str.strip().str.lower()

        self._emit(
            report,
            "orders",
            "delivery_not_before_purchase",
            delivered.notna() & purchase.notna() & (delivered < purchase),
            "Delivery timestamp precedes the purchase timestamp",
            Severity.FATAL,
            sample_from=orders["order_id"],
        )
        self._emit(
            report,
            "orders",
            "approval_not_before_purchase",
            approved.notna() & purchase.notna() & (approved < purchase),
            "Approval timestamp precedes the purchase timestamp",
            Severity.WARNING,
            sample_from=orders["order_id"],
        )
        self._emit(
            report,
            "orders",
            "delivered_orders_have_delivery_date",
            (status == "delivered") & delivered.isna(),
            "Order marked delivered without a delivery timestamp; excluded from duration metrics",
            Severity.WARNING,
            sample_from=orders["order_id"],
        )

    def _check_payment_rules(
        self, frames: Mapping[str, pd.DataFrame], report: QualityReport
    ) -> None:
        payments = frames.get("order_payments")
        if payments is None:
            return
        value = pd.to_numeric(payments["payment_value"], errors="coerce")
        self._emit(
            report,
            "order_payments",
            "payment_value_non_negative",
            value.notna() & (value < 0),
            "Negative payment value",
            Severity.FATAL,
            sample_from=payments["order_id"],
        )
        self._emit(
            report,
            "order_payments",
            "zero_value_payment",
            value.notna() & (value == 0),
            "Zero-value payment row (expected for fully voucher-covered orders)",
            Severity.WARNING,
            sample_from=payments["order_id"],
        )

    def _check_review_rules(
        self, frames: Mapping[str, pd.DataFrame], report: QualityReport
    ) -> None:
        reviews = frames.get("order_reviews")
        if reviews is None:
            return
        score = pd.to_numeric(reviews["review_score"], errors="coerce")
        self._emit(
            report,
            "order_reviews",
            "review_score_in_range",
            score.isna() | (score < 1) | (score > 5),
            "Review score outside 1-5",
            Severity.FATAL,
            sample_from=reviews["review_id"],
        )
        self._emit(
            report,
            "order_reviews",
            "empty_comment_message",
            reviews["review_comment_message"].isna()
            | (reviews["review_comment_message"].astype("string").str.strip() == ""),
            "Review has no free-text comment (expected for most reviews)",
            Severity.WARNING,
        )

        orders = frames.get("orders")
        if orders is not None:
            created = pd.to_datetime(reviews["review_creation_date"], errors="coerce")
            answered = pd.to_datetime(reviews["review_answer_timestamp"], errors="coerce")
            self._emit(
                report,
                "order_reviews",
                "review_answered_before_created",
                created.notna() & answered.notna() & (answered < created),
                "Review answered before the survey was created",
                Severity.WARNING,
                sample_from=reviews["review_id"],
            )
            purchase_by_order = (
                orders.set_index(orders["order_id"].astype("string").str.strip())[
                    "order_purchase_timestamp"
                ]
                .pipe(pd.to_datetime, errors="coerce")
                .to_dict()
            )
            review_orders = reviews["order_id"].astype("string").str.strip()
            purchase = review_orders.map(purchase_by_order)
            self._emit(
                report,
                "order_reviews",
                "review_before_purchase",
                created.notna() & purchase.notna() & (created < purchase),
                "Review created before the order was placed",
                Severity.WARNING,
                sample_from=reviews["review_id"],
            )

    def _check_category_rules(
        self, frames: Mapping[str, pd.DataFrame], report: QualityReport
    ) -> None:
        products = frames.get("products")
        translation = frames.get("product_category_translation")
        if products is None or translation is None:
            return
        known = set(
            translation["product_category_name"].astype("string").str.strip().str.lower().dropna()
        )
        category = products["product_category_name"].astype("string").str.strip().str.lower()
        unknown = category.notna() & (category != "") & ~category.isin(known)
        self._emit(
            report,
            "products",
            "unknown_category_mapping",
            unknown,
            "Product category has no English translation; kept and flagged downstream",
            Severity.WARNING,
            sample_from=category,
        )


def validate_sources(
    frames: Mapping[str, pd.DataFrame],
    registry: SourceRegistry,
    *,
    strict: bool = False,
) -> QualityReport:
    """Convenience wrapper: validate and log a one-line summary."""
    report = QualityEngine(registry).validate(frames)
    level = logging.ERROR if not report.passed(strict=strict) else logging.INFO
    logger.log(level, "Data quality: %s", report.summary())
    for finding in report.findings:
        logger.log(
            logging.ERROR if finding.severity is Severity.FATAL else logging.WARNING,
            "%s",
            finding,
        )
    return report


class DataQualityError(RuntimeError):
    """Raised when validation findings block the pipeline."""

    def __init__(self, report: QualityReport) -> None:
        blocking: list[Any] = [str(f) for f in report.fatal] or [str(f) for f in report.warnings]
        super().__init__(
            "Source validation failed:\n  " + "\n  ".join(str(item) for item in blocking)
        )
        self.report = report
