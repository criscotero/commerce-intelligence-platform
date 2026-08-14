"""Typed access to the AI layer's YAML policy files.

Three files, three responsibilities:

    configs/models.yml     which model runs for which task, and what it costs
    configs/retrieval.yml  how the catalogue is indexed and searched
    configs/app.yml        when to call a model at all, and what to do on failure

They are parsed into frozen Pydantic models with ``extra="forbid"``, so a typo
in a key is a startup error rather than a silently ignored setting. Each loader
is ``lru_cache``d: the files are read once per process, and the parsed objects
are immutable, so there is no shared mutable configuration state.

Secrets are deliberately *not* here. The API key is read from the environment by
:class:`AISettings` and is a ``SecretStr`` that never lands in a log line or a
``repr``.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from commerce_intelligence.config.paths import config_file

# ---------------------------------------------------------------------------
# Environment-sourced settings
# ---------------------------------------------------------------------------


class AISettings(BaseSettings):
    """Runtime settings for the AI layer, all ``COMMERCE_AI_``-prefixed.

    ``api_key`` is the only secret. It is optional on purpose: the whole
    offline surface of this repository - retrieval, guardrails, the router, the
    deterministic evaluators, the entire test suite - runs without it, and
    :func:`commerce_intelligence.ai.llm.client.build_client` falls back to the
    stub transport when it is absent. That is what keeps CI free and
    reproducible (ADR-0016).
    """

    model_config = SettingsConfigDict(
        env_prefix="COMMERCE_AI_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    api_key: SecretStr | None = Field(
        default=None,
        description="Anthropic API key. Absent means the stub transport is used.",
    )
    # Named separately from the SDK's own ANTHROPIC_API_KEY so that a developer
    # with a personal key exported globally does not accidentally bill it from a
    # test run. Opting in is explicit.
    enabled: bool = Field(
        default=True,
        description="Master switch. False forces the stub transport even with a key present.",
    )
    # Where recorded provider exchanges live, for the contract tests and for
    # offline replay of the evaluation suite.
    cassette_dir: str = Field(default="tests/fixtures/cassettes")

    @property
    def has_credentials(self) -> bool:
        """True when a live provider call is both possible and permitted."""
        return self.enabled and self.api_key is not None


@lru_cache(maxsize=1)
def get_ai_settings() -> AISettings:
    """Process-wide AI settings."""
    return AISettings()


# ---------------------------------------------------------------------------
# configs/models.yml
# ---------------------------------------------------------------------------


class ModelPrice(BaseModel):
    """List-price snapshot for one model, in USD per million tokens."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_per_mtok: float
    output_per_mtok: float


class TaskDefaults(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Literal["anthropic"] = "anthropic"
    timeout_seconds: float = 60.0
    max_retries: int = 2
    max_output_tokens: int = 4096


class TaskProfile(BaseModel):
    """One routing entry: the model and settings for a named task."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    reason: str = Field(description="Why this task routes to this model. Required, not decorative.")
    provider: Literal["anthropic"] | None = None
    timeout_seconds: float | None = None
    max_retries: int | None = None
    max_output_tokens: int | None = None
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None


class ModelRegistry(BaseModel):
    """Parsed ``configs/models.yml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int
    prices: dict[str, ModelPrice]
    defaults: TaskDefaults
    tasks: dict[str, TaskProfile]

    def resolve(self, task: str) -> ResolvedTask:
        """Merge a task profile over the defaults into a complete call spec.

        Raises :class:`KeyError` for an unknown task. That is intentional: the
        set of tasks is closed and lives in one file, so an unknown name is a
        bug in the caller rather than something to paper over with a default.
        """
        if task not in self.tasks:
            raise KeyError(f"Unknown model task {task!r}. Known tasks: {sorted(self.tasks)}")
        profile = self.tasks[task]
        return ResolvedTask(
            task=task,
            model=profile.model,
            provider=profile.provider or self.defaults.provider,
            timeout_seconds=(
                profile.timeout_seconds
                if profile.timeout_seconds is not None
                else self.defaults.timeout_seconds
            ),
            max_retries=(
                profile.max_retries
                if profile.max_retries is not None
                else self.defaults.max_retries
            ),
            max_output_tokens=(
                profile.max_output_tokens
                if profile.max_output_tokens is not None
                else self.defaults.max_output_tokens
            ),
            effort=profile.effort,
            reason=profile.reason,
        )

    def price(self, model: str) -> ModelPrice | None:
        """List price for a model, or ``None`` if it is not in the snapshot.

        A missing price is not an error - it means cost cannot be estimated for
        that model, and the estimator reports ``None`` rather than guessing.
        """
        return self.prices.get(model)


class ResolvedTask(BaseModel):
    """A fully resolved call specification. What the client actually sends."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task: str
    model: str
    provider: Literal["anthropic"]
    timeout_seconds: float
    max_retries: int
    max_output_tokens: int
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None
    reason: str


# ---------------------------------------------------------------------------
# configs/retrieval.yml
# ---------------------------------------------------------------------------


class IndexConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    k1: float = 1.5
    b: float = 0.75
    field_weights: dict[str, float] = Field(default_factory=dict)
    strip_sql_keywords: bool = True


class RetrievalPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    top_k: int = 5
    min_score_ratio: float = 0.25
    min_absolute_score: float = 1.0
    always_include: list[str] = Field(default_factory=list)


class ContextPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_context_chars: int = 12000
    order: Literal["ascending_score", "descending_score"] = "ascending_score"


class RetrievalConfig(BaseModel):
    """Parsed ``configs/retrieval.yml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int
    index: IndexConfig
    retrieval: RetrievalPolicy
    context: ContextPolicy
    synonyms: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Business term -> schema vocabulary. Additive, never substitutive.",
    )


# ---------------------------------------------------------------------------
# configs/app.yml
# ---------------------------------------------------------------------------


class AskPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_repair_attempts: int = 1
    default_row_limit: int = 50
    max_row_limit: int = 500
    total_timeout_seconds: float = 180.0
    sql_timeout_seconds: float = 30.0


class TriagePolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    escalate_confidences: list[str] = Field(default_factory=list)
    min_baseline_confidence: float = 0.60
    batch_size: int = 32
    max_concurrency: int = 4
    max_review_chars: int = 1000


class FallbackPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Literal["deterministic", "error"] = "deterministic"
    label_degraded_responses: bool = True


class SecurityPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_question_chars: int = 500
    reject_control_characters: bool = True
    redact_log_fields: list[str] = Field(default_factory=list)


class AppConfig(BaseModel):
    """Parsed ``configs/app.yml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int
    ask: AskPolicy
    triage: TriagePolicy
    fallback: FallbackPolicy
    security: SecurityPolicy


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------


def _read_yaml(name: str) -> Any:
    return yaml.safe_load(config_file(name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def get_model_registry() -> ModelRegistry:
    """Parsed ``configs/models.yml`` (cached)."""
    return ModelRegistry.model_validate(_read_yaml("models.yml"))


@lru_cache(maxsize=1)
def get_retrieval_config() -> RetrievalConfig:
    """Parsed ``configs/retrieval.yml`` (cached)."""
    return RetrievalConfig.model_validate(_read_yaml("retrieval.yml"))


@lru_cache(maxsize=1)
def get_app_config() -> AppConfig:
    """Parsed ``configs/app.yml`` (cached)."""
    return AppConfig.model_validate(_read_yaml("app.yml"))
