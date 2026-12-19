"""
dashboard/charts.py: turn a ChartSpec into a Plotly chart. No AI here.

A ChartSpec (schemas/report.py) says "draw a bar chart of tool result t3,
segment on the x axis, change on the y axis". This file:

  check_spec()      checks the spec against the real result: does t3 exist and
                    did it succeed, is it cited by the finding, are x and y real
                    columns, are the y values numbers?
  default_spec()    a sensible chart for a tool result, chosen by code. Used when
                    Claude's pick fails the check, and as the choices you can
                    switch between at checkpoint 4.
  chart_rows()      the rows the chart will draw (at most MAX_BARS for bar charts)
  build_figure()    the Plotly figure, drawn from those rows only

Because every chart is drawn from a tool result, a chart can never show a
number that didn't come out of a query. Analogy: Claude picks the chart type
in Excel's "Insert chart" menu and selects the columns; it can't type into the cells.

Colours follow the dataviz palette: blue for the first series, orange for the
second, and blue (up) / red (down) for waterfall steps. Hovering any bar or
point shows its value, written the same way as everywhere else (97.4M, -6.3%).

Day 5: the app draws these with theme=None (see app.py), so Streamlit no longer
repaints them with its own theme, and the hover box sets its text colour
explicitly. PLOTLY_CONFIG below makes the camera icon download a sharp PNG
named after the chart, ready to paste into slides.
"""

import plotly.graph_objects as go

from core.formatting import format_value
from schemas.context import DatasetContext
from schemas.report import ChartSpec
from tools.base import ToolResult

MAX_BARS = 12  # more than this and a bar chart stops being readable


def plotly_config(title: str = "chart") -> dict:
    """
    Settings for the chart toolbar. The camera icon downloads the chart as a PNG at
    twice screen resolution, named after its title, so it stays sharp on a slide.
    """
    name = "".join(ch if ch.isalnum() else "_" for ch in title.lower()).strip("_")[:60] or "chart"
    return {"displaylogo": False, "responsive": True, "displayModeBar": True,
            "modeBarButtonsToRemove": ["select2d", "lasso2d", "autoScale2d"],
            "toImageButtonOptions": {"format": "png", "filename": name, "scale": 2}}

BLUE, ORANGE, RED, GREY = "#257de0", "#f47230", "#ec4647", "#8a8a8a"
TEXT, MUTED, GRID = "#191919", "#666666", "#e6e6e6"


# ---------------------------------------------------------------------------
# Which chart fits which tool result
# ---------------------------------------------------------------------------

def default_spec(finding: int, call_id: str, result: ToolResult) -> ChartSpec | None:
    """The chart code would pick for this kind of result, or None if it has nothing to draw."""
    if result.error or not result.rows:
        return None
    m = result.args.get("metric", "")
    choices = {
        "compare_periods": ("bar", "period", ["value"], f"{m}: {result.args.get('period_a')} vs {result.args.get('period_b')}"),
        "breakdown_by": ("bar", "segment", ["value_a", "value_b"], f"{m} by {result.args.get('dimension')}"),
        "decompose_metric": ("waterfall", "component", ["effect_on_total"],
                             f"What moved {result.args.get('total_metric')}: count vs average"),
        "trend": ("line", "period", ["value"], f"{m} per {result.args.get('grain')}"),
        "distribution": ("bar", "from", ["row_count"], f"Spread of {result.args.get('column')}"),
        "top_n": ("bar", "segment", ["value"], f"{result.args.get('order', 'top').title()} {result.args.get('dimension')} by {m}"),
    }
    chart_type, x, y, title = choices.get(result.tool, ("table", result.columns[0], [], f"Result of {call_id}"))
    if not all(c in result.columns for c in [x, *y]):
        chart_type, x, y = "table", result.columns[0], []
    return ChartSpec(finding=finding, chart_type=chart_type, source=call_id, x=x, y=y, title=title)


def is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_spec(spec: ChartSpec, results: dict[str, ToolResult], cited: set[str] | None = None) -> str:
    """'' if the chart can be drawn as specified, otherwise the problem in one sentence."""
    result = results.get(spec.source)
    if result is None:
        return f"There is no tool result '{spec.source}'."
    if cited is not None and spec.source not in cited:
        return f"Finding {spec.finding} does not cite {spec.source}, so a chart of it would not support the finding."
    if result.error or not result.rows:
        return f"Tool result {spec.source} has no rows to draw."
    if spec.chart_type == "table":
        return ""
    missing = [c for c in [spec.x, *spec.y] if c not in result.columns]
    if missing:
        return f"{spec.source} has no column(s) {', '.join(missing)}. Its columns: {', '.join(result.columns)}."
    if not 1 <= len(spec.y) <= 2:
        return "A chart needs one or two y columns."
    if spec.chart_type in ("waterfall", "line") and len(spec.y) != 1:
        return f"A {spec.chart_type} chart takes exactly one y column."
    for col in spec.y:
        if not any(is_number(r.get(col)) for r in result.rows):
            return f"Column '{col}' of {spec.source} has no numbers to draw."
    return ""


def chart_rows(spec: ChartSpec, result: ToolResult) -> list[dict]:
    """The rows the chart draws. Bar charts keep the first MAX_BARS (tools already sort the biggest first)."""
    rows = result.rows
    if spec.chart_type in ("bar", "waterfall"):
        rows = rows[:MAX_BARS]
    return rows


