"""Fournisseurs LLM configurables (variable LLM_PROVIDER).

- `anthropic` : API Claude via le SDK officiel, sorties structurées (Pydantic).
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
    sql: str = Field(description="Une unique requête SELECT PostgreSQL")
    explication_courte: str = Field(description="Une phrase en français simple")


class AnalysisText(BaseModel):
    explication: str = Field(description="Explication en français simple, 2 à 5 phrases")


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
            raise LLMError("Le service d'IA n'est pas configuré (clé API invalide ou absente).") from error
        except anthropic.RateLimitError as error:
            raise LLMError("Le service d'IA est momentanément saturé, réessayez dans un instant.") from error
        except anthropic.APIStatusError as error:
            logger.error("Erreur API LLM %s : %s", error.status_code, error.message)
            raise LLMError("Le service d'IA a renvoyé une erreur.") from error
        except anthropic.APIConnectionError as error:
            raise LLMError("Impossible de joindre le service d'IA.") from error
        if response.stop_reason == "refusal":
            raise LLMError("Le service d'IA a refusé de traiter cette demande.")
        if response.parsed_output is None:
            raise LLMError("Réponse du service d'IA illisible.")
        return response.parsed_output

    def generate_sql(self, request: SqlRequest) -> SqlGeneration:
        parts = [f"<schema>\n{_escape_data(request.schema_context)}\n</schema>"]
        if request.history:
            hist = "\n".join(f"- Q: {_escape_data(h.get('question', ''))} | SQL: {_escape_data(h.get('sql') or '')}"
                             for h in request.history[-5:])
            parts.append(f"<historique_conversation>\n{hist}\n</historique_conversation>")
        if request.instructions:
            parts.append("<consignes_utilisateur>\n" + "\n".join(f"- {_escape_data(i)}" for i in
                                                                 request.instructions) + "\n</consignes_utilisateur>")
        if request.feedback:
            parts.append(f"<tentative_precedente>\nSQL : {_escape_data(request.previous_sql or '')}\n"
                         f"Motif du refus ou de l'erreur : {_escape_data(request.feedback)}\n</tentative_precedente>")
        parts.append(f"<question>\n{_escape_data(request.question)}\n</question>")
        result: SqlGeneration = self._parse(load_prompt("sql_system"), "\n\n".join(parts), SqlGeneration)
        return result

    def explain(self, request: AnalysisRequest) -> str:
        preview = "\n".join(_escape_data(str(row)) for row in request.preview[:30])
        user = (
            f"<question>{_escape_data(request.question)}</question>\n"
            f"<ce_que_calcule_le_resultat>{_escape_data(request.sql_explanation)}</ce_que_calcule_le_resultat>\n"
            f"<nombre_de_lignes>{request.row_count}</nombre_de_lignes>\n"
            "<faits_calcules>\n" + "\n".join(f"- {_escape_data(f)}" for f in request.facts) + "\n</faits_calcules>\n"
            f"<apercu_donnees>\n{preview}\n</apercu_donnees>\n"
            "<avertissements>\n" + "\n".join(f"- {_escape_data(w)}" for w in request.warnings)
            + "\n</avertissements>"
        )
        result: AnalysisText = self._parse(load_prompt("analysis_system"), user, AnalysisText)
        return result.explication


# --------------------------------------------------------------------------------------
# Mock (hors-ligne)
# --------------------------------------------------------------------------------------
def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch)).replace("’", "'")


_NUMBERS = {"un": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "douze": 12, "dix": 10}


class MockProvider(LLMProvider):
    """Traduit les questions courantes du schéma e-commerce de démonstration, sans appel réseau."""

    name = "mock"

    def generate_sql(self, request: SqlRequest) -> SqlGeneration:
        q = normalize(request.question)
        ctx = normalize(" ".join([request.question, *request.instructions]))
        exclude_negative = "exclure" in ctx and "negati" in ctx
        detail_negative = ("detail" in ctx and "negati" in ctx) or (
            "negati" in q and any(w in q for w in ("quel", "liste", "montre", "affiche")))
        measure = self._measure_for(q, request.instructions)
        period = self._period(q)
        status = "c.statut <> 'annulee'"
        filters = [status] + ([period] if period else []) + (["lc.quantite > 0"] if exclude_negative else [])

        if detail_negative:
            return SqlGeneration(sql=(
                "SELECT c.date_commande, c.id AS commande_id, p.nom AS produit, lc.quantite, lc.prix_unitaire\n"
                "FROM lignes_commande lc JOIN commandes c ON c.id = lc.commande_id\n"
                "JOIN produits p ON p.id = lc.produit_id\nWHERE lc.quantite < 0\nORDER BY c.date_commande"),
                explication_courte="Liste des lignes de commande dont la quantité est négative.")

        if "client" in q and any(w in q for w in ("meilleur", "top", "plus gros", "plus depens", "fidele")):
            n = self._top_n(q, 10)
            where = " AND ".join(f for f in filters if not f.startswith("lc."))
            return SqlGeneration(sql=(
                "SELECT cl.prenom || ' ' || cl.nom AS client, COUNT(c.id) AS nombre_commandes,\n"
                "       ROUND(SUM(c.montant_total), 2) AS chiffre_affaires\n"
                "FROM commandes c JOIN clients cl ON cl.id = c.client_id\n"
                f"WHERE {where}\nGROUP BY cl.id, cl.prenom, cl.nom\nORDER BY chiffre_affaires DESC\nLIMIT {n}"),
                explication_courte=f"Les {n} clients ayant généré le plus de chiffre d'affaires.")

        if any(w in q for w in ("evolu", "mois par mois", "mensuel", "par mois", "tendance")):
            if measure == "quantite":
                select, joins = "SUM(lc.quantite) AS quantite_vendue", " JOIN lignes_commande lc ON lc.commande_id = c.id"
            else:
                select, joins = "ROUND(SUM(c.montant_total), 2) AS chiffre_affaires", ""
                filters = [f for f in filters if not f.startswith("lc.")]
            return SqlGeneration(sql=(
                f"SELECT DATE_TRUNC('month', c.date_commande)::date AS mois, {select}\n"
                f"FROM commandes c{joins}\nWHERE {' AND '.join(filters)}\nGROUP BY 1\nORDER BY 1"),
                explication_courte="Évolution mensuelle des ventes.")

        if "categor" in q or "repartition" in q:
            value = {"quantite": "SUM(lc.quantite) AS quantite_vendue",
                     "commandes": "COUNT(DISTINCT c.id) AS nombre_commandes"}.get(
                measure, "ROUND(SUM(lc.quantite * lc.prix_unitaire), 2) AS chiffre_affaires")
            return SqlGeneration(sql=(
                f"SELECT cat.nom AS categorie, {value}\n"
                "FROM lignes_commande lc JOIN commandes c ON c.id = lc.commande_id\n"
                "JOIN produits p ON p.id = lc.produit_id JOIN categories cat ON cat.id = p.categorie_id\n"
                f"WHERE {' AND '.join(filters)}\nGROUP BY cat.nom\nORDER BY 2 DESC"),
                explication_courte="Répartition des ventes par catégorie.")

        if "produit" in q or "vendu" in q or "article" in q:
            n = self._top_n(q, 10)
            value = ("ROUND(SUM(lc.quantite * lc.prix_unitaire), 2) AS chiffre_affaires" if measure == "chiffre"
                     else "SUM(lc.quantite) AS quantite_vendue")
            return SqlGeneration(sql=(
                f"SELECT p.nom AS produit, {value}\n"
                "FROM lignes_commande lc JOIN commandes c ON c.id = lc.commande_id\n"
                "JOIN produits p ON p.id = lc.produit_id\n"
                f"WHERE {' AND '.join(filters)}\nGROUP BY p.nom\nORDER BY 2 DESC\nLIMIT {n}"),
                explication_courte="Classement des produits selon les ventes.")

        if "paiement" in q or "methode" in q or "moyen" in q:
            return SqlGeneration(sql=(
                "SELECT methode AS moyen_paiement, COUNT(*) AS nombre_paiements, ROUND(SUM(montant), 2) AS montant\n"
                "FROM paiements WHERE statut = 'valide' GROUP BY methode ORDER BY montant DESC"),
                explication_courte="Répartition des paiements par moyen de paiement.")

        if any(w in q for w in ("pays", "ville")):
            col = "pays" if "pays" in q else "ville"
            return SqlGeneration(sql=(
                f"SELECT {col}, COUNT(*) AS nombre_clients FROM clients GROUP BY {col} ORDER BY 2 DESC LIMIT 15"),
                explication_courte=f"Nombre de clients par {col}.")

        if "combien" in q and "commande" in q:
            where = " AND ".join(f for f in filters if not f.startswith("lc."))
            return SqlGeneration(sql=f"SELECT COUNT(*) AS nombre_commandes FROM commandes c WHERE {where}",
                                 explication_courte="Nombre de commandes.")

        if any(w in q for w in ("chiffre d'affaires", "ca total", "total des ventes", "panier moyen")):
            where = " AND ".join(f for f in filters if not f.startswith("lc."))
            agg = "AVG" if "moyen" in q else "SUM"
            alias = "panier_moyen" if agg == "AVG" else "chiffre_affaires"
            return SqlGeneration(sql=f"SELECT ROUND({agg}(c.montant_total), 2) AS {alias} FROM commandes c WHERE {where}",
                                 explication_courte="Calcul du chiffre d'affaires.")

        raise LLMError("En mode démonstration (sans IA), je ne sais pas encore répondre à cette question. "
                       "Essayez une des questions d'exemple ou configurez un fournisseur LLM.")

    @staticmethod
    def _measure_in(text: str) -> str | None:
        text = f" {text} "
        if any(w in text for w in ("chiffre", " ca ", "montant", "euros", "revenu")):
            return "chiffre"
        if any(w in text for w in ("quantit", "unites", "plus vendu", "nombre d'articles")):
            return "quantite"
        if "nombre de commandes" in text:
            return "commandes"
        return None

    def _measure_for(self, question: str, instructions: list[str]) -> str:
        """La question prime ; sinon on applique la consigne mémorisée ; sinon le chiffre d'affaires."""
        return (self._measure_in(question) or self._measure_in(normalize(" ".join(instructions)))
                or "chiffre")

    @staticmethod
    def _period(q: str) -> str | None:
        match = re.search(r"(\d+|un|deux|trois|quatre|cinq|six|douze)\s+derniers\s+mois", q)
        if match:
            raw = match.group(1)
            months = int(raw) if raw.isdigit() else _NUMBERS[raw]
            return f"c.date_commande >= CURRENT_DATE - INTERVAL '{months} months'"
        if "dernier mois" in q or "mois dernier" in q:
            return "c.date_commande >= CURRENT_DATE - INTERVAL '1 month'"
        if "cette annee" in q or "annee en cours" in q:
            return "EXTRACT(YEAR FROM c.date_commande) = EXTRACT(YEAR FROM CURRENT_DATE)"
        if "annee derniere" in q or "annee precedente" in q or "l'an dernier" in q:
            return "EXTRACT(YEAR FROM c.date_commande) = EXTRACT(YEAR FROM CURRENT_DATE) - 1"
        if "ce mois" in q:
            return "DATE_TRUNC('month', c.date_commande) = DATE_TRUNC('month', CURRENT_DATE)"
        return None

    @staticmethod
    def _top_n(q: str, default: int) -> int:
        match = re.search(r"\b(\d{1,3})\b", q)
        return int(match.group(1)) if match and 0 < int(match.group(1)) <= 100 else default

    def explain(self, request: AnalysisRequest) -> str:
        if request.row_count == 0:
            text = ("Je n'ai trouvé aucune donnée correspondant à votre question. "
                    "Essayez d'élargir la période ou de reformuler.")
        else:
            text = " ".join(request.facts)
        if request.warnings:
            text += " À noter : " + " ".join(request.warnings)
        return text


@lru_cache
def get_llm() -> LLMProvider:
    """Instancie le fournisseur configuré."""
    settings = get_settings()
    provider = settings.llm_provider.lower()
    if provider == "anthropic":
        return AnthropicProvider(settings.llm_model, settings.llm_effort, settings.llm_refusal_fallback)
    if provider == "mock":
        return MockProvider()
    raise ValueError(f"Fournisseur LLM inconnu : {settings.llm_provider}")
