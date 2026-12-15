"""Connexion PostgreSQL en lecture seule (rôle dédié, transaction READ ONLY, timeout)."""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import pandas as pd
from sqlalchemy import Engine, create_engine, event, text

from app.config import get_settings

logger = logging.getLogger("datamind.db")


@dataclass
class QueryResult:
    """Résultat d'une requête exécutée."""

    dataframe: pd.DataFrame
    row_count: int
    truncated: bool
    duration_ms: float


def build_engine(url: str, statement_timeout_ms: int) -> Engine:
    """Crée un moteur SQLAlchemy dont chaque connexion est en lecture seule avec timeout."""
    engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        # Défense en profondeur : même si le rôle avait trop de droits, la session reste READ ONLY.
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            cursor.execute(f"SET statement_timeout = {int(statement_timeout_ms)}")
        dbapi_connection.commit()

    return engine


@lru_cache
def get_engine() -> Engine:
    """Moteur partagé de l'application (rôle en lecture seule)."""
    settings = get_settings()
    return build_engine(settings.readonly_database_url, settings.sql_statement_timeout_ms)


def run_select(sql: str, max_rows: int | None = None, engine: Engine | None = None) -> QueryResult:
    """Exécute une requête SELECT dans une transaction READ ONLY et retourne un DataFrame."""
    settings = get_settings()
    max_rows = max_rows or settings.sql_max_rows
    engine = engine or get_engine()
    started = time.perf_counter()
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = conn.execute(text(sql))
        if not result.returns_rows:  # instruction sans résultat (aucune validation en amont)
            columns: list[str] = []
            rows: Sequence[Any] = []
        else:
            columns = list(result.keys())
            rows = result.fetchmany(max_rows + 1)
    duration_ms = (time.perf_counter() - started) * 1000
    truncated = len(rows) > max_rows
    rows = rows[:max_rows]
    df = pd.DataFrame([tuple(r) for r in rows], columns=columns)
    return QueryResult(dataframe=df, row_count=len(df), truncated=truncated, duration_ms=duration_ms)


def run_scalar(sql: str, engine: Engine | None = None) -> Any:
    """Exécute une requête de contrôle légère et retourne la première valeur."""
    engine = engine or get_engine()
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        return conn.execute(text(sql)).scalar()


def check_health(engine: Engine | None = None) -> bool:
    """Vérifie que la base répond."""
    try:
        return run_scalar("SELECT 1", engine=engine) == 1
    except Exception:  # noqa: BLE001 - l'état de santé ne doit jamais lever
        logger.exception("Base de données indisponible")
        return False
