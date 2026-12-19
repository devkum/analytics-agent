"""
tools/generic.py: analysis tools that work on ANY dataset.

None of these functions knows about orders, revenue or cities. They take
names (a metric, a dimension, a period), look them up in the approved
semantic layer, build SQL, run it read-only, and do any arithmetic (changes,
shares) in Python. That is the "code calculates" half of the design.

Each tool returns a ToolResult (tools/base.py) with the numbers AND the exact
SQL that produced them, so every number can be traced.

  describe_table   what's in a table: columns, roles, row count, sample rows
  run_sql          any read-only SELECT (the escape hatch), through the guard
  compare_periods  a metric in period A vs period B
  breakdown_by     that change split by a dimension, with each segment's contribution
                   in percentage points (Day 6), optionally split into volume and value
  decompose_metric total = count x average: was it fewer orders or smaller ones?
  trend            a metric over time (day, week or month), with its turning points (Day 6)

Day 6: every tool that reads a metric takes optional filters, e.g.
{"city": "Pune"}, so the agent can drill in: "within Pune, which delivery
partner fell?" That is how an analyst separates a cause from a coincidence.
  distribution     percentiles and a histogram of a measure
  top_n            the top (or bottom) segments by a metric
"""

from typing import Literal

import duckdb

import config
from schemas.context import DatasetContext
from tools.base import (
    ToolError, ToolResult, contribution_pts, filters_label, get_dimension, get_metric, metric_base_sql,
    parse_filters, parse_period, pct_change, period_filter, q, resolve_table, run_query, time_column,
)

NO_DATA = "No rows matched these filters, so there is no evidence either way."
BLANK = "(blank)"   # Day 6: rows with no value for a dimension, shown as their own segment


def describe_table(con: duckdb.DuckDBPyConnection, context: DatasetContext, table: str) -> ToolResult:
    args = {"table": table}
    known = [t.table for t in context.tables]
    if table not in known:
        raise ToolError(f"Unknown table '{table}'. Tables: {', '.join(known)}.")
    source = resolve_table(con, table)
    info = context.table(table)
    roles = {c.column: c for c in context.columns if c.table == table}
    _, samples, sample_sql = run_query(con, f"SELECT * FROM {source} LIMIT 5")
    total = con.execute(f"SELECT COUNT(*) FROM {source}").fetchone()[0]
    rows = [
        {"column": name, "type": dtype,
         "role": roles[name].role if name in roles else "",
         "description": roles[name].description if name in roles else ""}
        for name, dtype, *_ in con.execute(f"DESCRIBE {source}").fetchall()
    ]
    return ToolResult(
        tool="describe_table", args=args,
        summary={"table": source, "rows": total, "grain": info.grain, "time_column": info.time_column,
                 "sample_rows": samples},
        columns=["column", "type", "role", "description"], rows=rows, row_count=len(rows),
        sql=[sample_sql], tables_used=[source],
    )


# Column names a person can't read. The table a reviewer sees uses the query's own column
# names, so a custom query must name its columns in words ("orders", "period"), not "n" or "win".
CRYPTIC = {"n", "cnt", "ct", "num", "val", "v", "x", "y", "c", "k", "win", "grp", "agg", "tmp", "col", "res",
           "a", "b", "t", "s", "m", "d", "p", "q", "r", "w", "f", "g", "h", "z", "sum", "avg", "count", "max", "min"}


def cryptic_columns(columns: list[str]) -> list[str]:
    """Output columns a reader could not understand: one or two letters, or a code word like 'cnt'."""
    return [c for c in columns if c.lower() in CRYPTIC or len(c) <= 2 or c.lower().startswith(("count_star", "sum(", "count("))]


def run_sql(con: duckdb.DuckDBPyConnection, context: DatasetContext, sql: str, title: str = "") -> ToolResult:
    columns, rows, ran = run_query(con, sql)
    bad = cryptic_columns(columns)
    if bad:
        raise ToolError(
            f"Rename these output columns so a reader understands them without the SQL: {', '.join(bad)}. Use "
            f"words, e.g. COUNT(*) AS orders, and label periods with real dates ('Before 1 Nov 2026'), not A/B.")
    return ToolResult(
        tool="run_sql", args={"sql": sql, "title": title}, columns=columns, rows=rows[: config.TOOL_MAX_ROWS],
        row_count=len(rows), sql=[ran],
        note=NO_DATA if not rows else (
            f"Showing {config.TOOL_MAX_ROWS} of {len(rows)} rows." if len(rows) > config.TOOL_MAX_ROWS else ""),
    )


