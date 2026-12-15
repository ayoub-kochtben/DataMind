"""Tests de l'Analysis Agent (contrôles, faits) et du Visualization Agent."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pandas as pd

from app.agents import analysis_agent as aa
from app.agents.formatting import (
    dataframe_to_records,
    format_number,
    humanize,
    is_money,
    records_to_dataframe,
    to_jsonable,
)
from app.agents.schema_agent import SchemaCatalog
from app.agents.viz_agent import build_chart, choose_chart, run_viz_agent
from app.services.llm import LLMError, LLMProvider


def _monthly(months: list[str], values: list[float]) -> pd.DataFrame:
    return pd.DataFrame({"mois": pd.to_datetime(months), "chiffre_affaires": values})


# ----------------------------------------------------------------- ambiguïtés
def test_ambiguous_sales_question_asks_for_measure() -> None:
    pending = aa.detect_ambiguity("Quelle est la répartition des ventes par catégorie ?", {})
    assert pending and pending["key"] == "mesure_ventes" and len(pending["options"]) == 3


def test_english_sales_question_is_ambiguous() -> None:
    pending = aa.detect_ambiguity("What is the breakdown of sales by category?", {})
    assert pending and pending["options"][0]["label"] == "By revenue (euros)"
    assert aa.detect_ambiguity("Sales revenue by category", {}) is None


def test_explicit_measure_is_not_ambiguous() -> None:
    assert aa.detect_ambiguity("Répartition des ventes en chiffre d'affaires par catégorie", {}) is None
    assert aa.detect_ambiguity("Quels sont les produits les plus vendus ?", {}) is None


def test_resolved_ambiguity_is_not_asked_again() -> None:
    assert aa.detect_ambiguity("répartition des ventes", {"mesure_ventes": "En chiffre d'affaires"}) is None


def test_date_column_ambiguity() -> None:
    pending = aa.detect_ambiguity("Montant des paiements des 3 derniers mois", {})
    assert pending and pending["key"] == "colonne_date"


# -------------------------------------------------------------- contrôles data
def test_empty_result_is_reported() -> None:
    assert aa.dataframe_checks(pd.DataFrame())[0]["type"] == "resultat_vide"


def test_time_gap_is_detected() -> None:
    df = _monthly(["2026-01-01", "2026-02-01", "2026-04-01", "2026-05-01"], [10, 12, 11, 13])
    gaps = aa.time_gap_checks(df)
    assert gaps and "March 2026" in gaps[0]["message"]


def test_no_gap_for_contiguous_series() -> None:
    assert aa.time_gap_checks(_monthly(["2026-01-01", "2026-02-01", "2026-03-01"], [1, 2, 3])) == []


def test_outliers_nulls_duplicates_and_negatives_in_result() -> None:
    df = pd.DataFrame({
        "produit": [f"p{i}" for i in range(9)] + ["p0"],
        "quantite": [10, 11, 12, 10, 11, 12, 10, 11, 500, 10],
        "ville": [None] * 5 + ["Paris"] * 5,
    })
    df.loc[9] = df.loc[0]
    df.loc[1, "quantite"] = -3
    types = {a["type"] for a in aa.dataframe_checks(df, truncated=True)}
    assert {"valeurs_aberrantes", "valeurs_manquantes", "doublons_resultat",
            "valeurs_negatives_resultat", "tronque"} <= types


def test_negative_control_query_keeps_scope_and_drops_grouping() -> None:
    sql = ("SELECT p.nom AS produit, SUM(lc.quantite) AS q FROM lignes_commande lc "
           "JOIN produits p ON p.id = lc.produit_id JOIN commandes c ON c.id = lc.commande_id "
           "WHERE c.statut <> 'annulee' GROUP BY p.nom ORDER BY 2 DESC LIMIT 10")
    control = aa.build_negative_control_query(sql, "lc", "quantite")
    assert control is not None
    assert "COUNT(*)" in control and "lc.quantite < 0" in control and "statut <> 'annulee'" in control
    assert "GROUP BY" not in control and "LIMIT" not in control


def test_negative_control_query_skips_complex_queries() -> None:
    assert aa.build_negative_control_query("WITH x AS (SELECT 1 AS a) SELECT a FROM x", "", "a") is None
    assert aa.build_negative_control_query("SELECT a FROM (SELECT 1 AS a) s", "s", "a") is None
    assert aa.build_negative_control_query("pas du sql (", "", "a") is None


def test_negative_checks_produce_blocking_anomaly_and_respect_resolution() -> None:
    sql = "SELECT SUM(lc.quantite) AS q FROM lignes_commande lc"
    found = aa.negative_value_checks(sql, lambda _q: 12, {})
    assert found and found[0]["severity"] == "blocking" and found[0]["count"] == 12
    assert aa.negative_value_checks(sql, lambda _q: 12, {"negatifs:lignes_commande.quantite": "Les inclure"}) == []
    assert aa.negative_value_checks(sql, lambda _q: 0, {}) == []

    def broken(_q: str) -> int:
        raise RuntimeError("boom")

    assert aa.negative_value_checks(sql, broken, {}) == []


def test_duplicate_table_checks(catalog: SchemaCatalog) -> None:
    found = aa.duplicate_table_checks("SELECT COUNT(*) FROM commandes", catalog, lambda _q: 6)
    assert found and found[0]["count"] == 6 and found[0]["key"] == "doublons:commandes"
    assert aa.duplicate_table_checks("SELECT COUNT(*) FROM commandes", catalog, lambda _q: 0) == []


def test_clarification_for_anomaly_offers_three_choices() -> None:
    anomaly = aa.negative_value_checks("SELECT SUM(lc.quantite) FROM lignes_commande lc", lambda _q: 3, {})[0]
    pending = aa.clarification_for_anomaly(anomaly)
    assert [o["action"] for o in pending["options"]] == ["regenerate", "continue", "regenerate"]
    assert "(A) exclude them" in pending["question"]


# ---------------------------------------------------------------------- faits
def test_facts_for_ranking() -> None:
    df = pd.DataFrame({"produit": ["A", "B", "C", "D"], "chiffre_affaires": [400.0, 300.0, 200.0, 100.0]})
    facts = " ".join(aa.compute_facts(df))
    assert '"A"' in facts and "€400.00" in facts and "40%" in facts and '"D"' in facts


def test_facts_prefer_amount_over_count_column() -> None:
    df = pd.DataFrame({"customer": ["A", "B"], "order_count": [90, 10], "revenue": [100.0, 900.0]})
    assert 'Top: "B"' in aa.compute_facts(df)[0]
    assert choose_chart(df).value_column == "revenue"


def test_facts_for_time_series_and_single_value() -> None:
    df = _monthly(["2026-01-01", "2026-02-01", "2026-03-01"], [100.0, 150.0, 120.0])
    facts = " ".join(aa.compute_facts(df))
    assert "January 2026" in facts and "February 2026" in facts and "up 20%" in facts
    single = aa.compute_facts(pd.DataFrame({"chiffre_affaires": [1234.5]}))
    assert single == ["Revenue: €1,234.50."]
    assert aa.compute_facts(pd.DataFrame()) == ["No rows match the request."]
    assert "2 row(s)" in aa.compute_facts(pd.DataFrame({"nom": ["a", "b"]}))[0]


def test_explanation_falls_back_to_facts_when_llm_fails() -> None:
    class Failing(LLMProvider):
        def generate_sql(self, request):  # type: ignore[no-untyped-def]
            raise LLMError("x")

        def explain(self, request):  # type: ignore[no-untyped-def]
            raise LLMError("indisponible")

    df = pd.DataFrame({"produit": ["A", "B"], "quantite_vendue": [3, 1]})
    anomalies = [{"type": "x", "severity": "warning", "message": "Attention."}]
    text = aa.write_explanation("q", "e", df, [], anomalies, Failing())  # type: ignore[arg-type]
    assert '"A"' in text and "Attention." not in text


# ------------------------------------------------------------------ formatage
def test_formatting_helpers() -> None:
    assert format_number(1234567.891, money=True) == "€1,234,567.89"
    assert format_number(-5, money=True) == "-€5.00"
    assert format_number(42) == "42"
    assert humanize("chiffre_affaires") == "Revenue (€)"
    assert humanize("nombre_clients") == "Number of customers"
    assert is_money("prix_unitaire") and not is_money("quantite")
    assert to_jsonable(Decimal("1.50")) == 1.5
    assert to_jsonable(dt.date(2026, 1, 1)) == "2026-01-01"
    assert to_jsonable(float("nan")) is None
    df = pd.DataFrame({"mois": [dt.date(2026, 1, 1)], "ca": [Decimal("2.5")], "n": [None]})
    rows = dataframe_to_records(df)
    back = records_to_dataframe(rows, ["mois", "ca", "n"])
    assert pd.api.types.is_datetime64_any_dtype(back["mois"]) and back["ca"].iloc[0] == 2.5


# --------------------------------------------------------------- Visualisation
def test_chart_choice_by_data_shape() -> None:
    assert choose_chart(pd.DataFrame()).chart_type == "none"
    assert choose_chart(pd.DataFrame({"chiffre_affaires": [10.0]})).chart_type == "indicator"
    assert choose_chart(_monthly(["2026-01-01", "2026-02-01"], [1, 2])).chart_type == "line"
    cats = pd.DataFrame({"categorie": list("ABCD"), "chiffre_affaires": [4.0, 3, 2, 1]})
    assert choose_chart(cats, "Répartition des ventes").chart_type == "pie"
    assert choose_chart(cats, "Top catégories").chart_type == "bar"
    many = pd.DataFrame({"x": [str(i) for i in range(40)], "v": range(40)})
    assert choose_chart(many).chart_type == "table"
    assert choose_chart(pd.DataFrame({"nom": ["a", "b"]})).chart_type == "table"
    detail = pd.DataFrame({"date_commande": pd.to_datetime(["2025-01-01", "2025-01-01"]),
                           "commande_id": [1, 2], "quantite": [-1, -2]})
    assert choose_chart(detail).chart_type == "table"


def test_chart_specs_are_plotly_json_with_english_labels() -> None:
    chart_type, spec = run_viz_agent(_monthly(["2026-01-01", "2026-02-01", "2026-03-01"], [1.0, 2, 3]),
                                     "Évolution du CA ?")
    assert chart_type == "line" and spec is not None
    assert spec["data"][0]["type"] == "scatter"
    assert spec["layout"]["yaxis"]["title"]["text"] == "Revenue (€)"
    assert "template" not in spec["layout"]
    cats = pd.DataFrame({"categorie": list("ABCD"), "quantite_vendue": [4, 3, 2, 1]})
    _, pie = run_viz_agent(cats, "Répartition des ventes par catégorie")
    assert pie and pie["data"][0]["type"] == "pie"
    _, bar = run_viz_agent(pd.DataFrame({"produit": [f"Produit {i}" for i in range(8)], "quantite": range(8)}), "Top")
    assert bar and bar["data"][0]["orientation"] == "h"
    _, small_bar = run_viz_agent(cats, "Top")
    assert small_bar and small_bar["data"][0]["type"] == "bar"
    _, indicator = run_viz_agent(pd.DataFrame({"panier_moyen": [55.2]}), "Panier moyen")
    assert indicator and indicator["data"][0]["type"] == "indicator"
    assert build_chart(pd.DataFrame(), choose_chart(pd.DataFrame()), "x") is None
    _, gap = run_viz_agent(_monthly(["2026-01-01", "2026-02-01", "2026-04-01"], [1.0, 2, 3]), "CA")
    assert gap and gap["data"][0]["y"] == [1.0, 2.0, None, 3.0]
