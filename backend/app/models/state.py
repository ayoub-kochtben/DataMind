"""État partagé du graphe LangGraph."""

from __future__ import annotations

from typing import Any, Literal, TypedDict


class ValidationResult(TypedDict):
    is_safe: bool
    reasons: list[str]


class ClarificationOption(TypedDict):
    """Choix proposé à l'utilisateur.

    `action` : "continue" (garder le résultat) ou "regenerate" (régénérer le SQL avec `instruction`).
    """

    label: str
    action: Literal["continue", "regenerate"]
    instruction: str


class PendingClarification(TypedDict):
    key: str
    question: str
    options: list[ClarificationOption]


class Anomaly(TypedDict, total=False):
    type: str
    severity: Literal["info", "warning", "blocking"]
    message: str
    column: str
    table: str
    count: int
    key: str


class AgentState(TypedDict, total=False):
    """Objet transmis entre les agents (persisté par le checkpointer)."""

    question: str
    conversation_history: list[dict[str, Any]]
    schema_context: str
    relevant_tables: list[str]
    sql_query: str | None
    sql_explanation: str
    validation: ValidationResult
    retry_count: int
    feedback: str | None
    result_rows: list[dict[str, Any]]
    dataframe_preview: list[dict[str, Any]]
    columns: list[str]
    row_count: int
    truncated: bool
    affected_rows: int | None
    chat_only: bool
    anomalies: list[Anomaly]
    needs_clarification: bool
    clarification_question: str | None
    pending_clarification: PendingClarification | None
    clarifications: dict[str, str]
    standing_instructions: dict[str, str]
    notified_warnings: list[str]
    instructions: list[str]
    analysis_text: str
    chart: dict[str, Any] | None
    chart_type: str
    error: str | None
    progress: list[str]


def initial_state(question: str, history: list[dict[str, Any]] | None = None) -> AgentState:
    """État de départ pour une nouvelle question (les clarifications passées sont conservées)."""
    return AgentState(
        question=question,
        conversation_history=history or [],
        schema_context="",
        relevant_tables=[],
        sql_query=None,
        sql_explanation="",
        validation={"is_safe": False, "reasons": []},
        retry_count=0,
        feedback=None,
        result_rows=[],
        dataframe_preview=[],
        columns=[],
        row_count=0,
        truncated=False,
        affected_rows=None,
        chat_only=False,
        anomalies=[],
        needs_clarification=False,
        clarification_question=None,
        pending_clarification=None,
        instructions=[],
        analysis_text="",
        chart=None,
        chart_type="none",
        error=None,
        progress=[],
    )
