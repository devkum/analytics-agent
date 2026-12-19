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
    assert t.driver == ("Revenue grew 50.0%: more orders added 25.0% and a higher revenue per order added 25.0%.")
    assert t.sources == ["t1", "t2"]


def test_breakdown_table_and_its_driver_line(tiny_db, tiny_context):
    tables = finding_tables(finding("t3"), results(tiny_db, tiny_context), tiny_context)
    t = tables[0]
    assert t.header == ["City", "Oct 2026", "Nov 2026", "Change", "% change", "Effect on total"]
    assert t.rows[0] == ["Delhi", "700", "1,400", "+700", "+100.0%", "+70.0%"]   # biggest mover first
    assert t.rows[-1] == ["Total", "1,000", "1,500", "+500", "+50.0%", "+50.0%"]  # effects add up to the total %
    # Day 6: gains and losses split on their own, never "140% of the net change"
    assert t.driver == ("Revenue grew 50.0% (+500). All of the revenue gained came from Delhi; falls in other cities "
                        "took back 29% of the gains. Without Delhi, revenue would have fallen 66.7%.")
    gains, losses = tables[2], tables[1]
    assert losses.title == "Where the losses came from" and losses.kind == "losses"
    assert losses.rows == [["Pune", "-200", "100%"], ["Total", "-200", "100%"]]
    assert gains.rows == [["Delhi", "+700", "100%"], ["Total", "+700", "100%"]]


def test_losses_table_adds_an_other_row():
    from dashboard.tables import split_table, breakdown_table
    from tools.base import ToolResult
    rows = [{"segment": f"C{i}", "value_a": 100.0, "value_b": 100.0 - (10 - i), "change": -(10.0 - i),
             "pct_change": -(10.0 - i), "contribution_pts": -(10.0 - i) / 10, "share_of_losses_pct": (10 - i) / 45 * 100,
             "share_of_gains_pct": None, "rows_a": 50, "rows_b": 50, "small_sample": False} for i in range(9)]
    r = ToolResult(tool="breakdown_by", args={"metric": "revenue", "dimension": "city", "period_a": "2026-10",
                                               "period_b": "2026-11"},
                   summary={"total_a": 900.0, "total_b": 855.0, "total_change": -45.0, "total_pct_change": -5.0,
                            "gross_loss": 45.0, "gross_gain": 0.0, "falling_segments": 9, "growing_segments": 0,
                            "top_segment": "C0", "top_contribution_pts": -1.0, "others_contribution_pts": -4.0},
                   rows=rows, row_count=9)
    t = split_table("t1", r, None, "losses")
    assert t.rows[-2][0] == "Other (4 cities)" and t.rows[-1] == ["Total", "-45", "100%"]
    b = breakdown_table("t1", r, None)
    assert b.rows[-2][0] == "Other (4 cities)" and b.rows[-1][-1] == "-5.0%"   # visible rows add up to the total
    assert split_table("t1", r, None, "gains") is None


def test_other_results_get_a_plain_table(tiny_db, tiny_context):
    t = finding_tables(finding("t4"), results(tiny_db, tiny_context), tiny_context)[0]
    assert t.header == ["Period", "Revenue"] and t.rows == [["Oct 2026", "1,000"], ["Nov 2026", "1,500"]]
    assert t.driver == "Revenue grew 50.0% between Oct 2026 and Nov 2026. The biggest move came in Nov 2026 (+500, +50.0%)."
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
    # weeks as the dates they cover, never "w/c"
    assert format_period("2026-10-05", "week") == "5–11 Oct 2026" and format_period("Pune") == "Pune"
    assert format_period("2026-10-26", "week") == "26 Oct – 1 Nov 2026"
    assert format_period("2026-12-28", "week") == "28 Dec 2026 – 3 Jan 2027"
    assert format_period("2026-10-26", "day") == "Mon 26 Oct 2026"
    assert format_pts(-10.04) == "-10.0%" and format_pts(3.25) in ("+3.2%", "+3.3%")   # no "pts" jargon


