"""
dashboard/tables.py: tables written for people. No AI here.

Tool results keep exact numbers (-8686220.6) because code checks findings
against them. People should never have to read that. This file turns a tool
result into the same rows with every number written the way the report writes
it (-8.69M, 9,203, -6.3%), using one formatter (core/formatting.py).

  formatted_rows()  a tool result's rows, every number formatted, for the app's tables
  finding_tables()  (Day 5) one or two small tables per finding, laid out like a
                    spreadsheet summary, with a plain-English driver line
  table_html()      such a table as real HTML that pastes cleanly into Docs,
                    Sheets and PowerPoint

Analogy: the exact values stay in the cells; this is the cell formatting.
"""

from dataclasses import dataclass, field
from html import escape

from core.formatting import format_change, format_period, format_pts, format_value
from schemas.context import DatasetContext
from tools.base import ToolResult, pct_change

COUNT_COLUMNS = {"row_count", "rows_a", "rows_b", "rows", "n", "count_a", "count_b"}


def is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def metric_unit(result: ToolResult, context: DatasetContext | None) -> str:
    """The unit of the metric a result is about (currency, count, ...), or '' if unknown."""
    name = result.args.get("metric") or result.args.get("total_metric") or ""
    metric = context.metric(name) if context else None
    return metric.unit if metric else ""


def column_unit(column: str, result: ToolResult, context: DatasetContext | None, row: dict) -> str:
    """How to write a number in this column: a percent, a count, or the metric's own unit."""
    if "pct" in column or column.endswith("%"):
        return "percent"
    if column in COUNT_COLUMNS:
        return "count"
    if result.tool == "decompose_metric" and column in ("value_a", "value_b"):
        # the count row is a count; the "per" row is in the total metric's unit
        count_metric = result.args.get("count_metric")
        if row.get("component") == count_metric:
            return "count"
    return metric_unit(result, context)


def formatted_rows(result: ToolResult, context: DatasetContext | None = None,
                   rows: list[dict] | None = None) -> list[dict]:
    """The result's rows (or the rows given) with every number formatted for reading."""
    out = []
    for row in result.rows if rows is None else rows:
        new = {}
        for column, value in row.items():
            if isinstance(value, bool):
                new[column] = "yes" if value else ""
            elif is_number(value) and column.endswith("_pts"):
                new[column] = format_pts(value)
            elif is_number(value):
                unit = column_unit(column, result, context, row)
                writer = format_change if ("change" in column or "effect" in column) else format_value
                new[column] = writer(value, unit)
            else:
                new[column] = "" if value is None else value
        out.append(new)
    return out


# ---------------------------------------------------------------------------
# Day 5: one readable table per finding, the way an analyst builds it in Sheets
#
#   Metric             Oct     Nov     Change   %
#   Revenue            87.7M   81.8M   -5.87M   -6.7%
#   Orders             9,203   8,635   -568     -6.2%
#   Revenue per order  9,530   9,477   -53      -0.6%
#
#   "92% of the drop came from fewer orders and 8% from a lower revenue per order."
#
# Every value comes from the tool results the finding cites. Code works out
# the change columns and writes the driver line from the numbers, so nothing
# here was typed by Claude. The ids (t2, t6) go in a "Show sources" section.
# ---------------------------------------------------------------------------

BREAKDOWN_ROWS = 6   # segments shown in a breakdown table; the rest are in the sources
LIST_ROWS = 12       # rows shown for a trend or a top-N list


@dataclass
class SummaryTable:
    """A small table for people: header, formatted rows, and a plain-English line under it."""

    title: str
    header: list[str]
    rows: list[list[str]]
    numeric: list[bool]                 # per column: right-align numbers
    driver: str = ""                    # the one-line takeaway, written by code
    note: str = ""                      # e.g. "Top 6 of 14 segments."
    sources: list[str] = field(default_factory=list)   # tool call ids it was built from


def humanize(name: str) -> str:
    """avg_order_value -> Avg order value."""
    text = name.replace("_", " ").strip()
    return text[:1].upper() + text[1:]


