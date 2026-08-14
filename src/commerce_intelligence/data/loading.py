"""Reading source CSVs into dataframes according to their contracts."""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from commerce_intelligence.data.contracts import SourceContract, SourceRegistry

logger = logging.getLogger(__name__)


class MissingSourceFileError(FileNotFoundError):
    """Raised when a declared source CSV is not present in the input directory."""


def read_source(contract: SourceContract, directory: Path) -> pd.DataFrame:
    """Read one source CSV as text.

    Everything is read as ``string`` on purpose. Letting pandas infer types
    would silently coerce a malformed value to NaN, and the validator would then
    report it as a missing value instead of as a bad one. It also protects the
    Brazilian zip prefixes, whose leading zeros are destroyed by numeric
    inference - ``01310`` becoming ``1310`` breaks every geography join.
    """
    path = directory / contract.file
    if not path.is_file():
        raise MissingSourceFileError(f"{contract.name}: expected source file at {path}")

    frame = pd.read_csv(
        path,
        dtype="string",
        keep_default_na=True,
        na_values=["", "NA", "null", "NULL"],
        encoding="utf-8",
    )

    for column, spec in contract.columns.items():
        if column not in frame.columns:
            continue
        frame[column] = frame[column].str.strip()
        if spec.pad_zeros:
            frame[column] = frame[column].str.zfill(spec.pad_zeros)

    logger.debug("Read %s rows from %s", len(frame), path)
    return frame


def read_all_sources(
    registry: SourceRegistry,
    directory: Path,
    *,
    only: list[str] | None = None,
) -> dict[str, pd.DataFrame]:
    """Read every declared source from ``directory``, in load order."""
    selected = [c for c in registry.load_order() if only is None or c.name in only]
    return {contract.name: read_source(contract, directory) for contract in selected}


def raw_column_types(contract: SourceContract) -> dict[str, str]:
    """Column types for the ``raw`` landing table.

    The landing layer is text-only. Casting happens in the staging models, where
    a failure is visible as a build error against a named model rather than as a
    partially loaded table. The declared logical types still drive validation
    and the data dictionary.
    """
    return dict.fromkeys(contract.column_names, "TEXT")
