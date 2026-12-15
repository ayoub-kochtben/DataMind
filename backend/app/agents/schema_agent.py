"""Schema Agent : introspection de la base, cache, sélection des tables pertinentes."""

from __future__ import annotations

import logging
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, inspect, text

from app.config import get_settings

logger = logging.getLogger("datamind.schema")

MAX_TABLES_IN_CONTEXT = 8
SAMPLE_VALUES = 3
SAMPLE_MAX_LEN = 40


@dataclass
class ColumnMeta:
    name: str
    type: str
    nullable: bool = True
    primary_key: bool = False
    foreign_key: str | None = None  # "table.colonne"
    samples: list[str] = field(default_factory=list)
    masked: bool = False


@dataclass
class TableMeta:
    name: str
    columns: list[ColumnMeta]
    comment: str | None = None
    row_estimate: int | None = None

    def column(self, name: str) -> ColumnMeta | None:
        return next((c for c in self.columns if c.name == name), None)


@dataclass
class SchemaCatalog:
    """Description complète du schéma, partagée par les agents."""

    tables: dict[str, TableMeta]

    def has_table(self, name: str) -> bool:
        return name.lower() in self.tables

    def column_names(self, table: str) -> set[str]:
        meta = self.tables.get(table.lower())
        return {c.name for c in meta.columns} if meta else set()

    def all_columns(self) -> set[str]:
        return {c.name for t in self.tables.values() for c in t.columns}

    def neighbours(self, table: str) -> set[str]:
        """Tables liées par une clé étrangère (dans les deux sens)."""
        linked: set[str] = set()
        for meta in self.tables.values():
            for col in meta.columns:
                if col.foreign_key:
                    target = col.foreign_key.split(".")[0]
                    if meta.name == table:
                        linked.add(target)
                    elif target == table:
                        linked.add(meta.name)
        return linked


def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.lower())
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def _sanitize_sample(value: Any) -> str:
    """Les valeurs de la base sont des DONNÉES : on les tronque et on retire les retours à la ligne."""
    text_value = re.sub(r"[\r\n\t`]+", " ", str(value)).strip()
    return text_value[:SAMPLE_MAX_LEN]


def introspect(engine: Engine, sensitive_columns: set[str] | None = None,
               schema: str = "public") -> SchemaCatalog:
    """Lit tables, colonnes, types, clés et quelques valeurs d'exemple."""
    sensitive_columns = sensitive_columns or set()
    inspector = inspect(engine)
    tables: dict[str, TableMeta] = {}
    with engine.connect() as conn:
        for table_name in sorted(inspector.get_table_names(schema=schema)):
            pk = set(inspector.get_pk_constraint(table_name, schema=schema).get("constrained_columns") or [])
            fks: dict[str, str] = {}
            for fk in inspector.get_foreign_keys(table_name, schema=schema):
                for local, remote in zip(fk["constrained_columns"], fk["referred_columns"], strict=False):
                    fks[local] = f"{fk['referred_table']}.{remote}"
            try:
                comment = inspector.get_table_comment(table_name, schema=schema).get("text")
            except NotImplementedError:  # pragma: no cover
                comment = None
            columns: list[ColumnMeta] = []
            for col in inspector.get_columns(table_name, schema=schema):
                name = col["name"]
                masked = name.lower() in sensitive_columns
                meta = ColumnMeta(name=name, type=str(col["type"]), nullable=bool(col.get("nullable", True)),
                                  primary_key=name in pk, foreign_key=fks.get(name), masked=masked)
                if not masked and not meta.primary_key and not meta.foreign_key:
                    meta.samples = _sample_values(conn, table_name, meta)
                columns.append(meta)
            estimate = conn.execute(
                text("SELECT reltuples::bigint FROM pg_class WHERE oid = to_regclass(:t)"),
                {"t": f"{schema}.{table_name}"},
            ).scalar()
            tables[table_name] = TableMeta(name=table_name, columns=columns, comment=comment,
                                           row_estimate=int(estimate) if estimate and estimate > 0 else None)
    return SchemaCatalog(tables=tables)


