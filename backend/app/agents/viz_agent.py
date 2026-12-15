"""Visualization Agent : choix du type de graphique et spécification Plotly (JSON)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pandas as pd
import plotly.graph_objects as go

from app.agents.analysis_agent import find_date_column
from app.agents.formatting import format_month, humanize, is_money
from app.services.llm import normalize

PALETTE = ["#4f46e5", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#14b8a6", "#ec4899"]
MAX_PIE_CATEGORIES = 6
MAX_BAR_CATEGORIES = 30
SHARE_WORDS = ("repartition", "part ", "parts", "proportion", "pourcentage", "distribution",
               "breakdown", "share", "split", "percentage")


@dataclass
class ChartChoice:
    chart_type: str  # bar | line | pie | indicator | table | none
    label_column: str | None = None
    value_column: str | None = None
    reason: str = ""


def _numeric_columns(df: pd.DataFrame) -> list[str]:
    return [str(c) for c in df.select_dtypes(include="number").columns if not str(c).lower().endswith("id")]


def choose_chart(df: pd.DataFrame, question: str = "") -> ChartChoice:
    """Choisit le graphique le plus adapté à la forme des données."""
    if df.empty:
        return ChartChoice("none", reason="Résultat vide : pas de graphique pertinent.")
    numeric = _numeric_columns(df)
    if len(df) == 1 and len(numeric) == 1 and len(df.columns) <= 2:
        return ChartChoice("indicator", value_column=numeric[0])
    if not numeric:
        return ChartChoice("table", reason="Aucune valeur numérique à représenter.")
    if any(str(c).lower() == "id" or str(c).lower().endswith("_id") for c in df.columns):
        return ChartChoice("table", reason="Lignes de détail : un tableau est plus lisible.")
    value_col = numeric[-1] if len(numeric) > 1 and "nombre" in numeric[0] else numeric[0]
    date_col = find_date_column(df)
    if date_col and len(df) >= 2 and df[date_col].is_unique:
        return ChartChoice("line", label_column=date_col, value_column=value_col)
    labels = [str(c) for c in df.columns if str(c) not in numeric and str(c) != date_col]
    if not labels or len(df) < 2:
        return ChartChoice("table", reason="Pas de catégorie à comparer.")
    label_col = labels[0]
    q = f" {normalize(question)} "
    values = df[value_col].dropna()
    if (any(w in q for w in SHARE_WORDS) and len(df) <= MAX_PIE_CATEGORIES and (values >= 0).all()):
        return ChartChoice("pie", label_column=label_col, value_column=value_col)
    if len(df) <= MAX_BAR_CATEGORIES:
        return ChartChoice("bar", label_column=label_col, value_column=value_col)
    return ChartChoice("table", reason="Trop de catégories pour un graphique lisible.")


def _fill_missing_months(df: pd.DataFrame, date_col: str, value_col: str) -> pd.DataFrame:
    """Série mensuelle : ajoute les mois absents (valeur vide) pour que la courbe montre le trou."""
    ordered = df[[date_col, value_col]].sort_values(date_col)
    dates = pd.to_datetime(ordered[date_col])
    if len(dates) < 3 or not (dates.dt.day == 1).all():
        return ordered
    full = pd.date_range(dates.min(), dates.max(), freq="MS")
    if len(full) == len(dates):
        return ordered
    filled = ordered.assign(**{date_col: dates}).set_index(date_col).reindex(full)
    return filled.rename_axis(date_col).reset_index()


def _base_layout(title: str) -> dict[str, Any]:
    return {
        "title": {"text": title, "x": 0.02, "xanchor": "left", "font": {"size": 16}},
        "colorway": PALETTE,
        "paper_bgcolor": "rgba(0,0,0,0)",
        "plot_bgcolor": "rgba(0,0,0,0)",
        "font": {"family": "Inter, Segoe UI, sans-serif", "color": "#1f2937"},
        "margin": {"l": 60, "r": 20, "t": 60, "b": 60},
        "separators": ".,",
        "hoverlabel": {"bgcolor": "white"},
    }


def build_chart(df: pd.DataFrame, choice: ChartChoice, title: str) -> dict[str, Any] | None:
    """Construit la spécification Plotly (data + layout) en JSON."""
    if choice.chart_type in ("none", "table") or not choice.value_column:
        return None
    value_col = choice.value_column
    money = is_money(value_col)
    value_label = humanize(value_col)
    prefix = "€" if money else ""
    fig = go.Figure()
    if choice.chart_type == "indicator":
        fig.add_trace(go.Indicator(mode="number", value=float(df[value_col].iloc[0]),
                                   number={"prefix": prefix, "valueformat": ",.2f" if money else ",.0f"},
                                   title={"text": value_label}))
    elif choice.chart_type == "line" and choice.label_column:
        ordered = _fill_missing_months(df, choice.label_column, value_col)
        x = pd.to_datetime(ordered[choice.label_column])
        fig.add_trace(go.Scatter(
            x=[d.strftime("%Y-%m-%d") for d in x],
            y=[None if pd.isna(v) else float(v) for v in ordered[value_col]],
            connectgaps=False,
            mode="lines+markers", name=value_label, line={"width": 3},
            customdata=[format_month(d) for d in x],
            hovertemplate="%{customdata}<br>" + prefix + "%{y:,.2f}<extra></extra>",
        ))
        fig.update_layout(xaxis={"title": {"text": humanize(choice.label_column)}, "tickformat": "%b %Y"},
                          yaxis={"title": {"text": value_label}, "rangemode": "tozero"})
    elif choice.chart_type == "bar" and choice.label_column:
        ordered = df.sort_values(value_col, ascending=True)
        horizontal = len(ordered) > 6 or ordered[choice.label_column].astype(str).str.len().max() > 14
        labels = ordered[choice.label_column].astype(str).tolist()
        values = ordered[value_col].astype(float).tolist()
        if horizontal:
            fig.add_trace(go.Bar(x=values, y=labels, orientation="h", marker={"color": PALETTE[0]},
                                 hovertemplate="%{y}<br>" + prefix + "%{x:,.2f}<extra></extra>"))
            fig.update_layout(xaxis={"title": {"text": value_label}},
                              yaxis={"automargin": True, "ticksuffix": "  "},  # les libellés suffisent
                              height=max(320, 32 * len(ordered) + 120))
        else:
            fig.add_trace(go.Bar(x=labels[::-1], y=values[::-1], marker={"color": PALETTE[0]},
                                 hovertemplate="%{x}<br>" + prefix + "%{y:,.2f}<extra></extra>"))
            fig.update_layout(xaxis={"title": {"text": humanize(choice.label_column)}},
                              yaxis={"title": {"text": value_label}})
    elif choice.chart_type == "pie" and choice.label_column:
        fig.add_trace(go.Pie(labels=df[choice.label_column].astype(str).tolist(),
                             values=df[value_col].astype(float).tolist(), hole=0.45, sort=True,
                             textinfo="percent+label",
                             hovertemplate="%{label}<br>" + prefix + "%{value:,.2f} (%{percent})<extra></extra>"))
    else:
        return None
    fig.update_layout(**_base_layout(title))
    spec: dict[str, Any] = json.loads(fig.to_json())
    spec.get("layout", {}).pop("template", None)
    return spec


def run_viz_agent(df: pd.DataFrame, question: str) -> tuple[str, dict[str, Any] | None]:
    """Point d'entrée : retourne (type de graphique, spécification Plotly ou None)."""
    choice = choose_chart(df, question)
    title = question.strip().rstrip("?").strip()
    title = title[:90] + ("…" if len(title) > 90 else "")
    return choice.chart_type, build_chart(df, choice, title)
