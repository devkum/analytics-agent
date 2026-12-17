"""
Tests for the readable findings tables (Day 5). No AI involved.

On the tiny database, revenue goes 1000 -> 1500 (Oct -> Nov), orders 4 -> 5 and
revenue per order 250 -> 300. Half the rise comes from more orders
(1 x 250 = 250) and half from bigger orders (50 x 5 = 250).
"""

from dashboard.tables import count_noun, finding_tables, period_labels, table_html
from schemas.analysis import Finding
from tools.registry import run_tool

OCT_NOV = {"period_a": "2026-10", "period_b": "2026-11"}


def finding(*evidence):
    return Finding(headline="h", detail="d", confidence="established",
                   numbers=[{"value": 1, "label": "x", "evidence": e} for e in evidence])


def results(tiny_db, tiny_context):
    calls = {
        "t1": ("compare_periods", {"metric": "revenue", **OCT_NOV}),
        "t2": ("decompose_metric", {"total_metric": "revenue", "count_metric": "order_count", **OCT_NOV}),
        "t3": ("breakdown_by", {"metric": "revenue", "dimension": "city", **OCT_NOV}),
        "t4": ("trend", {"metric": "revenue", "start": "2026-10", "end": "2026-11", "grain": "month"}),
    }
    return {cid: run_tool(name, args, tiny_context, tiny_db) for cid, (name, args) in calls.items()}


def test_comparison_table_reads_like_a_spreadsheet(tiny_db, tiny_context):
    tables = finding_tables(finding("t1", "t2"), results(tiny_db, tiny_context), tiny_context)
    t = tables[0]
    assert t.header == ["Metric", "Oct", "Nov", "Change", "%"]
    assert t.rows == [
        ["Revenue", "1,000", "1,500", "+500", "+50.0%"],
        ["Orders", "4", "5", "+1", "+25.0%"],
        ["Revenue per order", "250", "300", "+50", "+20.0%"],
    ]
    assert t.driver == "50% of the rise came from more orders and 50% from a higher revenue per order."
    assert t.sources == ["t1", "t2"]


def test_breakdown_table_and_its_driver_line(tiny_db, tiny_context):
    tables = finding_tables(finding("t3"), results(tiny_db, tiny_context), tiny_context)
    t = tables[0]
    assert t.header == ["City", "Oct", "Nov", "Change", "%", "Share of change"]
    assert t.rows[0][:4] == ["Delhi", "700", "1,400", "+700"]          # biggest mover first
    assert t.driver == "Delhi's change is 140% of the net change, because other city values moved the other way."


def test_other_results_get_a_plain_table(tiny_db, tiny_context):
    t = finding_tables(finding("t4"), results(tiny_db, tiny_context), tiny_context)[0]
    assert t.header == ["Period", "Revenue"] and t.rows == [["2026-10-01", "1,000"], ["2026-11-01", "1,500"]]
    assert finding_tables(finding("t9"), {}, tiny_context) == []        # nothing cited, nothing drawn


def test_html_table_pastes_cleanly(tiny_db, tiny_context):
    t = finding_tables(finding("t1", "t2"), results(tiny_db, tiny_context), tiny_context)[0]
    html = table_html(t)
    assert html.count("<tr>") == 4 and "text-align:right" in html      # inline styles survive a paste
    assert "<em>50% of the rise" in html


def test_small_helpers():
    assert count_noun("order_count") == "orders" and count_noun("num_users") == "users"
    assert period_labels("2026-10", "2026-11") == ("Oct", "Nov")
    assert period_labels("2025-12", "2026-01") == ("Dec 2025", "Jan 2026")
    assert period_labels("2026-10-01..2026-10-15", "2026-11") == ("2026-10-01..2026-10-15", "2026-11")