def _metric_value(con, context, metric, period: str, filters=None) -> tuple[float | None, int, str, list[str], str]:
    """One metric over one period: (value, rows counted, label, tables, sql)."""
    start, end, label = parse_period(period)
    base, tables = metric_base_sql(con, context, metric, filters=filters)
    where = period_filter(metric, time_column(context, metric), start, end, filters)
    _, rows, ran = run_query(con, f"{base} SELECT {metric.expression} AS value, COUNT(*) AS row_count FROM base WHERE {where}")
    return rows[0]["value"], rows[0]["row_count"], label, tables, ran


def _with_filters(args: dict, summary: dict, filters) -> None:
    """Record the filters in the args and summary, so every table and chart can say 'Pune only'."""
    if filters:
        summary["filter"] = filters_label(filters)


def compare_periods(con: duckdb.DuckDBPyConnection, context: DatasetContext,
                    metric: str, period_a: str, period_b: str, filters: dict | None = None) -> ToolResult:
    m = get_metric(context, metric)
    fs = parse_filters(context, filters)
    a, rows_a, label_a, tables, sql_a = _metric_value(con, context, m, period_a, fs)
    b, rows_b, label_b, _, sql_b = _metric_value(con, context, m, period_b, fs)
    change = None if a is None or b is None else round(b - a, 4)
    args = {"metric": metric, "period_a": period_a, "period_b": period_b, "filters": filters}
    summary = {"metric": metric, "unit": m.unit, "value_a": a, "value_b": b,
               "change": change, "pct_change": pct_change(a, b)}
    _with_filters(args, summary, fs)
    return ToolResult(
        tool="compare_periods", args=args, summary=summary,
        columns=["period", "value", "row_count"],
        rows=[{"period": label_a, "value": a, "row_count": rows_a}, {"period": label_b, "value": b, "row_count": rows_b}],
        row_count=2, sql=[sql_a, sql_b], tables_used=tables,
        note=NO_DATA if rows_a == 0 and rows_b == 0 else "",
    )


def _segments(con, context, m, dimension: str, period_a: str, period_b: str, filters=None):
    """Metric value per segment in both periods, joined side by side."""
    dim = get_dimension(context, dimension)
    a_start, a_end, label_a = parse_period(period_a)
    b_start, b_end, label_b = parse_period(period_b)
    t = time_column(context, m)
    base, tables = metric_base_sql(con, context, m, dim, filters)
    sql = (
        f"{base}, "
        f"a AS (SELECT segment, {m.expression} AS value, COUNT(*) AS row_count FROM base "
        f"WHERE {period_filter(m, t, a_start, a_end, filters)} GROUP BY segment), "
        f"b AS (SELECT segment, {m.expression} AS value, COUNT(*) AS row_count FROM base "
        f"WHERE {period_filter(m, t, b_start, b_end, filters)} GROUP BY segment) "
        f"SELECT COALESCE(a.segment, b.segment) AS segment, a.value AS value_a, b.value AS value_b, "
        f"a.row_count AS rows_a, b.row_count AS rows_b "
        f"FROM a FULL OUTER JOIN b ON a.segment IS NOT DISTINCT FROM b.segment"
    )
    _, rows, ran = run_query(con, sql)
    for r in rows:
        if r["segment"] is None:
            r["segment"] = BLANK   # rows with no value for the dimension, shown as one segment
    return rows, ran, tables, label_a, label_b


def find_count_metric(context: DatasetContext, total) -> str | None:
    """
    The count that goes with a total, for 'count x average': an additive metric on the
    same table and filter whose unit is a count (orders for revenue, invoices for MRR).
    """
    candidates = [m for m in context.metrics if m.name != total.name and m.additive and m.table == total.table
                  and (m.unit or "").lower() in ("count", "number", "orders", "#")]
    candidates.sort(key=lambda m: (m.filter != total.filter, "distinct" in m.expression.lower()))
    return candidates[0].name if candidates else None