def count_noun(count_metric: str) -> str:
    """order_count -> orders, num_users -> users, sessions -> sessions."""
    stem = count_metric.lower()
    for affix in ("_count", "count_", "num_", "n_", "_total", "total_"):
        stem = stem.replace(affix, "")
    stem = stem.replace("_", " ").strip() or "rows"
    return stem if stem.endswith("s") else stem + "s"


def period_labels(a: str, b: str) -> tuple[str, str]:
    """'2026-10', '2026-11' -> 'Oct 2026', 'Nov 2026' (Day 6: always with the year, as people write it)."""
    return format_period(a), format_period(b)


def cited_ids(finding) -> list[str]:
    """The tool call ids a finding cites, in the order it first cites them."""
    seen = []
    for ref in finding.numbers:
        if ref.evidence not in seen:
            seen.append(ref.evidence)
    return seen


def comparison_row(label: str, a, b, unit: str) -> list[str]:
    change = None if a is None or b is None else b - a
    pct = pct_change(a, b)
    return [label, format_value(a, unit), format_value(b, unit), format_change(change, unit), format_change(pct, "percent")]


def pts_phrase(pts: float) -> str:
    """-6.2 -> 'took 6.2 pts off', 0.3 -> 'added 0.3 pts', ~0 -> 'made almost no difference'."""
    if pts is None:
        return "made no measurable difference"
    if abs(pts) < 0.05:
        return "made almost no difference"
    return f"took {abs(pts):.1f} pts off" if pts < 0 else f"added {pts:.1f} pts"


def moved(pct: float | None) -> str:
    """-6.7 -> 'fell 6.7%', 4.0 -> 'grew 4.0%'."""
    if pct is None:
        return "changed"
    if abs(pct) < 0.05:
        return "was flat"
    return f"fell {abs(pct):.1f}%" if pct < 0 else f"grew {pct:.1f}%"


def scope(result: ToolResult) -> str:
    """'Within city = Pune, ' when the result is about a slice of the data."""
    filters = result.args.get("filters") or {}
    if not filters:
        return ""
    values = [v if isinstance(v, str) else " and ".join(map(str, v)) for v in filters.values()]
    return f"Within {', '.join(values)}, "


def decompose_driver(result: ToolResult, context) -> str:
    """
    Day 6, in percentage points of the starting total, so the parts add up to the headline %:
    'Revenue fell 6.7%: fewer orders took 6.2 pts off and a lower revenue per order took 0.5 pts off.'
    """
    s, rows = result.summary, result.rows
    if not rows or not s.get("total_change"):
        return ""
    count_metric, total_metric = result.args.get("count_metric", ""), result.args.get("total_metric", "")
    noun = count_noun(count_metric)
    per = f"{humanize(total_metric).lower()} per {noun.rstrip('s')}"
    fewer = "fewer" if (rows[0]["value_b"] or 0) < (rows[0]["value_a"] or 0) else "more"
    lower = "a lower" if (rows[1]["value_b"] or 0) < (rows[1]["value_a"] or 0) else "a higher"
    c_pts, a_pts = s.get("count_effect_pts"), s.get("average_effect_pts")
    joiner = " and " if (c_pts or 0) * (a_pts or 0) >= 0 else ", while "
    text = (f"{humanize(total_metric)} {moved(s.get('pct_change'))}: {fewer} {noun} {pts_phrase(c_pts)}"
            f"{joiner}{lower} {per} {pts_phrase(a_pts)}.")
    return scope(result) + (text[0].lower() + text[1:] if scope(result) else text)


