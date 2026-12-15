"""Tests d'intégration sur la base de démonstration : lecture seule, timeout, anomalies, bout en bout."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy.exc import DBAPIError

from app.config import get_settings
from app.db.connection import build_engine, check_health, get_engine, run_scalar, run_select
from scripts.seed_demo_data import EMPTY_MONTH_OFFSET, generate, month_start

pytestmark = pytest.mark.usefixtures("require_db")


@pytest.mark.parametrize("statement", [
    "DELETE FROM commandes",
    "UPDATE produits SET prix = 0",
    "DROP TABLE clients",
    "INSERT INTO categories (id, nom) VALUES (999, 'x')",
    "CREATE TABLE pirate (id int)",
    "TRUNCATE paiements",
])
def test_readonly_role_cannot_write_even_without_validation(statement: str) -> None:
    """Défense en profondeur : même si la validation était contournée, aucune écriture n'est possible."""
    with pytest.raises(DBAPIError):
        run_select(statement)
    assert run_scalar("SELECT COUNT(*) FROM clients") == 350


def test_readonly_role_has_no_write_privilege() -> None:
    role = get_settings().readonly_user
    assert run_scalar(f"SELECT has_table_privilege('{role}', 'commandes', 'INSERT')") is False
    assert run_scalar(f"SELECT has_table_privilege('{role}', 'commandes', 'SELECT')") is True
    assert run_scalar("SHOW transaction_read_only") == "on"


def test_writer_role_can_write_but_is_not_superuser() -> None:
    from app.db.connection import run_query

    writer = get_settings().writer_user
    assert run_scalar(f"SELECT has_table_privilege('{writer}', 'commandes', 'DELETE')") is True
    assert run_scalar(f"SELECT rolsuper FROM pg_roles WHERE rolname = '{writer}'") is False
    result = run_query("UPDATE produits SET stock = stock WHERE id = -1")  # aucune ligne réellement modifiée
    assert result.affected_rows == 0 and result.dataframe.empty


def test_statement_timeout_is_enforced() -> None:
    engine = build_engine(get_settings().readonly_database_url, statement_timeout_ms=200)
    with pytest.raises(DBAPIError):
        run_select("SELECT COUNT(*) FROM generate_series(1, 100000000)", engine=engine)


def test_row_limit_and_truncation() -> None:
    result = run_select("SELECT id FROM lignes_commande", max_rows=50)
    assert result.row_count == 50 and result.truncated


def test_health_check() -> None:
    assert check_health(get_engine())


def test_demo_data_contains_expected_anomalies() -> None:
    assert run_scalar("SELECT COUNT(*) FROM lignes_commande WHERE quantite < 0") == 12
    empty = month_start(dt.date.today(), EMPTY_MONTH_OFFSET)
    assert run_scalar(f"SELECT COUNT(*) FROM commandes WHERE DATE_TRUNC('month', date_commande) = '{empty}'") == 0
    duplicates = run_scalar("SELECT COUNT(*) FROM (SELECT client_id, date_commande, statut, montant_total "
                            "FROM commandes GROUP BY 1,2,3,4 HAVING COUNT(*) > 1) d")
    assert duplicates >= 6
    assert run_scalar("SELECT COUNT(*) FROM commandes") > 3000
    months = run_scalar("SELECT COUNT(DISTINCT DATE_TRUNC('month', date_commande)) FROM commandes")
    assert months >= 12


def test_generator_is_deterministic_and_injects_anomalies() -> None:
    today = dt.date(2026, 6, 15)
    data = generate(today)
    assert sum(1 for line in data.lignes_commande if line["quantite"] < 0) == 12
    assert all(c["montant_total"] > 0 for c in data.commandes)
    empty = month_start(today, EMPTY_MONTH_OFFSET)
    assert not [c for c in data.commandes if (c["date_commande"].year, c["date_commande"].month)
                == (empty.year, empty.month)]
    assert len(generate(today).commandes) == len(data.commandes)


def test_end_to_end_demo_questions_with_real_database() -> None:
    from app.agents.schema_agent import schema_cache
    from app.graph.workflow import DataMindService, Dependencies
    from app.services.llm import MockProvider

    service = DataMindService(Dependencies(llm_factory=MockProvider, catalog_provider=schema_cache.get))
    expectations = {
        "Quels sont les produits les plus vendus pendant les trois derniers mois ?": "bar",
        "Comment évolue le chiffre d'affaires mois par mois cette année ?": "line",
        "Qui sont mes 10 meilleurs clients ?": "bar",
    }
    for question, chart in expectations.items():
        response = service.ask("e2e", question)
        assert response["status"] == "answer", response
        assert response["chart_type"] == chart and response["analysis"]

    clarification = service.ask("e2e-2", "Quelle est la quantité totale vendue par produit l'année dernière ?")
    assert clarification["status"] == "needs_clarification"
    assert "12 ligne(s)" in clarification["clarification"]["question"]
    detail = service.clarify("e2e-2", "C")
    assert detail["status"] == "answer" and detail["row_count"] == 12
