"""
End-to-end test of the data preparation stages on the real demo data, with a scripted
fake Claude. It proves the plumbing works at full size (52,000 orders): load,
semantic layer, checks, cleaning, before/after score, and tools on the clean
tables pointing at the planted story (Pune, Electronics).
"""

import pytest

import config
import orchestrator
from data.generate_ecommerce import generate
from tests.fakes import FakeLLM
from tools.registry import run_tool


def col(table, column, role, description=""):
    return {"table": table, "column": column, "role": role, "description": description or column}


ECOMMERCE_CONTEXT = {
    "domain_summary": "An online retailer: customers place orders for products, which are then delivered.",
    "tables": [
        {"table": "orders", "grain": "one row per order", "description": "Orders", "time_column": "order_date"},
        {"table": "customers", "grain": "one row per customer", "description": "Customers", "time_column": "signup_date"},
        {"table": "products", "grain": "one row per product", "description": "Catalogue", "time_column": None},
        {"table": "delivery", "grain": "one row per shipped order", "description": "Shipments", "time_column": "delivered_at"},
    ],
    "columns": [
        col("orders", "order_id", "id"), col("orders", "customer_id", "id"), col("orders", "product_id", "id"),
        col("orders", "city", "dimension"), col("orders", "amount", "measure"), col("orders", "status", "status"),
        col("orders", "order_date", "timestamp"),
        col("customers", "customer_id", "id"), col("customers", "acquisition_channel", "dimension"),
        col("customers", "signup_date", "timestamp"),
        col("products", "product_id", "id"), col("products", "category", "dimension"), col("products", "price", "measure"),
        col("delivery", "order_id", "id"), col("delivery", "partner_id", "dimension"),
        col("delivery", "promised_at", "timestamp"), col("delivery", "delivered_at", "timestamp"),
    ],
    "relationships": [
        {"from_table": "orders", "from_column": "customer_id", "to_table": "customers", "to_column": "customer_id"},
        {"from_table": "orders", "from_column": "product_id", "to_table": "products", "to_column": "product_id"},
        {"from_table": "delivery", "from_column": "order_id", "to_table": "orders", "to_column": "order_id"},
    ],
    "metrics": [
        {"name": "revenue", "description": "Delivered order value", "table": "orders", "expression": "SUM(amount)",
         "filter": "status = 'delivered'", "unit": "currency", "additive": True},
        {"name": "order_count", "description": "Delivered orders", "table": "orders", "expression": "COUNT(*)",
         "filter": "status = 'delivered'", "unit": "count", "additive": True},
        {"name": "avg_order_value", "description": "Average delivered order", "table": "orders",
         "expression": "AVG(amount)", "filter": "status = 'delivered'", "unit": "currency", "additive": False},
    ],
    "default_grain": "month",
    "date_rules": [{"earlier_table": "orders", "earlier_column": "order_date", "later_table": "delivery",
                    "later_column": "delivered_at", "join_column": "order_id"}],
}

CLEANING = {
    "steps": [
        {"table": "orders", "title": "Remove exact duplicate orders", "why": "Double counting",
         "sql": "SELECT DISTINCT * FROM {input}", "fixes_issues": [1]},
        {"table": "orders", "title": "Label missing cities", "why": "Keep the revenue, mark the city unknown",
         "sql": "SELECT * REPLACE (COALESCE(city, 'Unknown') AS city) FROM {input}", "fixes_issues": [2]},
        {"table": "orders", "title": "Drop orders for unknown products", "why": "Can't be categorised",
         "sql": "SELECT * FROM {input} WHERE product_id IN (SELECT product_id FROM products)", "fixes_issues": [3]},
        {"table": "orders", "title": "Drop negative and placeholder amounts", "why": "Entry errors",
         "sql": "SELECT * FROM {input} WHERE amount > 0 AND amount < 999999", "fixes_issues": [4, 5]},
    ],
    "not_fixed": [],
}


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    raw = tmp_path_factory.mktemp("raw")
    generate(raw)
    old = config.RUNS_DIR
    config.RUNS_DIR = tmp_path_factory.mktemp("runs")
    try:
        llm = FakeLLM([
            ECOMMERCE_CONTEXT,
            {"items": [{"issue_number": n, "explanation": "Explained."} for n in range(1, 40)]},
            CLEANING,
        ])
        s = orchestrator.start_run(raw)
        orchestrator.propose_semantics(s, llm)
        orchestrator.approve_semantics(s, s.context, s.context, auto=True)
        orchestrator.propose_quality(s, llm)
        for step in s.steps:
            step.status = "approved"
        orchestrator.apply_cleaning(s, auto=True)
        yield s
    finally:
        config.RUNS_DIR = old


def test_semantic_layer_passes_code_checks(state):
    assert state.context_check.ok, state.context_check.errors
    assert state.context_approved
    rates = {r.to_table: r.match_rate for r in state.context.relationships}
    assert rates["products"] < 1.0  # the planted unknown products show up as a <100% match


def test_cleaning_removes_problems_and_improves_score(state):
    assert all(s.error == "" for s in state.steps), [s.error for s in state.steps]
    assert all(s.rows_changed > 0 for s in state.steps)
    assert state.clean_summary["orders"]["clean_rows"] < state.clean_summary["orders"]["raw_rows"]
    assert state.after_report.quality_score > state.dq_report.quality_score
    checks_left = {i.check for i in state.after_report.issues if i.table == "orders"}
    assert not checks_left & {"duplicate_rows", "nulls", "orphan_keys", "negative_values"}


def test_tools_on_clean_data_point_at_the_planted_cause(state):
    by_city = run_tool("breakdown_by", {"metric": "revenue", "dimension": "city",
                                        "period_a": "2026-10", "period_b": "2026-11"}, state.context, state.db_path)
    assert by_city.error == ""
    worst = min(by_city.rows, key=lambda r: r["change"])
    assert worst["segment"] == "Pune"

    by_cat = run_tool("breakdown_by", {"metric": "revenue", "dimension": "products.category",
                                       "period_a": "2026-10", "period_b": "2026-11"}, state.context, state.db_path)
    worst_cat = min(by_cat.rows, key=lambda r: r["change"])
    assert worst_cat["segment"] == "Electronics"

    split = run_tool("decompose_metric", {"total_metric": "revenue", "count_metric": "order_count",
                                          "period_a": "2026-10", "period_b": "2026-11"}, state.context, state.db_path)
    s = split.summary
    assert s["total_change"] < 0                       # revenue fell
    # Most of the drop is fewer orders (the planted story). The overall average
    # order value dips a little too, even though it ROSE in most segments: losing
    # many expensive Pune Electronics orders shifts the mix toward cheaper orders.
    assert s["count_effect"] / s["total_change"] > 0.8


def test_everything_is_in_the_run_log(state):
    events = state.logger.path.read_text()
    for event in ["run_started", "semantic_layer_proposed", "checkpoint_approved", "dq_explained",
                  "cleaning_proposed", "cleaning_step_applied", "clean_tables_built", "quality_after_cleaning"]:
        assert f'"event": "{event}"' in events