def unit_for(spec: ChartSpec, result: ToolResult, context: DatasetContext | None = None) -> str:
    """The unit for a chart's value labels: % for pct columns, count for row counts, otherwise the metric's unit."""
    if any("pct" in c for c in spec.y):
        return "percent"
    if any(c in ("row_count", "rows_a", "rows_b") for c in spec.y):
        return "count"
    metric = context.metric(result.args.get("metric") or result.args.get("total_metric") or "") if context else None
    return metric.unit if metric else ""


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------

def series_name(column: str, result: ToolResult) -> str:
    """value_a -> the period it stands for (e.g. 2026-10), so the legend says what each colour is."""
    names = {"value_a": result.args.get("period_a"), "value_b": result.args.get("period_b")}
    return str(names.get(column) or column)


def style(fig: go.Figure, spec: ChartSpec, unit: str, legend: bool) -> go.Figure:
    fig.update_layout(
        title={"text": spec.title, "font": {"size": 15, "color": TEXT}, "x": 0, "xanchor": "left"},
        template="plotly_white", height=360, margin={"l": 10, "r": 10, "t": 50, "b": 10},
        font={"family": "Inter, Segoe UI, Helvetica, Arial, sans-serif", "size": 12, "color": MUTED},
        showlegend=legend, legend={"orientation": "h", "y": 1.02, "x": 1, "xanchor": "right", "yanchor": "bottom"},
        barcornerradius=4, bargap=0.3, bargroupgap=0.08,
        # Hover box: white with dark text, set explicitly. Without a text colour, a dark app theme
        # makes the text white too, and the box looks blank.
        hoverlabel={"bgcolor": "white", "bordercolor": GRID, "font": {"color": TEXT, "size": 12}},
        paper_bgcolor="white", plot_bgcolor="white",
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID, type="category")
    fig.update_yaxes(gridcolor=GRID, zerolinecolor="#bdbdbd", ticksuffix="%" if unit == "percent" else "")
    return fig


def build_figure(spec: ChartSpec, result: ToolResult, unit: str = "") -> go.Figure | None:
    """
    The Plotly figure for a checked spec, or None for a table (the app shows the
    rows instead). unit is the metric's unit, used for the value labels.
    """
    if spec.chart_type == "table":
        return None
    rows = chart_rows(spec, result)
    x = [str(r.get(spec.x)) for r in rows]
    label = lambda v: format_value(v, unit) if is_number(v) else ""

    if spec.chart_type == "line":
        y = [r.get(spec.y[0]) for r in rows]
        fig = go.Figure(go.Scatter(x=x, y=y, mode="lines+markers", line={"color": BLUE, "width": 2},
                                   marker={"size": 8}, name=spec.y[0], customdata=[label(v) for v in y],
                                   hovertemplate="%{x}<br>%{customdata}<extra></extra>"))
        return style(fig, spec, unit, legend=False)

    if spec.chart_type == "waterfall":
        y = [r.get(spec.y[0]) or 0 for r in rows]
        measure, xs, ys = ["relative"] * len(y), list(x), list(y)
        start, end = result.summary.get("total_a"), result.summary.get("total_b")
        if is_number(start) and is_number(end):   # decompose_metric: start total -> effects -> end total
            xs = [series_name("value_a", result) or "before", *xs, series_name("value_b", result) or "after"]
            ys, measure = [start, *ys, end], ["absolute", *measure, "total"]
        else:                                     # breakdown_by etc.: each segment's change, then the net change
            net = "Net change" if len(result.rows) <= MAX_BARS else f"Net of these {MAX_BARS}"
            xs, ys, measure = [*xs, net], [*ys, 0], [*measure, "total"]
        fig = go.Figure(go.Waterfall(
            x=xs, y=ys, measure=measure, text=[label(v) if m != "total" or is_number(end) else "" for v, m in zip(ys, measure)],  # plotly adds up the net bar itself
            textposition="outside", connector={"line": {"color": GRID}},
            increasing={"marker": {"color": BLUE}}, decreasing={"marker": {"color": RED}},
            totals={"marker": {"color": GREY}},
            customdata=[label(sum(ys[:-1])) if m == "total" and not is_number(end) else label(v)
                        for v, m in zip(ys, measure)],
            hovertemplate="%{x}<br>%{customdata}<extra></extra>",
        ))
        return style(fig, spec, unit, legend=False)

    # bar: one series gets value labels; two series side by side get a legend instead
    fig = go.Figure()
    for col, colour in zip(spec.y, (BLUE, ORANGE)):
        y = [r.get(col) for r in rows]
        if len(spec.y) == 1 and "change" in col:   # a change: rises blue, falls red, like the waterfall
            colour = [RED if is_number(v) and v < 0 else BLUE for v in y]
        fig.add_bar(x=x, y=y, name=series_name(col, result), marker_color=colour,
                    text=[label(v) for v in y] if len(spec.y) == 1 else None, textposition="outside",
                    customdata=[label(v) for v in y],
                    hovertemplate=f"{series_name(col, result)}<br>%{{x}}: %{{customdata}}<extra></extra>")
    return style(fig, spec, unit, legend=len(spec.y) > 1)
