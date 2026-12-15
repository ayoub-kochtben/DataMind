"""Tests du graphe LangGraph avec des doublures (sans base ni LLM réel)."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest

from app.agents.schema_agent import SchemaCatalog
from app.db.connection import QueryResult
from app.graph.workflow import DataMindService, Dependencies, match_option
from app.services.llm import AnalysisRequest, LLMError, LLMProvider, MockProvider, SqlGeneration, SqlRequest
from tests.conftest import demo_catalog


class ScriptedLLM(LLMProvider):
    """Renvoie successivement les requêtes fournies et mémorise les demandes."""

    name = "scripted"

    def __init__(self, sqls: list[str]) -> None:
        self.sqls, self.requests = list(sqls), []

    def generate_sql(self, request: SqlRequest) -> SqlGeneration:
        self.requests.append(request)
        if not self.sqls:
            raise LLMError("plus de requêtes")
        return SqlGeneration(sql=self.sqls.pop(0), explication_courte="test")

    def explain(self, request: AnalysisRequest) -> str:
        return "Explication : " + " ".join(request.facts)


def _result(df: pd.DataFrame) -> QueryResult:
    return QueryResult(dataframe=df, row_count=len(df), truncated=False, duration_ms=1.0)


def _service(llm: LLMProvider, select: Any = None, scalar: Any = None) -> DataMindService:
    default_df = pd.DataFrame({"produit": ["A", "B", "C"], "quantite_vendue": [30, 20, 10]})
    deps = Dependencies(
        llm_factory=lambda: llm,
        catalog_provider=demo_catalog,
        run_select=select or (lambda _sql: _result(default_df)),
        run_scalar=scalar or (lambda _sql: 0),
    )
    return DataMindService(deps)


def test_happy_path_returns_answer_chart_and_sql() -> None:
    service = _service(MockProvider())
    response = service.ask("c1", "Quels sont les produits les plus vendus pendant les trois derniers mois ?")
    assert response["status"] == "answer"
    assert response["chart_type"] == "bar" and response["chart"]["data"]
    assert "LIMIT" in response["sql"] and response["analysis"]
    assert response["table_preview"][0]["produit"] == "A"
    history = service.state("c1")["conversation_history"]
    assert history[-1]["question"].startswith("Quels sont")
    progress = service.state("c1")["progress"]
    assert progress[0] == "Reading the database schema…" and progress[-1] == "Finalizing the answer…"


def test_generated_sql_is_executed_without_validation() -> None:
    executed: list[str] = []

    def select(sql: str) -> QueryResult:
        executed.append(sql)
        return _result(pd.DataFrame({"produit": ["A"], "quantite_vendue": [1]}))

    llm = ScriptedLLM(["SELECT nom AS produit, prix AS quantite_vendue FROM produits"])
    response = _service(llm, select=select).ask("c2", "Liste des produits")
    assert response["status"] == "answer"
    assert executed == ["SELECT nom AS produit, prix AS quantite_vendue FROM produits"]  # tel quel, sans LIMIT ajouté
    assert "validate_sql" not in _service(MockProvider()).graph.nodes


def test_write_statement_reports_affected_rows() -> None:
    def select(_sql: str) -> QueryResult:
        return QueryResult(pd.DataFrame(), 0, False, 1.0, affected_rows=3)

    llm = ScriptedLLM(["UPDATE produits SET stock = 0 WHERE id IN (1, 2, 3)"])
    response = _service(llm, select=select).ask("cw", "Mets le stock des produits 1 à 3 à zéro")
    assert response["status"] == "answer"
    assert response["analysis"] == "Done: 3 row(s) affected."
    assert response["chart"] is None


def test_max_three_attempts_on_sql_errors_then_error() -> None:
    def select(_sql: str) -> QueryResult:
        raise RuntimeError("permission denied for table commandes")

    llm = ScriptedLLM(["DELETE FROM commandes"] * 5)
    response = _service(llm, select=select).ask("c3", "Supprime tout")
    assert response["status"] == "error" and "could not answer" in response["error"]
    assert len(llm.requests) == 3


def test_sql_execution_error_is_sent_back_to_sql_agent() -> None:
    calls: list[str] = []

    def select(sql: str) -> QueryResult:
        calls.append(sql)
        if len(calls) == 1:
            raise RuntimeError('column "x" does not exist')
        return _result(pd.DataFrame({"produit": ["A"], "quantite_vendue": [1]}))

    llm = ScriptedLLM(["SELECT nom AS produit FROM produits", "SELECT nom AS produit FROM produits"])
    response = _service(llm, select=select).ask("c4", "produits")
    assert response["status"] == "answer"
    assert "Erreur PostgreSQL" in (llm.requests[1].feedback or "")


def test_timeout_is_reported_clearly() -> None:
    def select(_sql: str) -> QueryResult:
        raise RuntimeError("canceling statement due to statement timeout")

    response = _service(ScriptedLLM(["SELECT nom FROM produits"]), select=select).ask("c5", "produits")
    assert response["status"] == "error" and "took too long" in response["error"]


def test_llm_error_is_returned_as_error() -> None:
    response = _service(MockProvider()).ask("c6", "Quelle est la météo demain ?")
    assert response["status"] == "error" and "demo mode" in response["error"]


def test_ambiguity_pauses_and_resumes_with_choice_memorized() -> None:
    service = _service(MockProvider())
    first = service.ask("c7", "Quelle est la répartition des ventes par catégorie ?")
    assert first["status"] == "needs_clarification"
    assert first["clarification"]["options"][1] == "By quantity sold (units)"
    final = service.clarify("c7", "B")
    assert final["status"] == "answer" and "quantite_vendue" in final["sql"]
    again = service.ask("c7", "Et la répartition des ventes par catégorie cette année ?")
    assert again["status"] == "answer"  # choix mémorisé pour la conversation


def test_negative_values_trigger_clarification_and_exclusion() -> None:
    llm = MockProvider()
    counts = iter([12, 0, 0, 0, 0, 0])
    service = _service(llm, scalar=lambda sql: next(counts) if "< 0" in sql else 0)
    first = service.ask("c8", "Quelle est la quantité totale vendue par produit l'année dernière ?")
    assert first["status"] == "needs_clarification"
    assert "12 row(s)" in first["clarification"]["question"]
    final = service.clarify("c8", "A")
    assert final["status"] == "answer" and "lc.quantite > 0" in final["sql"]


def test_include_choice_continues_with_same_result() -> None:
    service = _service(MockProvider(), scalar=lambda sql: 5 if "< 0" in sql else 0)
    first = service.ask("c9", "Quelle est la quantité totale vendue par produit ?")
    assert first["status"] == "needs_clarification"
    final = service.clarify("c9", "Include them")
    assert final["status"] == "answer" and "lc.quantite > 0" not in final["sql"]


def test_duplicate_warning_is_reported_once_per_conversation() -> None:
    service = _service(MockProvider(), scalar=lambda sql: 6 if "doublons" in sql else 0)
    first = service.ask("c10", "Qui sont mes 10 meilleurs clients ?")
    assert any(a["type"] == "doublons" for a in first["anomalies"])
    second = service.ask("c10", "Qui sont mes 5 meilleurs clients ?")
    assert not any(a["type"] == "doublons" for a in second["anomalies"])


def test_clarify_without_pending_question_raises() -> None:
    with pytest.raises(ValueError):
        _service(MockProvider()).clarify("inconnue", "A")


def test_sensitive_columns_are_masked_in_results() -> None:
    df = pd.DataFrame({"nom": ["Dupont"], "email": ["a@b.fr"]})
    llm = ScriptedLLM(["SELECT nom FROM clients"])
    response = _service(llm, select=lambda _sql: _result(df)).ask("c11", "clients")
    assert response["table_preview"][0]["email"] == "•••"


def test_stream_emits_progress_then_result() -> None:
    service = _service(MockProvider())
    events = list(service.stream("c12", question="Qui sont mes 10 meilleurs clients ?"))
    assert events[0]["type"] == "progress" and events[0]["step"] == "read_schema"
    assert events[-1]["type"] == "result" and events[-1]["data"]["status"] == "answer"


def test_match_option_variants() -> None:
    pending = {"key": "k", "question": "?", "options": [
        {"label": "Les exclure", "action": "regenerate", "instruction": "i1"},
        {"label": "Les inclure", "action": "continue", "instruction": ""}]}
    assert match_option(pending, "a")["label"] == "Les exclure"  # type: ignore[arg-type]
    assert match_option(pending, "(B)")["label"] == "Les inclure"  # type: ignore[arg-type]
    assert match_option(pending, "2")["label"] == "Les inclure"  # type: ignore[arg-type]
    assert match_option(pending, "les inclure")["action"] == "continue"  # type: ignore[arg-type]
    free = match_option(pending, "seulement 2025")  # type: ignore[arg-type]
    assert free["action"] == "regenerate" and "2025" in free["instruction"]


def test_demo_catalog_fixture_is_consistent(catalog: SchemaCatalog) -> None:
    assert catalog.column_names("lignes_commande") >= {"quantite", "prix_unitaire"}


@pytest.mark.parametrize("message", ["hi", "Hello!", "thanks", "bonjour", "  hey  "])
def test_small_talk_gets_a_friendly_reply_without_query(message: str) -> None:
    executed: list[str] = []

    def select(sql: str) -> QueryResult:
        executed.append(sql)
        return _result(pd.DataFrame({"a": [1]}))

    llm = ScriptedLLM(["SELECT nom FROM produits"])
    response = _service(llm, select=select).ask("chat", message)
    assert response["status"] == "answer" and response["analysis"] == "Hi! Ask me anything about your data."
    assert response["chart"] is None and response["sql"] is None and response["table_preview"] == []
    assert executed == [] and llm.requests == []  # ni IA ni base sollicitées


def test_empty_sql_from_llm_is_a_chat_reply() -> None:
    class Chatty(ScriptedLLM):
        def generate_sql(self, request: SqlRequest) -> SqlGeneration:
            return SqlGeneration(sql="", explication_courte="I only answer questions about your data.")

    response = _service(Chatty([])).ask("chat2", "what is the meaning of life?")
    assert response["status"] == "answer" and response["analysis"] == "I only answer questions about your data."
    assert response["sql"] is None and response["chart"] is None
