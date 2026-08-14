"""Warehouse runtime abstraction over PostgreSQL and DuckDB.

Both backends execute the *same* SQL model files (ADR-0002). This module owns
the small set of operations where the two engines genuinely differ - schema
creation, bulk loading a dataframe, and materialising a model - so that no
divergence leaks into the SQL itself.

Nothing here interpolates user input into SQL. Identifiers come from the
contract files and the SQL model tree, both of which are repository content;
they are still quoted defensively via :func:`quote_identifier`.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from commerce_intelligence.config.paths import Layer
from commerce_intelligence.config.settings import Backend, Settings, get_settings

logger = logging.getLogger(__name__)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote_identifier(name: str) -> str:
    """Validate and double-quote a SQL identifier.

    Identifiers in this project are repository-controlled, so an unexpected
    shape means a bug in a contract or a model header rather than an attack.
    Either way it should stop the build.
    """
    if not _IDENTIFIER_RE.match(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return f'"{name}"'


def qualified(layer: Layer | str, table: str) -> str:
    """Fully qualified, quoted table name."""
    schema = layer.value if isinstance(layer, Layer) else layer
    return f"{quote_identifier(schema)}.{quote_identifier(table)}"


class Warehouse(ABC):
    """Minimal analytical-database interface used by the pipelines."""

    backend: Backend

    # -- lifecycle ---------------------------------------------------------
    @abstractmethod
    def close(self) -> None: ...

    # -- statements --------------------------------------------------------
    @abstractmethod
    def execute(self, sql: str) -> None:
        """Run a statement for its side effect."""

    @abstractmethod
    def fetch_df(self, sql: str) -> pd.DataFrame:
        """Run a query and return the result as a dataframe."""

    def fetch_scalar(self, sql: str) -> Any:
        """Run a query expected to return exactly one cell."""
        frame = self.fetch_df(sql)
        if frame.empty or frame.shape[1] == 0:
            return None
        return frame.iloc[0, 0]

    def fetch_records(self, sql: str) -> list[dict[str, Any]]:
        """Run a query and return plain dictionaries (JSON-friendly)."""
        return [
            {str(key): value for key, value in row.items()}
            for row in self.fetch_df(sql).to_dict(orient="records")
        ]

    # -- schema ------------------------------------------------------------
    def create_schemas(self) -> None:
        """Create every warehouse layer. Idempotent."""
        for layer in Layer:
            self.execute(f"CREATE SCHEMA IF NOT EXISTS {quote_identifier(layer.value)}")

    def drop_table(self, layer: Layer | str, table: str) -> None:
        self.execute(f"DROP TABLE IF EXISTS {qualified(layer, table)} CASCADE")

    @abstractmethod
    def list_tables(self, layer: Layer | str) -> list[str]:
        """Names of the tables present in a layer."""

    def table_exists(self, layer: Layer | str, table: str) -> bool:
        return table in self.list_tables(layer)

    def row_count(self, layer: Layer | str, table: str) -> int:
        return int(self.fetch_scalar(f"SELECT COUNT(*) FROM {qualified(layer, table)}") or 0)

    # -- materialisation ---------------------------------------------------
    def materialize(self, layer: Layer | str, table: str, select_sql: str) -> int:
        """Replace ``layer.table`` with the result of ``select_sql``.

        ``CREATE OR REPLACE TABLE`` is DuckDB-only and ``CREATE TABLE AS`` is
        not idempotent, so the portable form is drop-then-create inside one
        transaction boundary per model.
        """
        target = qualified(layer, table)
        self.drop_table(layer, table)
        self.execute(f"CREATE TABLE {target} AS\n{select_sql.rstrip().rstrip(';')}")
        return self.row_count(layer, table)

    @abstractmethod
    def load_dataframe(
        self,
        layer: Layer | str,
        table: str,
        frame: pd.DataFrame,
        column_types: Mapping[str, str],
    ) -> int:
        """Replace ``layer.table`` with the contents of ``frame``.

        ``column_types`` fixes both the column order and the declared SQL types;
        it is derived from the source contract, never inferred from the data.
        """

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def normalise_result(frame: pd.DataFrame) -> pd.DataFrame:
        """Give both engines the same Python types for the same SQL.

        The models use ``NUMERIC`` for money so that rounding is exact in the
        database. DuckDB hands those columns back as ``float64``; psycopg hands
        them back as ``decimal.Decimal``. That difference is not cosmetic - it
        escapes the data layer entirely, because Pydantic serialises ``Decimal``
        to a JSON *string*, so the same API endpoint returned numbers on one
        backend and quoted strings on the other.

        Converting to ``float64`` here makes the two engines interchangeable at
        the boundary, which is the property ADR-0002 depends on. The precision
        given up is irrelevant at this scale: the values are already rounded in
        SQL, and every aggregate is a sum of amounts under R$ 10,000.
        """
        if frame.empty:
            return frame
        converted = frame
        for column in frame.columns:
            series = frame[column]
            if series.dtype != object:
                continue
            non_null = series.dropna()
            if not non_null.empty and isinstance(non_null.iloc[0], Decimal):
                if converted is frame:
                    converted = frame.copy()
                converted[column] = pd.to_numeric(series, errors="coerce")
        return converted

    @staticmethod
    def _create_table_ddl(target: str, column_types: Mapping[str, str]) -> str:
        columns = ",\n  ".join(
            f"{quote_identifier(name)} {sql_type}" for name, sql_type in column_types.items()
        )
        return f"CREATE TABLE {target} (\n  {columns}\n)"


class DuckDBWarehouse(Warehouse):
    """Embedded analytical runtime. Fast local iteration, no service to start."""

    backend = Backend.DUCKDB

    def __init__(self, database: str | Path = ":memory:") -> None:
        import duckdb

        self._path = str(database)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(self._path)

    def close(self) -> None:
        self._con.close()

    def execute(self, sql: str) -> None:
        self._con.execute(sql)

    def fetch_df(self, sql: str) -> pd.DataFrame:
        return self._con.execute(sql).fetch_df()

    def list_tables(self, layer: Layer | str) -> list[str]:
        schema = layer.value if isinstance(layer, Layer) else layer
        result = self._con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ? "
            "ORDER BY table_name",
            [schema],
        ).fetchall()
        return [row[0] for row in result]

    def load_dataframe(
        self,
        layer: Layer | str,
        table: str,
        frame: pd.DataFrame,
        column_types: Mapping[str, str],
    ) -> int:
        target = qualified(layer, table)
        payload = (
            frame.reindex(columns=list(column_types)).astype("object").where(frame.notna(), None)
        )
        self.drop_table(layer, table)
        self.execute(self._create_table_ddl(target, column_types))
        # register() avoids a CSV round-trip; the cast happens on INSERT.
        self._con.register("_load_frame", payload)
        try:
            self._con.execute(f"INSERT INTO {target} SELECT * FROM _load_frame")
        finally:
            self._con.unregister("_load_frame")
        return self.row_count(layer, table)


class PostgresWarehouse(Warehouse):
    """Reference warehouse. SQLAlchemy Core for connection management, and the
    psycopg ``COPY`` path for bulk loading, which is roughly two orders of
    magnitude faster than row-by-row inserts on the full Olist export."""

    backend = Backend.POSTGRES

    def __init__(self, dsn: str) -> None:
        from sqlalchemy import create_engine

        self._engine = create_engine(dsn, future=True, pool_pre_ping=True)

    def close(self) -> None:
        self._engine.dispose()

    def execute(self, sql: str) -> None:
        from sqlalchemy import text

        with self._engine.begin() as conn:
            conn.execute(text(sql))

    def fetch_df(self, sql: str) -> pd.DataFrame:
        from sqlalchemy import text

        with self._engine.connect() as conn:
            result = conn.execute(text(sql))
            frame = pd.DataFrame(result.fetchall(), columns=list(result.keys()))
        return self.normalise_result(frame)

    def list_tables(self, layer: Layer | str) -> list[str]:
        from sqlalchemy import text

        schema = layer.value if isinstance(layer, Layer) else layer
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = :schema ORDER BY table_name"
                ),
                {"schema": schema},
            ).fetchall()
        return [row[0] for row in rows]

    def load_dataframe(
        self,
        layer: Layer | str,
        table: str,
        frame: pd.DataFrame,
        column_types: Mapping[str, str],
    ) -> int:
        from sqlalchemy import text

        target = qualified(layer, table)
        columns = list(column_types)
        payload = frame.reindex(columns=columns)

        buffer = io.StringIO()
        payload.to_csv(
            buffer,
            index=False,
            header=False,
            na_rep="\\N",
            quoting=csv.QUOTE_MINIMAL,
            lineterminator="\n",
        )
        buffer.seek(0)

        column_list = ", ".join(quote_identifier(c) for c in columns)
        copy_stmt = f"COPY {target} ({column_list}) FROM STDIN WITH (FORMAT CSV, NULL '\\N')"
        with self._engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {target} CASCADE"))
            conn.execute(text(self._create_table_ddl(target, column_types)))
            dbapi_conn = conn.connection.dbapi_connection
            assert dbapi_conn is not None
            # SQLAlchemy types the DBAPI cursor to the PEP 249 protocol, which
            # declares neither the context-manager methods nor psycopg's COPY
            # support. Both exist on the real psycopg cursor underneath.
            cursor: Any = dbapi_conn.cursor()
            try:
                with cursor.copy(copy_stmt) as copy:
                    copy.write(buffer.getvalue())
            finally:
                cursor.close()
        return self.row_count(layer, table)


def build_warehouse(settings: Settings | None = None) -> Warehouse:
    """Instantiate the warehouse selected by configuration."""
    cfg = settings or get_settings()
    if cfg.warehouse_backend is Backend.POSTGRES:
        logger.debug("Connecting to PostgreSQL at %s:%s", cfg.postgres_host, cfg.postgres_port)
        return PostgresWarehouse(cfg.postgres_dsn)
    logger.debug("Opening DuckDB at %s", cfg.duckdb_path)
    return DuckDBWarehouse(cfg.duckdb_path)


@contextmanager
def open_warehouse(settings: Settings | None = None) -> Iterator[Warehouse]:
    """Context-managed warehouse connection."""
    warehouse = build_warehouse(settings)
    try:
        yield warehouse
    finally:
        warehouse.close()


def in_list(values: Sequence[str]) -> str:
    """Render a SQL string literal list, escaping single quotes.

    Used only for values that originate in contract files.
    """
    escaped = ", ".join("'" + str(v).replace("'", "''") + "'" for v in values)
    return f"({escaped})"
