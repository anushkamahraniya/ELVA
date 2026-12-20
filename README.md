# ELVA: AI-Powered Text-to-SQL Analytics

Ask questions about your data in plain English. ELVA writes safe SQL, runs it on PostgreSQL and shows the
answer as a table, a chart and a plain-English explanation.



## Features

- **Schema-aware AI:** reads your real tables and relationships, so multi-table questions get correct JOINs.
- **Safe by design:** SELECT-only validation, a read-only database role, timeouts and row limits.
- **Self-correcting:** failed queries are sent back to the AI to fix automatically.
- **Bring your data:** upload CSV/Excel files; column types and table relationships are detected for you.
- **Analytics workflow:** charts, SQL editor, query history, explanations and CSV/Excel export.

## Accuracy

On a 30-question benchmark over the demo data (`python scripts/evaluate.py`), with Qwen2.5-Coder 7B:
**93% execution accuracy** with self-correction (87% without), median 2.6 s per answer.

## Tech stack

Streamlit · Python · PostgreSQL · SQLAlchemy · OpenAI-compatible LLMs · sqlglot · Pandas · Plotly · pytest

## Run locally

```bash
pip install -r requirements-dev.txt
cp .env.example .env    # add DATABASE_URL and your AI key
python scripts/init_db.py --readonly-user t2s_reader --readonly-password "<password>" --load-sample-data
streamlit run app.py
```
