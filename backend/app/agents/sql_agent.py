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


def run_sql_agent(request: SqlRequest, llm: LLMProvider | None = None) -> SqlGeneration:
    """Appelle le LLM et retourne `{sql, explication_courte}` (lève LLMError si impossible)."""
    llm = llm or get_llm()
    generation = llm.generate_sql(request)
    generation.sql = clean_sql(generation.sql)
    logger.info("SQL généré (%s) : %s", llm.name, generation.sql.replace("\n", " "))
    return generation
