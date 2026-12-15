"""Crée la base de démonstration e-commerce de DataMind AI.

- Schéma : categories, clients, produits, commandes, lignes_commande, paiements.
- Données fictives réalistes sur 18 mois (plusieurs milliers de lignes).
- Anomalies volontaires (pour tester la détection d'incohérences) :
    * 12 lignes de commande avec une quantité négative (il y a 13 à 15 mois) ;
    * un mois complet sans aucune commande (il y a 7 mois) ;
    * 6 commandes dupliquées (même client, date, montant, statut) ;
    * quelques villes manquantes (NULL).
- Rôle PostgreSQL en lecture seule `datamind_readonly` (GRANT SELECT uniquement).
- Rôle `datamind_writer` (lecture + écriture, non superutilisateur) utilisé quand ALLOW_WRITES=true.

Usage :
    python -m scripts.seed_demo_data            # crée si absent, sinon ne fait rien
    python -m scripts.seed_demo_data --reset    # recrée entièrement le schéma de démo
"""

from __future__ import annotations

import argparse
import logging
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from faker import Faker  # noqa: E402
from psycopg import sql  # noqa: E402

from app.config import get_settings  # noqa: E402

logger = logging.getLogger("seed")

RANDOM_SEED = 42
MONTHS_OF_HISTORY = 18
EMPTY_MONTH_OFFSET = 7  # mois sans données (en mois avant le mois courant)
NEGATIVE_MONTH_OFFSETS = (13, 14, 15)
NEGATIVE_LINES = 12
DUPLICATE_ORDERS = 6

DDL = """
CREATE TABLE categories (
    id          INTEGER PRIMARY KEY,
    nom         VARCHAR(80) NOT NULL UNIQUE,
    description TEXT
);
COMMENT ON TABLE categories IS 'Catégories de produits';

CREATE TABLE clients (
    id               INTEGER PRIMARY KEY,
    prenom           VARCHAR(60) NOT NULL,
    nom              VARCHAR(60) NOT NULL,
    email            VARCHAR(120) NOT NULL,
    telephone        VARCHAR(30),
    ville            VARCHAR(80),
    pays             VARCHAR(60) NOT NULL DEFAULT 'France',
    date_inscription DATE NOT NULL
);
COMMENT ON TABLE clients IS 'Clients de la boutique';

CREATE TABLE produits (
    id           INTEGER PRIMARY KEY,
    nom          VARCHAR(120) NOT NULL,
    categorie_id INTEGER NOT NULL REFERENCES categories(id),
    prix         NUMERIC(10, 2) NOT NULL,
    stock        INTEGER NOT NULL,
    date_ajout   DATE NOT NULL
);
COMMENT ON TABLE produits IS 'Catalogue des produits (prix unitaire actuel en euros)';

CREATE TABLE commandes (
    id            INTEGER PRIMARY KEY,
    client_id     INTEGER NOT NULL REFERENCES clients(id),
    date_commande DATE NOT NULL,
    statut        VARCHAR(20) NOT NULL,
    montant_total NUMERIC(12, 2) NOT NULL
);
COMMENT ON TABLE commandes IS 'Commandes passées par les clients (montant_total en euros TTC)';

CREATE TABLE lignes_commande (
    id            INTEGER PRIMARY KEY,
    commande_id   INTEGER NOT NULL REFERENCES commandes(id),
    produit_id    INTEGER NOT NULL REFERENCES produits(id),
    quantite      INTEGER NOT NULL,
    prix_unitaire NUMERIC(10, 2) NOT NULL
);
COMMENT ON TABLE lignes_commande IS 'Détail des produits de chaque commande';

CREATE TABLE paiements (
    id            INTEGER PRIMARY KEY,
    commande_id   INTEGER NOT NULL REFERENCES commandes(id),
    date_paiement DATE NOT NULL,
    montant       NUMERIC(12, 2) NOT NULL,
    methode       VARCHAR(20) NOT NULL,
    statut        VARCHAR(20) NOT NULL
);
COMMENT ON TABLE paiements IS 'Paiements reçus pour les commandes';

CREATE INDEX idx_commandes_date ON commandes(date_commande);
CREATE INDEX idx_commandes_client ON commandes(client_id);
CREATE INDEX idx_lignes_commande ON lignes_commande(commande_id);
CREATE INDEX idx_lignes_produit ON lignes_commande(produit_id);
CREATE INDEX idx_paiements_commande ON paiements(commande_id);
"""

