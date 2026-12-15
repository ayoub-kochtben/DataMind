"""Fournisseurs LLM configurables (variable LLM_PROVIDER).

- `anthropic` : API Claude via le SDK officiel, sorties structurées (Pydantic).
- `ollama`    : LLM local (gratuit, sans clé) servi par Ollama, ex. qwen2.5:7b.
- `mock`      : générateur heuristique hors-ligne, pour la démo sans clé et les tests.

Pour ajouter un fournisseur, implémenter `LLMProvider` et l'enregistrer dans `get_llm()`.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.config import get_settings

logger = logging.getLogger("datamind.llm")
PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"


class LLMError(RuntimeError):
    """Erreur côté fournisseur LLM (message destiné à l'utilisateur)."""


class SqlGeneration(BaseModel):
    sql: str = Field(description="A single PostgreSQL statement, or an empty string if the message is not a data request")
    explication_courte: str = Field(description="One plain-English sentence")


class AnalysisText(BaseModel):
    explication: str = Field(description="Plain-English explanation, 2 to 5 sentences")


@dataclass
class SqlRequest:
    question: str
    schema_context: str
    history: list[dict[str, Any]] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    feedback: str | None = None
    previous_sql: str | None = None


@dataclass
class AnalysisRequest:
    question: str
    sql_explanation: str
    facts: list[str]
    preview: list[dict[str, Any]]
    warnings: list[str]
    row_count: int


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def _escape_data(value: str) -> str:
    """Neutralise les balises dans les données pour qu'elles ne ferment pas nos délimiteurs."""
    return value.replace("<", "‹").replace(">", "›")


class LLMProvider(ABC):
    name: str = "abstract"

    @abstractmethod
    def generate_sql(self, request: SqlRequest) -> SqlGeneration: ...

    @abstractmethod
    def explain(self, request: AnalysisRequest) -> str: ...


# --------------------------------------------------------------------------------------
# Anthropic (Claude)
# --------------------------------------------------------------------------------------
class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str, effort: str, refusal_fallback: bool = True) -> None:
        import anthropic

        self._anthropic = anthropic
        self._client = anthropic.Anthropic()  # ANTHROPIC_API_KEY ou profil `ant auth login`
        self._model = model
        self._effort = effort
        self._fallback = refusal_fallback

    def _parse(self, system: str, user: str, output: type[BaseModel]) -> Any:
        anthropic = self._anthropic
        kwargs: dict[str, Any] = {}
        if self._fallback:
            kwargs["extra_headers"] = {"anthropic-beta": "server-side-fallback-2026-07-01"}
            kwargs["extra_body"] = {"fallbacks": "default"}
        try:
            response = self._client.messages.parse(
                model=self._model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_format=output,
                output_config={"effort": self._effort},  # type: ignore[arg-type]
                **kwargs,
            )
        except anthropic.AuthenticationError as error:
            raise LLMError("The AI service is not configured (missing or invalid API key).") from error
        except anthropic.RateLimitError as error:
            raise LLMError("The AI service is busy right now, please try again in a moment.") from error
        except anthropic.APIStatusError as error:
            logger.error("Erreur API LLM %s : %s", error.status_code, error.message)
            raise LLMError("The AI service returned an error.") from error
        except anthropic.APIConnectionError as error:
            raise LLMError("Cannot reach the AI service.") from error
        if response.stop_reason == "refusal":
            raise LLMError("The AI service declined to process this request.")
        if response.parsed_output is None:
            raise LLMError("Unreadable response from the AI service.")
        return response.parsed_output

    def generate_sql(self, request: SqlRequest) -> SqlGeneration:
        result: SqlGeneration = self._parse(load_prompt("sql_system"), build_sql_prompt(request), SqlGeneration)
        return result

    def explain(self, request: AnalysisRequest) -> str:
        result: AnalysisText = self._parse(load_prompt("analysis_system"), build_analysis_prompt(request),
                                           AnalysisText)
        return result.explication


