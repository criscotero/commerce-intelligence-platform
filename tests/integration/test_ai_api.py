"""The `/ai` HTTP surface.

The response contract matters as much as the behaviour: an integrator needs to
know which answer they got, what it was grounded on, and whether it was
degraded. Those fields are asserted here so they cannot quietly disappear.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from commerce_intelligence.ai.llm.client import StubClient
from commerce_intelligence.ai.workflows.ask import AskWorkflow
from commerce_intelligence.api.app import app
from commerce_intelligence.api.dependencies import get_ask_workflow, get_warehouse
from commerce_intelligence.data.warehouse import Warehouse
from tests.ai.conftest import dispatching_handler, grounded_answer, sql_plan

pytestmark = pytest.mark.integration

TOP_SELLERS_SQL = (
    "SELECT seller_id, gross_merchandise_value "
    "FROM marts.mart_seller_scorecard ORDER BY gross_merchandise_value DESC"
)


@pytest.fixture
def client(built_warehouse: Warehouse) -> Any:
    """A TestClient whose ask workflow is driven by a stub model."""
    stub = StubClient()
    stub.register(
        "sql_authoring",
        dispatching_handler(
            ask_sql_authoring=lambda _r: sql_plan(
                TOP_SELLERS_SQL, tables=["marts.mart_seller_scorecard"], metrics=["gmv"]
            ),
            ask_answer_synthesis=lambda _r: grounded_answer("The strongest sellers are listed."),
        ),
    )

    app.dependency_overrides[get_warehouse] = lambda: built_warehouse
    app.dependency_overrides[get_ask_workflow] = lambda: AskWorkflow(built_warehouse, client=stub)
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def test_ask_returns_the_full_provenance_envelope(client: Any) -> None:
    response = client.post("/ai/ask", json={"question": "which sellers have the highest GMV?"})
    assert response.status_code == 200
    payload = response.json()

    assert payload["status"] == "answered"
    assert payload["rows"]
    assert payload["sql"]
    assert payload["sources"], "an answer must name what grounded it"
    assert payload["request_id"]
    assert payload["degraded"] is False
    assert "estimated_cost_usd" in payload


def test_ask_returns_200_for_a_refusal(client: Any) -> None:
    """A refusal is a correct answer to an unsupportable question, not a client
    error. A 4xx would tell an integrator to fix a request that is fine."""
    response = client.post(
        "/ai/ask",
        json={"question": "how do our delivery times compare to Amazon and Mercado Livre?"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "refused"
    assert payload["refusal_reason"]
    assert payload["sql"] == ""


def test_ask_clamps_an_oversized_row_limit(client: Any) -> None:
    response = client.post("/ai/ask", json={"question": "top sellers by GMV?", "row_limit": 10_000})
    payload = response.json()
    assert payload["status"] == "answered"
    assert "LIMIT 500" in payload["sql"]


def test_request_id_is_echoed_and_honoured(client: Any) -> None:
    """A correlation id must survive a proxy in front of this service."""
    response = client.post(
        "/ai/ask",
        json={"question": "top sellers?"},
        headers={"X-Request-ID": "trace-abc-123"},
    )
    assert response.headers["X-Request-ID"] == "trace-abc-123"


def test_retrieve_endpoint_costs_nothing(client: Any) -> None:
    """Retrieval inspection without a model call: the first debugging step."""
    response = client.get("/ai/retrieve", params={"q": "which sellers have the highest GMV?"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["documents"]
    assert payload["allowed_relations"]
    assert payload["context_chars"] > 0


def test_retrieve_404s_on_an_out_of_scope_question(client: Any) -> None:
    response = client.get(
        "/ai/retrieve", params={"q": "how do our delivery times compare to Amazon?"}
    )
    assert response.status_code == 404


def test_triage_reports_when_no_model_was_called(client: Any) -> None:
    response = client.post(
        "/ai/triage",
        json={"text": "Produto nao chegou, ja passou do prazo.", "review_score": 1},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["escalated"] is False
    assert payload["tagger_theme"] == "logistics"
    assert payload["estimated_cost_usd"] is None


def test_metrics_endpoint_exposes_counters(client: Any) -> None:
    client.post("/ai/ask", json={"question": "top sellers by GMV?"})
    payload = client.get("/ai/metrics").json()
    assert "counters" in payload
    assert "latency_ms" in payload
    assert any("workflow_runs_total" in name for name in payload["counters"])


def test_boundaries_endpoint_lists_enforcement_sites(client: Any) -> None:
    """The documented invariants and the enforced ones are the same objects."""
    payload = client.get("/ai/boundaries").json()
    names = {b["name"] for b in payload["boundaries"]}
    assert {"read_only_execution", "retrieval_scoped_tables", "bounded_iteration"} <= names
    assert all(b["enforced_in"] for b in payload["boundaries"])


def test_config_endpoint_never_leaks_the_key(client: Any) -> None:
    payload = client.get("/ai/config").json()
    serialised = str(payload).lower()
    assert "sk-" not in serialised
    assert "api_key" not in serialised
    assert payload["models"]["sql_authoring"]["model"]
    assert payload["retrieval"]["corpus_size"] > 0


def test_deterministic_and_ai_surfaces_are_separate(client: Any) -> None:
    """`/queries` runs human-written SQL; `/ai/ask` runs model-written SQL.

    Different guarantees, so different endpoints - an integrator should never
    be unsure which one they called.
    """
    assert client.get("/queries").status_code == 200
    assert client.post("/ai/ask", json={"question": "top sellers?"}).status_code == 200
    paths = set(app.openapi()["paths"])
    assert "/queries" in paths
    assert "/ai/ask" in paths
