"""
Tests for core/sql_guard.py.

Each test is a small function whose name starts with test_. pytest finds and
runs them all. "assert" means "this must be true, otherwise the test fails".
Here we feed the guard good and bad SQL and check its verdict.
"""

import pytest

from core.sql_guard import validate_sql

# A tiny pretend catalog: two tables and their columns.
CATALOG = {
    "orders": {"order_id", "customer_id", "product_id", "city", "amount", "status", "order_date"},
    "products": {"product_id", "category", "price"},
}


# --- Queries that should be allowed ---------------------------------------

def test_simple_select_is_allowed_and_gets_a_limit():
    result = validate_sql("SELECT city, amount FROM orders", CATALOG)
    assert result.ok
    assert "LIMIT 1000" in result.sql
    assert result.tables_used == ["orders"]


def test_join_with_aliases_and_order_by_alias_is_allowed():
    sql = """
        SELECT p.category, SUM(o.amount) AS revenue
        FROM orders o JOIN products p ON o.product_id = p.product_id
        GROUP BY p.category
        ORDER BY revenue DESC
    """
    result = validate_sql(sql, CATALOG)
    assert result.ok, result.error


def test_with_cte_is_allowed():
    sql = """
        WITH monthly AS (
            SELECT DATE_TRUNC('month', order_date) AS month, SUM(amount) AS revenue
            FROM orders GROUP BY 1
        )
        SELECT month, revenue FROM monthly
    """
    assert validate_sql(sql, CATALOG).ok


def test_existing_small_limit_is_kept_and_big_limit_is_capped():
    assert "LIMIT 10" in validate_sql("SELECT city FROM orders LIMIT 10", CATALOG).sql
    assert "LIMIT 1000" in validate_sql("SELECT city FROM orders LIMIT 999999", CATALOG).sql


def test_column_name_containing_a_forbidden_word_is_fine():
    # A text search for "DROP" or "DELETE" would wrongly block these names.
    catalog = {"trips": {"dropoff_city", "is_deleted"}}
    assert validate_sql("SELECT dropoff_city, is_deleted FROM trips", catalog).ok


# --- Queries that must be rejected ----------------------------------------

@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders",
        "DROP TABLE orders",
        "UPDATE orders SET amount = 0",
        "INSERT INTO orders VALUES (1)",
        "CREATE TABLE x AS SELECT * FROM orders",
        "ALTER TABLE orders ADD COLUMN y INT",
        "COPY orders TO 'stolen.csv'",
        "ATTACH 'other.db'",
        "PRAGMA show_tables",
        "SET threads = 1",
        "INSTALL httpfs",
    ],
)
def test_statements_that_write_or_change_settings_are_rejected(sql):
    result = validate_sql(sql, CATALOG)
    assert not result.ok


def test_two_statements_are_rejected():
    result = validate_sql("SELECT * FROM orders; DROP TABLE orders", CATALOG)
    assert not result.ok
    assert "one statement" in result.error


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_parquet('s3://bucket/file.parquet')",
        "SELECT read_text('/etc/passwd')",
        "SELECT getenv('ANTHROPIC_API_KEY')",
        "SELECT * FROM glob('*')",
    ],
)
def test_file_and_system_functions_are_rejected(sql):
    assert not validate_sql(sql, CATALOG).ok


def test_made_up_table_is_rejected_with_the_real_table_names():
    result = validate_sql("SELECT * FROM sales", CATALOG)
    assert not result.ok
    assert "orders" in result.error and "products" in result.error


def test_made_up_column_is_rejected_with_the_real_column_names():
    result = validate_sql("SELECT revenue FROM orders", CATALOG)
    assert not result.ok
    assert "amount" in result.error  # the error lists the real columns


def test_made_up_column_on_an_alias_is_rejected():
    result = validate_sql("SELECT o.region FROM orders o", CATALOG)
    assert not result.ok
    assert "region" in result.error


def test_unparseable_sql_is_rejected():
    assert not validate_sql("SELEC city FROM", CATALOG).ok