def _sample_values(conn: Any, table: str, col: ColumnMeta) -> list[str]:
    """Quelques valeurs d'exemple (min/max pour les dates et nombres, valeurs distinctes pour le texte)."""
    quoted_table, quoted_col = f'"{table}"', f'"{col.name}"'
    col_type = col.type.upper()
    try:
        if any(k in col_type for k in ("DATE", "TIME", "INT", "NUMERIC", "DECIMAL", "FLOAT", "DOUBLE", "REAL")):
            row = conn.execute(text(f"SELECT MIN({quoted_col}), MAX({quoted_col}) FROM {quoted_table}")).one()
            return [f"min={_sanitize_sample(row[0])}", f"max={_sanitize_sample(row[1])}"]
        rows = conn.execute(text(
            f"SELECT DISTINCT {quoted_col} FROM {quoted_table} WHERE {quoted_col} IS NOT NULL LIMIT {SAMPLE_VALUES}"
        )).fetchall()
        return [_sanitize_sample(r[0]) for r in rows]
    except Exception:  # noqa: BLE001
        logger.warning("Échantillonnage impossible pour %s.%s", table, col.name)
        conn.rollback()
        return []


def select_relevant_tables(catalog: SchemaCatalog, question: str,
                           max_tables: int = MAX_TABLES_IN_CONTEXT) -> list[str]:
    """Choisit les tables utiles à la question (toutes si la base est petite)."""
    names = list(catalog.tables)
    if len(names) <= max_tables:
        return names
    words = {w for w in re.findall(r"[a-z0-9_]+", _normalize(question)) if len(w) > 2}
    scores: dict[str, int] = {}
    for name, meta in catalog.tables.items():
        tokens = {_normalize(name)} | {_normalize(c.name) for c in meta.columns}
        tokens |= set(re.findall(r"[a-z0-9]+", _normalize(meta.comment or "")))
        score = 0
        for word in words:
            stem = word[:5]
            score += sum(3 if word in tok else 1 for tok in tokens if stem in tok)
        scores[name] = score
    ranked = [n for n in sorted(names, key=lambda n: -scores[n]) if scores[n] > 0]
    selected: list[str] = []
    for name in ranked:
        for candidate in [name, *sorted(catalog.neighbours(name))]:
            if candidate not in selected and len(selected) < max_tables:
                selected.append(candidate)
    return selected or names[:max_tables]


def build_schema_context(catalog: SchemaCatalog, tables: list[str] | None = None) -> str:
    """Produit une description compacte du schéma pour le LLM."""
    lines: list[str] = []
    for name in tables or list(catalog.tables):
        meta = catalog.tables[name]
        header = f"TABLE {meta.name}"
        if meta.comment:
            header += f" -- {meta.comment}"
        if meta.row_estimate:
            header += f" (~{meta.row_estimate} lignes)"
        lines.append(header)
        for col in meta.columns:
            parts = [f"  - {col.name} {col.type}"]
            if col.primary_key:
                parts.append("PK")
            if col.foreign_key:
                parts.append(f"FK -> {col.foreign_key}")
            if col.masked:
                parts.append("[colonne sensible : ne pas sélectionner]")
            elif col.samples:
                parts.append("exemples: " + " | ".join(col.samples))
            lines.append(" ".join(parts))
        lines.append("")
    return "\n".join(lines).strip()


class SchemaCache:
    """Cache thread-safe du schéma, rafraîchissable via l'API."""

    def __init__(self) -> None:
        self._catalog: SchemaCatalog | None = None
        self._lock = threading.Lock()

    def get(self, engine: Engine | None = None) -> SchemaCatalog:
        with self._lock:
            if self._catalog is None:
                self._catalog = self._load(engine)
            return self._catalog

    def refresh(self, engine: Engine | None = None) -> SchemaCatalog:
        with self._lock:
            self._catalog = self._load(engine)
            return self._catalog

    def set(self, catalog: SchemaCatalog) -> None:
        with self._lock:
            self._catalog = catalog

    @staticmethod
    def _load(engine: Engine | None) -> SchemaCatalog:
        from app.db.connection import get_engine

        settings = get_settings()
        catalog = introspect(engine or get_engine(), settings.sensitive_column_set)
        logger.info("Schéma chargé : %s tables", len(catalog.tables))
        return catalog


schema_cache = SchemaCache()


def run_schema_agent(question: str, catalog: SchemaCatalog | None = None) -> tuple[str, list[str]]:
    """Point d'entrée du Schema Agent : retourne (schema_context, tables retenues)."""
    catalog = catalog or schema_cache.get()
    tables = select_relevant_tables(catalog, question)
    return build_schema_context(catalog, tables), tables
