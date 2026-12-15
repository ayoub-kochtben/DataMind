"""Routes FastAPI."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.agents.schema_agent import schema_cache
from app.config import get_settings
from app.db.connection import check_health
from app.graph.workflow import DataMindService
from app.models.schemas import (
    AskRequest,
    AskResponse,
    ClarifyRequest,
    ColumnInfo,
    HealthResponse,
    HistoryResponse,
    RowValues,
    SchemaResponse,
    TableInfo,
)
from app.services.table_editor import EditorError, get_editor

logger = logging.getLogger("datamind.api")
router = APIRouter(prefix="/api")

GENERIC_ERROR = "An unexpected error occurred. Please try again or rephrase your question."


class ConversationStore:
    """Historique des échanges par conversation (en mémoire) et verrous par conversation."""

    def __init__(self) -> None:
        self._messages: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._guard = threading.Lock()

    def lock(self, conversation_id: str) -> threading.Lock:
        with self._guard:
            return self._locks[conversation_id]

    def add(self, conversation_id: str, role: str, content: dict[str, Any]) -> None:
        self._messages[conversation_id].append({"role": role, "timestamp": time.time(), **content})

    def get(self, conversation_id: str) -> list[dict[str, Any]]:
        return list(self._messages.get(conversation_id, []))

    def clear(self, conversation_id: str) -> None:
        self._messages.pop(conversation_id, None)


_service: DataMindService | None = None
store = ConversationStore()


def get_service() -> DataMindService:
    global _service
    if _service is None:
        _service = DataMindService()
    return _service


def set_service(service: DataMindService) -> None:
    """Permet d'injecter un service (tests)."""
    global _service
    _service = service


def _safe_run(conversation_id: str, action: str, func: Any) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        with store.lock(conversation_id):
            result: dict[str, Any] = func()
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except Exception:  # noqa: BLE001 - jamais de trace technique côté utilisateur
        logger.exception("Échec de %s pour la conversation %s", action, conversation_id)
        result = {"status": "error", "conversation_id": conversation_id, "error": GENERIC_ERROR}
    logger.info("%s conversation=%s status=%s duration_ms=%.0f", action, conversation_id,
                result.get("status"), (time.perf_counter() - started) * 1000)
    return result


@router.post("/ask", response_model=AskResponse)
def ask(request: AskRequest) -> dict[str, Any]:
    """Pose une question en langage naturel."""
    conversation_id = request.conversation_id or uuid.uuid4().hex
    store.add(conversation_id, "user", {"text": request.question})
    result = _safe_run(conversation_id, "ask", lambda: get_service().ask(conversation_id, request.question))
    store.add(conversation_id, "assistant", {"response": result})
    return result


@router.post("/clarify", response_model=AskResponse)
def clarify(request: ClarifyRequest) -> dict[str, Any]:
    """Reprend le traitement après une demande de clarification."""
    store.add(request.conversation_id, "user", {"text": request.answer, "clarification": True})
    result = _safe_run(request.conversation_id, "clarify",
                       lambda: get_service().clarify(request.conversation_id, request.answer))
    store.add(request.conversation_id, "assistant", {"response": result})
    return result


def _sse(events: Iterator[dict[str, Any]], conversation_id: str) -> Iterator[str]:
    lock = store.lock(conversation_id)
    with lock:
        try:
            for event in events:
                if event["type"] == "result":
                    store.add(conversation_id, "assistant", {"response": event["data"]})
                yield f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
        except Exception:  # noqa: BLE001
            logger.exception("Échec du flux pour la conversation %s", conversation_id)
            payload = {"type": "result", "data": {"status": "error", "conversation_id": conversation_id,
                                                  "error": GENERIC_ERROR}}
            yield f"event: result\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/ask/stream")
