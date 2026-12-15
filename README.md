# DataMind AI

Posez vos questions à votre base PostgreSQL **en anglais** (le français est aussi compris), sans écrire de SQL. L'interface et les réponses sont en anglais.
DataMind AI comprend la question, lit le schéma, génère une requête SQL, l'exécute directement (sans étape de validation, écriture autorisée), contrôle la qualité des données, puis répond avec une explication simple, un graphique interactif et un tableau exportable.

![Flux](https://img.shields.io/badge/LangGraph-multi--agents-4f46e5) ![Python](https://img.shields.io/badge/Python-3.11%2B-blue) ![Angular](https://img.shields.io/badge/Angular-21-red)

---

## Démarrage rapide (Docker)

Prérequis : Docker Desktop (ou Docker Engine + Compose v2).

```bash
cp .env.example .env        # puis remplacez les deux mots de passe "change_me_…"
docker compose up --build
```

| Service | URL |
|---|---|
| Interface (Angular + nginx) | http://localhost:8080 |
| API (FastAPI, doc interactive) | http://localhost:8000/docs |
| PostgreSQL | localhost:5432 |

Au premier démarrage, le backend crée automatiquement le schéma de démonstration, les données fictives et le rôle `datamind_readonly`. Les ports se changent dans `.env` (`FRONTEND_HOST_PORT`, `BACKEND_HOST_PORT`, `POSTGRES_HOST_PORT`).

### Choisir le moteur d'IA

| `LLM_PROVIDER` | Usage |
|---|---|
| `ollama` (défaut) | LLM **local et gratuit** via [Ollama](https://ollama.com), sans clé API, les données restent sur la machine. Installez Ollama puis `ollama pull qwen2.5:7b` (`OLLAMA_MODEL` pour changer de modèle). En Docker, le backend joint Ollama sur l'hôte via `host.docker.internal`. Compter ~15–45 s par question selon la carte graphique ; moins précis que Claude sur les questions complexes. |
| `mock` | Générateur heuristique hors-ligne : fonctionne sans IA, couvre les questions de démonstration et les tests. |
| `anthropic` | Claude via le SDK officiel (`LLM_MODEL=claude-opus-5-5` par défaut, sorties structurées). Renseignez `ANTHROPIC_API_KEY` dans `.env`. En local hors Docker, `ant auth login` suffit. |

Pour ajouter un autre fournisseur : implémenter `LLMProvider` dans `backend/app/services/llm.py` et l'enregistrer dans `get_llm()`.

---

## Questions de démonstration

1. « Quels sont les produits les plus vendus pendant les trois derniers mois ? » → barres + explication
2. « Comment évolue le chiffre d'affaires mois par mois cette année ? » → courbe (le mois sans données est signalé et apparaît comme un trou)
3. « Quelle est la répartition des ventes par catégorie ? » → l'agent demande d'abord si « ventes » = chiffre d'affaires, quantités ou commandes, puis barres
4. « Qui sont mes 10 meilleurs clients ? » → barres + tableau
5. « Quelle est la quantité totale vendue par produit l'année dernière ? » → l'agent détecte 12 quantités négatives et demande : (A) les exclure, (B) les inclure, (C) les voir en détail

Les choix de clarification sont mémorisés pour la conversation (bouton « Nouvelle conversation » pour repartir de zéro).

---

## Architecture

```
Question ─► Schema Agent ─► contrôle d'ambiguïté ──(ambiguë)──► pause : question à l'utilisateur
                                   │                                     │ réponse
                                   ▼                                     ▼
                              SQL Agent ◄──(erreur SQL, 3 essais max)──────────┐
                                   ▼                                           │
                    Exécution (rôle datamind_writer, timeout) ─────────────────┘
                                   ▼
                   Contrôles qualité ──(anomalie bloquante)──► pause : question à l'utilisateur
                                   ▼
                  Analysis Agent ─► Visualization Agent ─► réponse (texte + graphique + SQL)
```

- **Orchestration** : LangGraph (`backend/app/graph/workflow.py`), état typé (`models/state.py`), arêtes conditionnelles, `interrupt()` + checkpointer pour la pause/reprise.
- **Schema Agent** : introspection SQLAlchemy (tables, types, PK/FK, exemples de valeurs), cache rafraîchissable, sélection des tables pertinentes si la base est grande.
- **SQL Agent** : sortie structurée `{sql, explication_courte}`, prompts dans `backend/app/prompts/`.
- **Validation Agent** : retiré du graphe à la demande — le SQL généré est exécuté tel quel. Le module `agents/validation_agent.py` (sqlglot) reste disponible et testé si on veut le rebrancher.
- **Analysis Agent** : faits chiffrés calculés en Pandas (le LLM ne fait que les reformuler), contrôles de qualité, détection d'ambiguïtés.
- **Visualization Agent** : barres, courbe, camembert (≤ 6 parts), indicateur, tableau ou « pas de graphique » ; spécification Plotly JSON avec libellés français.

### Détection d'incohérences

| Contrôle | Comportement |
|---|---|
| Valeurs négatives (quantité, prix, montant) dans le périmètre de la requête | **Pause** + choix A/B/C |
| Ambiguïté (« ventes » sans mesure, plusieurs dates possibles) | **Pause** + choix |
| Doublons suspects dans les tables interrogées | Avertissement (une fois par conversation) |
| Trous dans une série mensuelle | Avertissement + trou visible sur la courbe |
| Valeurs aberrantes (IQR × 3), NULL > 30 %, résultat vide ou tronqué | Avertissement |

### Sécurité

1. Exécution des requêtes générées avec le rôle `datamind_writer` (`ALLOW_WRITES=true`, défaut) : lecture, `INSERT/UPDATE/DELETE/TRUNCATE`, création de tables — **pas superutilisateur** (pas d'accès aux fichiers du serveur ni suppression des tables existantes, qui appartiennent à l'administrateur). Avec `ALLOW_WRITES=false`, l'exécution repasse sur le rôle `datamind_readonly` (`GRANT SELECT` uniquement).
2. Les requêtes de contrôle (qualité des données, schéma) restent en lecture seule (`datamind_readonly`, transaction `READ ONLY`) ; `statement_timeout` de 15 s pour tous les rôles.
3. Limite de lignes (`SQL_MAX_ROWS`) et aperçu limité envoyé au LLM (`LLM_PREVIEW_ROWS`).
4. Aucun secret dans le dépôt : `.env` (ignoré par git) + `.env.example`.
5. Anti-injection de prompt : données de la base délimitées, nettoyées et explicitement traitées comme des données.
6. Journal d'audit (`datamind.audit`) : chaque requête générée, son statut de validation et sa durée.
7. CORS restreint (`CORS_ORIGINS`) ; en Docker l'interface appelle l'API en même origine via nginx.
8. Colonnes sensibles (`SENSITIVE_COLUMNS`, ex. `email,telephone`) : masquées dans le schéma et dans les résultats.

> ⚠️ Sans Validation Agent et avec `ALLOW_WRITES=true`, toute instruction générée est exécutée et **validée immédiatement (COMMIT)** : une demande de modification ou de suppression agit réellement sur les données. Le prompt du SQL Agent lui demande de n'écrire que sur demande explicite. Le mode `mock` ne génère que des lectures.

---

## API

| Méthode | Route | Description |
|---|---|---|
| POST | `/api/ask` | `{question, conversation_id}` → réponse ou demande de clarification |
| POST | `/api/clarify` | `{conversation_id, answer}` (lettre, libellé ou texte libre) → reprise |
| POST | `/api/ask/stream`, `/api/clarify/stream` | Variante SSE : étapes de progression puis résultat |
| GET | `/api/schema` | Tables et colonnes |
| POST | `/api/schema/refresh` | Recharge le cache du schéma |
| GET | `/api/history/{conversation_id}` | Historique de la conversation |
| GET | `/api/health` | État du service et de la base |
| GET | `/api/tables/{table}/rows` | Lignes d'une table (pagination `limit`/`offset`, `search`) |
| POST | `/api/tables/{table}/rows` | Ajoute une ligne `{values: {...}}` |
| PUT | `/api/tables/{table}/rows/{id}` | Modifie une ligne |
| DELETE | `/api/tables/{table}/rows/{id}` | Supprime une ligne |

### Éditeur de tables

Dans le panneau « Database tables », ouvrez une table puis **✎ Browse & edit rows** : tableau paginé avec recherche, boutons **Add row**, **✎** (modifier) et **🗑** (supprimer, avec confirmation). Les champs s'adaptent au type de colonne (nombre, date, oui/non, texte) ; l'identifiant est attribué automatiquement ; les colonnes sensibles restent masquées (laisser `•••` pour ne pas les changer). Une suppression refusée par une clé étrangère (ex. catégorie utilisée par des produits) affiche un message clair. Les écritures utilisent le rôle `datamind_writer` et sont désactivées si `ALLOW_WRITES=false`.

---

## Développement local (sans Docker pour le code)

```bash
# Base de données seule
docker compose up -d db

# Backend
cd backend
python -m venv .venv && .venv/Scripts/activate      # Windows (Linux/macOS : source .venv/bin/activate)
pip install -r requirements-dev.txt
python -m scripts.seed_demo_data                    # --reset pour régénérer les données
uvicorn app.main:app --reload --port 8000

# Frontend (autre terminal)
cd frontend
npm install
npm start                                           # http://localhost:4200, proxy /api → :8000 (API_URL pour changer)
```

### Qualité et tests

```bash
cd backend
pytest --cov=app            # 128 tests ; ceux marqués « base » s'exécutent si PostgreSQL de démo est joignable
ruff check app scripts tests
mypy app scripts

cd ../frontend
npx ng lint
npx ng build
```

Les tests couvrent : les requêtes dangereuses imposées par le cahier des charges (et une vingtaine d'autres), l'impossibilité d'écrire avec le rôle en lecture seule même sans validation, le timeout, les agents, le graphe (retries, pauses, reprises, mémorisation), l'API (format, SSE, CORS, erreurs sans trace technique) et les questions de démonstration de bout en bout sur la vraie base. Couverture backend : environ 95 %.

---

## Structure

```
├── backend/
│   ├── app/
│   │   ├── main.py, config.py
│   │   ├── api/routes.py
│   │   ├── agents/        schema, sql, validation, analysis, viz (+ formatting)
│   │   ├── graph/workflow.py
│   │   ├── db/connection.py
│   │   ├── models/        state.py, schemas.py
│   │   ├── prompts/       prompts des LLM (modifiables)
│   │   └── services/llm.py
│   ├── scripts/seed_demo_data.py
│   └── tests/
├── frontend/              application Angular (chat, Plotly, clarification, schéma, historique, CSV)
├── docker-compose.yml
├── .env.example
└── README.md
```

## Base de démonstration

`clients` (350), `categories` (8), `produits` (50), `commandes` (~4 500 sur 18 mois), `lignes_commande` (~9 500), `paiements`. Anomalies volontaires : 12 quantités négatives (il y a 13 à 15 mois), un mois sans aucune commande (il y a 7 mois), 6 commandes dupliquées, quelques villes manquantes.

## Limites connues (MVP)

- Conversations et checkpoints LangGraph en mémoire : ils sont perdus au redémarrage du backend (un checkpointer PostgreSQL peut les remplacer).
- Le mode `mock` ne comprend que les formulations courantes du schéma de démonstration ; utilisez `anthropic` pour des questions libres.