TABLES = ["paiements", "lignes_commande", "commandes", "produits", "clients", "categories"]

CATALOGUE: dict[str, tuple[str, list[tuple[str, float]]]] = {
    "Informatique": (
        "Ordinateurs et accessoires",
        [("Ordinateur portable 14\"", 899), ("Souris sans fil", 24.9), ("Clavier mécanique", 79),
         ("Écran 27\" 4K", 329), ("Disque SSD 1 To", 89), ("Webcam HD", 49), ("Casque micro", 59),
         ("Station d'accueil USB-C", 119)],
    ),
    "Téléphonie": (
        "Smartphones et accessoires",
        [("Smartphone 128 Go", 549), ("Coque de protection", 15.9), ("Chargeur rapide 30W", 29),
         ("Écouteurs Bluetooth", 89), ("Batterie externe", 35), ("Montre connectée", 199)],
    ),
    "Maison": (
        "Équipement de la maison",
        [("Aspirateur robot", 279), ("Cafetière à grain", 349), ("Bouilloire inox", 39),
         ("Lampe de bureau LED", 32), ("Purificateur d'air", 159), ("Grille-pain", 45),
         ("Robot pâtissier", 299)],
    ),
    "Sport": (
        "Articles de sport",
        [("Tapis de yoga", 25), ("Haltères 2x5 kg", 39), ("Vélo d'appartement", 399),
         ("Gourde isotherme", 19.9), ("Chaussures de running", 119), ("Sac de sport", 45)],
    ),
    "Livres": (
        "Livres et BD",
        [("Roman policier", 9.9), ("Bande dessinée", 14.5), ("Livre de cuisine", 29),
         ("Guide de voyage", 22), ("Manuel Python", 39), ("Livre jeunesse", 12)],
    ),
    "Mode": (
        "Vêtements et accessoires",
        [("T-shirt coton bio", 19.9), ("Jean coupe droite", 59), ("Veste imperméable", 129),
         ("Sac à dos urbain", 69), ("Écharpe laine", 29), ("Baskets cuir", 99)],
    ),
    "Beauté": (
        "Soins et cosmétiques",
        [("Crème hydratante", 24), ("Parfum 50 ml", 79), ("Sèche-cheveux", 59),
         ("Brosse à dents électrique", 69), ("Coffret soins", 45)],
    ),
    "Jeux & Jouets": (
        "Jeux de société, jouets, consoles",
        [("Console de jeux", 449), ("Jeu de société familial", 34), ("Puzzle 1000 pièces", 18),
         ("Manette sans fil", 64), ("Jeu vidéo", 59), ("Peluche géante", 39)],
    ),
}

STATUTS = [("livree", 0.82), ("expediee", 0.06), ("en_cours", 0.04), ("annulee", 0.05), ("retournee", 0.03)]
METHODES = [("carte", 0.62), ("paypal", 0.23), ("virement", 0.10), ("cheque", 0.05)]


def month_start(ref: date, offset: int) -> date:
    """Premier jour du mois situé `offset` mois avant `ref`."""
    year, month = ref.year, ref.month - offset
    while month <= 0:
        month += 12
        year -= 1
    return date(year, month, 1)


def weighted(rng: random.Random, choices: list[tuple[str, float]]) -> str:
    values, weights = zip(*choices, strict=True)
    return rng.choices(values, weights=weights, k=1)[0]


