"""Graphe LangGraph : orchestration des agents, retries, pause/reprise pour clarification."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.agents import analysis_agent, viz_agent
from app.agents.formatting import dataframe_to_records, records_to_dataframe
from app.agents.schema_agent import SchemaCatalog, build_schema_context, schema_cache, select_relevant_tables
from app.agents.sql_agent import CHAT_REPLY, run_sql_agent, small_talk_reply
from app.config import get_settings
from app.db import connection
from app.models.state import AgentState, ClarificationOption, PendingClarification
from app.services.llm import LLMError, LLMProvider, SqlRequest, get_llm, normalize

logger = logging.getLogger("datamind.workflow")
audit_logger = logging.getLogger("datamind.audit")

PROGRESS_MESSAGES = {
    "read_schema": "Reading the database schema…",
    "check_question": "Checking that the question is clear…",
    "generate_sql": "Writing the query…",
    "execute_sql": "Querying the database…",
    "check_data": "Checking data quality…",
    "ask_user": "I need a clarification…",
    "analyze": "Analyzing the results…",
    "visualize": "Preparing the chart…",
    "finalize": "Finalizing the answer…",
}

# Choix qui restent valables pour toute la conversation.
PERSISTENT_KEYS_PREFIXES = ("mesure_ventes", "colonne_date", "negatifs:")


@dataclass
class Dependencies:
    """Dépendances injectables (remplacées par des doublures dans les tests)."""

    llm_factory: Callable[[], LLMProvider] = get_llm
    catalog_provider: Callable[[], SchemaCatalog] = schema_cache.get
    run_select: Callable[[str], connection.QueryResult] = field(default=lambda sql: connection.run_query(sql))
    run_scalar: Callable[[str], Any] = field(default=lambda sql: connection.run_scalar(sql))


def _progress(state: AgentState, node: str) -> list[str]:
    return [*state.get("progress", []), PROGRESS_MESSAGES[node]]


def build_workflow(deps: Dependencies | None = None, checkpointer: Any | None = None) -> Any:
    """Assemble et compile le graphe."""
    deps = deps or Dependencies()
    settings = get_settings()

    # ---------------------------------------------------------------- Schema Agent
    def read_schema(state: AgentState) -> dict[str, Any]:
        catalog = deps.catalog_provider()
        tables = select_relevant_tables(catalog, state["question"])
        standing = state.get("standing_instructions", {}) or {}
        return {"schema_context": build_schema_context(catalog, tables), "relevant_tables": tables,
                "instructions": [i for i in standing.values() if i],
                "progress": _progress(state, "read_schema")}

    # ------------------------------------------------- Ambiguïté de la question
    def check_question(state: AgentState) -> Command[Literal["generate_sql", "ask_user"]]:
        pending = analysis_agent.detect_ambiguity(state["question"], state.get("clarifications", {}) or {})
        update: dict[str, Any] = {"progress": _progress(state, "check_question")}
        if pending:
            update.update(pending_clarification=pending, needs_clarification=True,
                          clarification_question=pending["question"])
            return Command(goto="ask_user", update=update)
        return Command(goto="generate_sql", update=update)

    # -------------------------------------------------------------- SQL Agent
    def generate_sql(state: AgentState) -> dict[str, Any]:
        progress = _progress(state, "generate_sql")
        reply = small_talk_reply(state["question"])
        if reply is None:
            request = SqlRequest(
                question=state["question"], schema_context=state["schema_context"],
                history=state.get("conversation_history", []), instructions=state.get("instructions", []),
                feedback=state.get("feedback"), previous_sql=state.get("sql_query"),
            )
            try:
                generation = run_sql_agent(request, deps.llm_factory())
            except LLMError as error:
                return {"error": str(error), "sql_query": None, "progress": progress}
            if generation.sql.strip():
                return {"sql_query": generation.sql, "sql_explanation": generation.explication_courte,
                        "error": None, "progress": progress}
            reply = generation.explication_courte or CHAT_REPLY
        # Message sans rapport avec les données : réponse directe, aucune requête, aucun graphique.
        return {"sql_query": None, "analysis_text": reply, "chat_only": True, "chart": None, "chart_type": "none",
                "result_rows": [], "columns": [], "row_count": 0, "anomalies": [], "error": None,
                "progress": progress}

    def after_generate(state: AgentState) -> Literal["execute_sql", "__end__"]:
        # Pas de Validation Agent : le SQL généré est exécuté tel quel.
        return "__end__" if state.get("error") or state.get("chat_only") else "execute_sql"

    # --------------------------------------------------------------- Exécution
    def execute(state: AgentState) -> dict[str, Any]:
        sql = state["sql_query"] or ""
        started = time.perf_counter()
        try:
            result = deps.run_select(sql)
        except Exception as error:  # noqa: BLE001 - toute erreur SQL est renvoyée au SQL Agent
            duration = (time.perf_counter() - started) * 1000
            message = str(getattr(error, "orig", error)).split("\n")[0][:300]
            audit_logger.info("execution sql=%r status=error duration_ms=%.0f error=%r", sql, duration, message)
            retry = state.get("retry_count", 0) + 1
            update: dict[str, Any] = {"retry_count": retry, "feedback": f"Erreur PostgreSQL : {message}",
                                      "validation": {"is_safe": False, "reasons": [message]},
                                      "progress": _progress(state, "execute_sql")}
            if "statement timeout" in message or "canceling statement" in message:
                update["error"] = "The query took too long. Try narrowing the period."
            elif retry >= settings.sql_max_retries:
                update["error"] = "The database could not answer this question."
            return update
        df = _mask(result.dataframe, settings.sensitive_column_set)
        audit_logger.info("execution sql=%r status=ok rows=%s duration_ms=%.0f", sql, result.row_count,
                          result.duration_ms)
        rows = dataframe_to_records(df)
        return {"result_rows": rows, "columns": [str(c) for c in df.columns], "row_count": result.row_count,
                "truncated": result.truncated, "dataframe_preview": rows[: settings.llm_preview_rows],
                "affected_rows": result.affected_rows,
                "validation": {"is_safe": True, "reasons": []}, "feedback": None,
                "error": None, "progress": _progress(state, "execute_sql")}

    def after_execute(state: AgentState) -> Literal["check_data", "generate_sql", "__end__"]:
        if state.get("error"):
            return "__end__"
        if not state["validation"]["is_safe"]:
            return "generate_sql"
        return "check_data"

    # ------------------------------------------------ Détection d'incohérences
    def check_data(state: AgentState) -> Command[Literal["analyze", "ask_user"]]:
        df = records_to_dataframe(state["result_rows"], state["columns"])
        anomalies = analysis_agent.dataframe_checks(df, state.get("truncated", False))
        sql = state["sql_query"] or ""
        resolved = state.get("clarifications", {}) or {}
        anomalies += analysis_agent.negative_value_checks(sql, deps.run_scalar, resolved)
        notified = set(state.get("notified_warnings") or [])
        anomalies += [a for a in analysis_agent.duplicate_table_checks(sql, deps.catalog_provider(), deps.run_scalar)
                      if a.get("key") not in notified]  # signalé une seule fois par conversation
        update: dict[str, Any] = {"anomalies": anomalies, "progress": _progress(state, "check_data")}
        blocking = [a for a in anomalies if a.get("severity") == "blocking"]
        if blocking:
            pending = analysis_agent.clarification_for_anomaly(blocking[0])
            update.update(pending_clarification=pending, needs_clarification=True,
                          clarification_question=pending["question"])
            return Command(goto="ask_user", update=update)
        return Command(goto="analyze", update=update)

    # --------------------------------------------- Pause : question à l'utilisateur
    def ask_user(state: AgentState) -> Command[Literal["generate_sql", "analyze"]]:
        pending = state["pending_clarification"]
        assert pending is not None
        answer = interrupt({"question": pending["question"],
                            "options": [o["label"] for o in pending["options"]]})
        option = match_option(pending, str(answer))
        clarifications = {**(state.get("clarifications") or {}), pending["key"]: option["label"]}
        standing = dict(state.get("standing_instructions") or {})
        if pending["key"].startswith(PERSISTENT_KEYS_PREFIXES) and "detail" not in option["label"]:
            standing[pending["key"]] = option["instruction"]
        update: dict[str, Any] = {
            "clarifications": clarifications, "standing_instructions": standing,
            "pending_clarification": None, "needs_clarification": False, "clarification_question": None,
            "progress": _progress(state, "ask_user"),
        }
        if option["action"] == "continue":
            return Command(goto="analyze", update=update)
        instructions = [*state.get("instructions", [])]
        if option["instruction"] and option["instruction"] not in instructions:
            instructions.append(option["instruction"])
        update.update(instructions=instructions, retry_count=0, feedback=None)
        return Command(goto="generate_sql", update=update)

    # ------------------------------------------------------------ Analysis Agent
    def analyze(state: AgentState) -> dict[str, Any]:
        affected = state.get("affected_rows")
        if affected is not None:  # instruction d'écriture : pas de données à analyser
            text = f"Done: {affected} row(s) affected."
            return {"analysis_text": text, "progress": _progress(state, "analyze")}
        df = records_to_dataframe(state["result_rows"], state["columns"])
        text = analysis_agent.write_explanation(
            state["question"], state.get("sql_explanation", ""), df, state.get("dataframe_preview", []),
            state.get("anomalies", []), deps.llm_factory())
        return {"analysis_text": text, "progress": _progress(state, "analyze")}

    # ------------------------------------------------------- Visualization Agent
    def visualize(state: AgentState) -> dict[str, Any]:
        df = records_to_dataframe(state["result_rows"], state["columns"])
        chart_type, chart = viz_agent.run_viz_agent(df, state["question"])
        return {"chart_type": chart_type, "chart": chart, "progress": _progress(state, "visualize")}

    def finalize(state: AgentState) -> dict[str, Any]:
        history = [*state.get("conversation_history", []),
                   {"question": state["question"], "sql": state.get("sql_query")}]
        notified = list(dict.fromkeys([*(state.get("notified_warnings") or []),
                                       *(a["key"] for a in state.get("anomalies", []) if a.get("key"))]))
        return {"conversation_history": history[-20:], "notified_warnings": notified,
                "progress": _progress(state, "finalize")}

    graph = StateGraph(AgentState)
    graph.add_node("read_schema", read_schema)
    graph.add_node("check_question", check_question)
    graph.add_node("generate_sql", generate_sql)
    graph.add_node("execute_sql", execute)
    graph.add_node("check_data", check_data)
    graph.add_node("ask_user", ask_user)
    graph.add_node("analyze", analyze)
    graph.add_node("visualize", visualize)
    graph.add_node("finalize", finalize)

    graph.add_edge(START, "read_schema")
    graph.add_edge("read_schema", "check_question")
    graph.add_conditional_edges("generate_sql", after_generate)
    graph.add_conditional_edges("execute_sql", after_execute)
    graph.add_edge("analyze", "visualize")
    graph.add_edge("visualize", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer or InMemorySaver())


def _mask(df: Any, sensitive: set[str]) -> Any:
    """Masque les colonnes sensibles du résultat (défense en profondeur)."""
    for col in df.columns:
        if str(col).lower() in sensitive:
            df[col] = "•••"
    return df


def match_option(pending: PendingClarification, answer: str) -> ClarificationOption:
    """Associe la réponse (lettre, libellé ou texte libre) à une option."""
    options = pending["options"]
    cleaned = normalize(answer).strip().strip("().").strip()
    letters = "abcdefgh"
    if len(cleaned) == 1 and cleaned in letters[: len(options)]:
        return options[letters.index(cleaned)]
    if cleaned.isdigit() and 1 <= int(cleaned) <= len(options):
        return options[int(cleaned) - 1]
    for option in options:
        if normalize(option["label"]) == cleaned or cleaned in normalize(option["label"]):
            return option
    return {"label": answer.strip(), "action": "regenerate",
            "instruction": f"Clarification from the user: {answer.strip()}"}


# --------------------------------------------------------------------------------------
# Service : exécution d'une question et mise en forme de la réponse
# --------------------------------------------------------------------------------------
class DataMindService:
    """Façade utilisée par l'API : pose les questions, reprend après clarification."""

    def __init__(self, deps: Dependencies | None = None) -> None:
        self.graph = build_workflow(deps)

    @staticmethod
    def _config(conversation_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": conversation_id}, "recursion_limit": 40}

    def _input(self, question: str) -> dict[str, Any]:
        from app.models.state import initial_state

        return dict(initial_state(question))

    def _without_history(self, payload: dict[str, Any]) -> dict[str, Any]:
        payload.pop("conversation_history", None)  # l'historique est conservé par le checkpointer
        return payload

    def ask(self, conversation_id: str, question: str) -> dict[str, Any]:
        self.graph.invoke(self._without_history(self._input(question)), self._config(conversation_id))
        return self.response(conversation_id)

    def clarify(self, conversation_id: str, answer: str) -> dict[str, Any]:
        if not self.pending(conversation_id):
            raise ValueError("No pending clarification question for this conversation.")
        self.graph.invoke(Command(resume=answer), self._config(conversation_id))
        return self.response(conversation_id)

    def stream(self, conversation_id: str, question: str | None = None,
               answer: str | None = None) -> Iterator[dict[str, Any]]:
        """Diffuse la progression (nom de l'étape) puis la réponse finale."""
        payload: Any = Command(resume=answer) if answer is not None else self._without_history(
            self._input(question or ""))
        for update in self.graph.stream(payload, self._config(conversation_id), stream_mode="updates"):
            for node in update:
                if node in PROGRESS_MESSAGES:
                    yield {"type": "progress", "step": node, "message": PROGRESS_MESSAGES[node]}
        yield {"type": "result", "data": self.response(conversation_id)}

    def forget(self, conversation_id: str) -> None:
        """Supprime l'état mémorisé (checkpoints) d'une conversation."""
        checkpointer = self.graph.checkpointer
        if checkpointer is not None and hasattr(checkpointer, "delete_thread"):
            checkpointer.delete_thread(conversation_id)

    def pending(self, conversation_id: str) -> bool:
        snapshot = self.graph.get_state(self._config(conversation_id))
        return bool(snapshot.next) and "ask_user" in snapshot.next

    def state(self, conversation_id: str) -> dict[str, Any]:
        return dict(self.graph.get_state(self._config(conversation_id)).values or {})

    def response(self, conversation_id: str) -> dict[str, Any]:
        """Construit la réponse au format de l'API à partir de l'état courant."""
        values = self.state(conversation_id)
        base = {"conversation_id": conversation_id, "question": values.get("question"),
                "sql": values.get("sql_query")}
        if self.pending(conversation_id):
            pending = values.get("pending_clarification") or {}
            return {**base, "status": "needs_clarification", "anomalies": values.get("anomalies", []),
                    "clarification": {"question": pending.get("question", ""),
                                      "options": [o["label"] for o in pending.get("options", [])]}}
        if values.get("error"):
            return {**base, "status": "error", "error": values["error"]}
        return {
            **base, "status": "answer", "analysis": values.get("analysis_text"), "chart": values.get("chart"),
            "chart_type": values.get("chart_type"), "table_preview": values.get("result_rows", []),
            "columns": values.get("columns", []), "row_count": values.get("row_count", 0),
            "truncated": values.get("truncated", False), "anomalies": values.get("anomalies", []),
        }
