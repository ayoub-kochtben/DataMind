"""Analysis Agent : contrôles de qualité, détection d'ambiguïtés et explication en français."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

import pandas as pd
import sqlglot
from sqlglot import exp

from app.agents.formatting import format_month, format_number, humanize, is_money
from app.agents.schema_agent import SchemaCatalog
from app.models.state import Anomaly, ClarificationOption, PendingClarification
from app.services.llm import AnalysisRequest, LLMError, LLMProvider, get_llm, normalize

logger = logging.getLogger("datamind.analysis")

NEGATIVE_SENSITIVE = re.compile(r"(quantit|prix|montant|stock|total)", re.IGNORECASE)
NULL_RATIO_THRESHOLD = 0.3
IQR_FACTOR = 3.0
MIN_ROWS_FOR_OUTLIERS = 8

ScalarRunner = Callable[[str], Any]


# --------------------------------------------------------------------------------------
# Ambiguïtés de la question (avant génération SQL)
# --------------------------------------------------------------------------------------
_UNSPECIFIED = "When the question mentions sales without saying how to measure them, "
SALES_MEASURE_OPTIONS: list[ClarificationOption] = [
    {"label": "By revenue (euros)", "action": "regenerate",
     "instruction": _UNSPECIFIED + "measure sales as revenue (amounts in euros)."},
    {"label": "By quantity sold (units)", "action": "regenerate",
     "instruction": _UNSPECIFIED + "measure sales as quantity sold (number of units)."},
    {"label": "By number of orders", "action": "regenerate",
     "instruction": _UNSPECIFIED + "measure sales as number of orders."},
]

DATE_OPTIONS: list[ClarificationOption] = [
    {"label": "The order date", "action": "regenerate",
     "instruction": "Use the order date (commandes.date_commande) for the period."},
    {"label": "The payment date", "action": "regenerate",
     "instruction": "Use the payment date (paiements.date_paiement) for the period."},
]

# Mots (français et anglais) indiquant que la mesure des ventes est déjà précisée.
_MEASURE_WORDS = ("chiffre", " ca ", "montant", "euro", "quantit", "unite", "plus vendu", "moins vendu",
                  "nombre de commande", "nombre de vente", "combien de commande", "revenu", "article",
                  "revenue", "amount", "units", "best-selling", "best selling", "top selling", "number of orders",
                  "how many orders", "items")
_PERIOD_WORDS = ("mois", "annee", "semaine", "jour", "trimestre", "depuis", "entre", "periode", "an dernier",
                 "month", "year", "week", "day", "quarter", "since", "between", "period")


def detect_ambiguity(question: str, already_resolved: dict[str, str]) -> PendingClarification | None:
    """Repère une question ambiguë (mesure des « ventes », colonne de date) non encore tranchée."""
    q = f" {normalize(question)} "
    mentions_sales = "vente" in q or " sales" in q or " sale " in q
    if mentions_sales and not any(w in q for w in _MEASURE_WORDS) and "mesure_ventes" not in already_resolved:
        return {
            "key": "mesure_ventes",
            "question": "Your question is about \"sales\": how should they be measured? "
                        "(A) by revenue, (B) by quantity sold, or (C) by number of orders?",
            "options": SALES_MEASURE_OPTIONS,
        }
    mentions_payment = "paiement" in q or "payment" in q
    if mentions_payment and any(w in q for w in _PERIOD_WORDS) and "colonne_date" not in already_resolved:
        return {
            "key": "colonne_date",
            "question": "Several dates could define the period. Which one should I use: "
                        "(A) the order date or (B) the payment date?",
            "options": DATE_OPTIONS,
        }
    return None


# --------------------------------------------------------------------------------------
# Contrôles de qualité des données
# --------------------------------------------------------------------------------------
def _referenced_columns(tree: Any) -> list[tuple[str, str, str]]:
    """Retourne (alias, table réelle, colonne) des colonnes qualifiées de la requête."""
    alias_to_table = {}
    for table in tree.find_all(exp.Table):
        alias_to_table[(table.alias or table.name).lower()] = table.name.lower()
    refs = []
    for column in tree.find_all(exp.Column):
        qualifier = str(column.table).lower()
        if qualifier and qualifier in alias_to_table:
            refs.append((qualifier, alias_to_table[qualifier], str(column.name).lower()))
        elif not qualifier and len(alias_to_table) == 1:
            alias, table = next(iter(alias_to_table.items()))
            refs.append(("", table, str(column.name).lower()))
    return list(dict.fromkeys(refs))


def build_negative_control_query(sql: str, alias: str, column: str) -> str | None:
    """Construit une requête de contrôle : combien de lignes, dans le périmètre de la requête, ont `column < 0`.

    On reprend FROM / JOIN / WHERE de la requête d'origine sans GROUP BY / ORDER BY / LIMIT.
    Retourne None pour les requêtes trop complexes (CTE, UNION, sous-requêtes dans FROM).
    """
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.ParseError:
        return None
    from_clause = tree.args.get("from_") or tree.args.get("from") if isinstance(tree, exp.Select) else None
    if not isinstance(tree, exp.Select) or tree.args.get("with_") or tree.args.get("with") or from_clause is None:
        return None
    if any(isinstance(t.this, exp.Subquery) for t in [from_clause, *(tree.args.get("joins") or [])]):
        return None
    control = tree.copy()
    for arg in ("group", "having", "order", "limit", "offset", "distinct", "qualify"):
        control.set(arg, None)
    target = exp.column(column, table=alias) if alias else exp.column(column)
    control.set("expressions", [exp.Count(this=exp.Star())])
    control = control.where(exp.LT(this=target, expression=exp.Literal.number(0)))
    return control.sql(dialect="postgres")


def negative_value_checks(sql: str, run_scalar: ScalarRunner, resolved: dict[str, str]) -> list[Anomaly]:
    """Requêtes de contrôle légères sur les colonnes numériques sensibles utilisées par la requête."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.ParseError:
        return []
    anomalies: list[Anomaly] = []
    for alias, table, column in _referenced_columns(tree):
        if not NEGATIVE_SENSITIVE.search(column):
            continue
        key = f"negatifs:{table}.{column}"
        if key in resolved:
            continue
        control = build_negative_control_query(sql, alias, column)
        if not control:
            continue
        try:
            count = int(run_scalar(control) or 0)
        except Exception as error:  # noqa: BLE001
            logger.warning("Contrôle des valeurs négatives impossible : %s", error)
            continue
        if count > 0:
            anomalies.append({
                "type": "valeurs_negatives", "severity": "blocking", "table": table, "column": column,
                "count": count, "key": key,
                "message": f"I found {count} row(s) with a negative value for \"{column}\" "
                           f"(table {table}) in the data used.",
            })
    return anomalies


