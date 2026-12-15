"""SQL Agent : génère une requête SELECT à partir de la question et du schéma."""

from __future__ import annotations

import logging
import re

from app.services.llm import LLMProvider, SqlGeneration, SqlRequest, get_llm

logger = logging.getLogger("datamind.sql_agent")

_FENCE = re.compile(r"^```(?:sql)?\s*|\s*```$", re.IGNORECASE)


def clean_sql(sql: str) -> str:
    """Retire d'éventuelles balises Markdown et espaces autour de la requête."""
    return _FENCE.sub("", sql.strip()).strip()


_SMALL_TALK = re.compile(
    r"^\W*(hi+|hello+|hey+|yo|hola|salut|bonjour|bonsoir|coucou|good (morning|afternoon|evening)|"
    r"thanks?( you)?|thank u|thx|merci( beaucoup)?|ok(ay)?|cool|great|bye|goodbye|au revoir|"
    r"how are you|ca va|test|help|aide)\W*$",
    re.IGNORECASE,
)

CHAT_REPLY = ("Hi! I can answer questions about your data and show charts. "
              "Try asking, for example: \"Who are my top 10 customers?\" or \"How is revenue trending by month?\"")


def small_talk_reply(question: str) -> str | None:
    """Réponse directe aux salutations et messages sans rapport avec les données (pas de requête SQL)."""
    return CHAT_REPLY if _SMALL_TALK.match(question.strip()) else None


def run_sql_agent(request: SqlRequest, llm: LLMProvider | None = None) -> SqlGeneration:
    """Appelle le LLM et retourne `{sql, explication_courte}` (lève LLMError si impossible)."""
    llm = llm or get_llm()
    generation = llm.generate_sql(request)
    generation.sql = clean_sql(generation.sql)
    logger.info("SQL généré (%s) : %s", llm.name, generation.sql.replace("\n", " "))
    return generation
