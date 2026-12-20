# QueryMind: AI-Powered Text-to-SQL Analytics Platform

Ask questions about your data in plain English and get a safe SQL query, an interactive table, a chart and a
plain-English explanation. Upload CSV/Excel files (or create tables by hand) and QueryMind turns them into
PostgreSQL tables, works out how they relate, and lets an LLM act as your data analyst.

![Dashboard](docs/screenshots/dashboard.png)

## Highlights

- **Schema-aware SQL generation.** The model sees the real tables, columns, types, primary keys, row counts and
  join paths, plus example values for safe categorical columns. Only the tables relevant to the question (and
  their join neighbours) are sent.
- **Automatic relationship discovery.** Uploaded CSVs have no foreign keys. QueryMind infers them from naming
  conventions (`orders.customer_id → customers.customer_id`) and **confirms them by checking that the values
  actually match**, so multi-table questions produce correct JOINs.
- **Self-correcting AI engine.** Generated SQL is validated and executed. Validation or database errors are fed back to
  the model, which repairs its query (configurable retries). Every attempt is visible in the UI.
- **Defence-in-depth SQL safety.** AST-level validation (sqlglot), a read-only database role, `READ ONLY`
  transactions, statement timeouts and row caps. Details are under [Security model](#security-model).
- **Full analytics workflow.** Dashboard, upload, manual table builder, database explorer, AI chat, SQL editor,
  query history, AI query explanations, Plotly charts with automatic chart recommendation, and CSV/Excel export.
- **Tested against real PostgreSQL.** 118 tests: validator, upload pipeline, database layer, AI engine
  (scripted LLM, provider fallback) and an end-to-end upload → join → history workflow. CI runs them on GitHub Actions.

## Architecture

```mermaid
flowchart LR
    U[User] --> UI[Streamlit UI<br/>app.py + app_pages/]
    UI --> UP[upload_service<br/>read · clean · infer types]
    UI --> GEN[sql_generator<br/>TextToSQLEngine]
    UI --> ED[SQL editor<br/>QueryRunner]
    UP --> DB[(PostgreSQL)]
    GEN --> SCH[schema_service<br/>snapshot · relationships · relevance]
    SCH --> DB
    GEN --> LLM[llm_service<br/>OpenAI Structured Outputs]
    GEN --> VAL[sql_validator<br/>sqlglot AST checks]
    ED --> VAL
    VAL --> EXE[database_service<br/>read-only role · READ ONLY tx · timeout]
    EXE --> DB
    GEN --> VIZ[visualization_service<br/>chart recommendation · Plotly]
```

**Question → answer pipeline**

1. **Schema snapshot:** tables, columns, types, PKs, row counts, relationships (declared + inferred + manual).
2. **Relevance:** tables are ranked by overlap with the question; directly related tables are added so the model can
   join through bridge tables.
3. **Prompt:** a compact schema description with `REFERENCES` annotations and join paths, plus the last few
   questions for follow-ups.
4. **Generation:** OpenAI Chat Completions with a strict JSON schema returns `sql`, `explanation`, `tables_used`,
   `assumptions`, `chart_type`, and `can_answer` for out-of-scope questions.
5. **Validation:** single statement, SELECT only, no write/DDL nodes anywhere in the tree, blocked functions, known
   tables/columns only, row limit enforced.
6. **Execution:** read-only role, `READ ONLY` transaction, `statement_timeout`, `search_path` pinned to the data
   schema.
7. **Repair loop:** validation or execution errors go back to the model, up to `MAX_REPAIR_ATTEMPTS` times.
8. **History:** question, generated and executed SQL, status, error, rows, duration and model are stored.

### Database design

Business data and application metadata live in **separate schemas**:

| Schema | Contents |
|---|---|
| `user_data` (`DATA_SCHEMA`) | Uploaded and manually created business tables |
| `app_meta` (`META_SCHEMA`) | `datasets`, `dataset_columns`, `table_relationships`, `query_history` |

The read-only role is granted `SELECT` on `user_data` only. It cannot see `app_meta` at all.

### Project structure

```
text-to-sql-platform/
├── app.py                      # entry point: page config + st.navigation
├── config.py                   # settings from env / st.secrets, DB URL normalisation
├── app_pages/                  # one script per page (Dashboard, Upload, Create table, Explorer,
│                               #   Ask AI, SQL editor, Query history, Settings)
├── services/
│   ├── database_service.py     # engines, read-only execution, introspection, metadata, history
│   ├── upload_service.py       # CSV/Excel parsing, cleaning, type inference, table creation
│   ├── schema_service.py       # schema snapshot, relationship inference, relevance, prompt rendering
│   ├── llm_service.py          # OpenAI wrapper (Structured Outputs, error mapping)
│   ├── sql_generator.py        # TextToSQLEngine (generate → validate → execute → repair) + QueryRunner
│   ├── sql_validator.py        # sqlglot-based safety and schema validation
│   ├── visualization_service.py# chart recommendation + Plotly figures
│   └── sample_data_service.py  # loads the demo datasets through the upload pipeline
├── models/database_models.py   # SQLAlchemy metadata tables
├── ui/components.py            # cached services, result/chart/explanation rendering
├── utils/                      # validators (identifiers, file types) and helpers
├── scripts/                    # init_db.py, generate_sample_data.py, local_postgres.py
├── sample_data/                # demo retail CSVs (6 related tables)
└── tests/                      # pytest suite (real PostgreSQL)
```

> Pages live in `app_pages/` rather than `pages/`: with `st.navigation`, a `pages/` folder conflicts with
> Streamlit's legacy auto-discovery.

## Technology stack

| Layer | Technology |
|---|---|
| Frontend | Streamlit 1.68 (multipage `st.navigation`, custom theme) |
| Backend | Python 3.11 |
| LLM | OpenAI API (Chat Completions + Structured Outputs), default `gpt-4o-mini`; also Groq / Ollama / other OpenAI-compatible APIs |
| Database | PostgreSQL 16 via SQLAlchemy 2 + pg8000 (pure-Python driver, no native build needed) |
| SQL parsing | sqlglot (PostgreSQL dialect) |
| Data / charts | Pandas, Plotly |
| Config | python-dotenv / Streamlit secrets |
| Testing / CI | pytest, GitHub Actions with a PostgreSQL service container |

## Installation

```bash
git clone https://github.com/<your-username>/text-to-sql-platform.git
cd text-to-sql-platform
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env               # then edit .env
```

### PostgreSQL setup (pick one)

**A. Docker**
```bash
docker compose up -d db
# DATABASE_URL=postgresql://postgres:postgres@localhost:5432/text2sql
```

**B. No install (pgserver)**: starts a real PostgreSQL from a pip package and prints the URL:
```bash
python scripts/local_postgres.py
```

**C. Existing / hosted PostgreSQL** (local install, Neon, Supabase, RDS …): create a database and use its URL.
`?sslmode=require` is supported.

### Initialise the database

```bash
# schemas + metadata tables, a read-only role for query execution, and the demo data
python scripts/generate_sample_data.py
python scripts/init_db.py --readonly-user t2s_reader --readonly-password "<strong password>" --load-sample-data
```

`init_db.py` prints a `READONLY_DATABASE_URL`. Put it in `.env`. The app also creates the schemas automatically
on first start, and the demo data can be loaded from the Dashboard or Settings page.

### Environment variables

| Variable | Required | Description |
|---|---|---|
| `DATABASE_URL` | yes | Admin/owner connection (creates tables, stores metadata) |
| `READONLY_DATABASE_URL` | recommended | Read-only role used for every AI/editor query |
| `OPENAI_API_KEY` | for AI features | OpenAI API key |
| `OPENAI_MODEL` | no | Default `gpt-4o-mini` |
| `OPENAI_BASE_URL` | no | Use any OpenAI-compatible provider instead of OpenAI (see below) |
| `DATA_SCHEMA` / `META_SCHEMA` | no | Defaults `user_data` / `app_meta` |
| `QUERY_TIMEOUT_SECONDS` | no | Statement timeout (default 15) |
| `MAX_RESULT_ROWS` | no | Row cap per query (default 1000) |
| `MAX_UPLOAD_MB` | no | Upload size limit (default 50) |
| `SHARE_SAMPLE_VALUES` | no | Share distinct values of non-sensitive categorical columns with the LLM (default true) |
| `MAX_REPAIR_ATTEMPTS` | no | AI self-correction retries (default 2) |

### Free LLM options

The app talks to any OpenAI-compatible API. Models without strict JSON-schema support automatically fall back to
JSON mode, and the reply is checked against the schema.

| Provider | Cost | Settings |
|---|---|---|
| OpenAI | paid | `OPENAI_API_KEY=sk-...` |
| [Groq](https://console.groq.com/keys) | free tier | `OPENAI_BASE_URL=https://api.groq.com/openai/v1`, `OPENAI_API_KEY=gsk_...`, `OPENAI_MODEL=<a Groq model>` |
| [Ollama](https://ollama.com) (runs on your PC) | free, local only | `OPENAI_BASE_URL=http://localhost:11434/v1`, `OPENAI_API_KEY=ollama`, `OPENAI_MODEL=<pulled model>` |

On Streamlit Community Cloud, put the same keys in **App settings → Secrets** (see
`.streamlit/secrets.toml.example`).

## Running

```bash
streamlit run app.py          # http://localhost:8501
python -m pytest              # test suite (uses TEST_DATABASE_URL or starts pgserver)
docker compose up --build     # app + PostgreSQL in containers
```

## Deployment (Streamlit Community Cloud + Neon)

1. Create a free PostgreSQL database on [Neon](https://neon.tech) and copy its connection string.
2. From your machine, with `DATABASE_URL` set to the Neon URL, run
   `python scripts/init_db.py --readonly-user t2s_reader --readonly-password "<strong password>" --load-sample-data`.
3. Push this repository to GitHub.
4. On [share.streamlit.io](https://share.streamlit.io): **Create app**, then pick the repo, branch `main`, main file `app.py`,
   and Python 3.11 under *Advanced settings*.
5. Add the secrets: `DATABASE_URL`, `READONLY_DATABASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`.

The included `Dockerfile` also runs on Render, Railway, Fly.io or any container host.

## Screenshots

| Dashboard | Database explorer |
|---|---|
| ![Dashboard](docs/screenshots/dashboard.png) | ![Database explorer](docs/screenshots/explorer.png) |

| SQL editor: 3-table join with recommended line chart | Upload dataset |
|---|---|
| ![SQL editor](docs/screenshots/sql_editor_results.png) | ![Upload](docs/screenshots/upload.png) |

## Example questions (demo dataset)

The demo is a small retail company: `customers`, `orders`, `order_items`, `products`, `employees`, `departments`.

- Show total sales by region
- What are the top 10 customers by revenue?
- Calculate average employee salary by department
- Show monthly revenue trends
- Which products have the highest sales?
- Join customers and orders tables and show customer-wise spending
- Which sales rep generated the most revenue in 2025? *(orders → employees → order_items)*
- What share of revenue comes from each product category? *(pie chart)*
- Now only for the North region *(follow-up question)*

## Security model

| Layer | Protection |
|---|---|
| Validator | sqlglot AST: exactly one statement; must be a query; rejects INSERT/UPDATE/DELETE/MERGE/DDL/COPY/SET/GRANT anywhere in the tree (including data-modifying CTEs), `SELECT … INTO`, `FOR UPDATE`; blocks `pg_sleep`, `pg_read_file`, `dblink`, `set_config`, `lo_*` and any `pg_*` function; rejects system catalogs, other schemas and unknown tables/columns |
| Row limit | `LIMIT max_rows+1` enforced on the outermost query (truncation is reported) |
| Database role | `READONLY_DATABASE_URL` role: `SELECT` on the data schema only, no access to metadata, `default_transaction_read_only=on` |
| Transaction | Every query runs in `SET TRANSACTION READ ONLY` with `SET LOCAL statement_timeout` and a pinned `search_path` |
| Injection | Table/column names from uploads are sanitised identifiers and always quoted; all app values use bound parameters |
| Privacy | Only schema metadata goes to the LLM. Example values are shared only for low-cardinality text columns whose names don't look sensitive (names, emails, phones, addresses, salary …), and can be turned off |
| Secrets | Credentials come from env vars / Streamlit secrets; URLs and keys are masked in the UI |

## Features and limitations

**Features:** CSV/XLSX/XLS upload (encoding and delimiter detection, sheet selection), header cleaning
(missing/duplicate/unsafe names), type inference (INTEGER, BIGINT, NUMERIC, DOUBLE PRECISION, BOOLEAN, DATE,
TIMESTAMP, TEXT) with per-column overrides, primary keys, replace/append, manual table builder, relationship
manager, schema-aware text-to-SQL with self-correction and follow-ups, SQL editor (validate, format, run, explain),
automatic chart recommendation (KPI, bar, line, pie, scatter), CSV/Excel export, query history with re-run.

**Limitations**
- Relationship inference relies on `*_id`-style naming; other join keys can be added manually in the explorer.
- Session settings (model, limits) apply per browser session; defaults come from environment variables.
- No user accounts. Every visitor shares one database, so add authentication before exposing write features publicly.
- Large uploads are inserted in batches through the app; multi-GB files are better loaded with `COPY`.
- LLM output can still be semantically wrong while being valid SQL: always check the SQL and the explanation.