def comparison_table(ids: list[str], results: dict[str, ToolResult], context) -> SummaryTable | None:
    """Metric | Oct | Nov | Change | % from the cited compare_periods and decompose_metric results."""
    picked = [(cid, results[cid]) for cid in ids
              if results[cid].tool in ("compare_periods", "decompose_metric") and results[cid].summary]
    if not picked:
        return None
    pair = (picked[0][1].args["period_a"], picked[0][1].args["period_b"])
    rows, labels, sources, driver = [], set(), [], ""

    def add(label, a, b, unit, cid):
        if label not in labels:
            labels.add(label)
            rows.append(comparison_row(label, a, b, unit))
        if cid not in sources:
            sources.append(cid)

    for cid, r in picked:
        if (r.args["period_a"], r.args["period_b"]) != pair:
            continue   # a different pair of periods belongs in its own table, not mixed in here
        if r.tool == "compare_periods":
            add(humanize(r.args["metric"]), r.summary["value_a"], r.summary["value_b"], r.summary.get("unit", ""), cid)
        else:
            total, count = r.args["total_metric"], r.args["count_metric"]
            unit = metric_unit(r, context)
            add(humanize(total), r.summary["total_a"], r.summary["total_b"], unit, cid)
            add(humanize(count_noun(count)), r.rows[0]["value_a"], r.rows[0]["value_b"], "count", cid)
            add(f"{humanize(total)} per {count_noun(count).rstrip('s')}", r.rows[1]["value_a"], r.rows[1]["value_b"],
                unit, cid)
            driver = driver or decompose_driver(r, context)
    a, b = period_labels(*pair)
    return SummaryTable(title=f"{a} vs {b}", header=["Metric", a, b, "Change", "%"], rows=rows,
                        numeric=[False, True, True, True, True], driver=driver, sources=sources)


def plural(dim: str) -> str:
    """'city' -> 'cities', 'category' -> 'categories', 'delivery partner' -> 'delivery partners'."""
    dim = dim.lower()
    if dim.endswith("y") and not dim.endswith(("ay", "ey", "oy", "uy")):
        return dim[:-1] + "ies"
    return dim if dim.endswith("s") else dim + "s"


def breakdown_driver(r: ToolResult, context) -> str:
    """
    Day 6: the story of a breakdown in points, written by code, e.g.
      'Revenue fell 6.7%. Pune alone took 10.0 pts off; the other cities together
       added 3.3 pts. Without Pune, revenue would have grown 4.0%.'
    Points of the starting total always add up to the headline %, so the reader
    never sees '149% of the change'.
    """
    s = r.summary
    if not r.rows:
        return ""
    metric = humanize(r.args["metric"])
    dim = humanize(r.args["dimension"].split(".")[-1]).lower()
    if s.get("top_contribution_pts") is None:   # not additive (an average): name the biggest mover only
        top = r.rows[0]
        return f"{scope(r)}{metric.lower() if scope(r) else metric} moved most in {top['segment']} ({format_change(top['pct_change'], 'percent')})."
    total, top, rest = s.get("total_pct_change"), s["top_contribution_pts"], s.get("others_contribution_pts")
    seg = s["top_segment"]
    opposite = (top or 0) * (rest or 0) < 0
    lead = f"{metric} {moved(total)}."
    if scope(r):
        lead = scope(r) + lead[0].lower() + lead[1:]
    if s.get("segments") == 1:
        return f"{lead} All of it sits in {seg}, the only {dim} in this slice of the data."
    text = f"{lead} {seg}{' alone' if opposite else ''} {pts_phrase(top)}; the other {plural(dim)} together {pts_phrase(rest)}."
    without = s.get("pct_change_without_top")
    if opposite and without is not None:
        verb = "grown" if without > 0 else "fallen"
        text += f" Without {seg}, {metric.lower()} would have {verb} {abs(without):.1f}%."
    top_row = r.rows[0]
    if "volume_effect" in top_row and top_row["change"]:
        unit = metric_unit(r, context)
        noun = count_noun(s.get("count_metric", "rows"))
        vol, val = top_row["volume_effect"], top_row["value_effect"]
        main = f"volume ({'fewer' if vol < 0 else 'more'} {noun}, {format_change(vol, unit)})"
        other = f"value per {noun.rstrip('s')} ({format_change(val, unit)})"
        if abs(val) > abs(vol):
            main, other = other.replace("value", "value", 1), main
        text += f" Most of {seg}'s change came from {main} rather than {other}."
    return text


