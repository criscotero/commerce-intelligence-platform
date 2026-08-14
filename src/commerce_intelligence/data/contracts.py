"""Typed access to the source dataset contracts declared in ``configs/sources.yml``.

The YAML file is the single source of truth for what the Olist export is
expected to contain. These models parse it once and expose it to the validator,
the loader and the documentation checks, so a schema change is made in exactly
one place.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from commerce_intelligence.config.paths import config_file


class ColumnType(StrEnum):
    """Logical column types used by the contracts."""

    STRING = "string"
    INTEGER = "integer"
    FLOAT = "float"
    TIMESTAMP = "timestamp"
    DATE = "date"

    @property
    def pandas_dtype(self) -> str:
        """Nullable pandas dtype to read this column as.

        Everything is read as text first and cast explicitly afterwards, so
        that a malformed value surfaces as a validation finding rather than as
        a pandas parsing exception halfway through a file.
        """
        return "string"

    @property
    def sql_type(self) -> str:
        """ANSI type used for the ``raw`` landing tables (valid on both engines)."""
        return {
            ColumnType.STRING: "TEXT",
            ColumnType.INTEGER: "BIGINT",
            ColumnType.FLOAT: "DOUBLE PRECISION",
            ColumnType.TIMESTAMP: "TIMESTAMP",
            ColumnType.DATE: "DATE",
        }[self]


class Severity(StrEnum):
    """How a contract violation is treated by the pipeline."""

    FATAL = "fatal"
    WARNING = "warning"


class ColumnContract(BaseModel):
    """Expectations for one source column."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: ColumnType
    nullable: bool = True
    unique: bool = False
    accepted_values: list[Any] | None = None
    min: float | None = None
    max: float | None = None
    max_length: int | None = None
    severity: Severity = Field(
        default=Severity.FATAL,
        description=(
            "Severity for the value-domain checks on this column (accepted_values "
            "and min/max range). Structural checks - nullability, type castability "
            "and uniqueness - are always fatal, because nothing downstream can "
            "compensate for them. A value-domain violation can be survivable when a "
            "staging model filters or repairs it, and those columns declare "
            "`severity: warning` so the pipeline records the volume and continues."
        ),
    )
    pad_zeros: int | None = Field(
        default=None,
        description=(
            "Left-pad to this width with zeros. Brazilian zip prefixes lose "
            "leading zeros whenever the file is opened as numeric."
        ),
    )
    note: str | None = Field(
        default=None,
        description="Free-text reasoning, typically evidence behind a non-default severity.",
    )


class ForeignKeyContract(BaseModel):
    """A referential integrity expectation between two sources."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    column: str
    references: str
    severity: Severity = Severity.FATAL

    @property
    def parent_source(self) -> str:
        return self.references.split(".", 1)[0]

    @property
    def parent_column(self) -> str:
        return self.references.split(".", 1)[1]


class RuleContract(BaseModel):
    """A named semantic rule evaluated by the data quality engine."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    description: str | None = None
    severity: Severity = Severity.WARNING
    observed: str | None = Field(
        default=None,
        description="What this rule actually returned on the full export, with the date.",
    )
    decision: str | None = Field(
        default=None,
        description="Why the severity is what it is, given `observed`.",
    )


class RowCountExpectation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min: int = 0
    max: int | None = None


class SourceContract(BaseModel):
    """Everything expected of one source CSV."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    file: str
    raw_table: str
    description: str = ""
    primary_key: list[str] = Field(default_factory=list)
    fan_out_risk: str | None = None
    columns: dict[str, ColumnContract]
    foreign_keys: list[ForeignKeyContract] = Field(default_factory=list)
    rules: list[RuleContract] = Field(default_factory=list)
    row_count_expectation: RowCountExpectation | None = None

    @model_validator(mode="after")
    def _keys_must_be_declared_columns(self) -> SourceContract:
        unknown_pk = set(self.primary_key) - set(self.columns)
        if unknown_pk:
            raise ValueError(
                f"{self.name}: primary key references unknown columns {sorted(unknown_pk)}"
            )
        unknown_fk = {fk.column for fk in self.foreign_keys} - set(self.columns)
        if unknown_fk:
            raise ValueError(
                f"{self.name}: foreign key references unknown columns {sorted(unknown_fk)}"
            )
        return self

    @property
    def column_names(self) -> list[str]:
        return list(self.columns)

    def rule(self, name: str) -> RuleContract | None:
        """Look up a declared rule, or ``None`` if this source does not declare it."""
        return next((r for r in self.rules if r.name == name), None)


class DatasetMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="allow")

    name: str
    publisher: str
    source_url: str
    license: str
    geography: str
    period: str
    distributed_with_repo: bool = False
    notes: str = ""


class SourceRegistry(BaseModel):
    """The parsed contents of ``configs/sources.yml``."""

    model_config = ConfigDict(frozen=True)

    dataset: DatasetMetadata
    defaults: dict[str, Any] = Field(default_factory=dict)
    triage: dict[str, Any] = Field(
        default_factory=dict,
        description="Record of the last severity-triage run against a real export.",
    )
    sources: dict[str, SourceContract]

    @model_validator(mode="after")
    def _foreign_keys_must_resolve(self) -> SourceRegistry:
        for source in self.sources.values():
            for fk in source.foreign_keys:
                parent = self.sources.get(fk.parent_source)
                if parent is None:
                    raise ValueError(
                        f"{source.name}.{fk.column} references unknown source '{fk.parent_source}'"
                    )
                if fk.parent_column not in parent.columns:
                    raise ValueError(
                        f"{source.name}.{fk.column} references unknown column "
                        f"'{fk.parent_source}.{fk.parent_column}'"
                    )
        return self

    def __getitem__(self, name: str) -> SourceContract:
        return self.sources[name]

    def __iter__(self) -> Any:  # pragma: no cover - trivial delegation
        return iter(self.sources.values())

    @property
    def names(self) -> list[str]:
        return list(self.sources)

    def load_order(self) -> list[SourceContract]:
        """Sources ordered so that every FK parent is loaded before its child."""
        ordered: list[SourceContract] = []
        placed: set[str] = set()
        remaining = dict(self.sources)
        while remaining:
            progressed = False
            for name, source in list(remaining.items()):
                parents = {fk.parent_source for fk in source.foreign_keys} - {name}
                if parents <= placed:
                    ordered.append(source)
                    placed.add(name)
                    del remaining[name]
                    progressed = True
            if not progressed:  # pragma: no cover - guarded by contract validation
                raise ValueError(f"Cyclic foreign keys among sources: {sorted(remaining)}")
        return ordered


def load_registry(path: Path | None = None) -> SourceRegistry:
    """Parse a source contract file (defaults to the packaged ``sources.yml``)."""
    target = path or config_file("sources.yml")
    payload = yaml.safe_load(target.read_text(encoding="utf-8"))
    # Inject each source's key as its name so contracts can be passed around alone.
    for name, spec in payload.get("sources", {}).items():
        spec["name"] = name
    return SourceRegistry.model_validate(payload)


@lru_cache(maxsize=1)
def get_registry() -> SourceRegistry:
    """Cached registry for the packaged contract file."""
    return load_registry()
