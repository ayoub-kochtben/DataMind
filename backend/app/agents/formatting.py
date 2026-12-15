"""Utilitaires de formatage partagés (nombres, libellés français, conversion JSON)."""

from __future__ import annotations

import datetime as dt
import math
from decimal import Decimal
from typing import Any

import pandas as pd

MONEY_HINTS = ("chiffre", "montant", "prix", "ca", "panier", "revenu", "depense", "total_euros")
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
        "octobre", "novembre", "décembre"]

LABELS = {
    "chiffre_affaires": "Chiffre d'affaires",
    "quantite_vendue": "Quantité vendue",
    "quantite": "Quantité",
    "nombre_commandes": "Nombre de commandes",
    "nombre_clients": "Nombre de clients",
    "nombre_paiements": "Nombre de paiements",
    "montant_total": "Montant total",
    "prix_unitaire": "Prix unitaire",
    "date_commande": "Date de commande",
    "moyen_paiement": "Moyen de paiement",
    "categorie": "Catégorie",
    "panier_moyen": "Panier moyen",
    "commande_id": "N° de commande",
}


def is_money(column: str) -> bool:
    name = column.lower()
    return any(name == h or name.startswith(h + "_") or name.endswith("_" + h) or h in name.split("_")
               for h in MONEY_HINTS)


def humanize(column: str) -> str:
    """Libellé français lisible pour un nom de colonne."""
    label = LABELS.get(column.lower(), column.replace("_", " ").strip().capitalize())
    return f"{label} (€)" if is_money(column) else label


def format_number(value: float, money: bool = False) -> str:
    """Format français : espace insécable pour les milliers, virgule décimale."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    if float(value).is_integer() and not money:
        text = f"{int(value):,}".replace(",", " ")
    else:
        text = f"{float(value):,.2f}".replace(",", " ").replace(".", ",")
    return f"{text} €" if money else text


def format_month(value: Any) -> str:
    ts = pd.Timestamp(value)
    return f"{MOIS[ts.month - 1]} {ts.year}"


def to_jsonable(value: Any) -> Any:
    """Convertit une valeur issue de la base en type JSON."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dt.datetime | dt.date | pd.Timestamp):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, float) and math.isnan(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    if isinstance(value, int | float | str | bool):
        return value
    return str(value)


def dataframe_to_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    return [{str(k): to_jsonable(v) for k, v in row.items()} for row in df.to_dict(orient="records")]


def records_to_dataframe(rows: list[dict[str, Any]], columns: list[str]) -> pd.DataFrame:
    """Reconstruit un DataFrame typé (dates et nombres) à partir de lignes JSON."""
    df = pd.DataFrame(rows, columns=columns)
    for col in df.columns:
        series = df[col]
        if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
            non_null = series.dropna()
            if non_null.empty:
                continue
            if all(isinstance(v, int | float) and not isinstance(v, bool) for v in non_null):
                df[col] = pd.to_numeric(series)
            elif all(isinstance(v, str) for v in non_null) and _looks_like_date(non_null.iloc[0]):
                try:
                    df[col] = pd.to_datetime(series)
                except (ValueError, TypeError):
                    pass
    return df


def _looks_like_date(value: str) -> bool:
    return len(value) >= 10 and value[4] == "-" and value[7] == "-" and value[:4].isdigit()
