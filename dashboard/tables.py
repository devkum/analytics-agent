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

import re
from dataclasses import dataclass, field
from html import escape

from core.naming import is_abbreviation, label, learn, value_text, words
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
    kind: str = ""                      # Day 6: "losses" / "gains" tables are drawn side by side


def humanize(name: str) -> str:
    """avg_order_value -> Avg order value, mrr -> MRR (abbreviations stay in capitals, see core/naming.py)."""
    return label(name)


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


def effect_phrase(pts: float) -> str:
    """An effect on the total, in % of the starting total: -6.2 -> 'cut it by 6.2%', 0.3 -> 'added 0.3%'."""
    if pts is None:
        return "made no measurable difference"
    if abs(pts) < 0.05:
        return "made almost no difference"
    return f"cut it by {abs(pts):.1f}%" if pts < 0 else f"added {pts:.1f}%"


def share_text(pct) -> str:
    """95.37 -> '95%', 3.2 -> '3%', 0.4 -> 'under 1%'."""
    if pct is None:
        return "n/a"
    return "under 1%" if pct < 1 else f"{pct:.0f}%"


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
    Day 6, as % of the starting total, so the parts add up to the headline %:
    'Revenue fell 6.7%: fewer orders cut it by 6.2% and a lower revenue per order cut it by 0.5%.'
    """
    s, rows = result.summary, result.rows
    if not rows or not s.get("total_change"):
        return ""
    count_metric, total_metric = result.args.get("count_metric", ""), result.args.get("total_metric", "")
    noun = count_noun(count_metric)
    per = f"{words(total_metric)} per {noun.rstrip('s')}"
    fewer = "fewer" if (rows[0]["value_b"] or 0) < (rows[0]["value_a"] or 0) else "more"
    lower = "a lower" if (rows[1]["value_b"] or 0) < (rows[1]["value_a"] or 0) else "a higher"
    c_pts, a_pts = s.get("count_effect_pts"), s.get("average_effect_pts")
    joiner = " and " if (c_pts or 0) * (a_pts or 0) >= 0 else ", while "
    text = (f"{humanize(total_metric)} {moved(s.get('pct_change'))}: {fewer} {noun} {effect_phrase(c_pts)}"
            f"{joiner}{lower} {per} {effect_phrase(a_pts)}.")
    return scope(result) + (lower_first(text) if scope(result) else text)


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


def lower_first(text: str) -> str:
    """'Revenue fell' -> 'revenue fell' after 'Within Pune, ', but 'MRR fell' stays 'MRR fell'."""
    first = text.split(" ", 1)[0]
    return text if is_abbreviation(first.strip(".,;:")) else text[:1].lower() + text[1:]


def plural(dim: str) -> str:
    """'city' -> 'cities', 'category' -> 'categories', 'delivery partner' -> 'delivery partners'."""
    dim = words(dim)
    if dim.split()[-1:] and is_abbreviation(dim.split()[-1]):
        return dim + "s"   # SKU -> SKUs
    if dim.endswith("y") and not dim.endswith(("ay", "ey", "oy", "uy")):
        return dim[:-1] + "ies"
    return dim if dim.endswith("s") else dim + "s"


def breakdown_driver(r: ToolResult, context) -> str:
    """
    Day 6: the story of a breakdown, written by code, the way an analyst says it:
      'Revenue fell 6.4% (-5.62M). Of the revenue lost, 95% came from Pune; growth
       in other cities made back 38% of the losses. Without Pune, revenue would
       have grown 4.2%.'
    Losses and gains are split on their own, so each adds up to 100% and the
    reader never sees '149% of the change'.
    """
    s = r.summary
    if not r.rows:
        return ""
    unit = metric_unit(r, context)
    metric = humanize(r.args["metric"])
    dim = words(r.args["dimension"].split(".")[-1])
    if s.get("top_contribution_pts") is None:   # not additive (an average): name the biggest mover only
        top = r.rows[0]
        return f"{scope(r)}{words(r.args['metric']) if scope(r) else metric} moved most in {top['segment']} ({format_change(top['pct_change'], 'percent')})."
    total = s.get("total_pct_change")
    lead = f"{metric} {moved(total)}"
    if s.get("total_change"):
        lead += f" ({format_change(s['total_change'], unit)})"
    lead += "."
    if scope(r):
        lead = scope(r) + lower_first(lead)
    if s.get("segments") == 1:
        return f"{lead} All of it sits in {s['top_segment']}, the only {dim} in this slice of the data."

    fell = (s.get("total_change") or 0) < 0
    side, other = ("losses", "gains") if fell else ("gains", "losses")
    rows = [row for row in r.rows if row.get(f"share_of_{side}_pct") is not None]
    if not rows:
        return lead
    word = words(r.args["metric"])
    first = rows[0]
    if len(rows) == 1:
        text = f"{lead} All of the {word} {'lost' if fell else 'gained'} came from {first['segment']}"
    else:
        text = (f"{lead} Of the {word} {'lost' if fell else 'gained'}, "
                f"{share_text(first[f'share_of_{side}_pct'])} came from {first['segment']}")
        if first[f"share_of_{side}_pct"] < 80 and len(rows) > 1:
            text += f" and {share_text(rows[1][f'share_of_{side}_pct'])} from {rows[1]['segment']}"
    offset = s.get("gains_offset_losses_pct") if fell else s.get("losses_offset_gains_pct")
    if offset:
        verb = "growth in other" if fell else "falls in other"
        back = "made back" if fell else "took back"
        text += f"; {verb} {plural(dim)} {back} {share_text(offset)} of the {side}."
    else:
        text += f". Every {dim} {'fell' if fell else 'grew'}."
    without = s.get("pct_change_without_top")
    opposite = (s.get("top_contribution_pts") or 0) * (s.get("others_contribution_pts") or 0) < 0
    if opposite and without is not None and s.get("top_segment") == first["segment"]:
        verb = "grown" if without > 0 else "fallen"
        text += f" Without {first['segment']}, {word} would have {verb} {abs(without):.1f}%."
    top_row = r.rows[0]
    if "volume_effect" in top_row and top_row["change"]:
        noun = count_noun(s.get("count_metric", "rows"))
        vol, val = top_row["volume_effect"], top_row["value_effect"]
        main = f"volume ({'fewer' if vol < 0 else 'more'} {noun}, {format_change(vol, unit)})"
        rest = f"value per {noun.rstrip('s')} ({format_change(val, unit)})"
        if abs(val) > abs(vol):
            main, rest = rest, main
        text += f" Most of {top_row['segment']}'s change came from {main} rather than {rest}."
    return text


def other_label(n: int, dim: str) -> str:
    return f"Other ({n} {plural(dim) if n != 1 else words(dim)})"


def breakdown_table(cid: str, r: ToolResult, context) -> SummaryTable:
    """
    Segment | Oct 2026 | Nov 2026 | Change | % change | Effect on total, biggest movers first.
    Day 6: when segments are left out, an "Other (n cities)" row keeps the rows adding up to the Total.
    """
    unit = metric_unit(r, context)
    a, b = period_labels(r.args["period_a"], r.args["period_b"])
    dim = humanize(r.args["dimension"].split(".")[-1])
    effect = any(row.get("contribution_pts") is not None for row in r.rows)
    header = [dim, a, b, "Change", "% change"] + (["Effect on total"] if effect else [])
    total_known = effect and r.summary.get("total_a") is not None
    shown = r.rows[:BREAKDOWN_ROWS - 1] if total_known and r.row_count > BREAKDOWN_ROWS else r.rows[:BREAKDOWN_ROWS]
    rows = []
    for row in shown:
        cells = [value_text(row["segment"]), format_value(row["value_a"], unit), format_value(row["value_b"], unit),
                 format_change(row["change"], unit), format_change(row["pct_change"], "percent")]
        if effect:
            cells.append(format_pts(row.get("contribution_pts")))
        rows.append(cells)
    if total_known:
        s = r.summary
        left = r.row_count - len(shown)
        if left > 0:
            oa = s["total_a"] - sum(row["value_a"] or 0 for row in shown)
            ob = s["total_b"] - sum(row["value_b"] or 0 for row in shown)
            rows.append([other_label(left, dim), format_value(oa, unit), format_value(ob, unit),
                         format_change(ob - oa, unit), format_change(pct_change(oa, ob), "percent"),
                         format_pts(round((ob - oa) / s["total_a"] * 100, 2) if s["total_a"] else None)])
        rows.append(["Total", format_value(s["total_a"], unit), format_value(s["total_b"], unit),
                     format_change(s["total_change"], unit), format_change(s["total_pct_change"], "percent"),
                     format_pts(s["total_pct_change"])])
    note = ""
    if effect:
        note = ("Effect on total = each segment's change as a % of the starting total, so the rows add up to the "
                "total % change.")
    title = f"{humanize(r.args['metric'])} by {words(r.args['dimension'].split('.')[-1])}" + (f" ({r.summary['filter']})" if r.summary.get("filter") else "")
    return SummaryTable(title=title, header=header, rows=rows, numeric=[False] + [True] * (len(header) - 1),
                        driver=breakdown_driver(r, context), note=note, sources=[cid])


def split_table(cid: str, r: ToolResult, context, side: str) -> SummaryTable | None:
    """
    Day 6 (Devansh's rule): "Where the losses came from" or "Where the gains came from".
      City      Change    Share of losses
      Pune      -8.69M    95%
      Chennai   -292K     3%
      Delhi     -131K     1%
      Total     -9.11M    100%
    Only the segments that moved that way, so the shares always add up to 100%.
    """
    s = r.summary
    key = f"share_of_{side}_pct"
    gross = s.get("gross_loss" if side == "losses" else "gross_gain")
    rows_in = [row for row in r.rows if row.get(key) is not None]
    if not rows_in or not gross:
        return None
    unit = metric_unit(r, context)
    dim = humanize(r.args["dimension"].split(".")[-1])
    count = s.get("falling_segments" if side == "losses" else "growing_segments", len(rows_in))
    shown = rows_in[:BREAKDOWN_ROWS - 1] if count > BREAKDOWN_ROWS else rows_in[:BREAKDOWN_ROWS]
    sign = -1 if side == "losses" else 1
    rows = [[value_text(row["segment"]), format_change(row["change"], unit), share_text(row[key])] for row in shown]
    left = count - len(shown)
    if left > 0:
        rest = gross - sum(abs(row["change"]) for row in shown)
        rows.append([other_label(left, dim), format_change(sign * rest, unit), share_text(rest / gross * 100)])
    rows.append(["Total", format_change(sign * gross, unit), "100%"])
    word = "lost" if side == "losses" else "gained"
    a, b = period_labels(r.args["period_a"], r.args["period_b"])
    return SummaryTable(title=f"Where the {side} came from", header=[dim, "Change", f"Share of {side}"],
                        rows=rows, numeric=[False, True, True], sources=[cid], kind=side,
                        note=f"{label(plural(words(r.args['dimension'].split('.')[-1])))} whose {words(r.args['metric'])} "
                             f"{'fell' if side == 'losses' else 'grew'}, {a} to {b}; share of all {words(r.args['metric'])} {word}.")


SUMMARY_FROM = 6   # a trend with more points than this gets a summary table, not a list


def trend_table(cid: str, r: ToolResult, context) -> SummaryTable | None:
    """
    A trend as the three or four rows a reader wants, not a list of near-identical numbers:
                      Week                   Sessions   Change
      Start           5–11 Oct 2026          194K
      Biggest move    19–25 Oct 2026         183K       -5.7% vs week before
      Latest          30 Nov – 6 Dec 2026    182K       -6.2% vs start
    Peak and low are added when they are not already the start or the latest.
    The chart above it shows every period.
    """
    s = r.summary
    if not s.get("first_period") or not s.get("biggest_move_period"):
        return None
    partial = set(s.get("partial_periods_left_out", []))
    points = [row for row in r.rows if row.get("period") not in partial and is_number(row.get("value"))]
    if len(points) <= SUMMARY_FROM:
        return None
    unit, g = metric_unit(r, context), r.args.get("grain", "")
    value_of = {str(row["period"]): row["value"] for row in points}
    start = s["first_value"]
    picks = [("Start", s["first_period"], "")]
    for name, period in (("Peak", s.get("peak_period")), ("Low", s.get("low_period"))):
        if period and str(period) not in (str(s["first_period"]), str(s["last_period"])):
            picks.append((name, period, "start"))
    picks.append(("Biggest move", s["biggest_move_period"], "previous"))
    picks.append(("Latest", s["last_period"], "start"))
    order = {str(row["period"]): i for i, row in enumerate(points)}
    merged: dict[str, list] = {}
    for name, period, against in picks:
        key = str(period)
        if key in merged:
            merged[key][0] += f" ({name.lower()})"
            if against == "previous":
                merged[key][2] = "previous"
            continue
        merged[key] = [name, period, against]
    grain_word = {"week": "week", "day": "day", "month": "month"}.get(g, "period")
    rows = []
    for key in sorted(merged, key=lambda k: order.get(k, 0)):
        name, period, against = merged[key]
        value = value_of.get(key)
        if against == "previous":
            change = f"{format_change(s.get('biggest_move_pct'), 'percent')} vs {grain_word} before"
        elif against == "start":
            change = f"{format_change(pct_change(start, value), 'percent')} vs start"
        else:
            change = ""
        rows.append([name, format_period(period, g), format_value(value, unit), change])
    header = ["", label(grain_word), humanize(r.args["metric"]), "Change"]
    return SummaryTable(title=f"{humanize(r.args['metric'])} per {grain_word}", header=header, rows=rows,
                        numeric=[False, False, True, True], sources=[cid], driver=list_driver(r, context),
                        note=f"Every {grain_word} is in the chart."
                             + (" Part-covered periods at the edges are left out." if partial else ""))


PERIOD_WORDS = ("period", "window", "month", "week", "date", "year", "quarter", "when", "before", "after", "phase")
NOT_ADDITIVE = ("avg", "average", "mean", "rate", "pct", "percent", "share", "ratio", "median", "per_")


def _period_order(values: list[str]) -> list[str]:
    """Two period labels in time order: 'Before ...' first, otherwise dates or text sorted."""
    low = [str(v).lower() for v in values]
    if any(x.startswith(("before", "pre", "earlier", "previous")) for x in low):
        return sorted(values, key=lambda v: 0 if str(v).lower().startswith(("before", "pre", "earlier", "previous")) else 1)
    return sorted(values, key=str)


def pivot_table(cid: str, r: ToolResult, context) -> SummaryTable | None:
    """
    A long result (one row per category and period) turned into the comparison layout people expect:
      status     win  n                 Order status   Before 1 Nov   From 1 Nov   Change   % change
      cancelled  A    9        ->        Cancelled      9              3            -6       -66.7%
      cancelled  B    3                  ...
    Applies when a result has two text columns, one of them with exactly two values (the periods),
    and one number.
    """
    if not r.rows or len(r.columns) != 3:
        return None
    nums = [c for c in r.columns if all(is_number(row.get(c)) or row.get(c) is None for row in r.rows)]
    texts = [c for c in r.columns if c not in nums]
    if len(nums) != 1 or len(texts) != 2:
        return None
    two = [c for c in texts if len({str(row.get(c)) for row in r.rows}) == 2]
    if not two:
        return None
    period = next((c for c in two if any(w in c.lower() for w in PERIOD_WORDS)), two[-1])
    category = next(c for c in texts if c != period)
    measure = nums[0]
    a, b = _period_order(list({str(row.get(period)) for row in r.rows}))
    cells: dict[str, dict[str, float]] = {}
    for row in r.rows:
        cells.setdefault(str(row.get(category)), {})[str(row.get(period))] = row.get(measure)
    unit = "count" if not any(w in measure.lower() for w in NOT_ADDITIVE) else ""
    out = []
    ordered = sorted(cells, key=lambda k: -abs((cells[k].get(a) or 0)))
    for key in ordered:
        va, vb = cells[key].get(a), cells[key].get(b)
        change = None if va is None or vb is None else vb - va
        out.append([value_text(key), format_value(va, unit), format_value(vb, unit), format_change(change, unit),
                    format_change(pct_change(va, vb), "percent")])
    if unit == "count":
        ta = sum(cells[k].get(a) or 0 for k in cells)
        tb = sum(cells[k].get(b) or 0 for k in cells)
        out.append(["Total", format_value(ta, unit), format_value(tb, unit), format_change(tb - ta, unit),
                    format_change(pct_change(ta, tb), "percent")])
    grain = "week" if "week" in period.lower() else "month" if "month" in period.lower() else "date"
    header = [label(category)] + [format_period(x[:10], grain) if ISO_DATE.match(x) else value_text(x) for x in (a, b)] \
        + ["Change", "% change"]
    title = r.args.get("title") or f"{label(measure)} by {words(category)}"
    return SummaryTable(title=title, header=header, rows=out, numeric=[False, True, True, True, True],
                        sources=[cid], note=f"{label(measure)}.")


ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]00:00(:00)?)?$")


def list_table(cid: str, r: ToolResult, context) -> SummaryTable:
    """Any other result: its first rows with numbers formatted (trend, top_n, run_sql, ...)."""
    if r.tool == "trend":
        summary = trend_table(cid, r, context)
        if summary:
            return summary
        header, keys = ["Period", humanize(r.args["metric"])], ["period", "value"]
        title = f"{humanize(r.args['metric'])} per {r.args.get('grain', 'period')}"
    elif r.tool == "top_n":
        header, keys = [humanize(r.args["dimension"].split(".")[-1]), humanize(r.args["metric"])], ["segment", "value"]
        if "share_pct" in r.columns:
            header, keys = header + ["Share of total"], keys + ["share_pct"]
        title = (f"{r.args.get('order', 'top').title()} {plural(humanize(r.args['dimension'].split('.')[-1]))} by "
                 f"{words(r.args['metric'])}, {format_period(r.args.get('period', ''))}")
    else:
        pivot = pivot_table(cid, r, context)
        if pivot:
            return pivot
        keys = [c for c in r.columns if c not in ("small_sample",)][:6]
        header, title = [humanize(k) for k in keys], r.args.get("title") or humanize(r.tool)
    rows_in = r.rows
    if r.tool == "trend":   # Day 6: a part-covered edge period (a 2-day week) would look like a collapse
        partial = set(r.summary.get("partial_periods_left_out", []))
        rows_in = [row for row in r.rows if row.get("period") not in partial]
    shown = rows_in[-LIST_ROWS:] if r.tool == "trend" else rows_in[:LIST_ROWS]
    formatted = formatted_rows(r, context, shown)
    if r.tool == "trend":
        for row in formatted:
            row["period"] = format_period(row.get("period", ""), r.args.get("grain", ""))
    if r.tool not in ("trend", "top_n"):   # dates from a query read as people say them: '5–11 Oct 2026'
        for i, k in enumerate(keys):
            grain = "week" if "week" in k.lower() else "month" if "month" in k.lower() else "date"
            if any(ISO_DATE.match(str(row.get(k, ""))) for row in formatted):
                for row in formatted:
                    if ISO_DATE.match(str(row.get(k, ""))):
                        row[k] = format_period(str(row[k])[:10], grain)
                if grain == "week":
                    header[i] = re.sub(r"\s*(start|starting|begin|beginning)$", "", header[i], flags=re.I) or "Week"
    rows = [[value_text(row.get(k, "")) for k in keys] for row in formatted]
    numeric = [any(isinstance(x.get(k), (int, float)) and not isinstance(x.get(k), bool) for x in shown) for k in keys]
    note = f"Showing {len(shown)} of {r.row_count} rows." if r.row_count > len(shown) else ""
    if len(rows_in) < len(r.rows):
        note = (note + " " if note else "") + "Part-covered periods at the edges are left out."
    return SummaryTable(title=title, header=header, rows=rows, numeric=numeric, note=note, sources=[cid],
                        driver=list_driver(r, context))


def list_driver(r: ToolResult, context) -> str:
    """Day 6: the one line under a trend or a ranking, written by code from the tool's own summary."""
    s = r.summary
    unit = metric_unit(r, context)
    if r.tool == "trend" and s.get("peak_period"):
        g = r.args.get("grain", "")
        week = "the week of " if g == "week" else ""
        text = f"{humanize(r.args['metric'])} {moved(s.get('overall_pct_change'))}"
        if s.get("first_period") and s.get("last_period"):
            text += f" between {format_period(s['first_period'], g)} and {format_period(s['last_period'], g)}"
        text += (f". The biggest move came in {week}{format_period(s['biggest_move_period'], g)} "
                 f"({format_change(s['biggest_move'], unit)}"
                 + (f", {format_change(s['biggest_move_pct'], 'percent')}" if s.get("biggest_move_pct") is not None else "")
                 + ").")
        if str(s["peak_period"]) not in (str(s.get("first_period")), str(s.get("last_period"))):
            text += f" It peaked at {format_value(s['peak_value'], unit)} in {week}{format_period(s['peak_period'], g)}."
        return scope(r) + (lower_first(text) if scope(r) else text)
    if r.tool == "top_n" and s.get("shown_share_pct") is not None and r.rows:
        dim = words(r.args["dimension"].split(".")[-1])
        first = r.rows[0]
        return (f"{first['segment']} is the largest at {format_value(first.get('share_pct'), 'percent')} of "
                f"{words(r.args['metric'])}; the {len(r.rows)} {plural(dim)} shown make up "
                f"{format_value(s['shown_share_pct'], 'percent')}.")
    return ""


def finding_tables(finding, results: dict[str, ToolResult], context=None) -> list[SummaryTable]:
    """
    At most two readable tables for a finding: the period comparison (with the
    count-versus-average driver line) and the biggest segment breakdown. A
    finding that cites neither gets one table of its first cited result.
    """
    learn(context)
    ids = [cid for cid in cited_ids(finding) if cid in results and not results[cid].error and results[cid].rows]
    tables = []
    comparison = comparison_table(ids, results, context)
    if comparison:
        tables.append(comparison)
    breakdown = next((cid for cid in ids if results[cid].tool == "breakdown_by"), None)
    if breakdown:
        r = results[breakdown]
        tables.append(breakdown_table(breakdown, r, context))
        # Day 6: the two questions everyone asks next, answered every time.
        for side in ("losses", "gains"):
            t = split_table(breakdown, r, context, side)
            if t:
                tables.append(t)
    # Day 7: a statistical check the finding cites gets its own small table ("Is the change real?").
    from dashboard.stats_tables import stats_table
    for cid in ids:
        if len(tables) >= 4:
            break
        extra = stats_table(cid, results[cid], context)
        if extra:
            tables.append(extra)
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
            f"{'color:#A8500A;' if num and v.startswith('-') else ''}'>{escape(v)}</td>"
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


def tables_html(tables: list[SummaryTable]) -> str:
    """
    Day 6: a finding's tables as HTML, with the "Where the losses came from" and
    "Where the gains came from" tables side by side, each under its own small title.
    """
    out, i = [], 0
    while i < len(tables):
        t = tables[i]
        if t.kind:
            group = [t]
            while i + 1 < len(tables) and tables[i + 1].kind and len(group) < 2:
                i += 1
                group.append(tables[i])
            cells = "".join(
                f"<div style='flex:1 1 260px;min-width:240px'><p style='margin:4px 0;font-size:13px;font-weight:600;"
                f"color:inherit;opacity:0.85'>{escape(g.title)}</p>{table_html(g)}</div>" for g in group)
            out.append(f"<div style='display:flex;flex-wrap:wrap;gap:24px'>{cells}</div>")
        else:
            out.append(table_html(t))
        i += 1
    return "".join(out)
