"""
Tests for the readable findings tables (Day 5; Day 6 driver lines in points). No AI involved.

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
    assert t.header == ["Metric", "Oct 2026", "Nov 2026", "Change", "%"]
    assert t.rows == [
        ["Revenue", "1,000", "1,500", "+500", "+50.0%"],
        ["Orders", "4", "5", "+1", "+25.0%"],
        ["Revenue per order", "250", "300", "+50", "+20.0%"],
    ]
    assert t.driver == ("Revenue grew 50.0%: more orders added 25.0 pts and a higher revenue per order added 25.0 pts.")
    assert t.sources == ["t1", "t2"]


def test_breakdown_table_and_its_driver_line(tiny_db, tiny_context):
    tables = finding_tables(finding("t3"), results(tiny_db, tiny_context), tiny_context)
    t = tables[0]
    assert t.header == ["City", "Oct 2026", "Nov 2026", "Change", "%", "Contribution (pts)"]
    assert t.rows[0] == ["Delhi", "700", "1,400", "+700", "+100.0%", "+70.0 pts"]   # biggest mover first
    assert t.rows[-1] == ["Total", "1,000", "1,500", "+500", "+50.0%", "+50.0 pts"]  # points add up to the total %
    # Day 6: points, not "140% of the net change"
    assert t.driver == ("Revenue grew 50.0%. Delhi alone added 70.0 pts; the other cities together took 20.0 pts off. "
                        "Without Delhi, revenue would have fallen 66.7%.")


def test_other_results_get_a_plain_table(tiny_db, tiny_context):
    t = finding_tables(finding("t4"), results(tiny_db, tiny_context), tiny_context)[0]
    assert t.header == ["Period", "Revenue"] and t.rows == [["Oct 2026", "1,000"], ["Nov 2026", "1,500"]]
    assert t.driver.startswith("Revenue peaked in Nov 2026 (1,500)")
    assert finding_tables(finding("t9"), {}, tiny_context) == []        # nothing cited, nothing drawn


def test_html_table_pastes_cleanly(tiny_db, tiny_context):
    t = finding_tables(finding("t1", "t2"), results(tiny_db, tiny_context), tiny_context)[0]
    html = table_html(t)
    assert html.count("<tr>") == 4 and "text-align:right" in html      # inline styles survive a paste
    assert "<em>Revenue grew 50.0%" in html


def test_small_helpers():
    assert count_noun("order_count") == "orders" and count_noun("num_users") == "users"
    assert period_labels("2026-10", "2026-11") == ("Oct 2026", "Nov 2026")
    assert period_labels("2025-12", "2026-01") == ("Dec 2025", "Jan 2026")
    assert period_labels("2026-10-01..2026-10-15", "2026-11") == ("1 Oct 2026 to 15 Oct 2026", "Nov 2026")


def test_breakdown_volume_value_sentence(tiny_db, tiny_context):
    r = run_tool("breakdown_by", {"metric": "revenue", "dimension": "city", "count_metric": "order_count", **OCT_NOV},
                 tiny_context, tiny_db)
    t = finding_tables(finding("t1"), {"t1": r}, tiny_context)[0]
    assert "Most of Delhi's change came from" in t.driver


def test_period_and_points_formatting():
    from core.formatting import format_period, format_pts
    assert format_period("2026-10") == "Oct 2026" and format_period("2026-10-01", "month") == "Oct 2026"
    assert format_period("2026-10-26", "week") == "w/c 26 Oct 2026" and format_period("Pune") == "Pune"
    assert format_pts(-10.04) == "-10.0 pts" and format_pts(3.25) == "+3.2 pts" or format_pts(3.25) == "+3.3 pts"


def test_html_table_reads_in_dark_mode(tiny_db, tiny_context):
    """Day 6: no fixed near-black text (it vanished on Streamlit's dark background); colours are inherited."""
    t = finding_tables(finding("t3"), results(tiny_db, tiny_context), tiny_context)[0]
    html = table_html(t)
    assert "#191919" not in html and "color:#666" not in html
    assert "color:inherit" in html