def ask_stream(request: AskRequest) -> StreamingResponse:
    """Variante en streaming (SSE) : progression des étapes puis réponse finale."""
    conversation_id = request.conversation_id or uuid.uuid4().hex
    store.add(conversation_id, "user", {"text": request.question})
    events = get_service().stream(conversation_id, question=request.question)
    return StreamingResponse(_sse(events, conversation_id), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/clarify/stream")
def clarify_stream(request: ClarifyRequest) -> StreamingResponse:
    service = get_service()
    if not service.pending(request.conversation_id):
        raise HTTPException(status_code=409, detail="No pending clarification question.")
    store.add(request.conversation_id, "user", {"text": request.answer, "clarification": True})
    events = service.stream(request.conversation_id, answer=request.answer)
    return StreamingResponse(_sse(events, request.conversation_id), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/schema", response_model=SchemaResponse)
def schema() -> SchemaResponse:
    """Résumé du schéma (tables et colonnes)."""
    try:
        catalog = schema_cache.get()
    except Exception as error:  # noqa: BLE001
        logger.exception("Lecture du schéma impossible")
        raise HTTPException(status_code=503, detail="The database is unavailable.") from error
    return SchemaResponse(tables=[
        TableInfo(name=t.name, comment=t.comment, row_estimate=t.row_estimate,
                  columns=[ColumnInfo(name=c.name, type=c.type, primary_key=c.primary_key,
                                      foreign_key=c.foreign_key, masked=c.masked) for c in t.columns])
        for t in catalog.tables.values()
    ])


@router.post("/schema/refresh", response_model=SchemaResponse)
def refresh_schema() -> SchemaResponse:
    """Recharge le cache du schéma."""
    try:
        schema_cache.refresh()
    except Exception as error:  # noqa: BLE001
        logger.exception("Rafraîchissement du schéma impossible")
        raise HTTPException(status_code=503, detail="The database is unavailable.") from error
    return schema()


@router.get("/history/{conversation_id}", response_model=HistoryResponse)
def history(conversation_id: str) -> HistoryResponse:
    """Historique de la conversation."""
    return HistoryResponse(conversation_id=conversation_id, messages=store.get(conversation_id))


@router.delete("/history/{conversation_id}", status_code=204)
def clear_history(conversation_id: str) -> None:
    """Efface une conversation : messages, état du graphe et choix de clarification mémorisés."""
    with store.lock(conversation_id):
        store.clear(conversation_id)
        get_service().forget(conversation_id)
    logger.info("Conversation %s effacée", conversation_id)


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """État du service et de la base."""
    database = check_health()
    return HealthResponse(status="ok" if database else "degraded", database=database,
                          llm_provider=get_settings().llm_provider)


# ----------------------------------------------------------------------------------------
# Éditeur de tables (ajout, modification, suppression graphiques)
# ----------------------------------------------------------------------------------------
def _editor_call(func: Any) -> Any:
    try:
        return func()
    except EditorError as error:
        raise HTTPException(status_code=error.status_code, detail=error.message) from error


@router.get("/tables/{table}/rows")
def list_rows(table: str, limit: int = 50, offset: int = 0, search: str | None = None) -> dict[str, Any]:
    """Lignes d'une table (paginées, recherche texte optionnelle)."""
    return _editor_call(lambda: get_editor().list_rows(table, limit, offset, search))


@router.post("/tables/{table}/rows", status_code=201)
def insert_row(table: str, body: RowValues) -> dict[str, Any]:
    """Ajoute une ligne."""
    return _editor_call(lambda: get_editor().insert_row(table, body.values))


@router.put("/tables/{table}/rows/{row_id}")
def update_row(table: str, row_id: str, body: RowValues) -> dict[str, Any]:
    """Modifie une ligne (identifiée par sa clé primaire)."""
    return _editor_call(lambda: get_editor().update_row(table, row_id, body.values))


@router.delete("/tables/{table}/rows/{row_id}", status_code=204)
def delete_row(table: str, row_id: str) -> None:
    """Supprime une ligne."""
    _editor_call(lambda: get_editor().delete_row(table, row_id))
