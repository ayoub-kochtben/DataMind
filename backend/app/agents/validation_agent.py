"""Validation Agent : règles déterministes (sqlglot) garantissant une requête SELECT sûre."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.tokens import TokenType

from app.agents.schema_agent import SchemaCatalog

logger = logging.getLogger("datamind.validation")

FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    node for node in (
        getattr(exp, name, None)
        for name in ("Insert", "Update", "Delete", "Drop", "Create", "Alter", "Command", "Merge",
                     "TruncateTable", "Grant", "Revoke", "Copy", "Set", "Use", "Transaction",
                     "Commit", "Rollback", "Into", "Lock", "LoadData", "Analyze", "Pragma")
    ) if isinstance(node, type)
)

FORBIDDEN_TOKENS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE", "GRANT", "REVOKE", "COPY",
    "MERGE", "VACUUM", "REINDEX", "CLUSTER", "COMMENT", "EXECUTE", "PREPARE", "DO", "CALL",
    "LISTEN", "NOTIFY", "LOCK", "REFRESH", "SECURITY", "OWNER", "SET", "RESET", "DISCARD",
}

DANGEROUS_FUNCTION_PREFIXES = ("pg_", "lo_", "dblink", "txid_", "set_config", "current_setting",
                               "query_to_xml", "table_to_xml", "cursor_to_xml", "inet_", "version")
SAFE_PG_FUNCTIONS = {"pg_typeof"}
ALLOWED_SCHEMAS = {"", "public"}


@dataclass
class ValidationOutcome:
    """Résultat de la validation."""

    is_safe: bool
    reasons: list[str] = field(default_factory=list)
    sql: str | None = None  # SQL normalisé (LIMIT forcé) si sûr


def _statement_count(sql: str) -> int:
    try:
        return len([s for s in sqlglot.parse(sql, read="postgres") if s is not None])
    except (ParseError, TokenError):
        return -1


def _check_tokens(sql: str, reasons: list[str]) -> None:
    """Analyse lexicale : mots-clés interdits, commentaires, séparateurs `;`."""
    try:
        tokens = sqlglot.tokenize(sql, read="postgres")
    except TokenError as error:
        reasons.append(f"Requête illisible : {error}")
        return
    semicolons = [t for t in tokens if t.token_type == TokenType.SEMICOLON]
    if semicolons and tokens[-1].token_type != TokenType.SEMICOLON or len(semicolons) > 1:
        reasons.append("Plusieurs instructions séparées par ';' sont interdites.")
    for token in tokens:
        if token.comments:
            reasons.append("Les commentaires SQL sont interdits dans une requête générée.")
            break
    # Seuls les vrais mots-clés comptent (pas les chaînes, ni les identifiants comme une colonne "comment").
    keywords = {t.text.upper() for t in tokens
                if t.token_type not in (TokenType.STRING, TokenType.IDENTIFIER, TokenType.VAR)}
    forbidden = sorted(keywords & FORBIDDEN_TOKENS)
    if forbidden:
        reasons.append("Mots-clés interdits : " + ", ".join(forbidden) + ".")


def _function_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return (node.sql_name() if hasattr(node, "sql_name") else type(node).__name__).lower()


def _check_functions(tree: exp.Expression, reasons: list[str]) -> None:
    for node in tree.find_all(exp.Func):
        name = _function_name(node)
        if name in SAFE_PG_FUNCTIONS:
            continue
        if name.startswith(DANGEROUS_FUNCTION_PREFIXES):
            reasons.append(f"Fonction interdite : {name}().")


def _cte_names(tree: exp.Expression) -> set[str]:
    return {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}


def _check_tables_and_columns(tree: exp.Expression, catalog: SchemaCatalog,
                              sensitive: set[str], reasons: list[str]) -> None:
    ctes = _cte_names(tree)
    alias_to_table: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        schema = (table.db or "").lower()
        if not name:
            continue
        if schema not in ALLOWED_SCHEMAS:
            reasons.append(f"Accès au schéma '{schema}' interdit.")
            continue
        if name in ctes and not schema:
            continue
        if not catalog.has_table(name):
            reasons.append(f"Table inexistante : {name}.")
            continue
        alias_to_table[(table.alias or name).lower()] = name
        alias_to_table[name] = name

    known_aliases = {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}
    for table_alias in tree.find_all(exp.TableAlias):
        known_aliases |= {c.name.lower() for c in table_alias.columns}
    all_columns = {c.lower() for c in catalog.all_columns()}

    for column in tree.find_all(exp.Column):
        col_name = column.name.lower()
        if not col_name or isinstance(column.this, exp.Star):
            continue
        if col_name in sensitive:
            reasons.append(f"La colonne sensible '{col_name}' ne peut pas être consultée.")
            continue
        qualifier = column.table.lower()
        if qualifier and qualifier in alias_to_table:
            if col_name not in {c.lower() for c in catalog.column_names(alias_to_table[qualifier])}:
                reasons.append(f"Colonne inexistante : {alias_to_table[qualifier]}.{col_name}.")
        elif col_name not in all_columns and col_name not in known_aliases:
            reasons.append(f"Colonne inexistante : {col_name}.")

    if sensitive:
        for star in tree.find_all(exp.Star):
            parent = star.parent
            if isinstance(parent, exp.Count):
                continue
            touched = set(alias_to_table.values())
            if isinstance(parent, exp.Column) and parent.table:
                touched = {alias_to_table.get(parent.table.lower(), parent.table.lower())}
            exposed = {c.lower() for t in touched for c in catalog.column_names(t)} & sensitive
            if exposed:
                reasons.append("SELECT * exposerait des colonnes sensibles ("
                               + ", ".join(sorted(exposed)) + ") : listez les colonnes utiles.")
                break


def _enforce_limit(tree: exp.Expression, max_rows: int) -> exp.Expression:
    """Ajoute ou réduit le LIMIT de la requête principale."""
    if isinstance(tree, exp.Select):
        limit = tree.args.get("limit")
        current = None
        if limit is not None:
            try:
                current = int(limit.expression.name if hasattr(limit, "expression") and limit.expression
                              else limit.name)
            except (TypeError, ValueError):
                current = None
        if current is None or current > max_rows:
            tree = tree.limit(max_rows)
        return tree
    wrapper = exp.select("*").from_(tree.subquery("resultat")).limit(max_rows)
    return wrapper


def validate_sql(sql: str | None, catalog: SchemaCatalog, max_rows: int = 1000,
                 sensitive_columns: set[str] | None = None) -> ValidationOutcome:
    """Valide une requête : un seul SELECT, aucune écriture, tables/colonnes existantes, LIMIT forcé."""
    sensitive = {c.lower() for c in (sensitive_columns or set())}
    if not sql or not sql.strip():
        return ValidationOutcome(False, ["Requête vide."])
    sql = sql.strip()
    reasons: list[str] = []

    count = _statement_count(sql)
    if count == -1:
        return ValidationOutcome(False, ["La requête n'est pas du SQL PostgreSQL valide."])
    if count != 1:
        reasons.append("Une seule instruction SQL est autorisée.")
    _check_tokens(sql, reasons)
    if reasons:
        return ValidationOutcome(False, _dedupe(reasons))

    tree = sqlglot.parse_one(sql.rstrip(";"), read="postgres")
    if not isinstance(tree, exp.Select | exp.Union | exp.Intersect | exp.Except):
        return ValidationOutcome(False, [f"Seules les requêtes SELECT sont autorisées (reçu : {tree.key.upper()})."])
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            reasons.append(f"Opération interdite dans la requête : {node.key.upper()}.")
    _check_functions(tree, reasons)
    _check_tables_and_columns(tree, catalog, sensitive, reasons)
    if reasons:
        return ValidationOutcome(False, _dedupe(reasons))

    safe_tree = _enforce_limit(tree, max_rows)
    return ValidationOutcome(True, [], safe_tree.sql(dialect="postgres", pretty=True))


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def explain_cost(sql: str, max_cost: float, runner: object | None = None) -> str | None:
    """Vérifie le coût estimé via EXPLAIN. Retourne un motif de refus ou None."""
    from app.db.connection import run_scalar

    try:
        plan = run_scalar(f"EXPLAIN (FORMAT JSON) {sql}")
        data = plan if isinstance(plan, list) else json.loads(plan)
        cost = float(data[0]["Plan"]["Total Cost"])
    except Exception as error:  # noqa: BLE001
        logger.info("EXPLAIN impossible : %s", error)
        return None
    if cost > max_cost:
        return f"Requête trop coûteuse (coût estimé {cost:.0f} > {max_cost:.0f}) : ajoutez des filtres ou agrégez."
    return None