def breakdown_table(cid: str, r: ToolResult, context) -> SummaryTable:
    """Segment | Oct 2026 | Nov 2026 | Change | % | Contribution (pts), biggest movers first."""
    unit = metric_unit(r, context)
    a, b = period_labels(r.args["period_a"], r.args["period_b"])
    dim = humanize(r.args["dimension"].split(".")[-1])
    pts = any(row.get("contribution_pts") is not None for row in r.rows)
    header = [dim, a, b, "Change", "%"] + (["Contribution (pts)"] if pts else [])
    rows = []
    for row in r.rows[:BREAKDOWN_ROWS]:
        cells = [str(row["segment"]), format_value(row["value_a"], unit), format_value(row["value_b"], unit),
                 format_change(row["change"], unit), format_change(row["pct_change"], "percent")]
        if pts:
            cells.append(format_pts(row.get("contribution_pts")))
        rows.append(cells)
    if pts and r.summary.get("total_a") is not None:
        rows.append(["Total", format_value(r.summary["total_a"], unit), format_value(r.summary["total_b"], unit),
                     format_change(r.summary["total_change"], unit),
                     format_change(r.summary["total_pct_change"], "percent"),
                     format_pts(r.summary["total_pct_change"])])
    note = f"Top {BREAKDOWN_ROWS} of {r.row_count} segments, by size of change." if r.row_count > BREAKDOWN_ROWS else ""
    if pts:
        note = (note + " " if note else "") + ("Contribution = each segment's change as points of the starting "
                                                "total; they add up to the total % change.")
    title = f"{humanize(r.args['metric'])} by {dim.lower()}" + (f" ({r.summary['filter']})" if r.summary.get("filter") else "")
    return SummaryTable(title=title, header=header, rows=rows, numeric=[False] + [True] * (len(header) - 1),
                        driver=breakdown_driver(r, context), note=note, sources=[cid])


def list_table(cid: str, r: ToolResult, context) -> SummaryTable:
    """Any other result: its first rows with numbers formatted (trend, top_n, run_sql, ...)."""
    if r.tool == "trend":
        header, keys = ["Period", humanize(r.args["metric"])], ["period", "value"]
        title = f"{humanize(r.args['metric'])} per {r.args.get('grain', 'period')}"
    elif r.tool == "top_n":
        header, keys = [humanize(r.args["dimension"].split(".")[-1]), humanize(r.args["metric"])], ["segment", "value"]
        if "share_pct" in r.columns:
            header, keys = header + ["Share of total"], keys + ["share_pct"]
        title = (f"{r.args.get('order', 'top').title()} {plural(humanize(r.args['dimension'].split('.')[-1]))} by "
                 f"{humanize(r.args['metric']).lower()}, {format_period(r.args.get('period', ''))}")
    else:
        keys = [c for c in r.columns if c not in ("small_sample",)][:6]
        header, title = [humanize(k) for k in keys], f"Result of {cid}"
    shown = r.rows[-LIST_ROWS:] if r.tool == "trend" else r.rows[:LIST_ROWS]
    formatted = formatted_rows(r, context, shown)
    if r.tool == "trend":
        for row in formatted:
            row["period"] = format_period(row.get("period", ""), r.args.get("grain", ""))
    rows = [[str(row.get(k, "")) for k in keys] for row in formatted]
    numeric = [any(isinstance(x.get(k), (int, float)) and not isinstance(x.get(k), bool) for x in shown) for k in keys]
    note = f"Showing {len(shown)} of {r.row_count} rows." if r.row_count > len(shown) else ""
    return SummaryTable(title=title, header=header, rows=rows, numeric=numeric, note=note, sources=[cid],
                        driver=list_driver(r, context))


