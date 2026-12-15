"""Connexions PostgreSQL : rôle en lecture seule (contrôles) et rôle en écriture (exécution, si autorisée)."""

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
    affected_rows: int | None = None  # instruction sans résultat (INSERT, UPDATE, DELETE, DDL…)


def build_engine(url: str, statement_timeout_ms: int, read_only: bool = True) -> Engine:
    """Crée un moteur SQLAlchemy avec timeout ; connexions en lecture seule sauf `read_only=False`."""
    engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        # Défense en profondeur : même si le rôle avait trop de droits, la session reste READ ONLY.
        with dbapi_connection.cursor() as cursor:
            if read_only:
                cursor.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
            cursor.execute(f"SET statement_timeout = {int(statement_timeout_ms)}")
        dbapi_connection.commit()

    return engine


@lru_cache
def get_engine() -> Engine:
    """Moteur partagé de l'application (rôle en lecture seule)."""
    settings = get_settings()
    return build_engine(settings.readonly_database_url, settings.sql_statement_timeout_ms)


@lru_cache
def get_write_engine() -> Engine:
    """Moteur du rôle autorisé à écrire (utilisé seulement si ALLOW_WRITES=true)."""
    settings = get_settings()
    return build_engine(settings.writer_database_url, settings.sql_statement_timeout_ms, read_only=False)


def _execute(sql: str, max_rows: int, engine: Engine, read_only: bool) -> QueryResult:
    started = time.perf_counter()
    affected: int | None = None
    with engine.connect() as conn, conn.begin():  # validée (COMMIT) en sortie de bloc
        if read_only:
            conn.execute(text("SET TRANSACTION READ ONLY"))
        result = conn.execute(text(sql))
        if not result.returns_rows:
            columns: list[str] = []
            rows: Sequence[Any] = []
            affected = max(result.rowcount, 0)
        else:
            columns = list(result.keys())
            rows = result.fetchmany(max_rows + 1)
    duration_ms = (time.perf_counter() - started) * 1000
    truncated = len(rows) > max_rows
    rows = rows[:max_rows]
    df = pd.DataFrame([tuple(r) for r in rows], columns=columns)
    return QueryResult(dataframe=df, row_count=len(df), truncated=truncated, duration_ms=duration_ms,
                       affected_rows=affected)


def run_select(sql: str, max_rows: int | None = None, engine: Engine | None = None) -> QueryResult:
    """Exécute une requête dans une transaction READ ONLY (rôle en lecture seule par défaut)."""
    return _execute(sql, max_rows or get_settings().sql_max_rows, engine or get_engine(), read_only=True)


def run_query(sql: str, max_rows: int | None = None) -> QueryResult:
    """Exécute le SQL généré : avec le rôle en écriture si ALLOW_WRITES=true, sinon en lecture seule."""
    settings = get_settings()
    if settings.allow_writes:
        return _execute(sql, max_rows or settings.sql_max_rows, get_write_engine(), read_only=False)
    return run_select(sql, max_rows)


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