@dataclass
class DemoData:
    """Ensemble des lignes générées, prêtes à insérer."""

    categories: list[dict[str, Any]] = field(default_factory=list)
    clients: list[dict[str, Any]] = field(default_factory=list)
    produits: list[dict[str, Any]] = field(default_factory=list)
    commandes: list[dict[str, Any]] = field(default_factory=list)
    lignes_commande: list[dict[str, Any]] = field(default_factory=list)
    paiements: list[dict[str, Any]] = field(default_factory=list)


def generate(today: date | None = None, seed: int = RANDOM_SEED) -> DemoData:
    """Génère des données e-commerce fictives (déterministes pour une graine donnée)."""
    today = today or date.today()
    rng = random.Random(seed)
    fake = Faker("fr_FR")
    Faker.seed(seed)
    data = DemoData()

    # --- Catégories et produits ---
    product_id = 0
    for cat_id, (cat_name, (desc, products)) in enumerate(CATALOGUE.items(), start=1):
        data.categories.append({"id": cat_id, "nom": cat_name, "description": desc})
        for name, price in products:
            product_id += 1
            data.produits.append({
                "id": product_id, "nom": name, "categorie_id": cat_id,
                "prix": Decimal(str(price)).quantize(Decimal("0.01")),
                "stock": rng.randint(0, 400),
                "date_ajout": month_start(today, MONTHS_OF_HISTORY + 2) + timedelta(days=rng.randint(0, 60)),
            })
    # popularité : certains produits se vendent beaucoup plus
    popularity = [rng.lognormvariate(0, 0.7) for _ in data.produits]

    # --- Clients ---
    start = month_start(today, MONTHS_OF_HISTORY - 1)
    for client_id in range(1, 351):
        prenom, nom = fake.first_name(), fake.last_name()
        data.clients.append({
            "id": client_id, "prenom": prenom, "nom": nom,
            "email": f"{prenom}.{nom}{client_id}@exemple.fr".lower().replace(" ", ""),
            "telephone": fake.phone_number(),
            "ville": None if rng.random() < 0.03 else fake.city(),
            "pays": weighted(rng, [("France", 0.86), ("Belgique", 0.07), ("Suisse", 0.04), ("Canada", 0.03)]),
            "date_inscription": start - timedelta(days=rng.randint(0, 700)),
        })
    client_weights = [rng.lognormvariate(0, 0.8) for _ in data.clients]

    # --- Commandes, lignes, paiements ---
    empty_month = month_start(today, EMPTY_MONTH_OFFSET)
    order_id = line_id = payment_id = 0
    day = start
    while day <= today:
        in_empty_month = day.year == empty_month.year and day.month == empty_month.month
        if not in_empty_month:
            seasonal = 1.6 if day.month in (11, 12) else 1.0
            growth = 1.0 + 0.4 * ((day - start).days / max(1, (today - start).days))
            n_orders = max(0, int(rng.gauss(7 * seasonal * growth, 2)))
            for _ in range(n_orders):
                order_id += 1
                client = rng.choices(data.clients, weights=client_weights, k=1)[0]
                statut = weighted(rng, STATUTS)
                if (today - day).days < 5 and statut == "livree":
                    statut = "en_cours"
                total = Decimal("0")
                chosen = rng.choices(data.produits, weights=popularity, k=rng.choice([1, 1, 2, 2, 3, 4]))
                seen: set[int] = set()
                for produit in chosen:
                    if produit["id"] in seen:
                        continue
                    seen.add(produit["id"])
                    line_id += 1
                    quantite = rng.choices([1, 2, 3, 4, 5], weights=[60, 22, 10, 5, 3], k=1)[0]
                    prix = produit["prix"]
                    data.lignes_commande.append({
                        "id": line_id, "commande_id": order_id, "produit_id": produit["id"],
                        "quantite": quantite, "prix_unitaire": prix,
                    })
                    total += prix * quantite
                data.commandes.append({
                    "id": order_id, "client_id": client["id"], "date_commande": day,
                    "statut": statut, "montant_total": total.quantize(Decimal("0.01")),
                })
                if statut != "annulee":
                    payment_id += 1
                    data.paiements.append({
                        "id": payment_id, "commande_id": order_id,
                        "date_paiement": day + timedelta(days=rng.choice([0, 0, 0, 1, 2])),
                        "montant": total.quantize(Decimal("0.01")),
                        "methode": weighted(rng, METHODES),
                        "statut": "rembourse" if statut == "retournee" else "valide",
                    })
        day += timedelta(days=1)

    _inject_negative_quantities(data, today, rng)
    _inject_duplicates(data, today, rng)
    return data


