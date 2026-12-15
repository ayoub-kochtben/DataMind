"""Édition graphique des tables : lister, ajouter, modifier, supprimer des lignes.

Toutes les requêtes passent par SQLAlchemy Core (paramètres liés, noms de tables et de colonnes
vérifiés par réflexion) : aucune valeur saisie par l'utilisateur n'est concaténée dans du SQL.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Engine,
    Float,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    cast,
    delete,
    func,
    insert,
    inspect,
    or_,
    select,
    update,
)
from sqlalchemy.exc import DBAPIError, IntegrityError, NoSuchTableError

from app.agents.formatting import to_jsonable

logger = logging.getLogger("datamind.editor")
audit_logger = logging.getLogger("datamind.audit")

MAX_PAGE_SIZE = 200
MASK = "•••"


class EditorError(Exception):
    """Erreur destinée à l'utilisateur (message lisible), avec un code HTTP."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class ColumnSpec:
    name: str
    type: str
    input_type: str  # integer | number | date | datetime | boolean | text
    nullable: bool
    primary_key: bool
    foreign_key: str | None
    masked: bool
    has_default: bool

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def input_type_for(column_type: Any) -> str:
    """Type de champ de formulaire selon le type SQL."""
    if isinstance(column_type, Boolean):
        return "boolean"
    if isinstance(column_type, Integer):
        return "integer"
    if isinstance(column_type, Numeric | Float):
        return "number"
    if isinstance(column_type, DateTime):
        return "datetime"
    if isinstance(column_type, Date):
        return "date"
    return "text"


