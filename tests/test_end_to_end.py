"""End-to-end workflow: upload related CSVs -> detect relationships -> ask -> join -> history.

The LLM is replaced by a deterministic stand-in that writes the SQL a model
would, using only the schema it is shown; everything else (upload pipeline,
PostgreSQL, validation, execution, history) is the real implementation.
An optional live test calls the real OpenAI API when RUN_LIVE_LLM_TESTS=1.
"""

import os
import re

import pandas as pd
import pytest

from config import load_settings
from services.llm_service import OpenAILLM
from services.schema_service import SchemaService
from services.sql_generator import TextToSQLEngine
from services.upload_service import clean_dataframe, create_table, infer_column_specs, read_file, suggest_primary_key
from services.visualization_service import recommend_chart
from tests.conftest import sql_reply

CUSTOMERS = b"""Customer ID,Customer Name,Region
1,Asha,North
2,Ben,South
3,Chen,North
"""
ORDERS = b"""Order ID,Customer ID,Order Date,Amount
10,1,2024-01-03,100.00
11,1,2024-02-04,50.50
12,2,2024-02-05,75.25
13,3,2024-03-01,20.00
"""


def upload(db, filename: str, content: bytes) -> None:
    df, originals, _ = clean_dataframe(read_file(content, filename))
    specs = infer_column_specs(df, originals)
    name = filename.split(".")[0]
    create_table(db, name, df, specs, primary_key=suggest_primary_key(df, specs, name), original_filename=filename)


def schema_aware_llm(system: str, user: str) -> dict:
    """Writes a join only if the prompt shows the relationship - like a model would need to."""
    match = re.search(r"orders\.customer_id -> customers\.customer_id", user)
    assert match, "relationship missing from prompt"
    sql = ("SELECT c.customer_name, COUNT(o.order_id) AS orders, SUM(o.amount) AS total_spent "
           "FROM customers c JOIN orders o ON o.customer_id = c.customer_id "
           "GROUP BY c.customer_name ORDER BY total_spent DESC")
    return sql_reply(sql, chart_type="bar", tables=["customers", "orders"])


def test_upload_join_and_history_workflow(db, settings, fake_llm_factory):
    upload(db, "customers.csv", CUSTOMERS)
    upload(db, "orders.csv", ORDERS)

    relationships = SchemaService(db).detect_relationships()
    assert [r.describe() for r in relationships] == ["orders.customer_id -> customers.customer_id"]

    engine = TextToSQLEngine(db, fake_llm_factory(schema_aware_llm), settings)
    result = engine.ask("Join customers and orders tables and show customer-wise spending")

    assert result.status == "success"
    df = result.result.dataframe
    expected = pd.DataFrame({"customer_name": ["Asha", "Ben", "Chen"], "orders": [2, 1, 1],
                             "total_spent": [150.5, 75.25, 20.0]})
    pd.testing.assert_frame_equal(df.reset_index(drop=True), expected, check_dtype=False)
    assert recommend_chart(df, result.chart_type).recommended == "bar"

    history = db.get_query_history()
    assert history.iloc[0]["status"] == "success"
    assert "JOIN orders" in history.iloc[0]["executed_sql"]


@pytest.mark.skipif(os.getenv("RUN_LIVE_LLM_TESTS") != "1" or not os.getenv("OPENAI_API_KEY"),
                    reason="Set RUN_LIVE_LLM_TESTS=1 and OPENAI_API_KEY to call the real OpenAI API.")
def test_live_openai_generates_join(sample_db, settings):
    live = load_settings()
    engine = TextToSQLEngine(sample_db, OpenAILLM(live.openai_api_key, live.openai_model, base_url=live.openai_base_url), settings)
    result = engine.ask("What are the top 5 customers by revenue?")
    assert result.status == "success", result.error
    assert len(result.result.dataframe) == 5
    assert "join" in result.executed_sql.lower()
