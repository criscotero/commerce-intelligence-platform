"""Source contracts, ingestion, data quality and warehouse access."""

from commerce_intelligence.data.contracts import (
    ColumnContract,
    Severity,
    SourceContract,
    SourceRegistry,
    get_registry,
    load_registry,
)
from commerce_intelligence.data.loading import read_all_sources, read_source
from commerce_intelligence.data.quality import (
    DataQualityError,
    QualityEngine,
    QualityFinding,
    QualityReport,
    validate_sources,
)
from commerce_intelligence.data.sql_models import SqlModel, discover_models
from commerce_intelligence.data.warehouse import (
    DuckDBWarehouse,
    PostgresWarehouse,
    Warehouse,
    build_warehouse,
    open_warehouse,
)

__all__ = [
    "ColumnContract",
    "DataQualityError",
    "DuckDBWarehouse",
    "PostgresWarehouse",
    "QualityEngine",
    "QualityFinding",
    "QualityReport",
    "Severity",
    "SourceContract",
    "SourceRegistry",
    "SqlModel",
    "Warehouse",
    "build_warehouse",
    "discover_models",
    "get_registry",
    "load_registry",
    "open_warehouse",
    "read_all_sources",
    "read_source",
    "validate_sources",
]