def _inject_negative_quantities(data: DemoData, today: date, rng: random.Random) -> None:
    """Anomalie : quantités négatives sur quelques lignes (commandes multi-lignes, total positif)."""
    months = {(month_start(today, o).year, month_start(today, o).month) for o in NEGATIVE_MONTH_OFFSETS}
    orders = {c["id"]: c for c in data.commandes
              if (c["date_commande"].year, c["date_commande"].month) in months}
    lines_by_order: dict[int, list[dict[str, Any]]] = {}
    for line in data.lignes_commande:
        if line["commande_id"] in orders:
            lines_by_order.setdefault(line["commande_id"], []).append(line)
    candidates = [lines for lines in lines_by_order.values() if len(lines) >= 2]
    rng.shuffle(candidates)
    done = 0
    for lines in candidates:
        if done >= NEGATIVE_LINES:
            break
        cheapest = min(lines, key=lambda line: line["prix_unitaire"])
        new_qty = -rng.randint(1, 2)
        order = orders[cheapest["commande_id"]]
        delta = cheapest["prix_unitaire"] * (new_qty - cheapest["quantite"])
        if order["montant_total"] + delta <= 0:
            continue
        cheapest["quantite"] = new_qty
        order["montant_total"] = (order["montant_total"] + delta).quantize(Decimal("0.01"))
        for p in data.paiements:
            if p["commande_id"] == order["id"]:
                p["montant"] = order["montant_total"]
        done += 1


def _inject_duplicates(data: DemoData, today: date, rng: random.Random) -> None:
    """Anomalie : commandes dupliquées (copie exacte, nouvel identifiant)."""
    old = [c for c in data.commandes if (today - c["date_commande"]).days > 120 and c["statut"] == "livree"]
    next_order = max(c["id"] for c in data.commandes)
    next_line = max(line["id"] for line in data.lignes_commande)
    for original in rng.sample(old, DUPLICATE_ORDERS):
        next_order += 1
        data.commandes.append({**original, "id": next_order})
        for line in [li for li in data.lignes_commande if li["commande_id"] == original["id"]]:
            next_line += 1
            data.lignes_commande.append({**line, "id": next_line, "commande_id": next_order})


def _insert(cur: psycopg.Cursor[Any], table: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    cols = list(rows[0].keys())
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, cols)),
        sql.SQL(", ").join(sql.Placeholder() * len(cols)),
    )
    cur.executemany(query, [tuple(r[c] for c in cols) for r in rows])


TABLE_COMMENTS = {
    "categories": "Product categories",
    "clients": "Store customers",
    "produits": "Product catalog (current unit price in euros)",
    "commandes": "Customer orders (montant_total in euros incl. VAT)",
    "lignes_commande": "Products in each order",
    "paiements": "Payments received for orders",
}


def apply_table_comments(cur: psycopg.Cursor[Any]) -> None:
    """Descriptions (en anglais) des tables, affichées dans l'interface. Sans effet sur les données."""
    for table, comment in TABLE_COMMENTS.items():
        cur.execute(sql.SQL("COMMENT ON TABLE {} IS {}").format(sql.Identifier(table), sql.Literal(comment)))


