"""Contract tests for the Anthropic transport.

These pin the *shape* of what we send and how we react to what comes back,
against a fake SDK client. They never touch the network and never cost
anything, which is the point: the request contract is exactly the kind of thing
that breaks silently on an SDK upgrade and would otherwise only be discovered in
production.

What is pinned here:

  * the request body carries no parameter the target models reject
  * the system prompt is marked cacheable and the question is not in it
  * structured output is requested via ``output_config.format``, not the
    deprecated top-level ``output_format``
  * every SDK exception maps to our own hierarchy
  * a refusal is detected from ``stop_reason`` before ``content`` is touched
  * a schema-invalid response is retried exactly once, then raises
  * token usage and cost are recorded on both the success and failure paths
"""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from commerce_intelligence.ai.config import AISettings
from commerce_intelligence.ai.exceptions import (
    ContextLengthError,
    ModelRefusalError,
    OutputValidationError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from commerce_intelligence.ai.llm.models import LLMRequest
from commerce_intelligence.ai.llm.schemas import SqlPlan
from commerce_intelligence.ai.observability.metrics import get_metrics

pytestmark = [pytest.mark.contract, pytest.mark.unit]


# ---------------------------------------------------------------------------
# A fake SDK surface
# ---------------------------------------------------------------------------


class _Block:
    def __init__(self, text: str) -> None:
        self.type = "text"
        self.text = text


class _Usage:
    def __init__(self) -> None:
        self.input_tokens = 1200
        self.output_tokens = 300
        self.cache_read_input_tokens = 800
        self.cache_creation_input_tokens = 0


class _Message:
    def __init__(self, text: str, stop_reason: str = "end_turn") -> None:
        self.content = [_Block(text)] if text else []
        self.stop_reason = stop_reason
        self.usage = _Usage()
        self.stop_details = None


class _Messages:
    """Records every request and replays a scripted sequence of outcomes."""

    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.requests: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _FakeClient:
    def __init__(self, outcomes: list[Any]) -> None:
        self.messages = _Messages(outcomes)

    def with_options(self, **_kwargs: Any) -> _FakeClient:
        return self


@pytest.fixture
def anthropic_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Install a stand-in ``anthropic`` module with the SDK's exception types.

    The real SDK is installed, but constructing its exceptions requires HTTP
    response objects. Substituting a module with the same *names* keeps the
    mapping under test - which is the part that can regress - without building
    fake httpx responses.
    """
    module = types.ModuleType("anthropic")

    class APIError(Exception): ...

    class APITimeoutError(APIError): ...

    class APIConnectionError(APIError): ...

    class BadRequestError(APIError): ...

    class RateLimitError(APIError):
        def __init__(self, message: str = "rate limited") -> None:
            super().__init__(message)
            self.response = types.SimpleNamespace(headers={"retry-after": "12"})

    class APIStatusError(APIError):
        def __init__(self, message: str = "server error", status_code: int = 503) -> None:
            super().__init__(message)
            self.status_code = status_code

    module.APIError = APIError  # type: ignore[attr-defined]
    module.APITimeoutError = APITimeoutError  # type: ignore[attr-defined]
    module.APIConnectionError = APIConnectionError  # type: ignore[attr-defined]
    module.BadRequestError = BadRequestError  # type: ignore[attr-defined]
    module.RateLimitError = RateLimitError  # type: ignore[attr-defined]
    module.APIStatusError = APIStatusError  # type: ignore[attr-defined]
    module.AsyncAnthropic = lambda **_kwargs: None  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "anthropic", module)
    return module


def _client(outcomes: list[Any]) -> Any:
    """An AnthropicClient wired to the fake transport.

    Constructed via ``__new__`` so the real ``AsyncAnthropic`` is never built.
    Typed ``Any`` because the private attributes are deliberately being
    substituted - the point of a contract test is to exercise the real
    ``generate`` against a controlled transport.
    """
    from commerce_intelligence.ai.config import get_model_registry
    from commerce_intelligence.ai.llm.client import AnthropicClient

    client: Any = AnthropicClient.__new__(AnthropicClient)
    client._settings = AISettings(api_key="sk-test")
    client._client = _FakeClient(outcomes)
    client._registry = get_model_registry()
    return client


def _request(**overrides: Any) -> LLMRequest:
    payload: dict[str, Any] = {
        "task": "sql_authoring",
        "system": "SYSTEM RULES",
        "user": "USER QUESTION",
        "prompt_id": "ask.sql_authoring",
        "prompt_version": "1",
        "output_schema": SqlPlan,
    }
    payload.update(overrides)
    return LLMRequest(**payload)


_VALID_PLAN = (
    '{"sql":"SELECT 1 FROM marts.mart_seller_scorecard","tables_used":'
    '["marts.mart_seller_scorecard"],"metrics_cited":["gmv"],'
    '"assumptions":[],"refusal":null}'
)


# ---------------------------------------------------------------------------
# Request shape
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_request_omits_parameters_the_models_reject(anthropic_module) -> None:
    """`temperature`, `top_p`, `top_k` and `budget_tokens` are 400s on the
    frontier models this routes to. Sending one would break every request."""
    client = _client([_Message(_VALID_PLAN)])
    await client.generate(_request())
    sent = client._client.messages.requests[0]
    for forbidden in ("temperature", "top_p", "top_k"):
        assert forbidden not in sent
    assert "budget_tokens" not in str(sent.get("thinking", {}))


@pytest.mark.anyio
async def test_system_prompt_is_cacheable_and_excludes_the_question(anthropic_module) -> None:
    """The cache only works if the system half is byte-stable, which means the
    per-request question must not be in it."""
    client = _client([_Message(_VALID_PLAN)])
    await client.generate(_request())
    sent = client._client.messages.requests[0]

    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert sent["system"][0]["text"] == "SYSTEM RULES"
    assert "USER QUESTION" not in sent["system"][0]["text"]
    assert sent["messages"][0]["content"] == "USER QUESTION"


@pytest.mark.anyio
async def test_structured_output_uses_output_config_format(anthropic_module) -> None:
    """`output_format` at the top level is deprecated API-wide."""
    client = _client([_Message(_VALID_PLAN)])
    await client.generate(_request())
    sent = client._client.messages.requests[0]

    assert "output_format" not in sent
    schema = sent["output_config"]["format"]
    assert schema["type"] == "json_schema"
    assert schema["schema"]["additionalProperties"] is False


@pytest.mark.anyio
async def test_effort_comes_from_the_routing_table(anthropic_module) -> None:
    client = _client([_Message(_VALID_PLAN)])
    await client.generate(_request())
    sent = client._client.messages.requests[0]
    assert sent["output_config"]["effort"] == "high"
    assert sent["model"] == "claude-opus-5"
    assert sent["max_tokens"] == 8192


@pytest.mark.anyio
async def test_cheap_task_routes_to_the_cheap_model(anthropic_module) -> None:
    """Model routing is config, and this is the assertion that it is wired."""
    client = _client(
        [
            _Message(
                '{"aspects":[],"overall_sentiment":"neutral",'
                '"contradicts_operational_facts":false,"unresolved":null}'
            )
        ]
    )
    from commerce_intelligence.ai.llm.schemas import ReviewAnalysis

    await client.generate(
        _request(
            task="review_extraction",
            output_schema=ReviewAnalysis,
            prompt_id="triage.review_extraction",
        )
    )
    assert client._client.messages.requests[0]["model"] == "claude-haiku-4-5"


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("sdk_error", "expected"),
    [
        ("APITimeoutError", ProviderTimeoutError),
        ("RateLimitError", ProviderRateLimitError),
        ("APIConnectionError", ProviderUnavailableError),
        ("APIStatusError", ProviderUnavailableError),
    ],
)
async def test_sdk_errors_map_to_our_hierarchy(anthropic_module, sdk_error, expected) -> None:
    """Callers branch on these types; a mismapping silently changes behaviour."""
    error_class = getattr(anthropic_module, sdk_error)
    client = _client([error_class()])
    with pytest.raises(expected):
        await client.generate(_request())


@pytest.mark.anyio
async def test_rate_limit_carries_retry_after(anthropic_module) -> None:
    client = _client([anthropic_module.RateLimitError()])
    with pytest.raises(ProviderRateLimitError) as exc:
        await client.generate(_request())
    assert exc.value.retry_after_seconds == 12.0


@pytest.mark.anyio
async def test_context_overflow_is_distinguished_from_other_400s(anthropic_module) -> None:
    """The one provider 400 the application can act on: retrieve less."""
    client = _client([anthropic_module.BadRequestError("prompt is too long for context window")])
    with pytest.raises(ContextLengthError):
        await client.generate(_request())


@pytest.mark.anyio
async def test_refusal_is_detected_before_content_is_read(anthropic_module) -> None:
    """A refusal returns HTTP 200 with an empty content list.

    Code that indexes content[0] first raises IndexError and hides the actual
    event, which is exactly the bug this asserts against.
    """
    client = _client([_Message("", stop_reason="refusal")])
    with pytest.raises(ModelRefusalError):
        await client.generate(_request())


# ---------------------------------------------------------------------------
# Output validation
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_valid_response_is_parsed_into_the_schema(anthropic_module) -> None:
    client = _client([_Message(_VALID_PLAN)])
    response = await client.generate(_request())
    plan = response.parsed_as(SqlPlan)
    assert plan.tables_used == ["marts.mart_seller_scorecard"]
    assert response.retry_count == 0


@pytest.mark.anyio
async def test_schema_failure_is_retried_exactly_once(anthropic_module) -> None:
    """One re-ask with the specific validation error, then success."""
    client = _client([_Message("not json at all"), _Message(_VALID_PLAN)])
    response = await client.generate(_request())
    assert response.retry_count == 1
    assert len(client._client.messages.requests) == 2

    # The retry must name the failure rather than say "try again" - a generic
    # re-ask reliably produces the same generic mistake.
    retry_messages = client._client.messages.requests[1]["messages"]
    assert retry_messages[1]["content"] == "not json at all"
    assert "SqlPlan" in retry_messages[2]["content"]


@pytest.mark.anyio
async def test_second_schema_failure_raises(anthropic_module) -> None:
    """The budget is one retry. Not two, not unbounded."""
    client = _client([_Message("garbage"), _Message("still garbage")])
    with pytest.raises(OutputValidationError):
        await client.generate(_request())
    assert len(client._client.messages.requests) == 2


@pytest.mark.anyio
async def test_constraints_stripped_from_the_wire_schema_are_still_enforced(
    anthropic_module,
) -> None:
    """`confidence` is bounded 0..1 on the model but the bound is not sent.

    The provider rejects range keywords, so they are stripped from the wire
    schema - and enforced locally instead. An out-of-range value must therefore
    still fail validation.
    """
    from commerce_intelligence.ai.llm.schemas import ReviewAnalysis

    client = _client(
        [
            _Message(
                '{"aspects":[{"theme":"logistics","sentiment":"negative",'
                '"evidence_pt":"atrasou","confidence":9.5}],'
                '"overall_sentiment":"negative","contradicts_operational_facts":false,'
                '"unresolved":null}'
            )
        ]
        * 2
    )
    with pytest.raises(OutputValidationError):
        await client.generate(
            _request(
                task="review_extraction",
                output_schema=ReviewAnalysis,
                prompt_id="triage.review_extraction",
            )
        )


# ---------------------------------------------------------------------------
# Accounting
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_usage_and_cost_are_recorded(anthropic_module) -> None:
    client = _client([_Message(_VALID_PLAN)])
    response = await client.generate(_request())

    assert response.usage.input_tokens == 1200
    assert response.usage.cache_read_input_tokens == 800
    assert response.usage.total_input_tokens == 2000
    assert response.estimated_cost_usd is not None and response.estimated_cost_usd > 0

    counters = get_metrics().snapshot()["counters"]
    assert any(name == "llm_requests_total" for name in counters)
    assert "llm_cost_usd_total" in counters


@pytest.mark.anyio
async def test_failed_calls_still_record_cost(anthropic_module) -> None:
    """A validation failure still burned tokens.

    Omitting failures from the cost metric is the easiest way to build a
    dashboard that understates spend.
    """
    client = _client([_Message("garbage"), _Message("garbage")])
    with pytest.raises(OutputValidationError):
        await client.generate(_request())

    counters = get_metrics().snapshot()["counters"]
    assert "llm_cost_usd_total" in counters
    outcomes = " ".join(counters["llm_requests_total"])
    assert "output_validation" in outcomes


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
