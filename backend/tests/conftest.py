"""Fixtures communes."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("LLM_PROVIDER", "mock")

from app.agents.schema_agent import ColumnMeta, SchemaCatalog, TableMeta  # noqa: E402


def _cols(spec: list[tuple[str, str]], pk: str = "id", fks: dict[str, str] | None = None) -> list[ColumnMeta]:
    fks = fks or {}
    return [ColumnMeta(name=n, type=t, primary_key=(n == pk), foreign_key=fks.get(n),
                       masked=n in {"email", "telephone"}) for n, t in spec]


def demo_catalog() -> SchemaCatalog:
    """Catalogue identique au schéma de démonstration (sans base)."""
    tables = {
        "categories": TableMeta("categories", _cols([("id", "INTEGER"), ("nom", "VARCHAR(80)"),
                                                      ("description", "TEXT")])),
        "clients": TableMeta("clients", _cols([
            ("id", "INTEGER"), ("prenom", "VARCHAR(60)"), ("nom", "VARCHAR(60)"), ("email", "VARCHAR(120)"),
            ("telephone", "VARCHAR(30)"), ("ville", "VARCHAR(80)"), ("pays", "VARCHAR(60)"),
            ("date_inscription", "DATE")])),
        "produits": TableMeta("produits", _cols([
            ("id", "INTEGER"), ("nom", "VARCHAR(120)"), ("categorie_id", "INTEGER"), ("prix", "NUMERIC(10, 2)"),
            ("stock", "INTEGER"), ("date_ajout", "DATE")], fks={"categorie_id": "categories.id"})),
        "commandes": TableMeta("commandes", _cols([
            ("id", "INTEGER"), ("client_id", "INTEGER"), ("date_commande", "DATE"), ("statut", "VARCHAR(20)"),
            ("montant_total", "NUMERIC(12, 2)")], fks={"client_id": "clients.id"})),
        "lignes_commande": TableMeta("lignes_commande", _cols([
            ("id", "INTEGER"), ("commande_id", "INTEGER"), ("produit_id", "INTEGER"), ("quantite", "INTEGER"),
            ("prix_unitaire", "NUMERIC(10, 2)")], fks={"commande_id": "commandes.id", "produit_id": "produits.id"})),
        "paiements": TableMeta("paiements", _cols([
            ("id", "INTEGER"), ("commande_id", "INTEGER"), ("date_paiement", "DATE"), ("montant", "NUMERIC(12, 2)"),
            ("methode", "VARCHAR(20)"), ("statut", "VARCHAR(20)")], fks={"commande_id": "commandes.id"})),
    }
    return SchemaCatalog(tables=tables)


@pytest.fixture
def catalog() -> SchemaCatalog:
    return demo_catalog()


def _db_available() -> bool:
    try:
        from app.db.connection import check_health

        return check_health()
    except Exception:  # noqa: BLE001
        return False


DB_AVAILABLE = _db_available()


@pytest.fixture
def require_db() -> None:
    if not DB_AVAILABLE:
        pytest.skip("Base de démonstration PostgreSQL indisponible")
