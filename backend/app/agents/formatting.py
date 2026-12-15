"""Utilitaires de formatage partagés (nombres, libellés anglais, conversion JSON)."""

from __future__ import annotations

import contextlib
import datetime as dt
import math
from decimal import Decimal
from typing import Any

import pandas as pd

MONEY_HINTS = ("chiffre", "montant", "prix", "ca", "panier", "revenu", "depense", "total_euros",
               "revenue", "amount", "price", "sales_value", "spent", "basket")
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]

# Libellés anglais des noms de colonnes (français) du schéma de démonstration.
LABELS = {
    "chiffre_affaires": "Revenue",
    "quantite_vendue": "Quantity sold",
    "quantite": "Quantity",
    "nombre_commandes": "Number of orders",
    "nombre_clients": "Number of customers",
    "nombre_paiements": "Number of payments",
    "montant_total": "Total amount",
    "montant": "Amount",
    "prix_unitaire": "Unit price",
    "prix": "Price",
    "date_commande": "Order date",
    "date_paiement": "Payment date",
    "moyen_paiement": "Payment method",
    "categorie": "Category",
    "produit": "Product",
    "client": "Customer",
    "mois": "Month",
    "panier_moyen": "Average basket",
    "commande_id": "Order #",
    "pays": "Country",
    "ville": "City",
}


def is_money(column: str) -> bool:
    name = column.lower()
    return any(name == h or name.startswith(h + "_") or name.endswith("_" + h) or h in name.split("_")
               for h in MONEY_HINTS)


def main_value_column(numeric_columns: list[str]) -> str:
    """Colonne à mettre en avant : un montant s'il y en a un, sinon pas un simple comptage si possible."""
    money = [c for c in numeric_columns if is_money(c)]
    if money:
        return money[0]
    non_count = [c for c in numeric_columns if not any(k in c.lower() for k in ("nombre", "count", "nb_"))]
    return (non_count or numeric_columns)[0]


def humanize(column: str) -> str:
    """Libellé anglais lisible pour un nom de colonne."""
    label = LABELS.get(column.lower(), column.replace("_", " ").strip().capitalize())
    return f"{label} (€)" if is_money(column) else label


def format_number(value: float, money: bool = False) -> str:
    """Format anglais : virgule pour les milliers, point décimal (€1,234.50)."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    text = f"{int(value):,}" if float(value).is_integer() and not money else f"{float(value):,.2f}"
    if money:
        return f"-€{text[1:]}" if text.startswith("-") else f"€{text}"
    return text


def format_month(value: Any) -> str:
    ts = pd.Timestamp(value)
    return f"{MONTHS[ts.month - 1]} {ts.year}"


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
                with contextlib.suppress(ValueError, TypeError):
                    df[col] = pd.to_datetime(series)
    return df


def _looks_like_date(value: str) -> bool:
    return len(value) >= 10 and value[4] == "-" and value[7] == "-" and value[:4].isdigit()
