"""Application settings, sourced from the environment and ``.env``."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Backend(StrEnum):
    """Supported warehouse runtimes.

    Both execute the *same* SQL models (ADR-0002). DuckDB is the zero-setup
    local runtime; PostgreSQL is the reference warehouse.
    """

    DUCKDB = "duckdb"
    POSTGRES = "postgres"


class Settings(BaseSettings):
    """Runtime configuration.

    Every field is overridable through a ``COMMERCE_``-prefixed environment
    variable, which is how the Docker image and CI configure themselves.
    """

    model_config = SettingsConfigDict(
        env_prefix="COMMERCE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    warehouse_backend: Backend = Backend.DUCKDB

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "commerce"
    postgres_user: str = "commerce"
    postgres_password: SecretStr = SecretStr("commerce_local_dev_only")

    duckdb_path: Path = Path("data/processed/commerce.duckdb")

    raw_dir: Path = Path("data/raw/olist")
    interim_dir: Path = Path("data/interim")
    processed_dir: Path = Path("data/processed")
    artifacts_dir: Path = Path("artifacts")

    strict_quality: bool = Field(
        default=False,
        description="Treat WARNING-severity data quality findings as fatal.",
    )
    log_level: str = "INFO"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def postgres_dsn(self) -> str:
        """SQLAlchemy URL for the PostgreSQL warehouse."""
        pwd = self.postgres_password.get_secret_value()
        return (
            f"postgresql+psycopg://{self.postgres_user}:{pwd}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    def with_backend(self, backend: Backend | None) -> Settings:
        """Return a copy pinned to ``backend`` (no-op when ``None``)."""
        if backend is None or backend == self.warehouse_backend:
            return self
        return self.model_copy(update={"warehouse_backend": backend})


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton."""
    return Settings()
