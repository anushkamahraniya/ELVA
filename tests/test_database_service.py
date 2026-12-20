"""Database service tests against a real PostgreSQL server."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from config import load_settings, normalize_database_url
from services.database_service import (
    DatabaseNotConfiguredError,
    DatabaseService,
    QueryExecutionError,
    QueryTimeoutError,
)
from services.schema_service import SchemaService


# ----------------------------------------------------------------- config
def test_normalize_database_url_translates_ssl_and_driver():
    url, connect_args = normalize_database_url(
        "postgres://user:p%40ss@db.example.com:5432/app?sslmode=require&channel_binding=require"
    )
    assert url.startswith("postgresql+pg8000://user:p%40ss@db.example.com:5432/app")
    assert "sslmode" not in url and "channel_binding" not in url
    assert "ssl_context" in connect_args


def test_rejects_non_postgres_urls():
    with pytest.raises(ValueError):
        normalize_database_url("mysql://user:pw@localhost/db")


def test_missing_database_url_raises_clear_error(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = load_settings()
    if settings.database_url:  # provided via Streamlit secrets in this environment
        pytest.skip("DATABASE_URL is configured via secrets")
    with pytest.raises(DatabaseNotConfiguredError, match="DATABASE_URL"):
        DatabaseService(settings)


def test_unreachable_database_reports_failure(settings):
    import dataclasses

    bad = dataclasses.replace(settings, database_url="postgresql://nobody:x@127.0.0.1:1/none", readonly_database_url=None)
    ok, message = DatabaseService(bad).test_connection()
    assert not ok and "Could not connect" in message


# --------------------------------------------------------------- execution
def test_connection_and_initialize(db):
    ok, message = db.test_connection()
    assert ok and message.startswith("PostgreSQL")
    with db.engine.connect() as conn:
        schemas = {r[0] for r in conn.execute(text("SELECT schema_name FROM information_schema.schemata"))}
    assert {db.data_schema, db.meta_schema} <= schemas


def test_execute_read_only_returns_dataframe(sample_db):
    result = sample_db.execute_read_only(
        "SELECT region, COUNT(*) AS customers FROM customers GROUP BY region ORDER BY region", 100, 10
    )
    assert list(result.dataframe.columns) == ["region", "customers"]
    assert result.dataframe["customers"].sum() == 300
    assert not result.truncated and result.duration_ms >= 0


def test_numeric_columns_become_floats(sample_db):
    result = sample_db.execute_read_only("SELECT SUM(unit_price) AS total FROM products", 10, 10)
    assert isinstance(result.dataframe["total"].iloc[0], float)


def test_row_cap_marks_truncation(sample_db):
    result = sample_db.execute_read_only("SELECT * FROM orders", 50, 10)
    assert result.row_count == 50 and result.truncated


def test_writes_fail_inside_read_only_transaction(sample_db):
    with pytest.raises(QueryExecutionError, match="read-only transaction"):
        sample_db.execute_read_only("DELETE FROM orders", 10, 10)
    assert next(t.row_count for t in sample_db.list_tables() if t.name == "orders") == 2500


def test_statement_timeout(db):
    with pytest.raises(QueryTimeoutError, match="cancelled after 1s"):
        db.execute_read_only("SELECT pg_sleep(3)", 10, 1)


def test_sql_errors_are_reported(sample_db):
    with pytest.raises(QueryExecutionError, match="does not exist"):
        sample_db.execute_read_only("SELECT nope FROM customers", 10, 10)


# ------------------------------------------------------- schema + metadata
def test_schema_inspection(sample_db):
    tables = {t.name: t for t in sample_db.list_tables()}
    assert set(tables) == {"customers", "orders", "order_items", "products", "employees", "departments"}
    assert tables["order_items"].row_count == 5010
    columns = {c.name: c for c in sample_db.get_columns("orders")}
    assert columns["order_id"].is_primary_key and columns["order_date"].data_type == "date"
    assert len(sample_db.preview_table("products", 5)) == 5
    with pytest.raises(QueryExecutionError):
        sample_db.preview_table("not_a_table")


def test_relationship_detection_finds_join_paths(sample_db):
    relationships = {r.describe() for r in SchemaService(sample_db).detect_relationships()}
    assert relationships == {
        "orders.customer_id -> customers.customer_id",
        "orders.employee_id -> employees.employee_id",
        "order_items.order_id -> orders.order_id",
        "order_items.product_id -> products.product_id",
        "employees.department_id -> departments.department_id",
    }


def test_relationship_detection_ignores_unrelated_values(db):
    from services.upload_service import clean_dataframe, create_table, infer_column_specs, read_file

    for name, content in (("teams", b"team_id,name\n1,a\n2,b\n"), ("players", b"player_id,team_id\n1,77\n2,88\n")):
        df, originals, _ = clean_dataframe(read_file(content, f"{name}.csv"))
        create_table(db, name, df, infer_column_specs(df, originals), primary_key=f"{name[:-1]}_id")
    assert SchemaService(db).detect_relationships() == []  # names match, values don't


def test_query_history_and_dashboard_stats(sample_db):
    sample_db.record_query(source="ai", status="success", question="How many customers?",
                           executed_sql="SELECT COUNT(*) FROM customers", row_count=1, duration_ms=3.2)
    sample_db.record_query(source="editor", status="rejected", executed_sql="DROP TABLE x", error_message="no")
    history = sample_db.get_query_history()
    assert len(history) == 2
    assert len(sample_db.get_query_history(status="rejected")) == 1
    assert len(sample_db.get_query_history(search="customers")) == 1

    stats = sample_db.get_dashboard_stats()
    assert stats["dataset_count"] == 6 and stats["table_count"] == 6
    assert stats["total_records"] == 8 + 60 + 300 + 30 + 2500 + 5010
    assert stats["query_count"] == 2 and stats["success_rate"] == 0.5


def test_drop_table_removes_metadata(sample_db):
    sample_db.drop_table("departments")
    assert "departments" not in sample_db.table_names()
    assert "departments" not in set(sample_db.list_datasets()["table_name"])
    assert all("departments" not in (r["from_table"], r["to_table"]) for r in sample_db.list_relationships())


def test_readonly_role_cannot_write_or_read_metadata(sample_db):
    """End-to-end check of scripts/init_db.py's read-only role."""
    import dataclasses

    from scripts.init_db import create_readonly_role

    url = create_readonly_role(sample_db, "pytest_reader", "Pytest#Reader1")
    readonly = DatabaseService(dataclasses.replace(sample_db.settings, readonly_database_url=url))
    try:
        ok, message = readonly.test_readonly_connection()
        assert ok and "pytest_reader" in message
        assert readonly.execute_read_only("SELECT COUNT(*) AS n FROM customers", 10, 5).dataframe["n"][0] == 300
        with pytest.raises(QueryExecutionError):
            readonly.execute_read_only("SELECT * FROM test_app_meta.query_history", 10, 5)
        with pytest.raises(DBAPIError, match="read-only transaction"):
            with readonly.readonly_engine.begin() as conn:  # even outside a READ ONLY transaction
                conn.execute(text("DELETE FROM test_user_data.customers"))
    finally:
        readonly.readonly_engine.dispose()
