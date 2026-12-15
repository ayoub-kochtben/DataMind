"""Tests de l'éditeur de tables (SQLite en mémoire : aucune donnée PostgreSQL n'est modifiée)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.pool import StaticPool

from app.main import app
from app.services import table_editor as te
from app.services.table_editor import EditorError, TableEditor, coerce


@pytest.fixture
def engine() -> Engine:
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _fk(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE categories (id INTEGER PRIMARY KEY, nom VARCHAR(80) NOT NULL)"))
        conn.execute(text(
            "CREATE TABLE clients (id INTEGER PRIMARY KEY, nom VARCHAR(60) NOT NULL, email VARCHAR(120) NOT NULL, "
            "inscription DATE, actif BOOLEAN, solde NUMERIC(10, 2))"))
        conn.execute(text(
            "CREATE TABLE produits (id INTEGER PRIMARY KEY, nom VARCHAR(80) NOT NULL, "
            "categorie_id INTEGER NOT NULL REFERENCES categories(id))"))
        conn.execute(text("CREATE TABLE liens (a INTEGER, b INTEGER, PRIMARY KEY (a, b))"))
        conn.execute(text("INSERT INTO categories VALUES (1, 'Livres'), (2, 'Sport')"))
        conn.execute(text("INSERT INTO produits VALUES (1, 'Roman', 1)"))
        conn.execute(text("INSERT INTO clients VALUES (1, 'Dupont', 'a@b.fr', '2025-01-02', 1, 10.5)"))
    return eng


@pytest.fixture
def editor(engine: Engine) -> TableEditor:
    return TableEditor(engine, engine, {"email"})


def test_list_rows_masks_sensitive_columns_and_describes_columns(editor: TableEditor) -> None:
    data = editor.list_rows("clients")
    assert data["total"] == 1 and data["primary_key"] == "id" and data["writable"]
    assert data["rows"][0]["email"] == "•••" and data["rows"][0]["nom"] == "Dupont"
    types = {c["name"]: c["input_type"] for c in data["columns"]}
    assert types == {"id": "integer", "nom": "text", "email": "text", "inscription": "date",
                     "actif": "boolean", "solde": "number"}
    produits = editor.list_rows("produits")
    assert next(c for c in produits["columns"] if c["name"] == "categorie_id")["foreign_key"] == "categories.id"


def test_pagination_and_search(editor: TableEditor) -> None:
    for i in range(5):
        editor.insert_row("categories", {"nom": f"Cat {i}"})
    page = editor.list_rows("categories", limit=3, offset=3)
    assert page["total"] == 7 and len(page["rows"]) == 3 and page["rows"][0]["id"] == 4
    found = editor.list_rows("categories", search="spo")
    assert [r["nom"] for r in found["rows"]] == ["Sport"]
    assert editor.list_rows("clients", search="a@b")["total"] == 0  # pas de recherche dans les colonnes masquées


def test_insert_assigns_next_id_and_converts_types(editor: TableEditor) -> None:
    row = editor.insert_row("clients", {"nom": "Martin", "email": "m@x.fr", "inscription": "2026-03-04",
                                        "actif": "false", "solde": "12,30"})
    assert row["id"] == 2 and row["email"] == "•••" and row["inscription"] == "2026-03-04"
    assert row["actif"] is False and row["solde"] == 12.3


def test_insert_validation_errors(editor: TableEditor) -> None:
    with pytest.raises(EditorError, match="Required"):
        editor.insert_row("clients", {"nom": "Sans email"})
    with pytest.raises(EditorError, match="Unknown column"):
        editor.insert_row("categories", {"nom": "x", "pirate": 1})
    with pytest.raises(EditorError, match="expected integer"):
        editor.insert_row("produits", {"nom": "x", "categorie_id": "abc"})
    with pytest.raises(EditorError, match="referenced row does not exist") as error:
        editor.insert_row("produits", {"nom": "x", "categorie_id": 99})
    assert error.value.status_code == 409


def test_update_keeps_masked_value_and_rejects_pk_change(editor: TableEditor) -> None:
    row = editor.update_row("clients", "1", {"nom": "Dupond", "email": "•••"})
    assert row["nom"] == "Dupond"
    assert editor.update_row("clients", "1", {"email": "•••"})["nom"] == "Dupond"  # rien à modifier
    with pytest.raises(EditorError, match="primary key"):
        editor.update_row("clients", "1", {"id": 5})
    with pytest.raises(EditorError) as missing:
        editor.update_row("clients", "42", {"nom": "x"})
    assert missing.value.status_code == 404


def test_delete_and_foreign_key_protection(editor: TableEditor) -> None:
    with pytest.raises(EditorError, match="used by other rows") as used:
        editor.delete_row("categories", "1")
    assert used.value.status_code == 409
    editor.delete_row("categories", "2")
    assert editor.list_rows("categories")["total"] == 1
    with pytest.raises(EditorError) as missing:
        editor.delete_row("categories", "2")
    assert missing.value.status_code == 404


def test_unknown_table_composite_key_and_read_only_mode(engine: Engine) -> None:
    editor = TableEditor(engine, None, set())
    with pytest.raises(EditorError) as unknown:
        editor.list_rows("pg_shadow")
    assert unknown.value.status_code == 404
    with pytest.raises(EditorError, match="single-column"):
        editor.list_rows("liens")
    assert editor.list_rows("categories")["writable"] is False
    with pytest.raises(EditorError) as disabled:
        editor.insert_row("categories", {"nom": "x"})
    assert disabled.value.status_code == 403
    editor.forget("categories")
    editor.forget()


def test_coerce() -> None:
    assert coerce("", "integer", "x") is None
    assert coerce(" 7 ", "integer", "x") == 7
    assert coerce("1.5", "number", "x") == Decimal("1.5")
    assert coerce("2026-01-02T10:00:00", "datetime", "x") == dt.datetime(2026, 1, 2, 10)
    assert coerce(True, "boolean", "x") is True and coerce("oui", "boolean", "x") is True
    assert coerce(3, "text", "x") == "3"
    for value, kind in [("x", "date"), ("peut-être", "boolean"), (1.5, "integer"), ("abc", "number")]:
        with pytest.raises(EditorError):
            coerce(value, kind, "x")


@pytest.fixture
def client(editor: TableEditor) -> Iterator[TestClient]:
    te.set_editor(editor)
    yield TestClient(app)
    te.set_editor(None)


def test_crud_api(client: TestClient) -> None:
    listed = client.get("/api/tables/categories/rows", params={"limit": 10}).json()
    assert listed["total"] == 2
    created = client.post("/api/tables/categories/rows", json={"values": {"nom": "Jardin"}})
    assert created.status_code == 201 and created.json()["id"] == 3
    updated = client.put("/api/tables/categories/rows/3", json={"values": {"nom": "Jardin & maison"}})
    assert updated.json()["nom"] == "Jardin & maison"
    assert client.delete("/api/tables/categories/rows/3").status_code == 204
    conflict = client.delete("/api/tables/categories/rows/1")
    assert conflict.status_code == 409 and "cannot be deleted" in conflict.json()["detail"]
    assert client.get("/api/tables/inconnue/rows").status_code == 404
