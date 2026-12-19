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
from datetime import date
from html import escape

from core.formatting import format_change, format_value
from schemas.context import DatasetContext
from tools.base import ToolResult, pct_change

COUNT_COLUMNS = {"row_count", "rows_a", "rows_b", "rows", "n"}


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

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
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
    """'2026-10', '2026-11' -> 'Oct', 'Nov' (with the year only when the years differ)."""
    def parse(text):
        try:
            year, month = (int(x) for x in text.split("-"))
            return date(year, month, 1)
        except (ValueError, AttributeError):
            return None
    da, db = parse(a), parse(b)
    if da is None or db is None:
        return a, b
    if da.year == db.year:
        return MONTHS[da.month - 1], MONTHS[db.month - 1]
    return f"{MONTHS[da.month - 1]} {da.year}", f"{MONTHS[db.month - 1]} {db.year}"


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


def decompose_driver(result: ToolResult, context) -> str:
    """'92% of the drop came from fewer orders and 8% from a lower revenue per order.'"""
    s, rows = result.summary, result.rows
    if not rows or not s.get("total_change"):
        return ""
    count_metric, total_metric = result.args.get("count_metric", ""), result.args.get("total_metric", "")
    noun = count_noun(count_metric)
    per = f"{humanize(total_metric).lower()} per {noun.rstrip('s')}"
    fewer = "fewer" if (rows[0]["value_b"] or 0) < (rows[0]["value_a"] or 0) else "more"
    lower = "a lower" if (rows[1]["value_b"] or 0) < (rows[1]["value_a"] or 0) else "a higher"
    share_count, share_avg = rows[0].get("share_of_change_pct"), rows[1].get("share_of_change_pct")
    direction = "drop" if s["total_change"] < 0 else "rise"
    if share_count is not None and share_avg is not None and 0 <= share_count <= 100 and 0 <= share_avg <= 100:
        return (f"{share_count:.0f}% of the {direction} came from {fewer} {noun} "
                f"and {share_avg:.0f}% from {lower} {per}.")
    unit = next((m.unit for m in (context.metrics if context else []) if m.name == total_metric), "")
    return (f"{fewer.capitalize()} {noun} moved {humanize(total_metric).lower()} by "
            f"{format_change(s['count_effect'], unit)}; {lower} {per} moved it by "
            f"{format_change(s['average_effect'], unit)}.")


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


def breakdown_table(cid: str, r: ToolResult, context) -> SummaryTable:
    """Segment | Oct | Nov | Change | % | Share of change, biggest movers first."""
    unit = metric_unit(r, context)
    a, b = period_labels(r.args["period_a"], r.args["period_b"])
    dim = humanize(r.args["dimension"].split(".")[-1])
    shares = any(row.get("share_of_change_pct") is not None for row in r.rows)
    header = [dim, a, b, "Change", "%"] + (["Share of change"] if shares else [])
    rows = []
    for row in r.rows[:BREAKDOWN_ROWS]:
        cells = [str(row["segment"]), format_value(row["value_a"], unit), format_value(row["value_b"], unit),
                 format_change(row["change"], unit), format_change(row["pct_change"], "percent")]
        if shares:
            cells.append(format_value(row.get("share_of_change_pct"), "percent"))
        rows.append(cells)
    driver = ""
    top = [row for row in r.rows if row.get("share_of_change_pct") is not None]
    if top:
        first, share = top[0]["segment"], top[0]["share_of_change_pct"]
        if share > 100:   # one segment moved more than the total: the others partly made up for it
            driver = (f"{first}'s change is {share:.0f}% of the net change, because other "
                      f"{dim.lower()} values moved the other way.")
        else:
            driver = f"{first} accounts for {share:.0f}% of the change"
            if len(top) >= 3 and all(x["share_of_change_pct"] > 0 for x in top[:3]):
                driver += f"; the top 3 together for {sum(x['share_of_change_pct'] for x in top[:3]):.0f}%"
            driver += "."
    note = f"Top {BREAKDOWN_ROWS} of {r.row_count} segments, by size of change." if r.row_count > BREAKDOWN_ROWS else ""
    return SummaryTable(title=f"{humanize(r.args['metric'])} by {dim.lower()}", header=header, rows=rows,
                        numeric=[False] + [True] * (len(header) - 1), driver=driver, note=note, sources=[cid])


def list_table(cid: str, r: ToolResult, context) -> SummaryTable:
    """Any other result: its first rows with numbers formatted (trend, top_n, run_sql, ...)."""
    if r.tool == "trend":
        header, keys = ["Period", humanize(r.args["metric"])], ["period", "value"]
        title = f"{humanize(r.args['metric'])} per {r.args.get('grain', 'period')}"
    elif r.tool == "top_n":
        header, keys = [humanize(r.args["dimension"].split(".")[-1]), humanize(r.args["metric"])], ["segment", "value"]
        title = f"{r.args.get('order', 'top').title()} {r.args['dimension']} by {r.args['metric']}, {r.args.get('period', '')}"
    else:
        keys = [c for c in r.columns if c not in ("small_sample",)][:6]
        header, title = [humanize(k) for k in keys], f"Result of {cid}"
    shown = r.rows[-LIST_ROWS:] if r.tool == "trend" else r.rows[:LIST_ROWS]
    formatted = formatted_rows(r, context, shown)
    rows = [[str(row.get(k, "")) for k in keys] for row in formatted]
    numeric = [any(isinstance(x.get(k), (int, float)) and not isinstance(x.get(k), bool) for x in shown) for k in keys]
    note = f"Showing {len(shown)} of {r.row_count} rows." if r.row_count > len(shown) else ""
    return SummaryTable(title=title, header=header, rows=rows, numeric=numeric, note=note, sources=[cid])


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
    """
    cell = "padding:6px 12px;border-bottom:1px solid #e6e6e6;font-size:14px;"
    head = "".join(
        f"<th style='{cell}text-align:{'right' if num else 'left'};color:#666;font-weight:600;"
        f"border-bottom:1px solid #bdbdbd'>{escape(h)}</th>" for h, num in zip(t.header, t.numeric))
    body = "".join(
        "<tr>" + "".join(
            f"<td style='{cell}text-align:{'right' if num else 'left'};"
            f"{'font-variant-numeric:tabular-nums;' if num else ''}"
            f"{'color:#ec4647;' if num and v.startswith('-') else ''}'>{escape(v)}</td>"
            for v, num in zip(row, t.numeric)) + "</tr>"
        for row in t.rows)
    lines = "".join(f"<p style='margin:6px 0 0;font-size:14px'><em>{escape(x)}</em></p>" for x in [t.driver] if x)
    note = f"<p style='margin:4px 0 0;font-size:12px;color:#666'>{escape(t.note)}</p>" if t.note else ""
    return (f"<div class='summary-table' style='margin:8px 0 12px'>"
            f"<table style='border-collapse:collapse;font-family:Inter,Segoe UI,Helvetica,Arial,sans-serif;"
            f"color:#191919'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>{lines}{note}</div>")
