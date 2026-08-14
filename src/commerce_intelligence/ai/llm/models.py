"""Transport-neutral request and response models.

These are the only shapes that cross the provider boundary. A response carries
everything needed to answer the four questions an operator asks about an AI
system in production - what ran, how long it took, how many tokens it burned,
and what it cost - without anyone having to reach back into the SDK object.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from commerce_intelligence.ai.config import ModelPrice


def new_request_id() -> str:
    """A short, sortable-enough correlation id.

    Not a UUID in full: this value appears in every log line and in the API
    response body, and 32 hex characters of it is noise. Collision risk across
    the volume this system handles is not a real concern.
    """
    return uuid.uuid4().hex[:16]


class TokenUsage(BaseModel):
    """Token accounting for one model call.

    Cache fields matter here: the retrieved catalogue and the system prompt are
    a stable prefix across requests, so ``cache_read_input_tokens`` is what
    tells you whether prompt caching is actually working. A silent cache
    invalidation is invisible in latency but obvious in this number.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    @property
    def total_input_tokens(self) -> int:
        """Every input token the request touched, cached or not.

        ``input_tokens`` alone is the *uncached remainder*, which is the single
        most misread field in provider usage reporting.
        """
        return self.input_tokens + self.cache_read_input_tokens + self.cache_creation_input_tokens

    @property
    def total_tokens(self) -> int:
        return self.total_input_tokens + self.output_tokens

    def estimated_cost_usd(self, price: ModelPrice | None) -> float | None:
        """Estimated cost, or ``None`` when the model has no price snapshot.

        Cached reads bill at roughly 0.1x input and cache writes at roughly
        1.25x; both multipliers are applied here rather than assuming every
        input token costs full price, which would overstate a cache-warm
        workload substantially.

        This is an estimate against a list-price snapshot in ``configs/
        models.yml``, not an invoice. It is right for comparing two designs and
        wrong for accounting.
        """
        if price is None:
            return None
        per_token_in = price.input_per_mtok / 1_000_000
        per_token_out = price.output_per_mtok / 1_000_000
        return (
            self.input_tokens * per_token_in
            + self.cache_read_input_tokens * per_token_in * 0.1
            + self.cache_creation_input_tokens * per_token_in * 1.25
            + self.output_tokens * per_token_out
        )


class LLMRequest(BaseModel):
    """One call to the provider boundary.

    ``task`` names an entry in ``configs/models.yml``; the client resolves it to
    a model and settings. Callers do not choose models.

    ``prompt_id`` and ``prompt_version`` are carried through to the response and
    into every log line, so a behaviour change can be attributed to a prompt
    revision after the fact. An evaluation result that cannot name the prompt
    version that produced it is not reproducible.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    task: str
    system: str
    user: str
    prompt_id: str
    prompt_version: str

    # When set, the provider is asked to emit JSON matching this schema and the
    # client validates the response against it before returning. When unset the
    # response is free text and ``LLMResponse.parsed`` is None.
    output_schema: type[BaseModel] | None = None

    request_id: str = Field(default_factory=new_request_id)

    # Non-secret dimensions for logs and metrics: workflow name, attempt number,
    # case id during evaluation. Never user content - that is redacted by the
    # security layer before logging, and putting it here would bypass that.
    metadata: dict[str, str] = Field(default_factory=dict)

    # Marks the stable prefix for prompt caching. The system prompt and the
    # retrieved catalogue are cacheable; the user's question is not, and must
    # therefore be rendered after it. See docs/ai-system-design.md#caching.
    cache_system_prompt: bool = True


class LLMResponse(BaseModel):
    """The result of one call, with everything observability needs attached."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: str
    task: str
    model: str
    provider: str
    prompt_id: str
    prompt_version: str

    text: str
    # Populated only when the request declared an ``output_schema``. Typed as
    # Any because the concrete type is the caller's schema; callers immediately
    # narrow it via ``parsed_as``.
    parsed: Any | None = None

    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = 0.0
    stop_reason: str | None = None
    retry_count: int = 0
    estimated_cost_usd: float | None = None

    # True when this response came from the stub transport rather than a live
    # provider. Surfaced so an evaluation report can never silently mix stubbed
    # and live results into one number.
    stubbed: bool = False

    def parsed_as(self, schema: type[BaseModel]) -> Any:
        """Return ``parsed`` narrowed to ``schema``, or raise if it is missing.

        A tiny helper, but it removes the ``assert response.parsed is not None``
        that would otherwise appear at every call site and would be compiled
        away under ``python -O``.
        """
        if self.parsed is None:
            raise ValueError(
                f"Response {self.request_id} carries no parsed output; "
                f"the request did not declare an output_schema"
            )
        if not isinstance(self.parsed, schema):
            raise TypeError(
                f"Response {self.request_id} parsed as {type(self.parsed).__name__}, "
                f"caller expected {schema.__name__}"
            )
        return self.parsed