def coerce(value: Any, input_type: str, column: str) -> Any:
    """Convertit une valeur saisie (souvent une chaîne) vers le type Python de la colonne."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    try:
        if input_type == "integer":
            if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                raise ValueError
            return int(str(value).strip())
        if input_type == "number":
            return Decimal(str(value).strip().replace(",", "."))
        if input_type == "date":
            return dt.date.fromisoformat(str(value).strip()[:10])
        if input_type == "datetime":
            return dt.datetime.fromisoformat(str(value).strip())
        if input_type == "boolean":
            if isinstance(value, bool):
                return value
            text = str(value).strip().lower()
            if text in ("true", "1", "yes", "oui"):
                return True
            if text in ("false", "0", "no", "non"):
                return False
            raise ValueError
    except (ValueError, InvalidOperation) as error:
        raise EditorError(f'Invalid value for "{column}": expected {input_type}.') from error
    return str(value)


class TableEditor:
    """Opérations CRUD sur les tables de la base (lecture via `read_engine`, écriture via `write_engine`)."""

    def __init__(self, read_engine: Engine, write_engine: Engine | None, sensitive_columns: set[str],
                 schema: str | None = None) -> None:
        self.read_engine = read_engine
        self.write_engine = write_engine
        self.sensitive = {c.lower() for c in sensitive_columns}
        self.schema = schema
        self._tables: dict[str, Table] = {}

    # ----------------------------------------------------------------- réflexion
    def table_names(self) -> list[str]:
        return sorted(inspect(self.read_engine).get_table_names(schema=self.schema))

    def _table(self, name: str) -> Table:
        if name not in self.table_names():
            raise EditorError(f'Unknown table "{name}".', 404)
        if name not in self._tables:
            try:
                self._tables[name] = Table(name, MetaData(), autoload_with=self.read_engine, schema=self.schema)
            except NoSuchTableError as error:  # pragma: no cover - course entre deux appels
                raise EditorError(f'Unknown table "{name}".', 404) from error
        return self._tables[name]

    def forget(self, name: str | None = None) -> None:
        """Oublie la structure mise en cache (après une modification de schéma)."""
        if name:
            self._tables.pop(name, None)
        else:
            self._tables.clear()

    def _primary_key(self, table: Table) -> Any:
        keys = list(table.primary_key.columns)
        if len(keys) != 1:
            raise EditorError("Editing requires a table with a single-column primary key.", 422)
        return keys[0]

    def columns(self, table: Table) -> list[ColumnSpec]:
        specs = []
        for col in table.columns:
            fk = next(iter(col.foreign_keys), None)
            specs.append(ColumnSpec(
                name=col.name, type=str(col.type), input_type=input_type_for(col.type),
                nullable=bool(col.nullable), primary_key=bool(col.primary_key),
                foreign_key=f"{fk.column.table.name}.{fk.column.name}" if fk else None,
                masked=col.name.lower() in self.sensitive,
                has_default=col.server_default is not None or bool(col.autoincrement is True),
            ))
        return specs

    def _row_out(self, table: Table, row: Any) -> dict[str, Any]:
        out = {}
        for col in table.columns:
            value = row._mapping[col.name]
            out[col.name] = MASK if col.name.lower() in self.sensitive and value is not None else to_jsonable(value)
        return out

    # -------------------------------------------------------------------- lecture
    def list_rows(self, name: str, limit: int = 50, offset: int = 0, search: str | None = None) -> dict[str, Any]:
        table = self._table(name)
        pk = self._primary_key(table)
        limit = max(1, min(limit, MAX_PAGE_SIZE))
        offset = max(0, offset)
        query = select(table)
        count = select(func.count()).select_from(table)
        if search and search.strip():
            pattern = f"%{search.strip()}%"
            searchable = [c for c in table.columns if c.name.lower() not in self.sensitive]
            condition = or_(*(cast(c, String).ilike(pattern) for c in searchable))
            query, count = query.where(condition), count.where(condition)
        with self.read_engine.connect() as conn:
            rows = conn.execute(query.order_by(pk).limit(limit).offset(offset)).fetchall()
            total = int(conn.execute(count).scalar() or 0)
        return {
            "table": name, "primary_key": pk.name,
            "columns": [c.as_dict() for c in self.columns(table)],
            "rows": [self._row_out(table, r) for r in rows],
            "total": total, "limit": limit, "offset": offset,
            "writable": self.write_engine is not None,
        }

    # ------------------------------------------------------------------ écriture
    def _writer(self) -> Engine:
        if self.write_engine is None:
            raise EditorError("Editing is disabled (ALLOW_WRITES=false).", 403)
        return self.write_engine

    def _values(self, table: Table, values: dict[str, Any], for_insert: bool) -> dict[str, Any]:
        specs = {c.name: c for c in self.columns(table)}
        clean: dict[str, Any] = {}
        for key, raw in values.items():
            spec = specs.get(key)
            if spec is None:
                raise EditorError(f'Unknown column "{key}".')
            if spec.masked and raw == MASK:
                continue  # valeur masquée renvoyée telle quelle : on ne la modifie pas
            clean[key] = coerce(raw, spec.input_type, key)
        if for_insert:
            missing = [s.name for s in specs.values()
                       if not s.nullable and not s.has_default and not s.primary_key and clean.get(s.name) is None]
            if missing:
                raise EditorError("Required field(s) missing: " + ", ".join(missing) + ".")
        return clean

    def _run_write(self, statement: Any, action: str, name: str) -> Any:
        try:
            with self._writer().begin() as conn:
                result = conn.execute(statement)
                return result
        except IntegrityError as error:
            raise EditorError(_integrity_message(error, action), 409) from error
        except DBAPIError as error:
            logger.warning("Échec %s sur %s : %s", action, name, error.orig)
            raise EditorError(f"The database refused the change: {str(error.orig).splitlines()[0][:200]}") from error

    def insert_row(self, name: str, values: dict[str, Any]) -> dict[str, Any]:
        table = self._table(name)
        pk = self._primary_key(table)
        clean = self._values(table, values, for_insert=True)
        if clean.get(pk.name) is None:
            if input_type_for(pk.type) != "integer":
                raise EditorError(f'Field "{pk.name}" is required.')
            # Les tables de démo n'ont pas de séquence : identifiant suivant calculé.
            with self._writer().connect() as conn:
                clean[pk.name] = int(conn.execute(select(func.coalesce(func.max(pk), 0) + 1)).scalar() or 1)
        self._run_write(insert(table).values(**clean), "insert", name)
        audit_logger.info("editor insert table=%s id=%s", name, clean[pk.name])
        return self.get_row(name, clean[pk.name])

    def update_row(self, name: str, row_id: Any, values: dict[str, Any]) -> dict[str, Any]:
        table = self._table(name)
        pk = self._primary_key(table)
        key = coerce(row_id, input_type_for(pk.type), pk.name)
        clean = self._values(table, values, for_insert=False)
        if pk.name in clean and clean[pk.name] != key:
            raise EditorError("The primary key cannot be changed.")
        clean.pop(pk.name, None)
        if not clean:
            return self.get_row(name, key)
        result = self._run_write(update(table).where(pk == key).values(**clean), "update", name)
        if result.rowcount == 0:
            raise EditorError("Row not found.", 404)
        audit_logger.info("editor update table=%s id=%s columns=%s", name, key, sorted(clean))
        return self.get_row(name, key)

    def delete_row(self, name: str, row_id: Any) -> None:
        table = self._table(name)
        pk = self._primary_key(table)
        key = coerce(row_id, input_type_for(pk.type), pk.name)
        result = self._run_write(delete(table).where(pk == key), "delete", name)
        if result.rowcount == 0:
            raise EditorError("Row not found.", 404)
        audit_logger.info("editor delete table=%s id=%s", name, key)

    def get_row(self, name: str, row_id: Any) -> dict[str, Any]:
        table = self._table(name)
        pk = self._primary_key(table)
        engine = self.write_engine or self.read_engine
        with engine.connect() as conn:
            row = conn.execute(select(table).where(pk == row_id)).first()
        if row is None:
            raise EditorError("Row not found.", 404)
        return self._row_out(table, row)


def _integrity_message(error: IntegrityError, action: str) -> str:
    text = str(error.orig).lower()
    if "foreign key" in text and (action == "delete" or "still referenced" in text):
        return "This row is used by other rows (e.g. orders) and cannot be deleted. Delete those first."
    if "foreign key" in text:
        return "A referenced row does not exist (check the linked id)."
    if "unique" in text or "duplicate" in text:
        return "A row with this value already exists."
    if "not null" in text or "null value" in text:
        return "A required field is empty."
    return "The change violates a database constraint."


_editor: TableEditor | None = None


def get_editor() -> TableEditor:
    """Éditeur de l'application : lecture avec le rôle en lecture seule, écriture avec le rôle d'écriture."""
    global _editor
    if _editor is None:
        from app.config import get_settings
        from app.db.connection import get_engine, get_write_engine

        settings = get_settings()
        writer = get_write_engine() if settings.allow_writes else None
        _editor = TableEditor(get_engine(), writer, settings.sensitive_column_set, schema="public")
    return _editor


def set_editor(editor: TableEditor | None) -> None:
    """Injection (tests)."""
    global _editor
    _editor = editor