def breakdown_by(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, dimension: str,
                 period_a: str, period_b: str, filters: dict | None = None,
                 count_metric: str | None = None) -> ToolResult:
    """
    Which segments drove the change? For each segment: value in A, value in B,
    change, % change, and (for additive metrics, Day 6) its contribution in
    percentage points of the starting total (shown to people as "effect on total,
    %"). Contributions add up to the total % change. The summary also says what
    the change would have been without the biggest mover ("without Pune, revenue
    would have grown 4.1%").

    Losses and gains are also split on their own: each falling segment's share
    of all the losses (share_of_losses_pct, adds to 100%) and each growing
    segment's share of all the gains, plus how much of the losses the gains made
    back. "Of the revenue lost, 95% came from Pune; growth elsewhere made back 38%."

    With count_metric (e.g. order_count), each segment's change is also split
    into a volume effect (fewer orders) and a value effect (smaller orders), in
    the same query family, so the two always add up to the segment's change.
    """
    m = get_metric(context, metric)
    fs = parse_filters(context, filters)
    rows, ran, tables, label_a, label_b = _segments(con, context, m, dimension, period_a, period_b, fs)
    sql = [ran]

    for r in rows:
        r["change"] = round((r["value_b"] or 0) - (r["value_a"] or 0), 4)
        r["pct_change"] = pct_change(r["value_a"], r["value_b"])
        r["small_sample"] = min(r["rows_a"] or 0, r["rows_b"] or 0) < config.MIN_SEGMENT_ROWS
    total_a = sum(r["value_a"] or 0 for r in rows) if m.additive else None
    total_b = sum(r["value_b"] or 0 for r in rows) if m.additive else None
    for r in rows:
        r["contribution_pts"] = contribution_pts(r["change"], total_a) if m.additive else None
    # Day 6 (Devansh's rule): split the losses and the gains on their own, so each adds up to 100%.
    # "Of the revenue lost, 95% came from Pune" answers the question every reader asks first.
    gross_loss = -sum(r["change"] for r in rows if r["change"] < 0) if m.additive else None
    gross_gain = sum(r["change"] for r in rows if r["change"] > 0) if m.additive else None
    for r in rows:
        r["share_of_losses_pct"] = (round(-r["change"] / gross_loss * 100, 2)
                                    if m.additive and r["change"] < 0 and gross_loss else None)
        r["share_of_gains_pct"] = (round(r["change"] / gross_gain * 100, 2)
                                   if m.additive and r["change"] > 0 and gross_gain else None)
    rows.sort(key=lambda r: abs(r["change"]), reverse=True)

    columns = ["segment", "value_a", "value_b", "change", "pct_change", "contribution_pts",
               "share_of_losses_pct", "share_of_gains_pct", "rows_a", "rows_b", "small_sample"]
    count_name = count_metric
    if count_metric:
        cm = get_metric(context, count_metric)
        if not (m.additive and cm.additive):
            raise ToolError("count_metric needs an additive total (e.g. revenue) and an additive count (e.g. order_count).")
        counts, ran2, _, _, _ = _segments(con, context, cm, dimension, period_a, period_b, fs)
        sql.append(ran2)
        by_seg = {c["segment"]: c for c in counts}
        for r in rows:
            c = by_seg.get(r["segment"], {})
            ca, cb = c.get("value_a") or 0, c.get("value_b") or 0
            va, vb = r["value_a"] or 0, r["value_b"] or 0
            avg_a = va / ca if ca else 0
            avg_b = vb / cb if cb else 0
            r["count_a"], r["count_b"] = ca, cb
            r["volume_effect"] = round((cb - ca) * avg_a, 4) if ca else round(vb, 4)
            r["value_effect"] = round(r["change"] - r["volume_effect"], 4)
        columns += ["count_a", "count_b", "volume_effect", "value_effect"]

    summary = {"metric": metric, "dimension": dimension, "period_a": label_a, "period_b": label_b,
               "segments": len(rows)}
    if m.additive and rows:
        top = rows[0]
        rest_a, rest_b = total_a - (top["value_a"] or 0), total_b - (top["value_b"] or 0)
        summary.update({
            "total_a": round(total_a, 4), "total_b": round(total_b, 4), "total_change": round(total_b - total_a, 4),
            "total_pct_change": pct_change(total_a, total_b),
            "top_segment": top["segment"], "top_contribution_pts": top["contribution_pts"],
            "others_contribution_pts": contribution_pts(rest_b - rest_a, total_a),
            "pct_change_without_top": pct_change(rest_a, rest_b),
        })
        losers = [r for r in rows if r["change"] < 0]
        gainers = [r for r in rows if r["change"] > 0]
        summary.update({
            "gross_loss": round(gross_loss, 4), "gross_gain": round(gross_gain, 4),
            "falling_segments": len(losers), "growing_segments": len(gainers),
        })
        if losers:
            summary.update({"top_loser": losers[0]["segment"],
                            "top_loser_share_of_losses_pct": losers[0]["share_of_losses_pct"]})
        if gainers:
            summary.update({"top_gainer": gainers[0]["segment"],
                            "top_gainer_share_of_gains_pct": gainers[0]["share_of_gains_pct"]})
        # How much of the losses the gains made back (or of the gains the losses took back).
        if total_b < total_a and gross_loss:
            summary["gains_offset_losses_pct"] = round(gross_gain / gross_loss * 100, 2)
        elif total_b > total_a and gross_gain:
            summary["losses_offset_gains_pct"] = round(gross_loss / gross_gain * 100, 2)
    if count_name:
        summary["count_metric"] = count_name
    _with_filters({}, summary, fs)

    notes = []
    if not rows:
        notes.append(NO_DATA)
    if not m.additive:
        notes.append(f"'{metric}' is not additive (e.g. an average), so contributions to the change are not shown.")
    if any(r["small_sample"] for r in rows):
        notes.append(f"Segments marked small_sample have fewer than {config.MIN_SEGMENT_ROWS} rows in a period; treat with care.")
    if len(rows) > config.TOOL_MAX_ROWS:
        notes.append(f"Showing the {config.TOOL_MAX_ROWS} segments with the largest change out of {len(rows)}.")

    return ToolResult(
        tool="breakdown_by",
        args={"metric": metric, "dimension": dimension, "period_a": period_a, "period_b": period_b,
              "filters": filters, "count_metric": count_metric},
        summary=summary, columns=columns,
        rows=rows[: config.TOOL_MAX_ROWS], row_count=len(rows), sql=sql, tables_used=tables,
        note=" ".join(notes),
    )


