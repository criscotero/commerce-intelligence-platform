"""Fixtures for the AI layer.

The important one is :func:`stub_client`. Every workflow test drives a
:class:`StubClient` with handlers registered per case, so the whole pipeline -
retrieval, guardrails, control flow, fallbacks, verification - is exercised with
no API key and no network. That is what makes these tests suitable for CI.

What the stub does *not* do is stand in for model quality. It proves the
plumbing is right; the golden suites in ``evals/`` are what would tell you the
answers are right, and they are quarantined behind credentials for exactly that
reason.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from commerce_intelligence.ai.llm.client import StubClient
from commerce_intelligence.ai.llm.models import LLMRequest
from commerce_intelligence.ai.llm.schemas import (
    AspectSentiment,
    ExperienceThemeLabel,
    GroundedAnswer,
    ReviewAnalysis,
    ReviewAspect,
    SqlPlan,
)
from commerce_intelligence.ai.observability.metrics import get_metrics
from commerce_intelligence.ai.retrieval.ingestion import build_catalogue
from commerce_intelligence.ai.retrieval.retriever import get_retriever


@pytest.fixture(autouse=True)
def reset_ai_metrics() -> Iterator[None]:
    """Isolate metric assertions between tests.

    The registry is process-global by design (metrics are), so without this a
    test asserting a counter would see whatever ran before it.
    """
    get_metrics().reset()
    yield
    get_metrics().reset()


@pytest.fixture(scope="session")
def catalogue() -> tuple[Any, ...]:
    return build_catalogue()


@pytest.fixture(scope="session")
def retriever() -> Any:
    return get_retriever()


# ---------------------------------------------------------------------------
# Stub handler builders
# ---------------------------------------------------------------------------


def sql_plan(
    sql: str,
    *,
    tables: list[str] | None = None,
    metrics: list[str] | None = None,
    assumptions: list[str] | None = None,
    refusal: str | None = None,
) -> SqlPlan:
    """Build a schema-valid :class:`SqlPlan` for a stub handler."""
    return SqlPlan(
        sql=sql,
        tables_used=tables or [],
        metrics_cited=metrics or [],
        assumptions=assumptions or [],
        refusal=refusal,
    )


def grounded_answer(
    answer: str, *, figures: list[str] | None = None, causal: bool = False
) -> GroundedAnswer:
    return GroundedAnswer(
        answer=answer,
        figures_cited=figures or [],
        caveats=[],
        is_causal_claim=causal,
    )


def review_analysis(
    *aspects: tuple[str, str, str],
    overall: str = "negative",
    contradicts: bool = False,
    unresolved: str | None = None,
) -> ReviewAnalysis:
    """Build a :class:`ReviewAnalysis` from ``(theme, sentiment, evidence)`` triples."""
    return ReviewAnalysis(
        aspects=[
            ReviewAspect(
                theme=ExperienceThemeLabel(theme),
                sentiment=AspectSentiment(sentiment),
                evidence_pt=evidence,
                confidence=0.9,
            )
            for theme, sentiment, evidence in aspects
        ],
        overall_sentiment=AspectSentiment(overall),
        contradicts_operational_facts=contradicts,
        unresolved=unresolved,
    )


@pytest.fixture
def stub_client() -> StubClient:
    """A stub with no handlers. Tests register what they need."""
    return StubClient()


@pytest.fixture
def answering_client() -> StubClient:
    """A stub wired for the happy path of the ask workflow.

    The SQL is a real statement against the fixture warehouse, so the execution
    step is genuinely exercised rather than mocked away - only the *choice* of
    query is stubbed.
    """
    client = StubClient()
    client.register(
        "sql_authoring",
        lambda _request: sql_plan(
            "SELECT seller_id, gross_merchandise_value "
            "FROM marts.mart_seller_scorecard ORDER BY gross_merchandise_value DESC",
            tables=["marts.mart_seller_scorecard"],
            metrics=["gmv"],
        ),
    )
    client.register(
        "sql_authoring:synthesis",
        lambda _request: grounded_answer("The top sellers by GMV are listed above."),
    )
    return client


def dispatching_handler(**by_prompt: Any) -> Any:
    """Route a stub handler by ``prompt_id``.

    Both the authoring and the synthesis prompt map to the ``sql_authoring``
    task - deliberately, since they are the same model at the same settings - so
    a stub keyed only by task cannot tell them apart. Keying on prompt id is how
    a test drives the two steps independently.
    """

    def handler(request: LLMRequest) -> Any:
        try:
            return by_prompt[request.prompt_id.replace(".", "_")](request)
        except KeyError:  # pragma: no cover - a test wiring error
            raise AssertionError(
                f"stub has no handler for prompt {request.prompt_id!r}; "
                f"registered: {sorted(by_prompt)}"
            ) from None

    return handler