def test_html_table_reads_in_dark_mode(tiny_db, tiny_context):
    """Day 6: no fixed near-black text (it vanished on Streamlit's dark background); colours are inherited."""
    t = finding_tables(finding("t3"), results(tiny_db, tiny_context), tiny_context)[0]
    html = table_html(t)
    assert "#191919" not in html and "color:#666" not in html
    assert "color:inherit" in html


def test_long_trend_becomes_a_summary_table():
    from dashboard.tables import trend_table
    from tools.generic import turning_points
    from tools.base import ToolResult
    values = [194, 194, 183, 184, 183, 182, 182, 181, 182]
    rows = [{"period": f"2026-{10 + (i * 7 + 4) // 31:02d}-{(i * 7 + 4) % 31 + 1:02d}", "value": v * 1000.0,
             "row_count": 100} for i, v in enumerate(values)]
    r = ToolResult(tool="trend", args={"metric": "total_sessions", "grain": "week"}, rows=rows, row_count=len(rows),
                   summary=turning_points(rows))
    t = trend_table("t1", r, None)
    assert [row[0] for row in t.rows] == ["Start", "Biggest move", "Low", "Latest"]   # the peak is the start here
    assert t.rows[1][3] == "-5.7% vs week before" and t.rows[-1][3] == "-6.2% vs start"
    assert t.header == ["", "Week", "Total sessions", "Change"]


def test_abbreviations_keep_their_capitals():
    from core.naming import label, words
    assert label("mrr") == "MRR" and words("net_mrr") == "net MRR" and label("partner_id") == "Partner ID"
    assert label("avg_order_value") == "Avg order value"


def test_long_custom_query_result_is_pivoted_and_readable():
    from tools.base import ToolResult
    from dashboard.tables import list_table
    rows = [dict(status=s, period=p, orders=n) for s, p, n in [
        ("cancelled", "Before 1 Nov 2026", 9), ("cancelled", "From 1 Nov 2026", 3),
        ("delivered", "Before 1 Nov 2026", 114), ("delivered", "From 1 Nov 2026", 64)]]
    r = ToolResult(tool="run_sql", args={"title": "Pune orders by status"}, columns=["status", "period", "orders"],
                   rows=rows, row_count=4)
    t = list_table("t13", r, None)
    assert t.title == "Pune orders by status"
    assert t.header == ["Status", "Before 1 Nov 2026", "From 1 Nov 2026", "Change", "% change"]
    assert t.rows[0] == ["Delivered", "114", "64", "-50", "-43.9%"] and t.rows[-1][0] == "Total"


def test_query_dates_read_as_weeks_and_numbers_in_text_are_tidied():
    """Day 6 review: '2026-10-05' under 'Week start' reads '5–11 Oct 2026'; Claude's '3389' reads '3,389'."""
    from tools.base import ToolResult
    from dashboard.tables import list_table
    from core.formatting import tidy_numbers
    rows = [dict(account_group=g, week_start=w, active_user_weeks=n, sessions=n * 3)
            for g, w, n in [("Cohort", "2026-10-05", 3485), ("Retained", "2026-10-05", 3712),
                            ("Cohort", "2026-10-26", 1473), ("Retained", "2026-10-26", 3719)]]
    r = ToolResult(tool="run_sql", args={"title": "Weekly usage"}, rows=rows, row_count=4,
                   columns=["account_group", "week_start", "active_user_weeks", "sessions"])
    t = list_table("t8", r, None)
    assert t.header[1] == "Week"
    assert t.rows[0][1] == "5–11 Oct 2026" and t.rows[2][1] == "26 Oct – 1 Nov 2026"
    assert tidy_numbers("fell from 3389 to 1641 in 2026; 95.36% via DP03 on 2026-10-05, 1,234 kept") == \
        "fell from 3,389 to 1,641 in 2026; 95.4% via DP03 on 2026-10-05, 1,234 kept"
