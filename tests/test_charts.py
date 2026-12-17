"""
Tests for the charts, the KPI cards and number formatting (Day 4). No AI involved.

The tiny database (tests/conftest.py) has known answers: revenue 1000 in
October and 1500 in November; Pune -200, Delhi +700.
"""

import plotly.graph_objects as go

from core.formatting import compact, format_value, unit_from_label
from dashboard.charts import MAX_BARS, build_figure, chart_rows, check_spec, default_spec
from dashboard.kpis import kpi_cards, latest_complete_months
from schemas.report import ChartSpec
from tools.base import ToolResult
from tools.registry import run_tool

OCT_NOV = {"period_a": "2026-10", "period_b": "2026-11"}


def results_for(tiny_db, tiny_context):
    calls = {
        "t1": ("compare_periods", {"metric": "revenue", **OCT_NOV}),
        "t2": ("breakdown_by", {"metric": "revenue", "dimension": "city", **OCT_NOV}),
        "t3": ("decompose_metric", {"total_metric": "revenue", "count_metric": "order_count", **OCT_NOV}),
        "t4": ("trend", {"metric": "revenue", "start": "2026-10", "end": "2026-11", "grain": "month"}),
        "t5": ("run_sql", {"sql": "SELECT city, COUNT(*) AS n FROM orders GROUP BY city"}),
    }
    return {cid: run_tool(name, args, tiny_context, tiny_db) for cid, (name, args) in calls.items()}


def test_formatting():
    assert format_value(97412345.5, "currency") == "97.4M"
    assert format_value(-2_150_000, "currency") == "-2.15M"
    assert format_value(45_300, "count") == "45.3K"
    assert format_value(1234, "count") == "1,234"
    assert format_value(-6.27, "percent") == "-6.27%"
    assert format_value(250.0, "currency") == "250"
    assert format_value(None) == "n/a"
    assert compact(1_250_000_000) == "1.25B"
    assert unit_from_label("Revenue change, Nov vs Oct (%)") == "percent"
    assert unit_from_label("Pune revenue (currency)") == ""


def test_default_charts_fit_each_tool(tiny_db, tiny_context):
    results = results_for(tiny_db, tiny_context)
    kinds = {cid: default_spec(1, cid, r).chart_type for cid, r in results.items()}
    assert kinds == {"t1": "bar", "t2": "bar", "t3": "waterfall", "t4": "line", "t5": "table"}
    for cid, r in results.items():
        spec = default_spec(1, cid, r)
        assert check_spec(spec, results) == ""          # code's own picks always pass the check
    assert default_spec(1, "t9", ToolResult(tool="trend", args={}, error="boom")) is None


def test_figures_draw_the_real_numbers(tiny_db, tiny_context):
    results = results_for(tiny_db, tiny_context)
    bars = build_figure(default_spec(1, "t2", results["t2"]), results["t2"], "currency")
    assert isinstance(bars, go.Figure)
    assert [t.name for t in bars.data] == ["2026-10", "2026-11"]       # the legend names the periods
    delhi = list(bars.data[0].x).index("Delhi")
    assert bars.data[0].y[delhi] == 700 and bars.data[1].y[delhi] == 1400

    waterfall = build_figure(default_spec(1, "t3", results["t3"]), results["t3"], "currency")
    w = waterfall.data[0]
    assert list(w.measure) == ["absolute", "relative", "relative", "total"]
    assert w.y[0] == 1000 and w.y[-1] == 1500                          # start and end totals from the tool
    assert w.y[1] + w.y[2] == 500                                      # the two effects add up to the change

    line = build_figure(default_spec(1, "t4", results["t4"]), results["t4"])
    assert list(line.data[0].y) == [1000, 1500]
    assert build_figure(default_spec(1, "t5", results["t5"]), results["t5"]) is None  # tables aren't drawn


def test_check_spec_catches_bad_picks(tiny_db, tiny_context):
    results = results_for(tiny_db, tiny_context)
    spec = lambda **kw: ChartSpec(**{"finding": 1, "chart_type": "bar", "source": "t2", "x": "segment",
                                     "y": ["change"], "title": "x", **kw})
    assert check_spec(spec(), results) == ""
    assert "no tool result" in check_spec(spec(source="t42"), results)
    assert "does not cite" in check_spec(spec(), results, cited={"t1"})
    assert "no column" in check_spec(spec(y=["profit"]), results)
    assert "no numbers" in check_spec(spec(y=["segment"]), results)       # text can't go on a y axis
    assert "exactly one" in check_spec(spec(chart_type="line", y=["value_a", "value_b"]), results)


def test_bar_charts_keep_the_biggest_rows():
    rows = [{"segment": f"s{i}", "change": -i} for i in range(30)]
    result = ToolResult(tool="breakdown_by", args={}, columns=["segment", "change"], rows=rows, row_count=30)
    spec = ChartSpec(finding=1, chart_type="bar", source="t1", x="segment", y=["change"], title="x")
    assert len(chart_rows(spec, result)) == MAX_BARS


def test_kpi_cards(tiny_db, tiny_context):
    cards = kpi_cards(tiny_context, tiny_db, periods=("2026-10", "2026-11"))
    assert [c.metric for c in cards] == ["revenue", "order_count", "avg_order_value"]  # totals first
    revenue = cards[0]
    assert (revenue.value_a, revenue.value_b, revenue.pct_change) == (1000, 1500, 50.0)
    assert revenue.sql  # every KPI carries the SQL that produced it


def test_latest_complete_months(tiny_db, tiny_context):
    # The tiny data stops on 5 November, so November is incomplete: compare September with October.
    assert latest_complete_months(tiny_context, tiny_db) == ("2026-09", "2026-10")