def create_readonly_role(cur: psycopg.Cursor[Any], db_name: str, role: str, password: str,
                         timeout_ms: int) -> None:
    """Crée (ou met à jour) le rôle en lecture seule : GRANT SELECT uniquement."""
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    verb = "ALTER" if cur.fetchone() else "CREATE"
    cur.execute(sql.SQL(verb + " ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(
        sql.Identifier(role), sql.Literal(password)))
    ident = sql.Identifier(role)
    statements: list[sql.SQL | sql.Composed] = [
        sql.SQL("REVOKE ALL ON SCHEMA public FROM PUBLIC"),
        sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(ident),
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db_name), ident),
        sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(ident),
        sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(ident),
        sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(ident),
        sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {}").format(ident),
        sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(ident),
        sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(ident, sql.Literal(timeout_ms)),
    ]
    for statement in statements:
        cur.execute(statement)


def create_writer_role(cur: psycopg.Cursor[Any], db_name: str, role: str, password: str,
                       readonly_role: str, timeout_ms: int) -> None:
    """Crée (ou met à jour) le rôle d'écriture : lecture, INSERT/UPDATE/DELETE/TRUNCATE, création de tables.

    Ce rôle n'est pas superutilisateur : pas d'accès aux fichiers du serveur ni aux autres bases.
    """
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    verb = "ALTER" if cur.fetchone() else "CREATE"
    cur.execute(sql.SQL(verb + " ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}").format(
        sql.Identifier(role), sql.Literal(password)))
    ident, reader = sql.Identifier(role), sql.Identifier(readonly_role)
    statements: list[sql.SQL | sql.Composed] = [
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db_name), ident),
        sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(ident),
        sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES ON ALL TABLES IN SCHEMA public "
                "TO {}").format(ident),
        sql.SQL("GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {}").format(ident),
        sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, "
                "REFERENCES ON TABLES TO {}").format(ident),
        # Les tables créées par le rôle d'écriture restent lisibles par le rôle en lecture seule.
        sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT SELECT ON TABLES TO {}").format(
            ident, reader),
        sql.SQL("ALTER ROLE {} SET statement_timeout = {}").format(ident, sql.Literal(timeout_ms)),
    ]
    for statement in statements:
        cur.execute(statement)


def wait_for_db(dsn: str, attempts: int = 30) -> None:
    for i in range(attempts):
        try:
            with psycopg.connect(dsn, connect_timeout=3):
                return
        except psycopg.OperationalError:
            logger.info("Base indisponible, nouvel essai (%s/%s)…", i + 1, attempts)
            time.sleep(2)
    raise SystemExit("Impossible de joindre PostgreSQL.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="supprime puis recrée les tables de démo")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    settings = get_settings()
    dsn = settings.admin_database_url.replace("postgresql+psycopg://", "postgresql://")
    wait_for_db(dsn)

    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.commandes') IS NOT NULL")
        row = cur.fetchone()
        exists = bool(row and row[0])
        if exists and not args.reset:
            logger.info("Les tables de démonstration existent déjà : génération ignorée.")
        else:
            if exists:
                logger.info("Réinitialisation des tables de démonstration…")
                for table in TABLES:
                    cur.execute(sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(sql.Identifier(table)))
            cur.execute(DDL)
            data = generate()
            for table in reversed(TABLES):
                _insert(cur, table, getattr(data, table))
            logger.info(
                "Données générées : %s clients, %s produits, %s commandes, %s lignes, %s paiements.",
                len(data.clients), len(data.produits), len(data.commandes),
                len(data.lignes_commande), len(data.paiements),
            )
        apply_table_comments(cur)
        create_readonly_role(cur, settings.postgres_db, settings.readonly_user,
                             settings.readonly_password, settings.sql_statement_timeout_ms)
        if settings.writer_password:
            create_writer_role(cur, settings.postgres_db, settings.writer_user, settings.writer_password,
                               settings.readonly_user, settings.sql_statement_timeout_ms)
            logger.info("Rôle d'écriture '%s' prêt.", settings.writer_user)
        conn.commit()
    logger.info("Rôle en lecture seule '%s' prêt.", settings.readonly_user)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
