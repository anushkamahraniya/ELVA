# QueryMind: AI-Powered Text-to-SQL Analytics Platform

Ask questions about your data in plain English and get a safe SQL query, a table, a chart and an explanation.
Upload CSV/Excel files, QueryMind loads them into PostgreSQL, detects how the tables relate, and an LLM writes
the SQL.

![Dashboard](docs/screenshots/dashboard.png)

## Features

- **Schema-aware SQL generation:** the model sees the real tables, columns, keys and join paths of your data.
- **Automatic relationship detection:** `*_id` columns are matched to other tables and confirmed by checking the
  values, so multi-table questions get correct JOINs.
- **Self-correction:** invalid SQL or database errors are sent back to the model to fix (up to 2 retries).
- **Safe execution:** SELECT-only validation (sqlglot), a read-only database role, read-only transactions,
  timeouts and row limits.
- **Full workflow:** dashboard, upload, table builder, database explorer, AI chat, SQL editor, query history,
  AI explanations, Plotly charts, CSV/Excel export.
- **Tested:** 118 pytest tests against a real PostgreSQL database, run in GitHub Actions.

## Tech stack

Streamlit · Python 3.11 · OpenAI API (or any OpenAI-compatible API such as Groq or Ollama) · PostgreSQL ·
SQLAlchemy · sqlglot · Pandas · Plotly

## How it works

```mermaid
flowchart LR
    Q[Question] --> S[Schema + relationships]
    S --> L[LLM writes SQL]
    L --> V[Validator]
    V -->|error| L
    V --> E[Read-only execution]
    E -->|error| L
    E --> R[Table, chart, explanation]
```

Business tables live in the `user_data` schema; app metadata (datasets, relationships, query history) lives in
`app_meta`, which the read-only role cannot access.

## Run locally

```bash
python -m venv .venv
.venv\Scripts\activate             # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env               # fill in DATABASE_URL and the AI key

python scripts/local_postgres.py   # optional: starts a local PostgreSQL and prints its URL
python scripts/init_db.py --readonly-user t2s_reader --readonly-password "<password>" --load-sample-data
streamlit run app.py
```

Run the tests with `python -m pytest`.

### Environment variables

| Variable | Description |
|---|---|
| `DATABASE_URL` | Owner connection (creates tables, stores metadata) |
| `READONLY_DATABASE_URL` | Read-only role used to run every query |
| `OPENAI_API_KEY` | API key for the LLM provider |
| `OPENAI_BASE_URL` | Optional: Groq (`https://api.groq.com/openai/v1`) or Ollama (`http://localhost:11434/v1`) |
| `OPENAI_MODEL` | Model name (default `gpt-4o-mini`) |

## Deploy (Streamlit Community Cloud + Neon)

1. Create a free PostgreSQL database on [Neon](https://neon.tech).
2. Run `init_db.py` (above) with `DATABASE_URL` set to the Neon URL.
3. On [share.streamlit.io](https://share.streamlit.io), create an app from this repo with `app.py` and Python 3.11.
4. Add the environment variables in **App settings → Secrets** (see `.streamlit/secrets.toml.example`).

## Example questions

The demo data is a small retail company (customers, orders, order_items, products, employees, departments).

- Show total sales by region
- What are the top 10 customers by revenue?
- Calculate average employee salary by department
- Show monthly revenue trends
- Which sales rep generated the most revenue in 2025?

## Screenshots

| Database explorer | SQL editor with chart |
|---|---|
| ![Explorer](docs/screenshots/explorer.png) | ![SQL editor](docs/screenshots/sql_editor_results.png) |
