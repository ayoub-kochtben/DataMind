"""Schémas Pydantic de l'API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    conversation_id: str | None = Field(default=None, max_length=100)


class ClarifyRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=100)
    answer: str = Field(min_length=1, max_length=500)


class Clarification(BaseModel):
    question: str
    options: list[str]


class AskResponse(BaseModel):
    status: Literal["answer", "needs_clarification", "error"]
    conversation_id: str
    question: str | None = None
    sql: str | None = None
    analysis: str | None = None
    chart: dict[str, Any] | None = None
    chart_type: str | None = None
    table_preview: list[dict[str, Any]] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    anomalies: list[dict[str, Any]] = Field(default_factory=list)
    clarification: Clarification | None = None
    error: str | None = None


class ColumnInfo(BaseModel):
    name: str
    type: str
    primary_key: bool = False
    foreign_key: str | None = None
    masked: bool = False


class TableInfo(BaseModel):
    name: str
    comment: str | None = None
    row_estimate: int | None = None
    columns: list[ColumnInfo]


class SchemaResponse(BaseModel):
    tables: list[TableInfo]


class HistoryResponse(BaseModel):
    conversation_id: str
    messages: list[dict[str, Any]]


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: bool
    llm_provider: str


class RowValues(BaseModel):
    """Valeurs d'une ligne saisies dans l'éditeur (nom de colonne -> valeur)."""

    values: dict[str, Any]