def decompose_metric(con: duckdb.DuckDBPyConnection, context: DatasetContext, total_metric: str, period_a: str,
                     period_b: str, count_metric: str | None = None, filters: dict | None = None) -> ToolResult:
    """
    Split the change in a total into a COUNT effect and an AVERAGE effect.
    total = count x average, e.g. revenue = orders x average order value.

      count effect   = (count_B - count_A) x average_A    "we sold fewer orders"
      average effect = (average_B - average_A) x count_B  "each order was worth more"

    The two effects add up exactly to the total change (check it on paper!).
    Day 6: count_metric is found automatically when left out, each effect is also
    given in percentage points of the starting total, and filters work here too.
    """
    total_m = get_metric(context, total_metric)
    count_metric = count_metric or find_count_metric(context, total_m)
    if not count_metric:
        raise ToolError(f"No count metric goes with '{total_metric}'. Pass count_metric (an additive count on "
                        f"the same table).")
    count_m = get_metric(context, count_metric)
    if not (total_m.additive and count_m.additive):
        raise ToolError("decompose_metric needs two additive metrics: a total (e.g. revenue) and a count (e.g. order_count).")
    fs = parse_filters(context, filters)
    args = {"total_metric": total_metric, "count_metric": count_metric, "period_a": period_a, "period_b": period_b,
            "filters": filters}
    ta, _, label_a, tables, s1 = _metric_value(con, context, total_m, period_a, fs)
    tb, _, label_b, _, s2 = _metric_value(con, context, total_m, period_b, fs)
    ca, _, _, _, s3 = _metric_value(con, context, count_m, period_a, fs)
    cb, _, _, _, s4 = _metric_value(con, context, count_m, period_b, fs)
    if not ca or not cb or ta is None or tb is None:
        return ToolResult(tool="decompose_metric", note=NO_DATA, sql=[s1, s2, s3, s4], args=args)

    avg_a, avg_b = ta / ca, tb / cb
    count_effect = (cb - ca) * avg_a
    avg_effect = (avg_b - avg_a) * cb
    change = tb - ta

    rows = [
        {"component": count_metric, "value_a": ca, "value_b": cb, "pct_change": pct_change(ca, cb),
         "effect_on_total": round(count_effect, 4), "contribution_pts": contribution_pts(count_effect, ta)},
        {"component": f"{total_metric} per {count_metric}", "value_a": round(avg_a, 4), "value_b": round(avg_b, 4),
         "pct_change": pct_change(avg_a, avg_b), "effect_on_total": round(avg_effect, 4),
         "contribution_pts": contribution_pts(avg_effect, ta)},
    ]
    summary = {"total_a": ta, "total_b": tb, "total_change": round(change, 4), "pct_change": pct_change(ta, tb),
               "count_effect": round(count_effect, 4), "average_effect": round(avg_effect, 4),
               "count_effect_pts": contribution_pts(count_effect, ta),
               "average_effect_pts": contribution_pts(avg_effect, ta)}
    _with_filters(args, summary, fs)
    return ToolResult(
        tool="decompose_metric", args=args, summary=summary,
        columns=list(rows[0]), rows=rows, row_count=2, sql=[s1, s2, s3, s4], tables_used=tables,
    )


