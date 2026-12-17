"""
Tests for the analysis tools, on the tiny shop in conftest.py, where every
right answer can be worked out by hand:

    Delivered revenue   October 1000 (4 orders)   November 1500 (5 orders)
    By city             Pune 300 -> 100           Delhi 700 -> 1400
    By category         Toys 400 -> 550           Books 600 -> 950
"""

import pytest

from core import cleaning
from schemas.quality import CleaningStep
from tools.base import parse_period
from tools.registry import TOOLS, run_tool
from tests.conftest import make_db


def run(name, ctx, db, **args):
    result = run_tool(name, args, ctx, db)
    assert result.error == "", result.error
    return result


def test_parse_period():
    from datetime import date
    assert parse_period("2026-11") == (date(2026, 11, 1), date(2026, 12, 1), "2026-11")
    assert parse_period("2026-12")[1] == date(2027, 1, 1)  # year rolls over
    assert parse_period("2026-10-01..2026-10-15")[1] == date(2026, 10, 16)  # end day included


def test_compare_periods(tiny_db, tiny_context):
    r = run("compare_periods", tiny_context, tiny_db, metric="revenue", period_a="2026-10", period_b="2026-11")
    assert r.summary["value_a"] == 1000 and r.summary["value_b"] == 1500
    assert r.summary["change"] == 500 and r.summary["pct_change"] == 50.0
    assert "status = 'delivered'" in r.sql[0]  # the approved definition was used (cancelled O5 excluded)


def test_breakdown_by_city_shares_add_up(tiny_db, tiny_context):
    r = run("breakdown_by", tiny_context, tiny_db, metric="revenue", dimension="city",
            period_a="2026-10", period_b="2026-11")
    by_city = {row["segment"]: row for row in r.rows}
    assert by_city["Pune"]["change"] == -200 and by_city["Delhi"]["change"] == 700
    assert by_city["Pune"]["share_of_change_pct"] == -40.0
    assert by_city["Delhi"]["share_of_change_pct"] == 140.0
    assert sum(row["share_of_change_pct"] for row in r.rows) == pytest.approx(100)
    assert r.rows[0]["segment"] == "Delhi"  # biggest change first
    assert all(row["small_sample"] for row in r.rows)  # tiny data is flagged


def test_breakdown_joins_dimension_from_another_table(tiny_db, tiny_context):
    r = run("breakdown_by", tiny_context, tiny_db, metric="revenue", dimension="products.category",
            period_a="2026-10", period_b="2026-11")
    by_cat = {row["segment"]: (row["value_a"], row["value_b"]) for row in r.rows}
    assert by_cat == {"Toys": (400, 550), "Books": (600, 950)}


def test_non_additive_metric_has_no_shares(tiny_db, tiny_context):
    r = run("breakdown_by", tiny_context, tiny_db, metric="avg_order_value", dimension="city",
            period_a="2026-10", period_b="2026-11")
    assert all(row["share_of_change_pct"] is None for row in r.rows)
    assert "not additive" in r.note


def test_decompose_effects_add_up_to_total_change(tiny_db, tiny_context):
    r = run("decompose_metric", tiny_context, tiny_db, total_metric="revenue", count_metric="order_count",
            period_a="2026-10", period_b="2026-11")
    s = r.summary
    # count effect = (5 - 4) x 250 = 250; average effect = (300 - 250) x 5 = 250
    assert s["count_effect"] == 250 and s["average_effect"] == 250
    assert s["count_effect"] + s["average_effect"] == s["total_change"] == 500


def test_trend_by_month(tiny_db, tiny_context):
    r = run("trend", tiny_context, tiny_db, metric="revenue", start="2026-10", end="2026-11")
    assert [(row["period"], row["value"]) for row in r.rows] == [("2026-10-01", 1000), ("2026-11-01", 1500)]


def test_top_n_and_distribution(tiny_db, tiny_context):
    r = run("top_n", tiny_context, tiny_db, metric="revenue", dimension="city", period="2026-11", n=1)
    assert r.rows == [{"segment": "Delhi", "value": 1400, "row_count": 4, "small_sample": True}]

    d = run("distribution", tiny_context, tiny_db, column="amount")
    assert d.summary["n"] == 10 and d.summary["max"] == 999
    assert sum(row["row_count"] for row in d.rows) == 10


def test_describe_table(tiny_db, tiny_context):
    r = run("describe_table", tiny_context, tiny_db, table="orders")
    assert r.summary["rows"] == 10
    assert {"column": "city", "type": "VARCHAR", "role": "dimension", "description": "Customer city"} in r.rows


def test_tools_use_clean_tables_once_they_exist(tmp_path, tiny_context):
    db = make_db(tmp_path / "x.duckdb", extra_orders=[("O1", "P1", "Pune", 100.0, "delivered", "2026-10-01")])
    before = run("compare_periods", tiny_context, db, metric="revenue", period_a="2026-10", period_b="2026-11")
    assert before.summary["value_a"] == 1100  # the duplicate is double counted

    sql = "SELECT DISTINCT * FROM {input}"
    cleaning.rebuild([CleaningStep(step_id="s1", table="orders", title="dedup", why="", sql=sql,
                                   original_sql=sql, status="approved")], db)
    after = run("compare_periods", tiny_context, db, metric="revenue", period_a="2026-10", period_b="2026-11")
    assert after.summary["value_a"] == 1000 and after.tables_used == ["clean_orders"]


@pytest.mark.parametrize("name, args, message", [
    ("compare_periods", {"metric": "profit", "period_a": "2026-10", "period_b": "2026-11"}, "Available metrics: revenue"),
    ("breakdown_by", {"metric": "revenue", "dimension": "amount", "period_a": "2026-10", "period_b": "2026-11"},
     "Dimensions you can group by"),
    ("compare_periods", {"metric": "revenue", "period_a": "October", "period_b": "2026-11"}, "not understood"),
    ("compare_periods", {"metric": "revenue"}, "Invalid arguments"),
    ("run_sql", {"sql": "DROP TABLE orders"}, "SQL guard"),
    ("run_sql", {"sql": "SELECT revenue FROM orders"}, "does not exist"),
    ("make_coffee", {}, "Unknown tool"),
])
def test_mistakes_come_back_as_readable_errors(tiny_db, tiny_context, name, args, message):
    result = run_tool(name, args, tiny_context, tiny_db)
    assert message in result.error


def test_no_rows_is_reported_not_guessed(tiny_db, tiny_context):
    r = run("compare_periods", tiny_context, tiny_db, metric="revenue", period_a="2025-01", period_b="2025-02")
    assert r.summary["value_a"] is None and "no evidence" in r.note


def test_every_tool_is_registered_with_a_description():
    assert set(TOOLS) == {"describe_table", "run_sql", "compare_periods", "breakdown_by",
                          "decompose_metric", "trend", "distribution", "top_n"}
    assert all(len(t.description) > 30 for t in TOOLS.values())
