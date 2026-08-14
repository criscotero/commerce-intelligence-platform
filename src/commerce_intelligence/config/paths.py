"""Resolution of packaged resources (SQL models, YAML contracts).

During development ``sql/`` and ``configs/`` live at the repository root. In a
built wheel they are force-included under the package as ``_sql`` and
``_configs`` (see ``pyproject.toml``). Both layouts resolve through here so no
module ever hardcodes a relative path from the current working directory.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent


class Layer(StrEnum):
    """Physical warehouse layers, in build order.

    The value is also the schema name in PostgreSQL and the schema name in
    DuckDB, so a model's fully qualified name is identical on both engines.
    """

    RAW = "raw"
    STAGING = "staging"
    WAREHOUSE = "warehouse"
    MARTS = "marts"
    QUALITY = "quality"

    @classmethod
    def build_order(cls) -> tuple[Layer, ...]:
        """Layers containing SQL models, in dependency order."""
        return (cls.STAGING, cls.WAREHOUSE, cls.MARTS)


def _resolve(packaged: str, source: str) -> Path:
    """Return the packaged directory if present, else the source-tree one."""
    packaged_path = _PACKAGE_ROOT / packaged
    if packaged_path.is_dir():
        return packaged_path
    # Editable install / source checkout: walk up to the repository root.
    source_path = _PACKAGE_ROOT.parent.parent / source
    if source_path.is_dir():
        return source_path
    raise FileNotFoundError(
        f"Could not locate the '{source}' directory. Looked in {packaged_path} and {source_path}."
    )


@lru_cache(maxsize=1)
def sql_dir() -> Path:
    """Root of the SQL model tree."""
    return _resolve("_sql", "sql")


@lru_cache(maxsize=1)
def config_dir() -> Path:
    """Root of the YAML contract tree."""
    return _resolve("_configs", "configs")


def config_file(name: str) -> Path:
    """Return a contract file by name, e.g. ``config_file("sources.yml")``."""
    path = config_dir() / name
    if not path.is_file():
        raise FileNotFoundError(f"Contract file not found: {path}")
    return path


def layer_sql_dir(layer: Layer) -> Path:
    """Directory holding the SQL models for a layer."""
    return sql_dir() / layer.value