def turning_points(rows: list[dict]) -> dict:
    """
    Day 6: where a trend peaked, bottomed out and moved most, worked out by code,
    so a trend finding can say "the fall started in the week of 26 October"
    without Claude eyeballing a list of numbers.
    """
    points = [r for r in rows if isinstance(r.get("value"), (int, float))]
    # A first or last period with far fewer rows than usual is only partly covered by the data
    # (e.g. a week with one day in it). Comparing it with full periods would invent a "collapse".
    partial = []
    if len(points) >= 4:
        counts = sorted(r.get("row_count") or 0 for r in points)
        median = counts[len(counts) // 2]
        for edge in (points[0], points[-1]):
            if (edge.get("row_count") or 0) < 0.5 * median:
                partial.append(edge["period"])
        points = [r for r in points if r["period"] not in partial]
    if len(points) < 2:
        return {}
    peak = max(points, key=lambda r: r["value"])
    low = min(points, key=lambda r: r["value"])
    moves = [(b["period"], b["value"] - a["value"], pct_change(a["value"], b["value"]))
             for a, b in zip(points, points[1:])]
    biggest = max(moves, key=lambda x: abs(x[1]))
    first, last = points[0]["value"], points[-1]["value"]
    return {"peak_period": peak["period"], "peak_value": peak["value"], "low_period": low["period"],
            "low_value": low["value"], "biggest_move_period": biggest[0], "biggest_move": round(biggest[1], 4),
            "biggest_move_pct": biggest[2], "first_period": points[0]["period"], "first_value": first,
            "last_period": points[-1]["period"], "last_value": last,
            "overall_pct_change": pct_change(first, last),
            **({"partial_periods_left_out": partial} if partial else {})}


def trend(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str,
          start: str, end: str, grain: Literal["day", "week", "month"] | None = None,
          filters: dict | None = None) -> ToolResult:
    """A metric per day, week or month between two periods (inclusive), e.g. start='2026-06', end='2026-11'."""
    m = get_metric(context, metric)
    grain = grain or context.default_grain
    if grain not in ("day", "week", "month"):
        raise ToolError("grain must be day, week or month.")
    fs = parse_filters(context, filters)
    s, _, _ = parse_period(start)
    _, e, _ = parse_period(end)
    t = time_column(context, m)
    base, tables = metric_base_sql(con, context, m, filters=fs)
    sql = (f"{base} SELECT CAST(date_trunc('{grain}', {q(t)}) AS DATE) AS period, {m.expression} AS value, "
           f"COUNT(*) AS row_count FROM base WHERE {period_filter(m, t, s, e, fs)} GROUP BY 1 ORDER BY 1")
    _, rows, ran = run_query(con, sql)
    summary = {"metric": metric, "grain": grain, "points": len(rows), **turning_points(rows)}
    _with_filters({}, summary, fs)
    return ToolResult(
        tool="trend", args={"metric": metric, "start": start, "end": end, "grain": grain, "filters": filters},
        summary=summary,
        columns=["period", "value", "row_count"], rows=rows[: config.TOOL_MAX_ROWS * 4], row_count=len(rows),
        sql=[ran], tables_used=tables, note=NO_DATA if not rows else "",
    )


def distribution(con: duckdb.DuckDBPyConnection, context: DatasetContext,
                 column: str, period: str | None = None, buckets: int = 10) -> ToolResult:
    """Percentiles and a histogram of a measure column ('amount' or 'orders.amount')."""
    measures = context.columns_with_role("measure")
    table, col = column.split(".", 1) if "." in column else (None, column)
    found = [c for c in measures if c.column == col and (table is None or c.table == table)]
    if len(found) != 1:
        options = ", ".join(f"{c.table}.{c.column}" for c in measures)
        raise ToolError(f"'{column}' is not a single measure column. Measures: {options}.")
    info = found[0]
    source = resolve_table(con, info.table)
    where = f"{q(info.column)} IS NOT NULL"
    if period:
        tinfo = context.table(info.table)
        if not tinfo or not tinfo.time_column:
            raise ToolError(f"Table '{info.table}' has no time column, so period can't be used.")
        s, e, _ = parse_period(period)
        where += f" AND {q(tinfo.time_column)} >= DATE '{s}' AND {q(tinfo.time_column)} < DATE '{e}'"
    c = q(info.column)
    stats_sql = (
        f"SELECT COUNT({c}) AS n, MIN({c}) AS min, QUANTILE_CONT({c}, 0.05) AS p05, QUANTILE_CONT({c}, 0.25) AS p25, "
        f"QUANTILE_CONT({c}, 0.5) AS median, QUANTILE_CONT({c}, 0.75) AS p75, QUANTILE_CONT({c}, 0.95) AS p95, "
        f"MAX({c}) AS max, AVG({c}) AS mean FROM {source} WHERE {where}"
    )
    _, stats, ran1 = run_query(con, stats_sql)
    stats = stats[0]
    if not stats["n"]:
        return ToolResult(tool="distribution", args={"column": column, "period": period}, note=NO_DATA, sql=[ran1])

    lo, hi = stats["min"], stats["max"]
    width = (hi - lo) / buckets or 1
    hist_sql = (
        f"SELECT LEAST(CAST(FLOOR(({c} - {lo}) / {width}) AS INTEGER), {buckets - 1}) AS bucket, COUNT(*) AS row_count "
        f"FROM {source} WHERE {where} GROUP BY 1 ORDER BY 1"
    )
    _, hist, ran2 = run_query(con, hist_sql)
    rows = [{"from": round(lo + h["bucket"] * width, 4), "to": round(lo + (h["bucket"] + 1) * width, 4),
             "row_count": h["row_count"]} for h in hist]
    return ToolResult(
        tool="distribution", args={"column": column, "period": period}, summary=stats,
        columns=["from", "to", "row_count"], rows=rows, row_count=len(rows), sql=[ran1, ran2], tables_used=[source],
    )


def top_n(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, dimension: str,
          period: str, n: int = 10, order: Literal["top", "bottom"] = "top",
          filters: dict | None = None) -> ToolResult:
    m = get_metric(context, metric)
    dim = get_dimension(context, dimension)
    fs = parse_filters(context, filters)
    if not 1 <= n <= config.TOOL_MAX_ROWS:
        raise ToolError(f"n must be between 1 and {config.TOOL_MAX_ROWS}.")
    s, e, label = parse_period(period)
    base, tables = metric_base_sql(con, context, m, dim, fs)
    direction = "DESC" if order == "top" else "ASC"
    sql = (f"{base} SELECT segment, {m.expression} AS value, COUNT(*) AS row_count FROM base "
           f"WHERE {period_filter(m, time_column(context, m), s, e, fs)} GROUP BY segment "
           f"ORDER BY value {direction} NULLS LAST LIMIT {n}")
    _, rows, ran = run_query(con, sql)
    total_sql = (f"{base} SELECT {m.expression} AS value FROM base "
                 f"WHERE {period_filter(m, time_column(context, m), s, e, fs)}")
    _, total_rows, total_ran = run_query(con, total_sql) if m.additive else ([], [{}], "")
    total = total_rows[0].get("value")
    for r in rows:
        if r["segment"] is None:
            r["segment"] = BLANK
        r["small_sample"] = r["row_count"] < config.MIN_SEGMENT_ROWS
        if m.additive:
            r["share_pct"] = round(100 * r["value"] / total, 2) if total and r["value"] is not None else None
    summary = {"metric": metric, "dimension": dimension, "period": label}
    if m.additive and total is not None:
        summary["total"] = total
        summary["shown_share_pct"] = round(sum(r.get("share_pct") or 0 for r in rows), 2)
    _with_filters({}, summary, fs)
    return ToolResult(
        tool="top_n", args={"metric": metric, "dimension": dimension, "period": period, "n": n, "order": order,
                            "filters": filters},
        summary=summary,
        columns=["segment", "value", *(["share_pct"] if m.additive else []), "row_count", "small_sample"],
        rows=rows, row_count=len(rows), sql=[ran] + ([total_ran] if total_ran else []), tables_used=tables,
        note=NO_DATA if not rows else "",
    )
