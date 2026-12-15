# DataMind

**Chat with your PostgreSQL database in plain English — no SQL required.**

DataMind turns a natural-language question into a SQL query, runs it, checks the data for problems, and answers with a short explanation, an interactive chart and a table. A built-in table editor lets you add, edit and delete rows from the browser.

> 🇫🇷 Version française : [README.fr.md](README.fr.md)

| Chat with a chart | Single-value answer |
|---|---|
| ![Top customers bar chart](docs/screenshots/bar-chart.png) | ![Single value answer](docs/screenshots/single-value.png) |

![Chat conversation](docs/screenshots/chat.png)

---

## Features

- **Natural-language questions** (English, French also understood) → SQL → answer, chart and table.
- **Multi-agent pipeline** orchestrated by [LangGraph](https://langchain-ai.github.io/langgraph/).
- **Local AI by default** via [Ollama](https://ollama.com) — free, no API key, your data stays on your machine. Claude (Anthropic API) is supported as an alternative.
- **Data-quality checks** before answering: negative values, duplicates, missing months, outliers, empty results. For important issues the agent **pauses and asks you** (A / B / C), then resumes and remembers your choice for the conversation.
- **Automatic charts**: line, bar, pie, single-value indicator or table, chosen from the shape of the result (Plotly).
- **Table editor**: browse, search, add, edit and delete rows graphically, with type-aware forms and foreign-key protection.
- **Extras**: collapsible "Show SQL" panel, CSV export, live progress steps (SSE), schema browser, history with a "Clear history" button, responsive layout.
- **Demo database**: e-commerce data with deliberate anomalies to try the checks.

## How it works

```
Question ─► Schema Agent ─► clarification check ──(ambiguous)──► pause: ask the user ─┐
                                   │                                                  │
                                   ▼                                                  │
                              SQL Agent ◄──(SQL error, max 3 tries)──┐ ◄──────────────┘
                                   ▼                                  │
                              Execution ──────────────────────────────┘
                                   ▼
                  Data-quality checks ──(blocking issue)──► pause: ask the user
                                   ▼
                  Analysis Agent ─► Visualization Agent ─► answer (text + chart + SQL)
```

| Agent | What it does | Technology |
|---|---|---|
| **Schema Agent** | Reads tables, columns, types and keys, plus a few sample values; cached. No AI. | SQLAlchemy `inspect` |
| **SQL Agent** | Translates the question into one SQL statement (structured JSON output). | Ollama / Claude, Pydantic |
| **Execution** | Runs the statement and returns a DataFrame; SQL errors go back to the SQL Agent. | SQLAlchemy, psycopg, Pandas |
| **Analysis Agent** | Computes key figures and runs quality checks with plain rules; the LLM only rephrases the computed facts. | Pandas, sqlglot |
| **Visualization Agent** | Picks the chart type with fixed rules, builds a Plotly JSON spec. No AI. | Plotly |

Other pieces: **FastAPI** + **Pydantic v2** (API), **Angular 21** + **plotly.js** (UI), **Docker Compose** (one-command start).

## Quick start (Docker)

Requirements: Docker Desktop (or Docker Engine + Compose v2) and [Ollama](https://ollama.com) with a model.

```bash
ollama pull qwen2.5:7b          # local model used by default

cp .env.example .env            # then replace the three "change_me_…" passwords
docker compose up --build
```

| Service | URL |
|---|---|
| Web app | http://localhost:8080 |
| API docs (Swagger) | http://localhost:8000/docs |

On first start the backend creates the demo schema, fake data and the PostgreSQL roles automatically. Host ports can be changed in `.env` (`FRONTEND_HOST_PORT`, `BACKEND_HOST_PORT`, `POSTGRES_HOST_PORT`).

### Choosing the AI

Set `LLM_PROVIDER` in `.env`:

| Value | Description |
|---|---|
| `ollama` (default) | Local model (`OLLAMA_MODEL`, default `qwen2.5:7b`). Free and private; expect ~15–45 s per question on a laptop GPU, and less accuracy than Claude on complex questions. From Docker, Ollama is reached on the host through `host.docker.internal`. |
| `anthropic` | Claude via the official SDK (`LLM_MODEL=claude-opus-5-5`). Requires `ANTHROPIC_API_KEY`. |
| `mock` | Offline heuristic generator for the demo questions and the tests. No AI needed. |

To add another provider, implement `LLMProvider` in `backend/app/services/llm.py` and register it in `get_llm()`.

## Things to try

- `Who are my top 10 customers?` → bar chart
- `How is revenue trending month by month this year?` → line chart (the empty month shows as a gap)
- `What are the sales by category?` → the agent asks how to measure "sales" (revenue / quantity / orders)
- `What is the total quantity sold per product?` → the agent finds 12 negative quantities and asks whether to exclude, include or inspect them
- `How many orders were placed last month?` → single-value indicator

## Table editor

Open a table in the **Database tables** panel and click **Browse & edit rows**. You get a paginated, searchable grid with **Add row**, edit (✎) and delete (🗑, with confirmation). Inputs adapt to the column type (number, date, yes/no, text); the primary key is assigned automatically; sensitive columns stay masked (`•••` keeps the stored value); deleting a row that other rows depend on is refused with a clear message.

## Security — please read

DataMind runs the SQL written by the AI **as is**: there is **no validation step**, and writes are enabled by default.

- `ALLOW_WRITES=true` (default): generated statements and the table editor use the `datamind_writer` role (read, insert, update, delete, create tables; **not** a superuser). A request such as "delete cancelled orders" really deletes data, and each statement is committed immediately.
- `ALLOW_WRITES=false`: everything runs with `datamind_readonly` (`SELECT` only, read-only transactions) and the editor becomes read-only.
- The AI is instructed to write only when you explicitly ask for a change, but a small local model can make mistakes. **Do not point DataMind at a database you cannot afford to modify.**
- Always on: statement timeout (15 s), row limit (1,000), sensitive columns (`SENSITIVE_COLUMNS`, default `email,telephone`) masked in results and the editor, only a preview of the data sent to the AI, database content treated as data rather than instructions (prompt-injection hardening), audit log of every executed statement, CORS restricted to `CORS_ORIGINS`, no secrets in the repository (`.env` is git-ignored).
- An optional SQL validator based on `sqlglot` exists in `backend/app/agents/validation_agent.py` (tested, currently not wired into the graph).

## API

| Method | Route | Description |
|---|---|---|
| POST | `/api/ask` | `{question, conversation_id}` → answer or clarification request |
| POST | `/api/clarify` | `{conversation_id, answer}` (letter, label or free text) → resumes |
| POST | `/api/ask/stream`, `/api/clarify/stream` | Same as above with Server-Sent Events progress |
| GET | `/api/schema` · POST `/api/schema/refresh` | Tables and columns · reload the schema cache |
| GET / DELETE | `/api/history/{conversation_id}` | Read / clear a conversation |
| GET / POST | `/api/tables/{table}/rows` | List (pagination, search) / insert rows |
| PUT / DELETE | `/api/tables/{table}/rows/{id}` | Update / delete a row |
| GET | `/api/health` | Service and database status |

## Local development

```bash
docker compose up -d db                              # database only

cd backend
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m scripts.seed_demo_data                     # add --reset to regenerate the demo data
uvicorn app.main:app --reload --port 8000

cd ../frontend                                       # another terminal
npm install
npm start                                            # http://localhost:4200, proxies /api to :8000 (API_URL to change)
```

### Tests and quality

```bash
cd backend
pytest --cov=app             # ~160 tests, ~94 % coverage; DB tests run when the demo PostgreSQL is reachable
ruff check app scripts tests
mypy app scripts

cd ../frontend
npx ng lint && npx ng build
```

## Project structure

```
├── backend/
│   ├── app/
│   │   ├── main.py, config.py
│   │   ├── api/routes.py              # REST + SSE routes
│   │   ├── agents/                    # schema, sql, analysis, viz (+ validation, formatting)
│   │   ├── graph/workflow.py          # LangGraph workflow
│   │   ├── db/connection.py           # read-only and writer engines
│   │   ├── models/                    # shared state, API schemas
│   │   ├── prompts/                   # LLM prompts (editable)
│   │   └── services/                  # llm.py (providers), table_editor.py
│   ├── scripts/seed_demo_data.py      # demo database and PostgreSQL roles
│   └── tests/
├── frontend/                          # Angular app (chat, charts, table editor)
├── docs/screenshots/
├── docker-compose.yml
├── .env.example
└── README.md
```

## Demo database

`clients` (350), `categories`, `produits` (50), `commandes` (~4,500 over 18 months), `lignes_commande` (~9,600), `paiements`. Table and column names are in French. Deliberate anomalies: 12 negative quantities, one month without any order, 6 duplicated orders, a few missing cities.

## Known limitations

- Conversations and LangGraph checkpoints are kept in memory and lost when the backend restarts (a PostgreSQL checkpointer could replace them).
- The local model is slower and less accurate than Claude, and may occasionally ignore an instruction.
- Mock mode only understands the demo questions.