def list_driver(r: ToolResult, context) -> str:
    """Day 6: the one line under a trend or a ranking, written by code from the tool's own summary."""
    s = r.summary
    unit = metric_unit(r, context)
    if r.tool == "trend" and s.get("peak_period"):
        g = r.args.get("grain", "")
        text = (f"{humanize(r.args['metric'])} peaked in {format_period(s['peak_period'], g)} "
                f"({format_value(s['peak_value'], unit)}); the biggest move was in "
                f"{format_period(s['biggest_move_period'], g)} ({format_change(s['biggest_move'], unit)}"
                + (f", {format_change(s['biggest_move_pct'], 'percent')}" if s.get("biggest_move_pct") is not None else "")
                + ").").replace("in w/c ", "in the week of ")
        if s.get("partial_periods_left_out"):
            text += " Part-covered periods at the edges are left out of this comparison."
        return scope(r) + (text[0].lower() + text[1:] if scope(r) else text)
    if r.tool == "top_n" and s.get("shown_share_pct") is not None and r.rows:
        dim = humanize(r.args["dimension"].split(".")[-1]).lower()
        first = r.rows[0]
        return (f"{first['segment']} is the largest at {format_value(first.get('share_pct'), 'percent')} of "
                f"{humanize(r.args['metric']).lower()}; the {len(r.rows)} {plural(dim)} shown make up "
                f"{format_value(s['shown_share_pct'], 'percent')}.")
    return ""


def finding_tables(finding, results: dict[str, ToolResult], context=None) -> list[SummaryTable]:
    """
    At most two readable tables for a finding: the period comparison (with the
    count-versus-average driver line) and the biggest segment breakdown. A
    finding that cites neither gets one table of its first cited result.
    """
    ids = [cid for cid in cited_ids(finding) if cid in results and not results[cid].error and results[cid].rows]
    tables = []
    comparison = comparison_table(ids, results, context)
    if comparison:
        tables.append(comparison)
    breakdown = next((cid for cid in ids if results[cid].tool == "breakdown_by"), None)
    if breakdown:
        tables.append(breakdown_table(breakdown, results[breakdown], context))
    if not tables:
        usable = [cid for cid in ids if results[cid].tool != "describe_table"]
        if usable:
            tables.append(list_table(usable[0], results[usable[0]], context))
    return tables


def table_html(t: SummaryTable) -> str:
    """
    A real HTML table with the styles written inline, so it pastes cleanly, borders
    and alignment included, into Google Docs, Sheets, Word and PowerPoint.

    Day 6 dark-mode fix: the text colour is no longer fixed to near-black. It is
    inherited from the page ("color:inherit"), so it is dark on a light page or
    document and light in the app's dark theme. Before, black text sat on Streamlit's
    dark background and the table looked empty. Muted text uses opacity instead of a
    grey, and the lines are a see-through grey, so both work on either background.
    """
    line = "rgba(128,128,128,0.35)"
    cell = f"padding:6px 12px;border-bottom:1px solid {line};font-size:14px;color:inherit;"
    head = "".join(
        f"<th style='{cell}text-align:{'right' if num else 'left'};opacity:0.75;font-weight:600;"
        f"border-bottom:1px solid rgba(128,128,128,0.6)'>{escape(h)}</th>" for h, num in zip(t.header, t.numeric))
    body = "".join(
        "<tr>" + "".join(
            f"<td style='{cell}text-align:{'right' if num else 'left'};"
            f"{'font-variant-numeric:tabular-nums;' if num else ''}"
            f"{'font-weight:600;' if row and row[0] == 'Total' else ''}"
            f"{'color:#D0603E;' if num and v.startswith('-') else ''}'>{escape(v)}</td>"
            for v, num in zip(row, t.numeric)) + "</tr>"
        for row in t.rows)
    lines = "".join(f"<p style='margin:6px 0 0;font-size:14px;color:inherit'><em>{escape(x)}</em></p>"
                    for x in [t.driver] if x)
    note = (f"<p style='margin:4px 0 0;font-size:12px;color:inherit;opacity:0.7'>{escape(t.note)}</p>"
            if t.note else "")
    return (f"<div class='summary-table' style='margin:8px 0 12px;color:inherit;font-family:Inter,Segoe UI,Helvetica,Arial,sans-serif'>"
            f"<table style='border-collapse:collapse;font-family:Inter,Segoe UI,Helvetica,Arial,sans-serif;"
            f"color:inherit;background:transparent'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
            f"{lines}{note}</div>")
