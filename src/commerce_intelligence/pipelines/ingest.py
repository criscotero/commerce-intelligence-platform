"""Source-to-raw ingestion pipeline.

Validate first, load second. Nothing reaches the warehouse until the whole
source set has passed its contracts, so a fatal violation in the last file does
not leave a half-populated raw schema behind.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from commerce_intelligence.config.paths import Layer
from commerce_intelligence.data.contracts import SourceRegistry, get_registry
from commerce_intelligence.data.loading import raw_column_types, read_all_sources
from commerce_intelligence.data.quality import (
    DataQualityError,
    QualityReport,
    validate_sources,
)
from commerce_intelligence.data.warehouse import Warehouse

logger = logging.getLogger(__name__)

_QUALITY_TABLE = "source_findings"


@dataclass
class IngestionResult:
    """Outcome of one ingestion run."""

    report: QualityReport
    loaded_rows: dict[str, int] = field(default_factory=dict)
    validated_only: bool = False

    @property
    def total_rows(self) -> int:
        return sum(self.loaded_rows.values())


def validate_only(
    directory: Path,
    *,
    registry: SourceRegistry | None = None,
    strict: bool = False,
) -> IngestionResult:
    """Read and validate the source files without touching the warehouse."""
    reg = registry or get_registry()
    frames = read_all_sources(reg, directory)
    report = validate_sources(frames, reg, strict=strict)
    return IngestionResult(report=report, validated_only=True)


def run_ingestion(
    warehouse: Warehouse,
    directory: Path,
    *,
    registry: SourceRegistry | None = None,
    strict: bool = False,
    persist_findings: bool = True,
) -> IngestionResult:
    """Validate the source files and land them in the ``raw`` schema.

    Raises :class:`DataQualityError` when findings block the run. The findings
    are still persisted to ``quality.source_findings`` first, so a failed run is
    debuggable from the warehouse rather than only from the log.
    """
    reg = registry or get_registry()
    frames = read_all_sources(reg, directory)
    report = validate_sources(frames, reg, strict=strict)

    warehouse.create_schemas()
    if persist_findings:
        _persist_findings(warehouse, report)

    if not report.passed(strict=strict):
        raise DataQualityError(report)

    loaded: dict[str, int] = {}
    for contract in reg.load_order():
        frame = frames[contract.name]
        rows = warehouse.load_dataframe(
            Layer.RAW,
            contract.raw_table,
            frame,
            raw_column_types(contract),
        )
        loaded[contract.raw_table] = rows
        logger.info("Loaded %s rows into %s.%s", rows, Layer.RAW.value, contract.raw_table)

    return IngestionResult(report=report, loaded_rows=loaded)


def _persist_findings(warehouse: Warehouse, report: QualityReport) -> None:
    warehouse.load_dataframe(
        Layer.QUALITY,
        _QUALITY_TABLE,
        report.to_frame(),
        {
            "source_name": "TEXT",
            "rule_name": "TEXT",
            "severity": "TEXT",
            "message": "TEXT",
            "failing_rows": "BIGINT",
            "sample_values": "TEXT",
        },
    )
