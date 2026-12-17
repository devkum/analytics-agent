"""
tests/conftest.py: shared test data. pytest loads this file automatically.

tiny_db is a small database file with numbers chosen so the right answers
are easy to work out by hand (see the comments). Many tests use it.
"""

import duckdb
import pytest

from schemas.context import DatasetContext

# Delivered revenue by month and city (cancelled O5 never counts):
#              October               November
#   Pune       100 + 200 = 300       100            -> change -200
#   Delhi      300 + 400 = 700       450+350+500+100 = 1400 -> change +700
#   Total      1000 (4 orders)       1500 (5 orders) -> change +500
# Average order value: October 250, November 300.
ORDERS = [
    ("O1", "P1", "Pune", 100.0, "delivered", "2026-10-01"),
    ("O2", "P2", "Pune", 200.0, "delivered", "2026-10-02"),
    ("O3", "P1", "Delhi", 300.0, "delivered", "2026-10-03"),
    ("O4", "P2", "Delhi", 400.0, "delivered", "2026-10-04"),
    ("O5", "P1", "Delhi", 999.0, "cancelled", "2026-10-05"),
    ("O6", "P1", "Pune", 100.0, "delivered", "2026-11-01"),
    ("O7", "P2", "Delhi", 450.0, "delivered", "2026-11-02"),
    ("O8", "P1", "Delhi", 350.0, "delivered", "2026-11-03"),
    ("O9", "P2", "Delhi", 500.0, "delivered", "2026-11-04"),
    ("O10", "P1", "Delhi", 100.0, "delivered", "2026-11-05"),
]


def make_db(path, extra_orders=()):
    """Write the tiny tables into a DuckDB file. extra_orders adds messy rows for cleaning tests."""
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE products (product_id VARCHAR, category VARCHAR)")
        con.execute("INSERT INTO products VALUES ('P1', 'Toys'), ('P2', 'Books')")
        con.execute(
            "CREATE TABLE orders (order_id VARCHAR, product_id VARCHAR, city VARCHAR, "
            "amount DOUBLE, status VARCHAR, order_date DATE)"
        )
        for row in list(ORDERS) + list(extra_orders):
            con.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)", list(row))
        con.execute("CREATE TABLE delivery (order_id VARCHAR, delivered_at TIMESTAMP)")
        con.execute("INSERT INTO delivery VALUES ('O1', '2026-10-03 10:00'), ('O2', '2026-10-04 09:00')")
    return path


@pytest.fixture
def tiny_db(tmp_path):
    return make_db(tmp_path / "tiny.duckdb")


def context_dict() -> dict:
    """A correct semantic layer for the tiny tables, as Claude would return it (a dict)."""
    return {
        "domain_summary": "A small online shop. Orders of products, with deliveries.",
        "tables": [
            {"table": "orders", "grain": "one row per order", "description": "Customer orders", "time_column": "order_date"},
            {"table": "products", "grain": "one row per product", "description": "Product catalogue", "time_column": None},
            {"table": "delivery", "grain": "one row per delivered order", "description": "Deliveries", "time_column": "delivered_at"},
        ],
        "columns": [
            {"table": "orders", "column": "order_id", "role": "id", "description": "Order id"},
            {"table": "orders", "column": "product_id", "role": "id", "description": "Product bought"},
            {"table": "orders", "column": "city", "role": "dimension", "description": "Customer city"},
            {"table": "orders", "column": "amount", "role": "measure", "description": "Order value"},
            {"table": "orders", "column": "status", "role": "status", "description": "Order outcome"},
            {"table": "orders", "column": "order_date", "role": "timestamp", "description": "Order date"},
            {"table": "products", "column": "product_id", "role": "id", "description": "Product id"},
            {"table": "products", "column": "category", "role": "dimension", "description": "Product category"},
            {"table": "delivery", "column": "order_id", "role": "id", "description": "Order delivered"},
            {"table": "delivery", "column": "delivered_at", "role": "timestamp", "description": "Delivery time"},
        ],
        "relationships": [
            {"from_table": "orders", "from_column": "product_id", "to_table": "products", "to_column": "product_id"},
            {"from_table": "delivery", "from_column": "order_id", "to_table": "orders", "to_column": "order_id"},
        ],
        "metrics": [
            {"name": "revenue", "description": "Delivered order value", "table": "orders",
             "expression": "SUM(amount)", "filter": "status = 'delivered'", "unit": "currency", "additive": True},
            {"name": "order_count", "description": "Delivered orders", "table": "orders",
             "expression": "COUNT(*)", "filter": "status = 'delivered'", "unit": "count", "additive": True},
            {"name": "avg_order_value", "description": "Average delivered order value", "table": "orders",
             "expression": "AVG(amount)", "filter": "status = 'delivered'", "unit": "currency", "additive": False},
        ],
        "default_grain": "month",
        "date_rules": [
            {"earlier_table": "orders", "earlier_column": "order_date",
             "later_table": "delivery", "later_column": "delivered_at", "join_column": "order_id"},
        ],
    }


@pytest.fixture
def tiny_context() -> DatasetContext:
    return DatasetContext.model_validate(context_dict())