# --------------------------------------------------------------------------------------
# Ollama (LLM local, gratuit, sans clé API)
# --------------------------------------------------------------------------------------
class OllamaProvider(LLMProvider):
    """Modèle local servi par Ollama ; sortie JSON contrainte par le schéma Pydantic (`format`)."""

    name = "ollama"

    def __init__(self, base_url: str, model: str, timeout_s: float = 180.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout_s

    def _chat(self, system: str, user: str, output: type[BaseModel]) -> Any:
        import httpx

        payload = {
            "model": self._model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "format": output.model_json_schema(),  # sorties structurées d'Ollama
            "options": {"temperature": 0},
        }
        try:
            response = httpx.post(f"{self._base_url}/api/chat", json=payload, timeout=self._timeout)
        except httpx.TimeoutException as error:
            raise LLMError("The local AI (Ollama) took too long to answer. Try a simpler question.") from error
        except httpx.HTTPError as error:
            raise LLMError("Cannot reach the local AI (Ollama). Check that Ollama is running.") from error
        if response.status_code == 404:
            raise LLMError(f"The local AI model '{self._model}' is not installed "
                           f"(run: ollama pull {self._model}).")
        if response.status_code >= 400:
            logger.error("Erreur Ollama %s : %s", response.status_code, response.text[:300])
            raise LLMError("The local AI (Ollama) returned an error.")
        try:
            content = response.json()["message"]["content"]
            return output.model_validate_json(content)
        except (KeyError, ValueError) as error:
            logger.warning("Réponse Ollama illisible : %s", response.text[:300])
            raise LLMError("Unreadable response from the local AI (Ollama).") from error

    def generate_sql(self, request: SqlRequest) -> SqlGeneration:
        result: SqlGeneration = self._chat(load_prompt("sql_system"), build_sql_prompt(request), SqlGeneration)
        return result

    def explain(self, request: AnalysisRequest) -> str:
        result: AnalysisText = self._chat(load_prompt("analysis_system"), build_analysis_prompt(request),
                                          AnalysisText)
        return result.explication


# --------------------------------------------------------------------------------------
# Construction des messages (communs à tous les LLM)
# --------------------------------------------------------------------------------------
def build_sql_prompt(request: SqlRequest) -> str:
    """Message utilisateur du SQL Agent : données délimitées par des balises, question à la fin."""
    parts = [f"<schema>\n{_escape_data(request.schema_context)}\n</schema>"]
    if request.history:
        hist = "\n".join(f"- Q: {_escape_data(h.get('question', ''))} | SQL: {_escape_data(h.get('sql') or '')}"
                         for h in request.history[-5:])
        parts.append(f"<conversation_history>\n{hist}\n</conversation_history>")
    if request.instructions:
        parts.append("<user_instructions>\n" + "\n".join(f"- {_escape_data(i)}" for i in request.instructions)
                     + "\n</user_instructions>")
    if request.feedback:
        parts.append(f"<previous_attempt>\nSQL: {_escape_data(request.previous_sql or '')}\n"
                     f"Error: {_escape_data(request.feedback)}\n</previous_attempt>")
    parts.append(f"<question>\n{_escape_data(request.question)}\n</question>")
    return "\n\n".join(parts)


def build_analysis_prompt(request: AnalysisRequest) -> str:
    """Message utilisateur de l'Analysis Agent : faits calculés + aperçu des données."""
    preview = "\n".join(_escape_data(str(row)) for row in request.preview[:30])
    return (
        f"<question>{_escape_data(request.question)}</question>\n"
        f"<what_the_result_computes>{_escape_data(request.sql_explanation)}</what_the_result_computes>\n"
        f"<row_count>{request.row_count}</row_count>\n"
        "<computed_facts>\n" + "\n".join(f"- {_escape_data(f)}" for f in request.facts) + "\n</computed_facts>\n"
        f"<data_preview>\n{preview}\n</data_preview>\n"
        "<warnings>\n" + "\n".join(f"- {_escape_data(w)}" for w in request.warnings) + "\n</warnings>"
    )


# --------------------------------------------------------------------------------------
# Mock (hors-ligne)
# --------------------------------------------------------------------------------------
def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch)).replace("’", "'")


