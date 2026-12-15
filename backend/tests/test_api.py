"""Tests de l'API FastAPI."""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.api import routes
from app.db.connection import QueryResult
from app.graph.workflow import DataMindService, Dependencies
from app.main import app
from app.services.llm import MockProvider
from tests.conftest import demo_catalog


@pytest.fixture
def client() -> Iterator[TestClient]:
    df = pd.DataFrame({"client": ["A", "B"], "nombre_commandes": [3, 2], "chiffre_affaires": [300.0, 100.0]})
    deps = Dependencies(llm_factory=MockProvider, catalog_provider=demo_catalog,
                        run_select=lambda _s: QueryResult(df, len(df), False, 1.0),
                        run_scalar=lambda _s: 0)
    previous = routes._service
    routes.set_service(DataMindService(deps))
    routes.schema_cache.set(demo_catalog())
    yield TestClient(app)
    routes._service = previous


def test_ask_returns_documented_format(client: TestClient) -> None:
    response = client.post("/api/ask", json={"question": "Qui sont mes 10 meilleurs clients ?",
                                             "conversation_id": "api-1"})
    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "answer"
    assert set(body) >= {"status", "sql", "analysis", "chart", "table_preview", "clarification", "error"}
    assert body["chart"]["data"] and body["table_preview"]


def test_ask_generates_conversation_id(client: TestClient) -> None:
    body = client.post("/api/ask", json={"question": "Qui sont mes 10 meilleurs clients ?"}).json()
    assert len(body["conversation_id"]) == 32


def test_clarification_flow_and_history(client: TestClient) -> None:
    first = client.post("/api/ask", json={"question": "Répartition des ventes par catégorie ?",
                                          "conversation_id": "api-2"}).json()
    assert first["status"] == "needs_clarification" and len(first["clarification"]["options"]) == 3
    second = client.post("/api/clarify", json={"conversation_id": "api-2", "answer": "A"}).json()
    assert second["status"] == "answer"
    history = client.get("/api/history/api-2").json()
    roles = [m["role"] for m in history["messages"]]
    assert roles == ["user", "assistant", "user", "assistant"]


def test_clarify_without_pending_returns_409(client: TestClient) -> None:
    response = client.post("/api/clarify", json={"conversation_id": "vide", "answer": "A"})
    assert response.status_code == 409


def test_validation_errors_are_readable(client: TestClient) -> None:
    response = client.post("/api/ask", json={"question": ""})
    assert response.status_code == 422 and "Invalid request" in response.json()["detail"]


def test_schema_endpoints(client: TestClient) -> None:
    body = client.get("/api/schema").json()
    names = {t["name"] for t in body["tables"]}
    assert "commandes" in names
    clients = next(t for t in body["tables"] if t["name"] == "clients")
    assert any(c["name"] == "email" and c["masked"] for c in clients["columns"])


def test_schema_refresh_unavailable_database(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr(routes.schema_cache, "refresh", boom)
    assert client.post("/api/schema/refresh").status_code == 503


def test_unexpected_errors_never_leak_traces(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object) -> None:
        raise RuntimeError("Traceback secret interne")

    monkeypatch.setattr(routes.get_service(), "ask", boom)
    body = client.post("/api/ask", json={"question": "Bonjour toi", "conversation_id": "x"}).json()
    assert body["status"] == "error" and "secret" not in body["error"]


def test_stream_endpoint_emits_sse(client: TestClient) -> None:
    with client.stream("POST", "/api/ask/stream", json={"question": "Qui sont mes 10 meilleurs clients ?",
                                                        "conversation_id": "api-3"}) as response:
        text = "".join(response.iter_text())
    assert "event: progress" in text and "event: result" in text
    assert "Reading the database schema" in text


def test_clarify_stream(client: TestClient) -> None:
    client.post("/api/ask", json={"question": "Répartition des ventes par catégorie ?", "conversation_id": "api-4"})
    with client.stream("POST", "/api/clarify/stream", json={"conversation_id": "api-4", "answer": "B"}) as response:
        text = "".join(response.iter_text())
    assert '"status": "answer"' in text
    assert client.post("/api/clarify/stream", json={"conversation_id": "api-4", "answer": "B"}).status_code == 409


def test_health(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "check_health", lambda: True)
    assert client.get("/api/health").json() == {"status": "ok", "database": True, "llm_provider": "mock"}
    monkeypatch.setattr(routes, "check_health", lambda: False)
    assert client.get("/api/health").json()["status"] == "degraded"


def test_cors_only_allows_configured_origins(client: TestClient) -> None:
    allowed = client.options("/api/ask", headers={"Origin": "http://localhost:4200",
                                                  "Access-Control-Request-Method": "POST"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:4200"
    denied = client.options("/api/ask", headers={"Origin": "http://evil.example",
                                                 "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in denied.headers


def test_clear_history_forgets_conversation(client: TestClient) -> None:
    client.post("/api/ask", json={"question": "Répartition des ventes par catégorie ?", "conversation_id": "api-clear"})
    assert client.get("/api/history/api-clear").json()["messages"]
    assert client.delete("/api/history/api-clear").status_code == 204
    assert client.get("/api/history/api-clear").json()["messages"] == []
    # l'état du graphe est oublié : plus de clarification en attente
    assert client.post("/api/clarify", json={"conversation_id": "api-clear", "answer": "A"}).status_code == 409
    assert client.delete("/api/history/inconnue").status_code == 204
