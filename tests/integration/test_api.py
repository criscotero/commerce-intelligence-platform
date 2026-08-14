"""FastAPI integration tests.

The API is wired to the session-built warehouse through a dependency override,
so these exercise the real handlers against real data.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from commerce_intelligence.api.app import app
from commerce_intelligence.api.dependencies import get_warehouse
from commerce_intelligence.data.warehouse import Warehouse

pytestmark = pytest.mark.integration


@pytest.fixture
def client(built_warehouse: Warehouse) -> Iterator[TestClient]:
    app.dependency_overrides[get_warehouse] = lambda: built_warehouse
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_health_reports_a_built_warehouse(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["warehouse_ready"] is True


def test_metric_catalog_exposes_contracts(client: TestClient) -> None:
    response = client.get("/metrics/catalog")
    assert response.status_code == 200
    metrics = {m["name"]: m for m in response.json()}
    assert "gmv" in metrics
    assert metrics["gmv"]["grain"]
    assert metrics["gmv"]["limitations"], "a money metric must publish its limitations"


def test_metric_summary_matches_the_service_layer(
    client: TestClient, built_warehouse: Warehouse
) -> None:
    from commerce_intelligence.services.metrics import core_kpis

    response = client.get("/metrics/summary")
    assert response.status_code == 200
    payload = response.json()
    expected = core_kpis(built_warehouse, valid_orders_only=True)
    assert payload["gross_merchandise_value"] == pytest.approx(expected.gross_merchandise_value)
    assert payload["order_count"] == expected.order_count
    assert payload["scope"] == "valid_orders"


def test_metric_summary_scope_switch(client: TestClient) -> None:
    valid = client.get("/metrics/summary").json()
    everything = client.get("/metrics/summary", params={"valid_orders_only": False}).json()
    assert everything["scope"] == "all_orders"
    assert everything["order_count"] > valid["order_count"]
    assert everything["gross_merchandise_value"] > valid["gross_merchandise_value"]


def test_query_listing_includes_the_business_questions(client: TestClient) -> None:
    response = client.get("/queries")
    assert response.status_code == 200
    queries = response.json()
    names = {q["name"] for q in queries}
    assert {"q_top_sellers_by_gmv", "q_delay_vs_review_score"} <= names
    assert all(q["question"] for q in queries), "every query must state its question"


def test_named_query_executes_and_carries_its_caveat(client: TestClient) -> None:
    response = client.get("/queries/q_delay_vs_review_score", params={"limit": 5})
    assert response.status_code == 200
    payload = response.json()
    assert payload["row_count"] <= 5
    assert payload["rows"]
    assert "causal" in payload["caveat"].lower() or "not" in payload["caveat"].lower()


def test_unknown_query_is_a_404_not_an_execution(client: TestClient) -> None:
    response = client.get("/queries/DROP TABLE warehouse.fact_orders")
    assert response.status_code == 404
    assert "Unknown query" in response.json()["detail"]


def test_query_limit_is_bounded(client: TestClient) -> None:
    assert client.get("/queries/q_top_sellers_by_gmv", params={"limit": 0}).status_code == 422
    assert client.get("/queries/q_top_sellers_by_gmv", params={"limit": 10_000}).status_code == 422


def test_seller_scorecard_returns_a_known_seller(client: TestClient) -> None:
    response = client.get("/sellers/SELLER_AAA")
    assert response.status_code == 200
    payload = response.json()
    assert payload["seller_id"] == "SELLER_AAA"
    assert payload["gross_merchandise_value"] > 0
    assert "single-seller orders" in payload["caveat"]


def test_unknown_seller_is_a_404(client: TestClient) -> None:
    response = client.get("/sellers/SELLER_DOES_NOT_EXIST")
    assert response.status_code == 404


def test_openapi_schema_is_generated(client: TestClient) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert "/metrics/summary" in schema["paths"]
    assert "GMV" in schema["info"]["description"]


def test_unbuilt_warehouse_returns_503(built_warehouse: Warehouse) -> None:
    """A missing warehouse must be a clear 503, not a raw SQL error."""
    from commerce_intelligence.data.warehouse import DuckDBWarehouse

    empty = DuckDBWarehouse(":memory:")
    empty.create_schemas()
    app.dependency_overrides[get_warehouse] = lambda: empty
    try:
        with TestClient(app) as test_client:
            response = test_client.get("/metrics/summary")
            assert response.status_code == 503
            assert "has not been built" in response.json()["detail"]
            assert test_client.get("/health").json()["warehouse_ready"] is False
    finally:
        app.dependency_overrides.clear()
        empty.close()