_NUMBERS = {"un": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "douze": 12, "dix": 10,
            "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "twelve": 12, "ten": 10}
_NUM = "|".join(["\\d+", *_NUMBERS])


def _has(text: str, *words: str) -> bool:
    return any(w in text for w in words)


class MockProvider(LLMProvider):
    """Traduit les questions courantes (anglais ou français) du schéma de démonstration, sans appel réseau."""

    name = "mock"

    def generate_sql(self, request: SqlRequest) -> SqlGeneration:
        q = normalize(request.question)
        ctx = normalize(" ".join([request.question, *request.instructions]))
        exclude_negative = _has(ctx, "exclure", "exclude") and "negati" in ctx
        detail_negative = ("detail" in ctx and "negati" in ctx) or (
            "negati" in q and _has(q, "quel", "liste", "montre", "affiche", "show", "list", "which"))
        measure = self._measure_for(q, request.instructions)
        period = self._period(q)
        status = "c.statut <> 'annulee'"
        filters = [status] + ([period] if period else []) + (["lc.quantite > 0"] if exclude_negative else [])

        if detail_negative:
            return SqlGeneration(sql=(
                "SELECT c.date_commande, c.id AS commande_id, p.nom AS produit, lc.quantite, lc.prix_unitaire\n"
                "FROM lignes_commande lc JOIN commandes c ON c.id = lc.commande_id\n"
                "JOIN produits p ON p.id = lc.produit_id\nWHERE lc.quantite < 0\nORDER BY c.date_commande"),
                explication_courte="Order lines with a negative quantity.")

        if _has(q, "client", "customer") and _has(q, "meilleur", "top", "plus gros", "plus depens", "fidele",
                                                   "best", "biggest", "loyal"):
            n = self._top_n(q, 10)
            where = " AND ".join(f for f in filters if not f.startswith("lc."))
            return SqlGeneration(sql=(
                "SELECT cl.prenom || ' ' || cl.nom AS client, COUNT(c.id) AS nombre_commandes,\n"
                "       ROUND(SUM(c.montant_total), 2) AS chiffre_affaires\n"
                "FROM commandes c JOIN clients cl ON cl.id = c.client_id\n"
                f"WHERE {where}\nGROUP BY cl.id, cl.prenom, cl.nom\nORDER BY chiffre_affaires DESC\nLIMIT {n}"),
                explication_courte=f"The {n} customers who generated the most revenue.")

        if _has(q, "evolu", "mois par mois", "mensuel", "par mois", "tendance", "trend", "month by month",
                "monthly", "per month"):
            if measure == "quantite":
                select, joins = "SUM(lc.quantite) AS quantite_vendue", " JOIN lignes_commande lc ON lc.commande_id = c.id"
            else:
                select, joins = "ROUND(SUM(c.montant_total), 2) AS chiffre_affaires", ""
                filters = [f for f in filters if not f.startswith("lc.")]
            return SqlGeneration(sql=(
                f"SELECT DATE_TRUNC('month', c.date_commande)::date AS mois, {select}\n"
                f"FROM commandes c{joins}\nWHERE {' AND '.join(filters)}\nGROUP BY 1\nORDER BY 1"),
                explication_courte="Monthly sales trend.")

        if _has(q, "categor", "repartition", "breakdown", "distribution", "share"):
            value = {"quantite": "SUM(lc.quantite) AS quantite_vendue",
                     "commandes": "COUNT(DISTINCT c.id) AS nombre_commandes"}.get(
                measure, "ROUND(SUM(lc.quantite * lc.prix_unitaire), 2) AS chiffre_affaires")
            return SqlGeneration(sql=(
                f"SELECT cat.nom AS categorie, {value}\n"
                "FROM lignes_commande lc JOIN commandes c ON c.id = lc.commande_id\n"
                "JOIN produits p ON p.id = lc.produit_id JOIN categories cat ON cat.id = p.categorie_id\n"
                f"WHERE {' AND '.join(filters)}\nGROUP BY cat.nom\nORDER BY 2 DESC"),
                explication_courte="Sales breakdown by category.")

        if _has(q, "produit", "vendu", "article", "product", "selling", "sold", "item"):
            n = self._top_n(q, 10)
            value = ("ROUND(SUM(lc.quantite * lc.prix_unitaire), 2) AS chiffre_affaires" if measure == "chiffre"
                     else "SUM(lc.quantite) AS quantite_vendue")
            return SqlGeneration(sql=(
                f"SELECT p.nom AS produit, {value}\n"
                "FROM lignes_commande lc JOIN commandes c ON c.id = lc.commande_id\n"
                "JOIN produits p ON p.id = lc.produit_id\n"
                f"WHERE {' AND '.join(filters)}\nGROUP BY p.nom\nORDER BY 2 DESC\nLIMIT {n}"),
                explication_courte="Products ranked by sales.")

        if _has(q, "paiement", "methode", "moyen", "payment", "method"):
            return SqlGeneration(sql=(
                "SELECT methode AS moyen_paiement, COUNT(*) AS nombre_paiements, ROUND(SUM(montant), 2) AS montant\n"
                "FROM paiements WHERE statut = 'valide' GROUP BY methode ORDER BY montant DESC"),
                explication_courte="Payments by payment method.")

        if _has(q, "pays", "ville", "country", "countries", "city", "cities"):
            col = "pays" if _has(q, "pays", "countr") else "ville"
            return SqlGeneration(sql=(
                f"SELECT {col}, COUNT(*) AS nombre_clients FROM clients GROUP BY {col} ORDER BY 2 DESC LIMIT 15"),
                explication_courte="Number of customers by " + ("country." if col == "pays" else "city."))

        if _has(q, "combien", "how many") and _has(q, "commande", "order"):
            where = " AND ".join(f for f in filters if not f.startswith("lc."))
            return SqlGeneration(sql=f"SELECT COUNT(*) AS nombre_commandes FROM commandes c WHERE {where}",
                                 explication_courte="Number of orders.")

        if _has(q, "chiffre d'affaires", "ca total", "total des ventes", "panier moyen", "revenue",
                "total sales", "average basket", "average order"):
            where = " AND ".join(f for f in filters if not f.startswith("lc."))
            agg = "AVG" if _has(q, "moyen", "average") else "SUM"
            alias = "panier_moyen" if agg == "AVG" else "chiffre_affaires"
            return SqlGeneration(sql=f"SELECT ROUND({agg}(c.montant_total), 2) AS {alias} FROM commandes c WHERE {where}",
                                 explication_courte="Revenue calculation.")

        raise LLMError("In demo mode (no AI), I can't answer this question yet. "
                       "Try one of the example questions or configure an LLM provider.")

    @staticmethod
    def _measure_in(text: str) -> str | None:
        text = f" {text} "
        if _has(text, "chiffre", " ca ", "montant", "euros", "revenu", "amount"):
            return "chiffre"
        if _has(text, "quantit", "unites", "units", "plus vendu", "nombre d'articles", "best-selling",
                "best selling", "most sold"):
            return "quantite"
        if _has(text, "nombre de commandes", "number of orders"):
            return "commandes"
        return None

    def _measure_for(self, question: str, instructions: list[str]) -> str:
        """La question prime ; sinon on applique la consigne mémorisée ; sinon le chiffre d'affaires."""
        return (self._measure_in(question) or self._measure_in(normalize(" ".join(instructions)))
                or "chiffre")

    @staticmethod
    def _period(q: str) -> str | None:
        match = (re.search(rf"({_NUM})\s+derniers\s+mois", q)
                 or re.search(rf"(?:last|past)\s+({_NUM})\s+months", q))
        if match:
            raw = match.group(1)
            months = int(raw) if raw.isdigit() else _NUMBERS[raw]
            return f"c.date_commande >= CURRENT_DATE - INTERVAL '{months} months'"
        if _has(q, "dernier mois", "mois dernier", "last month", "past month"):
            return "c.date_commande >= CURRENT_DATE - INTERVAL '1 month'"
        if _has(q, "cette annee", "annee en cours", "this year", "current year"):
            return "EXTRACT(YEAR FROM c.date_commande) = EXTRACT(YEAR FROM CURRENT_DATE)"
        if _has(q, "annee derniere", "annee precedente", "l'an dernier", "last year", "previous year"):
            return "EXTRACT(YEAR FROM c.date_commande) = EXTRACT(YEAR FROM CURRENT_DATE) - 1"
        if _has(q, "ce mois", "this month"):
            return "DATE_TRUNC('month', c.date_commande) = DATE_TRUNC('month', CURRENT_DATE)"
        return None

    @staticmethod
    def _top_n(q: str, default: int) -> int:
        match = re.search(r"\b(\d{1,3})\b", q)
        return int(match.group(1)) if match and 0 < int(match.group(1)) <= 100 else default

    def explain(self, request: AnalysisRequest) -> str:
        if request.row_count == 0:
            text = ("I didn't find any data matching your question. "
                    "Try widening the period or rephrasing.")
        else:
            text = " ".join(request.facts)
        return text  # les avertissements sont affichés séparément par l'interface


@lru_cache
def get_llm() -> LLMProvider:
    """Instancie le fournisseur configuré."""
    settings = get_settings()
    provider = settings.llm_provider.lower()
    if provider == "anthropic":
        return AnthropicProvider(settings.llm_model, settings.llm_effort, settings.llm_refusal_fallback)
    if provider == "ollama":
        return OllamaProvider(settings.ollama_base_url, settings.ollama_model, settings.ollama_timeout_s)
    if provider == "mock":
        return MockProvider()
    raise ValueError(f"Fournisseur LLM inconnu : {settings.llm_provider}")
