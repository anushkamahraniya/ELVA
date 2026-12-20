"""Text-to-SQL engine tests with a scripted LLM against the real database."""

import pytest

from services.llm_service import LLMError, LLMNotConfiguredError, OpenAILLM
from services.schema_service import SchemaService
from services.sql_generator import GENERATION_SCHEMA, TextToSQLEngine
from tests.conftest import sql_reply

REGION_SALES_SQL = (
    "SELECT c.region, ROUND(SUM(oi.quantity * oi.unit_price * (1 - oi.discount))::numeric, 2) AS total_sales "
    "FROM orders o JOIN customers c ON c.customer_id = o.customer_id "
    "JOIN order_items oi ON oi.order_id = o.order_id GROUP BY c.region ORDER BY total_sales DESC"
)


def make_engine(db, settings, llm, **kwargs):
    return TextToSQLEngine(db, llm, settings, **kwargs)


def test_prompt_contains_schema_relationships_and_safe_samples(sample_db, settings, fake_llm_factory):
    llm = fake_llm_factory([sql_reply(REGION_SALES_SQL, chart_type="bar", tables=["orders", "customers"])])
    engine = make_engine(sample_db, settings, llm, share_sample_values=True)
    result = engine.ask("Show total sales by region")
    assert result.status == "success"

    prompt = llm.calls[0]["user"]
    assert "TABLE customers" in prompt and "TABLE order_items" in prompt
    assert "orders.customer_id -> customers.customer_id" in prompt
    assert "'North'" in prompt  # categorical hint for filters
    assert "@example.com" not in prompt  # e-mail values are never shared
    assert "QUESTION: Show total sales by region" in prompt


def test_successful_multi_table_join(sample_db, settings, fake_llm_factory):
    llm = fake_llm_factory([sql_reply(REGION_SALES_SQL, chart_type="bar")])
    result = make_engine(sample_db, settings, llm).ask("Show total sales by region")
    df = result.result.dataframe
    assert result.status == "success" and len(result.attempts) == 1
    assert set(df["region"]) == {"North", "South", "East", "West"}
    assert df["total_sales"].is_monotonic_decreasing
    assert result.executed_sql.endswith("LIMIT 1001")
    history = sample_db.get_query_history()
    assert history.iloc[0]["status"] == "success" and history.iloc[0]["question"] == "Show total sales by region"


def test_self_corrects_after_validation_error(sample_db, settings, fake_llm_factory):
    llm = fake_llm_factory([
        sql_reply("SELECT c.region, SUM(o.amount) FROM orders o JOIN customers c ON c.customer_id = o.customer_id GROUP BY 1"),
        sql_reply(REGION_SALES_SQL),
    ])
    result = make_engine(sample_db, settings, llm).ask("Show total sales by region")
    assert result.status == "success"
    assert [a.stage for a in result.attempts] == ["validation", "success"]
    repair_prompt = llm.calls[1]["user"]
    assert "Your previous SQL failed" in repair_prompt and "amount" in repair_prompt
    assert "does not exist in table 'orders'" in repair_prompt


def test_self_corrects_after_execution_error(sample_db, settings, fake_llm_factory):
    llm = fake_llm_factory([
        sql_reply("SELECT region, COUNT(*) / 0 AS ratio FROM customers GROUP BY region"),
        sql_reply("SELECT region, COUNT(*) AS customers FROM customers GROUP BY region"),
    ])
    result = make_engine(sample_db, settings, llm).ask("Customers per region")
    assert result.status == "success"
    assert result.attempts[0].stage == "execution" and "division by zero" in result.attempts[0].error


def test_gives_up_after_max_repairs_and_records_rejection(sample_db, settings, fake_llm_factory):
    llm = fake_llm_factory([sql_reply("DELETE FROM orders")])
    result = make_engine(sample_db, settings, llm, max_repair_attempts=2).ask("Remove all orders")
    assert result.status == "rejected" and len(result.attempts) == 3
    assert len(llm.calls) == 3
    assert sample_db.get_query_history().iloc[0]["status"] == "rejected"
    assert next(t.row_count for t in sample_db.list_tables() if t.name == "orders") == 2500


def test_unanswerable_question(sample_db, settings, fake_llm_factory):
    llm = fake_llm_factory([sql_reply("", can_answer=False, explanation="There is no weather data.")])
    result = make_engine(sample_db, settings, llm).ask("What's the weather tomorrow?")
    assert result.status == "unanswerable" and "weather" in result.error


def test_llm_errors_are_reported(sample_db, settings, fake_llm_factory):
    llm = fake_llm_factory([LLMError("OpenAI rate limit or quota exceeded.")])
    result = make_engine(sample_db, settings, llm).ask("Show total sales by region")
    assert result.status == "error" and "rate limit" in result.error


def test_empty_database_and_empty_question(db, settings, fake_llm_factory):
    engine = make_engine(db, settings, fake_llm_factory([]))
    assert "Please enter a question" in engine.ask("  ").error
    assert "no tables" in engine.ask("anything").error


def test_follow_up_questions_include_history(sample_db, settings, fake_llm_factory):
    llm = fake_llm_factory([sql_reply("SELECT region, COUNT(*) AS n FROM customers WHERE region = 'North' GROUP BY region")])
    make_engine(sample_db, settings, llm).ask(
        "Only the north", history=[{"question": "Customers per region", "sql": "SELECT region, COUNT(*) FROM customers GROUP BY 1"}]
    )
    assert "Earlier questions" in llm.calls[0]["user"] and "Customers per region" in llm.calls[0]["user"]


def test_explain_returns_structured_explanation(sample_db, settings, fake_llm_factory):
    explanation = {"summary": "Sales per region.", "steps": ["Join", "Group"], "tables": [{"name": "orders", "role": "x"}],
                   "joins": "j", "aggregations": "a", "filters_and_sorting": "f", "interpretation": "i"}
    llm = fake_llm_factory([explanation])
    assert make_engine(sample_db, settings, llm).explain(REGION_SALES_SQL, "sales by region") == explanation
    assert "SQL TO EXPLAIN" in llm.calls[0]["user"] and "TABLE order_items" in llm.calls[0]["user"]


def test_relevant_table_selection_keeps_join_neighbours(sample_db):
    snapshot = SchemaService(sample_db).get_snapshot()
    selected = SchemaService.select_relevant_tables("average salary by department", snapshot, max_tables=3)
    assert "employees" in selected and "departments" in selected


def test_generation_schema_is_strict():
    assert GENERATION_SCHEMA["additionalProperties"] is False
    assert set(GENERATION_SCHEMA["required"]) == set(GENERATION_SCHEMA["properties"])


def test_openai_client_requires_key():
    with pytest.raises(LLMNotConfiguredError, match="OPENAI_API_KEY"):
        OpenAILLM(None, "gpt-4o-mini")
