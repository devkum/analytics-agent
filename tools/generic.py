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
  breakdown_by     that change split by a dimension, with each segment's share
  decompose_metric total = count x average: was it fewer orders or smaller ones?
  trend            a metric over time (day, week or month)
  distribution     percentiles and a histogram of a measure
  top_n            the top (or bottom) segments by a metric
"""

from typing import Literal

import duckdb

import config
from schemas.context import DatasetContext
from tools.base import (
    ToolError, ToolResult, get_dimension, get_metric, metric_base_sql, parse_period,
    pct_change, period_filter, q, resolve_table, run_query, time_column,
)

NO_DATA = "No rows matched these filters, so there is no evidence either way."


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


def run_sql(con: duckdb.DuckDBPyConnection, context: DatasetContext, sql: str) -> ToolResult:
    columns, rows, ran = run_query(con, sql)
    return ToolResult(
        tool="run_sql", args={"sql": sql}, columns=columns, rows=rows[: config.TOOL_MAX_ROWS],
        row_count=len(rows), sql=[ran],
        note=NO_DATA if not rows else (
            f"Showing {config.TOOL_MAX_ROWS} of {len(rows)} rows." if len(rows) > config.TOOL_MAX_ROWS else ""),
    )


def _metric_value(con, context, metric, period: str) -> tuple[float | None, int, str, list[str], str]:
    """One metric over one period: (value, rows counted, label, tables, sql)."""
    start, end, label = parse_period(period)
    base, tables = metric_base_sql(con, context, metric)
    where = period_filter(metric, time_column(context, metric), start, end)
    _, rows, ran = run_query(con, f"{base} SELECT {metric.expression} AS value, COUNT(*) AS row_count FROM base WHERE {where}")
    return rows[0]["value"], rows[0]["row_count"], label, tables, ran


def compare_periods(con: duckdb.DuckDBPyConnection, context: DatasetContext,
                    metric: str, period_a: str, period_b: str) -> ToolResult:
    m = get_metric(context, metric)
    a, rows_a, label_a, tables, sql_a = _metric_value(con, context, m, period_a)
    b, rows_b, label_b, _, sql_b = _metric_value(con, context, m, period_b)
    change = None if a is None or b is None else round(b - a, 4)
    return ToolResult(
        tool="compare_periods", args={"metric": metric, "period_a": period_a, "period_b": period_b},
        summary={"metric": metric, "unit": m.unit, "value_a": a, "value_b": b,
                 "change": change, "pct_change": pct_change(a, b)},
        columns=["period", "value", "row_count"],
        rows=[{"period": label_a, "value": a, "row_count": rows_a}, {"period": label_b, "value": b, "row_count": rows_b}],
        row_count=2, sql=[sql_a, sql_b], tables_used=tables,
        note=NO_DATA if rows_a == 0 and rows_b == 0 else "",
    )


def _segments(con, context, m, dimension: str, period_a: str, period_b: str):
    """Metric value per segment in both periods, joined side by side."""
    dim = get_dimension(context, dimension)
    a_start, a_end, label_a = parse_period(period_a)
    b_start, b_end, label_b = parse_period(period_b)
    t = time_column(context, m)
    base, tables = metric_base_sql(con, context, m, dim)
    sql = (
        f"{base}, "
        f"a AS (SELECT segment, {m.expression} AS value, COUNT(*) AS row_count FROM base "
        f"WHERE {period_filter(m, t, a_start, a_end)} GROUP BY segment), "
        f"b AS (SELECT segment, {m.expression} AS value, COUNT(*) AS row_count FROM base "
        f"WHERE {period_filter(m, t, b_start, b_end)} GROUP BY segment) "
        f"SELECT COALESCE(a.segment, b.segment) AS segment, a.value AS value_a, b.value AS value_b, "
        f"a.row_count AS rows_a, b.row_count AS rows_b "
        f"FROM a FULL OUTER JOIN b ON a.segment IS NOT DISTINCT FROM b.segment"
    )
    _, rows, ran = run_query(con, sql)
    return rows, ran, tables, label_a, label_b


def breakdown_by(con: duckdb.DuckDBPyConnection, context: DatasetContext,
                 metric: str, dimension: str, period_a: str, period_b: str) -> ToolResult:
    """
    Which segments drove the change? For each segment: value in A, value in B,
    change, % change, and (for additive metrics) its share of the total change.
    Shares add up to 100%; a segment can be above 100% if others moved the other way.
    """
    m = get_metric(context, metric)
    rows, ran, tables, label_a, label_b = _segments(con, context, m, dimension, period_a, period_b)

    for r in rows:
        r["change"] = round((r["value_b"] or 0) - (r["value_a"] or 0), 4)
        r["pct_change"] = pct_change(r["value_a"], r["value_b"])
        r["small_sample"] = min(r["rows_a"] or 0, r["rows_b"] or 0) < config.MIN_SEGMENT_ROWS
    total_change = round(sum(r["change"] for r in rows), 4)
    for r in rows:
        r["share_of_change_pct"] = (
            round(100 * r["change"] / total_change, 2) if m.additive and total_change else None
        )
    rows.sort(key=lambda r: abs(r["change"]), reverse=True)

    notes = []
    if not rows:
        notes.append(NO_DATA)
    if not m.additive:
        notes.append(f"'{metric}' is not additive (e.g. an average), so segment shares of the change are not shown.")
    if any(r["small_sample"] for r in rows):
        notes.append(f"Segments marked small_sample have fewer than {config.MIN_SEGMENT_ROWS} rows in a period; treat with care.")
    if len(rows) > config.TOOL_MAX_ROWS:
        notes.append(f"Showing the {config.TOOL_MAX_ROWS} segments with the largest change out of {len(rows)}.")

    return ToolResult(
        tool="breakdown_by",
        args={"metric": metric, "dimension": dimension, "period_a": period_a, "period_b": period_b},
        summary={"metric": metric, "dimension": dimension, "period_a": label_a, "period_b": label_b,
                 "total_change": total_change if m.additive else None, "segments": len(rows)},
        columns=["segment", "value_a", "value_b", "change", "pct_change", "share_of_change_pct",
                 "rows_a", "rows_b", "small_sample"],
        rows=rows[: config.TOOL_MAX_ROWS], row_count=len(rows), sql=[ran], tables_used=tables,
        note=" ".join(notes),
    )


def decompose_metric(con: duckdb.DuckDBPyConnection, context: DatasetContext,
                     total_metric: str, count_metric: str, period_a: str, period_b: str) -> ToolResult:
    """
    Split the change in a total into a COUNT effect and an AVERAGE effect.
    total = count x average, e.g. revenue = orders x average order value.

      count effect   = (count_B - count_A) x average_A    "we sold fewer orders"
      average effect = (average_B - average_A) x count_B  "each order was worth more"

    The two effects add up exactly to the total change (check it on paper!).
    """
    total_m, count_m = get_metric(context, total_metric), get_metric(context, count_metric)
    if not (total_m.additive and count_m.additive):
        raise ToolError("decompose_metric needs two additive metrics: a total (e.g. revenue) and a count (e.g. order_count).")
    ta, _, label_a, tables, s1 = _metric_value(con, context, total_m, period_a)
    tb, _, label_b, _, s2 = _metric_value(con, context, total_m, period_b)
    ca, _, _, _, s3 = _metric_value(con, context, count_m, period_a)
    cb, _, _, _, s4 = _metric_value(con, context, count_m, period_b)
    if not ca or not cb or ta is None or tb is None:
        return ToolResult(tool="decompose_metric", note=NO_DATA, sql=[s1, s2, s3, s4],
                          args={"total_metric": total_metric, "count_metric": count_metric,
                                "period_a": period_a, "period_b": period_b})

    avg_a, avg_b = ta / ca, tb / cb
    count_effect = (cb - ca) * avg_a
    avg_effect = (avg_b - avg_a) * cb
    change = tb - ta

    def share(x):
        return round(100 * x / change, 2) if change else None

    rows = [
        {"component": count_metric, "value_a": ca, "value_b": cb, "pct_change": pct_change(ca, cb),
         "effect_on_total": round(count_effect, 4), "share_of_change_pct": share(count_effect)},
        {"component": f"{total_metric} per {count_metric}", "value_a": round(avg_a, 4), "value_b": round(avg_b, 4),
         "pct_change": pct_change(avg_a, avg_b), "effect_on_total": round(avg_effect, 4),
         "share_of_change_pct": share(avg_effect)},
    ]
    return ToolResult(
        tool="decompose_metric",
        args={"total_metric": total_metric, "count_metric": count_metric, "period_a": period_a, "period_b": period_b},
        summary={"total_a": ta, "total_b": tb, "total_change": round(change, 4), "pct_change": pct_change(ta, tb),
                 "count_effect": round(count_effect, 4), "average_effect": round(avg_effect, 4)},
        columns=list(rows[0]), rows=rows, row_count=2, sql=[s1, s2, s3, s4], tables_used=tables,
    )


def trend(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str,
          start: str, end: str, grain: Literal["day", "week", "month"] | None = None) -> ToolResult:
    """A metric per day, week or month between two periods (inclusive), e.g. start='2026-06', end='2026-11'."""
    m = get_metric(context, metric)
    grain = grain or context.default_grain
    if grain not in ("day", "week", "month"):
        raise ToolError("grain must be day, week or month.")
    s, _, _ = parse_period(start)
    _, e, _ = parse_period(end)
    t = time_column(context, m)
    base, tables = metric_base_sql(con, context, m)
    sql = (f"{base} SELECT CAST(date_trunc('{grain}', {q(t)}) AS DATE) AS period, {m.expression} AS value, "
           f"COUNT(*) AS row_count FROM base WHERE {period_filter(m, t, s, e)} GROUP BY 1 ORDER BY 1")
    _, rows, ran = run_query(con, sql)
    return ToolResult(
        tool="trend", args={"metric": metric, "start": start, "end": end, "grain": grain},
        summary={"metric": metric, "grain": grain, "points": len(rows)},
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
          period: str, n: int = 10, order: Literal["top", "bottom"] = "top") -> ToolResult:
    m = get_metric(context, metric)
    dim = get_dimension(context, dimension)
    if not 1 <= n <= config.TOOL_MAX_ROWS:
        raise ToolError(f"n must be between 1 and {config.TOOL_MAX_ROWS}.")
    s, e, label = parse_period(period)
    base, tables = metric_base_sql(con, context, m, dim)
    direction = "DESC" if order == "top" else "ASC"
    sql = (f"{base} SELECT segment, {m.expression} AS value, COUNT(*) AS row_count FROM base "
           f"WHERE {period_filter(m, time_column(context, m), s, e)} GROUP BY segment "
           f"ORDER BY value {direction} NULLS LAST LIMIT {n}")
    _, rows, ran = run_query(con, sql)
    for r in rows:
        r["small_sample"] = r["row_count"] < config.MIN_SEGMENT_ROWS
    return ToolResult(
        tool="top_n", args={"metric": metric, "dimension": dimension, "period": period, "n": n, "order": order},
        summary={"metric": metric, "dimension": dimension, "period": label},
        columns=["segment", "value", "row_count", "small_sample"], rows=rows, row_count=len(rows),
        sql=[ran], tables_used=tables, note=NO_DATA if not rows else "",
    )
