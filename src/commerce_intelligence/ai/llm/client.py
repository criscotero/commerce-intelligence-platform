"""The LLM client: one Protocol, one live transport, one offline transport.

Everything a model call needs to be survivable and measurable is here and
nowhere else - timeouts, bounded retries, refusal handling, schema validation,
token accounting, cost estimation, structured logging. A workflow calls
``generate`` and gets back either a validated object or a typed exception.

The retry policy deserves a note. The Anthropic SDK already retries connection
errors, 408, 409, 429 and 5xx with exponential backoff, and it does it better
than a hand-rolled loop would (it reads ``retry-after``). So this module does
not re-implement transport retries; it configures the SDK's budget from
``configs/models.yml`` and translates whatever survives into the exception
hierarchy. The one retry this module *does* own is the schema-validation retry,
because that is an application concern the SDK knows nothing about: a response
that parses as JSON but fails our Pydantic model is worth exactly one more
attempt, with the validation error fed back, and then it is a failure.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ValidationError

from commerce_intelligence.ai.config import (
    AISettings,
    ResolvedTask,
    get_ai_settings,
    get_model_registry,
)
from commerce_intelligence.ai.exceptions import (
    ContextLengthError,
    ModelRefusalError,
    OutputValidationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from commerce_intelligence.ai.llm.models import LLMRequest, LLMResponse, TokenUsage
from commerce_intelligence.ai.llm.structured_output import output_config_for
from commerce_intelligence.ai.observability.events import record_llm_call

logger = logging.getLogger(__name__)

# One extra attempt when the response is well-formed JSON that fails our schema.
# Not configurable: a second re-ask has never been the difference between a
# working system and a broken one, and making it configurable invites someone to
# set it to 10.
_SCHEMA_RETRY_BUDGET = 1


@runtime_checkable
class LLMClient(Protocol):
    """What application code depends on. Deliberately one method wide."""

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Run ``request`` and return a validated response.

        Raises:
            ProviderTimeoutError: the task's wall-clock budget was exceeded.
            ProviderRateLimitError: rate limited after the retry budget.
            ProviderUnavailableError: connection or server failure after retries.
            ContextLengthError: the assembled prompt exceeded the context window.
            ModelRefusalError: the provider declined the request.
            OutputValidationError: output did not satisfy the declared schema.
        """
        ...


# ---------------------------------------------------------------------------
# Shared behaviour
# ---------------------------------------------------------------------------


def _validate(request: LLMRequest, text: str) -> Any | None:
    """Validate raw model text against the request's schema.

    This is the gate in section 7 of the brief: nothing that fails here reaches
    business logic. Note it validates against the *original* Pydantic model, so
    the range and length constraints stripped from the provider schema are
    enforced here instead.
    """
    schema = request.output_schema
    if schema is None:
        return None
    stripped = text.strip()
    if not stripped:
        raise OutputValidationError(
            f"{request.task}: model returned an empty body where "
            f"{schema.__name__} JSON was required",
            raw_output=text,
        )
    try:
        return schema.model_validate_json(stripped)
    except ValidationError as exc:
        raise OutputValidationError(
            f"{request.task}: response did not satisfy {schema.__name__}: {exc}",
            raw_output=text,
        ) from exc
    except json.JSONDecodeError as exc:
        raise OutputValidationError(
            f"{request.task}: response was not valid JSON: {exc}",
            raw_output=text,
        ) from exc


def _repair_instruction(error: OutputValidationError, schema: type[BaseModel]) -> str:
    """The follow-up turn sent on a schema-validation retry.

    Names the failure specifically instead of saying "try again", because a
    generic re-ask reliably produces the same generic mistake.
    """
    return (
        f"Your previous response could not be parsed as {schema.__name__}.\n"
        f"Validation error: {error}\n\n"
        "Return only a JSON object matching the required schema. "
        "No prose, no markdown fence, no trailing commentary."
    )


# ---------------------------------------------------------------------------
# Live transport
# ---------------------------------------------------------------------------


