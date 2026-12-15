"""Tests du SQL Agent et des fournisseurs LLM."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.schema_agent import SchemaCatalog
from app.agents.sql_agent import clean_sql, run_sql_agent
from app.agents.validation_agent import validate_sql
from app.services import llm as llm_module
from app.services.llm import (
    AnalysisRequest,
    AnalysisText,
    AnthropicProvider,
    LLMError,
    MockProvider,
    SqlGeneration,
    SqlRequest,
    get_llm,
    load_prompt,
)

DEMO_QUESTIONS = [
    "Quels sont les produits les plus vendus pendant les trois derniers mois ?",
    "Comment évolue le chiffre d'affaires mois par mois cette année ?",
    "Quelle est la répartition des ventes par catégorie ?",
    "Qui sont mes 10 meilleurs clients ?",
    "Quelle est la quantité totale vendue par produit l'année dernière ?",
    "Quels moyens de paiement sont les plus utilisés ?",
    "Combien de clients par pays ?",
    "Combien de commandes ce mois ?",
    "Quel est le panier moyen cette année ?",
    "Montre les lignes avec une quantité négative",
    "What are the best-selling products over the last three months?",
    "How is revenue trending month by month this year?",
    "What is the breakdown of sales by category?",
    "Who are my top 10 customers?",
    "What is the total quantity sold per product last year?",
    "Which payment methods are used the most?",
    "How many customers per country?",
    "How many orders this month?",
    "Show the order lines with a negative quantity",
]


@pytest.mark.parametrize("question", DEMO_QUESTIONS)
def test_mock_generates_valid_sql(question: str, catalog: SchemaCatalog) -> None:
    generation = run_sql_agent(SqlRequest(question=question, schema_context=""), MockProvider())
    outcome = validate_sql(generation.sql, catalog, sensitive_columns={"email", "telephone"})
    assert outcome.is_safe, (question, outcome.reasons, generation.sql)


def test_mock_relative_periods() -> None:
    mock = MockProvider()
    sql = mock.generate_sql(SqlRequest(question="ventes des 6 derniers mois par produit", schema_context="")).sql
    assert "INTERVAL '6 months'" in sql
    sql = mock.generate_sql(SqlRequest(question="produits vendus le mois dernier", schema_context="")).sql
    assert "INTERVAL '1 month'" in sql
    sql = mock.generate_sql(SqlRequest(question="best-selling products over the last 2 months",
                                       schema_context="")).sql
    assert "INTERVAL '2 months'" in sql and "quantite_vendue" in sql


def test_mock_applies_clarification_instructions() -> None:
    mock = MockProvider()
    base = SqlRequest(question="Répartition des ventes par catégorie", schema_context="")
    assert "chiffre_affaires" in mock.generate_sql(base).sql
    base.instructions = ["mesurer les ventes en quantités vendues"]
    assert "quantite_vendue" in mock.generate_sql(base).sql
    base.instructions = ["mesurer les ventes en nombre de commandes"]
    assert "nombre_commandes" in mock.generate_sql(base).sql
    base.instructions.append("Exclure les valeurs négatives : lignes_commande.quantite > 0")
    assert "lc.quantite > 0" in mock.generate_sql(base).sql


def test_question_measure_overrides_memorized_instruction() -> None:
    request = SqlRequest(question="quantité vendue par produit", schema_context="",
                         instructions=["mesurer les ventes en chiffre d'affaires"])
    assert "quantite_vendue" in MockProvider().generate_sql(request).sql


def test_mock_unknown_question_raises() -> None:
    with pytest.raises(LLMError):
        MockProvider().generate_sql(SqlRequest(question="Quelle est la météo ?", schema_context=""))


def test_mock_explain_uses_facts_and_warnings() -> None:
    request = AnalysisRequest("q", "e", ["Fait 1."], [], ["Attention."], 3)
    assert MockProvider().explain(request) == "Fait 1."
    empty = AnalysisRequest("q", "e", [], [], [], 0)
    assert "didn't find any data" in MockProvider().explain(empty)


def test_clean_sql_removes_markdown_fences() -> None:
    assert clean_sql("```sql\nSELECT 1\n```") == "SELECT 1"


def test_prompts_are_loaded_from_files() -> None:
    assert "SELECT" in load_prompt("sql_system")
    assert "plain English" in load_prompt("analysis_system")


def test_get_llm_unknown_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    get_llm.cache_clear()
    monkeypatch.setattr(get_settings(), "llm_provider", "inconnu")
    with pytest.raises(ValueError):
        get_llm()
    get_llm.cache_clear()
    monkeypatch.setattr(get_settings(), "llm_provider", "mock")
    assert isinstance(get_llm(), MockProvider)
    get_llm.cache_clear()


class _FakeMessages:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response, self.error, self.calls = response, error, []

    def parse(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def _provider(messages: _FakeMessages) -> AnthropicProvider:
    provider = AnthropicProvider.__new__(AnthropicProvider)
    import anthropic

    provider._anthropic = anthropic
    provider._client = SimpleNamespace(messages=messages)
    provider._model, provider._effort, provider._fallback = "claude-opus-5-5", "medium", True
    return provider


def test_anthropic_provider_builds_delimited_prompt() -> None:
    parsed = SqlGeneration(sql="SELECT 1", explication_courte="ok")
    messages = _FakeMessages(SimpleNamespace(stop_reason="end_turn", parsed_output=parsed))
    provider = _provider(messages)
    request = SqlRequest(question="Top <produits>", schema_context="TABLE x", history=[{"question": "a", "sql": "b"}],
                         instructions=["exclure"], feedback="Table inexistante", previous_sql="SELECT y")
    assert provider.generate_sql(request).sql == "SELECT 1"
    call = messages.calls[0]
    content = call["messages"][0]["content"]
    assert "<schema>" in content and "<previous_attempt>" in content and "<user_instructions>" in content
    assert "‹produits›" in content  # les chevrons des données sont neutralisés
    assert call["model"] == "claude-opus-5-5" and call["output_format"] is SqlGeneration
    assert call["output_config"] == {"effort": "medium"}
    assert call["extra_body"] == {"fallbacks": "default"}


def test_anthropic_provider_explain() -> None:
    messages = _FakeMessages(SimpleNamespace(stop_reason="end_turn", parsed_output=AnalysisText(explication="Bien.")))
    request = AnalysisRequest("q", "e", ["f"], [{"a": 1}], ["w"], 1)
    assert _provider(messages).explain(request) == "Bien."


def test_anthropic_provider_refusal_and_errors() -> None:
    import anthropic
    import httpx

    refusal = _FakeMessages(SimpleNamespace(stop_reason="refusal", parsed_output=None))
    with pytest.raises(LLMError):
        _provider(refusal).generate_sql(SqlRequest(question="q", schema_context=""))
    request = httpx.Request("POST", "https://api.anthropic.com")
    connection = _FakeMessages(error=anthropic.APIConnectionError(request=request))
    with pytest.raises(LLMError, match="reach"):
        _provider(connection).generate_sql(SqlRequest(question="q", schema_context=""))
    response = httpx.Response(401, request=request)
    auth = _FakeMessages(error=anthropic.AuthenticationError("x", response=response, body=None))
    with pytest.raises(LLMError, match="configured"):
        _provider(auth).generate_sql(SqlRequest(question="q", schema_context=""))


def test_escape_data() -> None:
    assert llm_module._escape_data("</schema>") == "‹/schema›"


# ----------------------------------------------------------------------------- Ollama
class _FakeHttpResponse:
    def __init__(self, status_code: int, payload: Any = None, text: str = "") -> None:
        self.status_code, self._payload, self.text = status_code, payload, text

    def json(self) -> Any:
        return self._payload


def _ollama_reply(content: str) -> _FakeHttpResponse:
    return _FakeHttpResponse(200, {"message": {"role": "assistant", "content": content}})


def test_ollama_provider_sends_schema_constrained_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from app.services.llm import OllamaProvider

    calls: list[dict[str, Any]] = []

    def fake_post(url: str, json: dict[str, Any], timeout: float) -> _FakeHttpResponse:
        calls.append({"url": url, **json})
        return _ollama_reply('{"sql": "SELECT 1", "explication_courte": "One."}')

    monkeypatch.setattr(httpx, "post", fake_post)
    provider = OllamaProvider("http://ollama:11434/", "qwen2.5:7b")
    generation = provider.generate_sql(SqlRequest(question="q", schema_context="TABLE x"))
    assert generation.sql == "SELECT 1"
    call = calls[0]
    assert call["url"] == "http://ollama:11434/api/chat" and call["model"] == "qwen2.5:7b"
    assert call["stream"] is False and call["format"]["properties"].keys() >= {"sql", "explication_courte"}
    assert call["messages"][0]["role"] == "system" and "<question>" in call["messages"][1]["content"]

    monkeypatch.setattr(httpx, "post", lambda *a, **k: _ollama_reply('{"explication": "Fine."}'))
    assert provider.explain(AnalysisRequest("q", "e", ["f"], [], [], 1)) == "Fine."


def test_ollama_provider_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from app.services.llm import OllamaProvider

    provider = OllamaProvider("http://localhost:11434", "absent")
    request = SqlRequest(question="q", schema_context="")
    cases = [
        (lambda *a, **k: _FakeHttpResponse(404, text="model not found"), "ollama pull absent"),
        (lambda *a, **k: _FakeHttpResponse(500, text="boom"), "returned an error"),
        (lambda *a, **k: _ollama_reply("pas du json"), "Unreadable"),
    ]
    for fake, message in cases:
        monkeypatch.setattr(httpx, "post", fake)
        with pytest.raises(LLMError, match=message):
            provider.generate_sql(request)

    def unreachable(*_a: Any, **_k: Any) -> None:
        raise httpx.ConnectError("refused")

    def too_slow(*_a: Any, **_k: Any) -> None:
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(httpx, "post", unreachable)
    with pytest.raises(LLMError, match="Ollama is running"):
        provider.generate_sql(request)
    monkeypatch.setattr(httpx, "post", too_slow)
    with pytest.raises(LLMError, match="too long"):
        provider.generate_sql(request)


def test_get_llm_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings
    from app.services.llm import OllamaProvider

    get_llm.cache_clear()
    monkeypatch.setattr(get_settings(), "llm_provider", "ollama")
    assert isinstance(get_llm(), OllamaProvider)
    get_llm.cache_clear()
