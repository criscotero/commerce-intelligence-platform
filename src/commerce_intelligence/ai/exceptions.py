"""Exception hierarchy for the AI layer.

Every failure mode a caller might reasonably want to distinguish gets a class,
because the API layer maps them to different HTTP statuses and the fallback
policy branches on them. The rule is: if two failures deserve different
behaviour, they are different types; if they only deserve a different message,
they are the same type with a different message.

``category`` exists so observability can aggregate without string-matching the
class name, and so the error-rate metric has a stable dimension.
"""

from __future__ import annotations


class AIError(Exception):
    """Base for everything raised by ``commerce_intelligence.ai``."""

    category = "ai_error"


# ---------------------------------------------------------------------------
# Provider-side failures
# ---------------------------------------------------------------------------


class ProviderError(AIError):
    """The model provider did not return a usable response."""

    category = "provider_error"


class ProviderUnavailableError(ProviderError):
    """Connection failure, 5xx, or overload after the retry budget is spent.

    Retryable in principle, but the budget is already gone by the time this is
    raised - the caller's job now is to degrade, not to try again.
    """

    category = "provider_unavailable"


class ProviderRateLimitError(ProviderError):
    """429 after the retry budget is spent.

    Separate from :class:`ProviderUnavailableError` because the operational
    response differs: this one means "shed load or raise the quota", not
    "the provider is broken".
    """

    category = "provider_rate_limit"

    def __init__(self, message: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class ProviderTimeoutError(ProviderError):
    """The request exceeded the task's configured wall-clock timeout."""

    category = "provider_timeout"


class ContextLengthError(ProviderError):
    """The assembled prompt exceeded the model's context window.

    Distinct from a generic bad request because it is the one provider 400 that
    the application can sometimes fix itself, by retrieving fewer documents.
    """

    category = "context_length"


class ModelRefusalError(ProviderError):
    """The model declined the request (``stop_reason == "refusal"``).

    Surfaced rather than retried. A refusal on this workload is far more likely
    to be a prompt-injection attempt reaching the model than a false positive,
    so it is logged as a security-relevant event.
    """

    category = "model_refusal"

    def __init__(self, message: str, refusal_category: str | None = None) -> None:
        super().__init__(message)
        self.refusal_category = refusal_category


# ---------------------------------------------------------------------------
# Output-validation failures
# ---------------------------------------------------------------------------


class OutputValidationError(AIError):
    """The model returned something that does not satisfy the declared schema.

    This is the boundary that stops unvalidated model output from entering
    business logic. It is a normal, expected event - not an exceptional one -
    which is why it is measured (``llm_output_validation_failures``) rather than
    merely logged.
    """

    category = "output_validation"

    def __init__(self, message: str, raw_output: str | None = None) -> None:
        super().__init__(message)
        # Truncated: the raw output goes into a debug log, and an unbounded
        # model response should not be able to blow up a log line.
        self.raw_output = raw_output[:2000] if raw_output else None


# ---------------------------------------------------------------------------
# Guardrail failures
# ---------------------------------------------------------------------------


class GuardrailError(AIError):
    """A deterministic policy check rejected model output before it took effect."""

    category = "guardrail"


class SQLPolicyError(GuardrailError):
    """Generated SQL violated the execution policy.

    ``violations`` is the structured list of what was wrong. It is handed back
    to the model verbatim on the single repair attempt, which is why it is a
    list of specific statements rather than one prose blob.
    """

    category = "sql_policy"

    def __init__(self, message: str, violations: list[str] | None = None) -> None:
        super().__init__(message)
        self.violations = violations or []


class UnsafeInputError(GuardrailError):
    """Untrusted input failed validation before any model call was made.

    Raised by the security layer, not the model. Nothing is billed for it.
    """

    category = "unsafe_input"


# ---------------------------------------------------------------------------
# Retrieval failures
# ---------------------------------------------------------------------------


class RetrievalError(AIError):
    """The catalogue could not be built or searched."""

    category = "retrieval_error"


class NoRelevantContextError(RetrievalError):
    """Retrieval returned nothing above the relevance floor.

    The single most important failure mode in a RAG system, and the one most
    often left unhandled: the honest response to "the knowledge base does not
    cover this" is a refusal, and refusing in code is strictly more reliable
    than asking a model to refuse. See ADR-0010.
    """

    category = "no_relevant_context"
