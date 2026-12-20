"""SQL validation tests (no database needed)."""

import pytest

from services.sql_validator import SQLValidator

SCHEMA = {
    "customers": ["customer_id", "customer_name", "region", "segment"],
    "orders": ["order_id", "customer_id", "order_date", "status"],
    "order_items": ["order_item_id", "order_id", "product_id", "quantity", "unit_price", "discount"],
    "products": ["product_id", "product_name", "category", "unit_price"],
}


@pytest.fixture()
def validator():
    return SQLValidator(SCHEMA, data_schema="user_data", max_rows=100)


# ---------------------------------------------------------------- accepted
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT region, COUNT(*) AS n FROM customers GROUP BY region",
        "select * from customers",
        "SELECT c.customer_name, SUM(oi.quantity * oi.unit_price) AS revenue FROM customers c "
        "JOIN orders o ON o.customer_id = c.customer_id JOIN order_items oi ON oi.order_id = o.order_id "
        "GROUP BY c.customer_name ORDER BY revenue DESC LIMIT 10",
        "WITH monthly AS (SELECT date_trunc('month', order_date) AS m, COUNT(*) AS n FROM orders GROUP BY 1) "
        "SELECT m, n FROM monthly ORDER BY m",
        "SELECT region FROM customers UNION SELECT category FROM products",
        "SELECT user_data.customers.region FROM user_data.customers",
        "SELECT 'drop table customers' AS harmless_text FROM customers",
        "SELECT x.region FROM (SELECT region FROM customers) x",
        "SELECT region, COUNT(*) FROM customers WHERE region ILIKE 'n%' GROUP BY region HAVING COUNT(*) > 1;",
        "SELECT p.category, ROUND(AVG(oi.unit_price)::numeric, 2) AS avg_price FROM products p "
        "JOIN order_items oi USING (product_id) GROUP BY p.category",
    ],
)
def test_accepts_read_only_queries(validator, sql):
    result = validator.validate(sql)
    assert result.is_valid, result.errors


def test_reports_referenced_tables(validator):
    result = validator.validate(
        "SELECT c.region, COUNT(o.order_id) FROM customers c JOIN orders o ON o.customer_id = c.customer_id GROUP BY 1"
    )
    assert result.tables == ["customers", "orders"]


# ---------------------------------------------------------------- rejected
@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("INSERT INTO customers VALUES (1, 'a', 'b', 'c')", "Only read-only SELECT"),
        ("UPDATE customers SET region = 'x'", "Only read-only SELECT"),
        ("DELETE FROM orders", "Only read-only SELECT"),
        ("DROP TABLE customers", "Only read-only SELECT"),
        ("ALTER TABLE customers ADD COLUMN x int", "Only read-only SELECT"),
        ("TRUNCATE orders", "Only read-only SELECT"),
        ("CREATE TABLE x (id int)", "Only read-only SELECT"),
        ("GRANT ALL ON customers TO public", "Only read-only SELECT"),
        ("COPY customers TO '/tmp/out.csv'", "Only read-only SELECT"),
        ("SELECT 1; DROP TABLE customers", "single SQL statement"),
        ("SELECT * INTO backup FROM customers", "SELECT ... INTO"),
        ("SELECT * FROM customers FOR UPDATE", "Row-locking"),
        ("WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d", "not allowed"),
        ("SELECT pg_sleep(10)", "pg_sleep"),
        ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
        ("SELECT set_config('statement_timeout', '0', false)", "set_config"),
        ("SELECT * FROM pg_catalog.pg_user", "system catalog"),
        ("SELECT * FROM information_schema.tables", "system catalog"),
        ("SELECT * FROM pg_shadow", "system catalog"),
        ("SELECT * FROM app_meta.query_history", "outside the data schema"),
        ("SELECT * FROM employees", "Unknown table 'employees'"),
        ("SELECT c.nope FROM customers c", "does not exist in table 'customers'"),
        ("SELECT o.region FROM orders o", "does not exist in table 'orders'"),
        ("SELECT costumer_name FROM customers", "Did you mean 'customer_name'"),
        ("SELECT FROM WHERE", "could not be parsed"),
        ("", "empty"),
    ],
)
def test_rejects_unsafe_or_invalid_queries(validator, sql, message):
    result = validator.validate(sql)
    assert not result.is_valid
    assert message.lower() in result.error_message.lower(), result.errors


def test_suggests_close_table_name(validator):
    result = validator.validate("SELECT * FROM customer")
    assert "Did you mean 'customers'" in result.error_message


# ------------------------------------------------------------- row limit
def test_appends_limit_when_missing(validator):
    result = validator.validate("SELECT * FROM customers -- trailing comment")
    assert result.is_valid
    assert result.sql.endswith("LIMIT 101")
    assert "\nLIMIT 101" in result.sql  # on its own line so a trailing comment cannot swallow it


def test_keeps_small_existing_limit(validator):
    result = validator.validate("SELECT * FROM customers ORDER BY customer_id LIMIT 5")
    assert result.sql == "SELECT * FROM customers ORDER BY customer_id LIMIT 5"


def test_caps_large_existing_limit(validator):
    result = validator.validate("SELECT * FROM customers LIMIT 100000")
    assert "LIMIT 101" in result.sql and "100000" not in result.sql


def test_limit_applies_to_union_as_a_whole(validator):
    result = validator.validate("SELECT region FROM customers UNION SELECT category FROM products")
    assert result.is_valid and result.sql.endswith("LIMIT 101")


def test_trailing_semicolon_is_stripped(validator):
    result = validator.validate("SELECT region FROM customers;")
    assert result.is_valid and ";" not in result.sql