class AnthropicClient:
    """Live transport. The only place in the repository that imports ``anthropic``."""

    provider = "anthropic"

    def __init__(self, settings: AISettings | None = None) -> None:
        # Imported lazily so that importing this module - which the CLI and the
        # API both do at startup - does not require the SDK to be importable in
        # environments that only ever use the stub.
        from anthropic import AsyncAnthropic

        self._settings = settings or get_ai_settings()
        key = self._settings.api_key
        if key is None:
            raise ProviderError(
                "AnthropicClient requires COMMERCE_AI_API_KEY. "
                "Use build_client() to fall back to the stub transport."
            )
        # Retries are set per request from the task profile, so the client-level
        # value is only a floor.
        self._client = AsyncAnthropic(api_key=key.get_secret_value(), max_retries=0)
        self._registry = get_model_registry()

    async def generate(self, request: LLMRequest) -> LLMResponse:
        spec = self._registry.resolve(request.task)
        started = time.perf_counter()

        # Message history for this call. On a schema-validation retry the failed
        # response and the specific complaint are appended, so the model is
        # correcting a named mistake rather than guessing again.
        messages: list[dict[str, Any]] = [{"role": "user", "content": request.user}]
        last_error: OutputValidationError | None = None

        for attempt in range(_SCHEMA_RETRY_BUDGET + 1):
            text, stop_reason, usage = await self._call(request, spec, messages)
            try:
                parsed = _validate(request, text)
            except OutputValidationError as exc:
                last_error = exc
                if attempt == _SCHEMA_RETRY_BUDGET or request.output_schema is None:
                    self._emit(request, spec, usage, started, attempt, failed=exc.category)
                    raise
                logger.warning(
                    "schema validation failed, retrying once",
                    extra={
                        "request_id": request.request_id,
                        "task": request.task,
                        "attempt": attempt,
                    },
                )
                messages.append({"role": "assistant", "content": text})
                messages.append(
                    {"role": "user", "content": _repair_instruction(exc, request.output_schema)}
                )
                continue

            latency_ms = (time.perf_counter() - started) * 1000
            cost = usage.estimated_cost_usd(self._registry.price(spec.model))
            response = LLMResponse(
                request_id=request.request_id,
                task=request.task,
                model=spec.model,
                provider=self.provider,
                prompt_id=request.prompt_id,
                prompt_version=request.prompt_version,
                text=text,
                parsed=parsed,
                usage=usage,
                latency_ms=latency_ms,
                stop_reason=stop_reason,
                retry_count=attempt,
                estimated_cost_usd=cost,
                stubbed=False,
            )
            record_llm_call(response, request.metadata)
            return response

        # Unreachable: the loop either returns or raises. Kept explicit so that
        # a future edit to the loop bounds cannot silently fall through to None.
        raise last_error or ProviderError(f"{request.task}: exhausted attempts with no response")

    async def _call(
        self,
        request: LLMRequest,
        spec: ResolvedTask,
        messages: list[dict[str, Any]],
    ) -> tuple[str, str | None, TokenUsage]:
        """One provider round trip, with SDK errors translated to ours."""
        import anthropic

        # The system prompt is the stable prefix; marking it cacheable is what
        # makes the retrieved catalogue cheap to re-send across a session. The
        # user's question deliberately follows it and is never marked.
        system: list[dict[str, Any]] = [{"type": "text", "text": request.system}]
        if request.cache_system_prompt:
            system[0]["cache_control"] = {"type": "ephemeral"}

        kwargs: dict[str, Any] = {
            "model": spec.model,
            "max_tokens": spec.max_output_tokens,
            "system": system,
            "messages": messages,
        }
        # No temperature / top_p / top_k anywhere: the frontier models this
        # routes to reject them outright, and steering here is done with the
        # prompt and `effort` instead.
        if spec.effort is not None:
            kwargs["output_config"] = {"effort": spec.effort}
        if request.output_schema is not None:
            fmt = output_config_for(request.output_schema)
            kwargs.setdefault("output_config", {}).update(fmt)

        client = self._client.with_options(
            timeout=spec.timeout_seconds,
            max_retries=spec.max_retries,
        )

        try:
            message = await client.messages.create(**kwargs)
        except anthropic.APITimeoutError as exc:
            raise ProviderTimeoutError(
                f"{request.task}: no response within {spec.timeout_seconds}s"
            ) from exc
        except anthropic.RateLimitError as exc:
            retry_after = exc.response.headers.get("retry-after") if exc.response else None
            raise ProviderRateLimitError(
                f"{request.task}: rate limited after {spec.max_retries} retries",
                retry_after_seconds=float(retry_after) if retry_after else None,
            ) from exc
        except anthropic.BadRequestError as exc:
            # The one 400 the application can act on: retrieve fewer documents
            # and the same question may fit. Everything else is a bug in how we
            # built the request, and should surface loudly.
            if "context" in str(exc).lower() or "too long" in str(exc).lower():
                raise ContextLengthError(f"{request.task}: prompt exceeded context window") from exc
            raise ProviderError(f"{request.task}: malformed request: {exc}") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderUnavailableError(f"{request.task}: connection failed: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderUnavailableError(
                f"{request.task}: provider returned {exc.status_code}"
            ) from exc

        # Check stop_reason before touching content. A refusal returns HTTP 200
        # with an empty or partial content list, so indexing content[0] first
        # would raise IndexError and hide the actual event.
        if message.stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            raise ModelRefusalError(
                f"{request.task}: provider declined the request",
                refusal_category=getattr(details, "category", None),
            )

        text = "".join(block.text for block in message.content if block.type == "text")
        usage = TokenUsage(
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
            cache_read_input_tokens=getattr(message.usage, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(message.usage, "cache_creation_input_tokens", 0)
            or 0,
        )
        return text, message.stop_reason, usage

    def _emit(
        self,
        request: LLMRequest,
        spec: ResolvedTask,
        usage: TokenUsage,
        started: float,
        attempt: int,
        *,
        failed: str,
    ) -> None:
        """Record a call that burned tokens and then failed validation.

        Failed calls cost money. Omitting them from the cost metric is the
        easiest way to build a dashboard that understates spend.
        """
        record_llm_call(
            LLMResponse(
                request_id=request.request_id,
                task=request.task,
                model=spec.model,
                provider=self.provider,
                prompt_id=request.prompt_id,
                prompt_version=request.prompt_version,
                text="",
                usage=usage,
                latency_ms=(time.perf_counter() - started) * 1000,
                retry_count=attempt,
                estimated_cost_usd=usage.estimated_cost_usd(self._registry.price(spec.model)),
            ),
            {**request.metadata, "error_category": failed},
        )


# ---------------------------------------------------------------------------
# Offline transport
# ---------------------------------------------------------------------------


class StubClient:
    """Deterministic offline transport. No network, no key, no cost.

    This is not a mock bolted on for the test suite - it is the reason the whole
    repository is runnable and CI is free. Handlers are registered per task and
    return a schema-valid object, so every layer above the provider boundary
    (retrieval, guardrails, workflow control flow, fallbacks, the API, the
    deterministic evaluators) is exercised end to end without an API key.

    What it deliberately does *not* do is simulate model quality. A stubbed run
    tells you the plumbing is correct; it tells you nothing about whether the
    SQL was right. Responses are flagged ``stubbed=True`` so an evaluation
    report can never present the two as the same thing.
    """

    provider = "stub"

    def __init__(self, handlers: dict[str, Any] | None = None) -> None:
        self._handlers = dict(handlers or {})
        self._registry = get_model_registry()
        self.calls: list[LLMRequest] = []

    def register(self, task: str, handler: Any) -> None:
        """Bind ``task`` to a callable taking an :class:`LLMRequest`.

        The handler returns either a ``str`` (used as the raw response body) or
        a ``BaseModel`` (serialised to JSON). Returning a model is the common
        case and keeps handlers readable.
        """
        self._handlers[task] = handler

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        spec = self._registry.resolve(request.task)
        handler = self._handlers.get(request.task)
        if handler is None:
            raise ProviderError(
                f"StubClient has no handler for task {request.task!r}. "
                f"Registered: {sorted(self._handlers)}"
            )

        started = time.perf_counter()
        produced = handler(request)
        text = produced.model_dump_json() if isinstance(produced, BaseModel) else str(produced)

        # Validation runs exactly as it does on the live path. A stub handler
        # that returns something the schema rejects fails the same way a model
        # would, which is what makes the stub useful for testing the failure
        # branches rather than only the happy one.
        parsed = _validate(request, text)

        # Rough token accounting so cost-reporting code paths are exercised
        # rather than skipped offline. ~4 characters per token is a crude
        # approximation and is labelled as such wherever it surfaces.
        usage = TokenUsage(
            input_tokens=(len(request.system) + len(request.user)) // 4,
            output_tokens=len(text) // 4,
        )
        response = LLMResponse(
            request_id=request.request_id,
            task=request.task,
            model=spec.model,
            provider=self.provider,
            prompt_id=request.prompt_id,
            prompt_version=request.prompt_version,
            text=text,
            parsed=parsed,
            usage=usage,
            latency_ms=(time.perf_counter() - started) * 1000,
            stop_reason="end_turn",
            estimated_cost_usd=usage.estimated_cost_usd(self._registry.price(spec.model)),
            stubbed=True,
        )
        record_llm_call(response, request.metadata)
        return response


def build_client(settings: AISettings | None = None) -> LLMClient:
    """Return the live client when credentials allow it, the stub otherwise.

    The fallback is silent by design at the type level and loud in the logs: a
    developer who forgot to export a key gets a working system with a warning,
    not a stack trace three layers deep in a workflow.
    """
    cfg = settings or get_ai_settings()
    if cfg.has_credentials:
        return AnthropicClient(cfg)
    logger.warning(
        "no COMMERCE_AI_API_KEY configured; using the offline stub transport. "
        "Responses are deterministic placeholders, not model output."
    )
    return StubClient()