def duplicate_table_checks(sql: str, catalog: SchemaCatalog, run_scalar: ScalarRunner) -> list[Anomaly]:
    """Doublons suspects : lignes identiques (hors clé primaire) dans les tables interrogées."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.ParseError:
        return []
    anomalies: list[Anomaly] = []
    for table_name in sorted({t.name.lower() for t in tree.find_all(exp.Table)}):
        meta = catalog.tables.get(table_name)
        if not meta or (meta.row_estimate or 0) > 2_000_000:
            continue
        cols = [c.name for c in meta.columns if not c.primary_key]
        if not cols or len(cols) == len(meta.columns):
            continue
        col_list = ", ".join(f'"{c}"' for c in cols)
        control = (f'SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) AS n FROM "{table_name}" '
                   f"GROUP BY {col_list} HAVING COUNT(*) > 1) AS doublons")
        try:
            count = int(run_scalar(control) or 0)
        except Exception as error:  # noqa: BLE001
            logger.warning("Contrôle des doublons impossible : %s", error)
            continue
        if count > 0:
            anomalies.append({
                "type": "doublons", "severity": "warning", "table": table_name, "count": count,
                "key": f"doublons:{table_name}",
                "message": f"{count} row(s) in table {table_name} look like duplicates.",
            })
    return anomalies


def dataframe_checks(df: pd.DataFrame, truncated: bool = False) -> list[Anomaly]:
    """Contrôles sur le résultat lui-même."""
    anomalies: list[Anomaly] = []
    if df.empty:
        return [{"type": "resultat_vide", "severity": "info", "message": "The result is empty."}]
    if truncated:
        anomalies.append({"type": "tronque", "severity": "info",
                          "message": f"Only the first {len(df)} rows are shown."})
    for col in df.columns:
        ratio = float(df[col].isna().mean())
        if ratio >= NULL_RATIO_THRESHOLD and len(df) >= 3:
            anomalies.append({"type": "valeurs_manquantes", "severity": "warning", "column": str(col),
                              "message": f"{ratio:.0%} of \"{humanize(str(col))}\" values are missing."})
    duplicated = int(df.duplicated().sum())
    if duplicated:
        anomalies.append({"type": "doublons_resultat", "severity": "warning", "count": duplicated,
                          "message": f"{duplicated} row(s) of the result are exact duplicates."})
    numeric = df.select_dtypes(include="number")
    for col in numeric.columns:
        series = numeric[col].dropna()
        if NEGATIVE_SENSITIVE.search(str(col)) and (series < 0).any():
            anomalies.append({"type": "valeurs_negatives_resultat", "severity": "warning", "column": str(col),
                              "count": int((series < 0).sum()),
                              "message": f"{int((series < 0).sum())} negative value(s) in "
                                         f"\"{humanize(str(col))}\"."})
        measured = NEGATIVE_SENSITIVE.search(str(col)) or is_money(str(col))
        if measured and len(series) >= MIN_ROWS_FOR_OUTLIERS:
            q1, q3 = series.quantile(0.25), series.quantile(0.75)
            iqr = q3 - q1
            if iqr > 0:
                outliers = series[(series > q3 + IQR_FACTOR * iqr) | (series < q1 - IQR_FACTOR * iqr)]
                if not outliers.empty:
                    anomalies.append({
                        "type": "valeurs_aberrantes", "severity": "warning", "column": str(col),
                        "count": int(len(outliers)),
                        "message": f"{len(outliers)} value(s) far from the median for "
                                   f"\"{humanize(str(col))}\".",
                    })
    anomalies.extend(time_gap_checks(df))
    return anomalies


def find_date_column(df: pd.DataFrame) -> str | None:
    for col in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[col]):
            return str(col)
    return None


def time_gap_checks(df: pd.DataFrame) -> list[Anomaly]:
    """Trous dans une série temporelle mensuelle (mois sans aucune donnée)."""
    date_col = find_date_column(df)
    if not date_col or len(df) < 3:
        return []
    dates = pd.to_datetime(df[date_col]).dropna()
    months = dates.dt.to_period("M").unique()
    if len(months) < 3:
        return []
    is_monthly = len(months) == len(dates.unique())
    if not is_monthly:
        return []
    full = pd.period_range(min(months), max(months), freq="M")
    missing = [p for p in full if p not in set(months)]
    if not missing:
        return []
    names = ", ".join(format_month(p.to_timestamp()) for p in missing)
    return [{"type": "trou_temporel", "severity": "warning", "count": len(missing),
             "message": f"No data for: {names}."}]


def clarification_for_anomaly(anomaly: Anomaly) -> PendingClarification:
    """Question à poser pour une anomalie bloquante."""
    table, column = anomaly.get("table", ""), anomaly.get("column", "")
    return {
        "key": anomaly.get("key", anomaly["type"]),
        "question": f"{anomaly['message']} Do you want to (A) exclude them, (B) include them, or (C) see them in detail?",
        "options": [
            {"label": "Exclude them", "action": "regenerate",
             "instruction": f"Exclude negative values: only keep rows where {table}.{column} > 0."},
            {"label": "Include them", "action": "continue", "instruction": ""},
            {"label": "See them in detail", "action": "regenerate",
             "instruction": f"Show the detail of the rows where {table}.{column} is negative "
                            "(date, order, product, quantity, price) instead of the requested calculation."},
        ],
    }


# --------------------------------------------------------------------------------------
# Faits chiffrés et explication
# --------------------------------------------------------------------------------------
def _label_column(df: pd.DataFrame, numeric_cols: list[str]) -> str | None:
    for col in df.columns:
        if str(col) not in numeric_cols:
            return str(col)
    return None


def value_phrase(column: str, value: float) -> str:
    """"€1,234.50 of revenue", "228 units sold", "12 orders"…"""
    name = column.lower()
    if is_money(column):
        label = humanize(column).split(" (")[0].lower()
        return f"{format_number(value, True)} of {label}"
    if "quantit" in name or "quantity" in name:
        return f"{format_number(value)} unit(s)" + (" sold" if "vend" in name or "sold" in name else "")
    if name.startswith("nombre_"):
        return f"{format_number(value)} {humanize(column).lower().removeprefix('number of ')}"
    return f"{format_number(value)} ({humanize(column).lower()})"


def compute_facts(df: pd.DataFrame) -> list[str]:
    """Calcule des phrases factuelles (chiffres clés) à partir du résultat, sans interprétation."""
    if df.empty:
        return ["No rows match the request."]
    numeric_cols = [str(c) for c in df.select_dtypes(include="number").columns
                    if not str(c).lower().endswith("id")]
    facts: list[str] = []
    if len(df) == 1 and len(df.columns) == 1 and numeric_cols:
        col = numeric_cols[0]
        return [f"{humanize(col).split(' (')[0]}: {format_number(df[col].iloc[0], is_money(col))}."]
    if not numeric_cols:
        return [f"The result contains {len(df)} row(s)."]
    value_col = numeric_cols[-1] if len(numeric_cols) > 1 and "nombre" in numeric_cols[0] else numeric_cols[0]
    money = is_money(value_col)
    label = humanize(value_col).split(" (")[0].lower()
    date_col = find_date_column(df)
    series = df[value_col].astype(float)
    if date_col:
        ordered = df.sort_values(date_col)
        first, last = ordered.iloc[0], ordered.iloc[-1]
        ordered_values = [float(v) for v in ordered[value_col].tolist()]
        top = ordered.iloc[ordered_values.index(max(ordered_values))]
        low = ordered.iloc[ordered_values.index(min(ordered_values))]
        facts.append(f"Over {len(df)} period(s), from {format_month(first[date_col])} to "
                     f"{format_month(last[date_col])}, the total is {value_phrase(value_col, float(series.sum()))}.")
        facts.append(f"The highest level is in {format_month(top[date_col])} "
                     f"({format_number(top[value_col], money)}) and the lowest in {format_month(low[date_col])} "
                     f"({format_number(low[value_col], money)}).")
        if float(first[value_col]) != 0:
            change = (float(last[value_col]) - float(first[value_col])) / abs(float(first[value_col]))
            direction = "up" if change >= 0 else "down"
            facts.append(f"Between the first and last period, {label} is {direction} {abs(change):.0%}.")
        return facts
    label_col = _label_column(df, numeric_cols)
    if label_col:
        ordered = df.sort_values(value_col, ascending=False)
        total = float(series.sum())
        top = ordered.iloc[0]
        facts.append(f"Top: \"{top[label_col]}\" with {value_phrase(value_col, float(top[value_col]))}.")
        if len(df) >= 3:
            podium = ", ".join(f"\"{r[label_col]}\"" for _, r in ordered.iloc[1:3].iterrows())
            facts.append(f"Followed by {podium}.")
        if total > 0 and len(df) > 1:
            facts.append(f"The first one accounts for {float(top[value_col]) / total:.0%} of the displayed total "
                         f"({format_number(total, money)}, {len(df)} items).")
        if len(df) > 3:
            last = ordered.iloc[-1]
            facts.append(f"Last in the list is \"{last[label_col]}\" "
                         f"({format_number(last[value_col], money)}).")
        return facts
    facts.append(f"Total: {value_phrase(value_col, float(series.sum()))} over {len(df)} row(s).")
    return facts


def write_explanation(question: str, sql_explanation: str, df: pd.DataFrame, preview: list[dict[str, Any]],
                      anomalies: list[Anomaly], llm: LLMProvider | None = None) -> str:
    """Explication finale ; repli sur les faits calculés si le LLM est indisponible."""
    facts = compute_facts(df)
    warnings = [a["message"] for a in anomalies if a.get("severity") == "warning"]
    request = AnalysisRequest(question=question, sql_explanation=sql_explanation, facts=facts,
                              preview=preview, warnings=warnings, row_count=len(df))
    try:
        return (llm or get_llm()).explain(request)
    except LLMError as error:
        logger.warning("Explication LLM indisponible, repli sur les faits : %s", error)
        return " ".join(facts)
