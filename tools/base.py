"""
tools/base.py: shared plumbing for the analysis tools.

A "tool" is a Python function the AI will be allowed to ask for (from Day 3):
"compare revenue between October and November", "break that change down by
city". The AI only picks the tool and its inputs; the tool writes the SQL
from the approved semantic layer, runs it on a read-only connection, and
returns real numbers. So the AI can never invent a figure or misdefine a metric.

This file holds the pieces every tool needs:
  ToolResult        the standard shape of every tool's answer
  parse_period      "2026-10" -> 1 Oct 2026 up to (not including) 1 Nov 2026
  metric_base_sql   the SQL that attaches a dimension (e.g. category) to a metric's table
  run_query         SQL guard + read-only execution + tidy rows
  Filter            (Day 6) 'only Pune': the same tools on a slice of the data
  contribution_pts  (Day 6) a segment's change in percentage points of the starting total
"""

import math
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import duckdb
from pydantic import BaseModel

import config
from core import database, sql_guard
from schemas.context import ColumnInfo, DatasetContext, MetricDef


class ToolError(Exception):
    """A problem with the tool's inputs. The message tells the AI (or you) how to fix it."""


class ToolResult(BaseModel):
    tool: str
    args: dict[str, Any]
    summary: dict[str, Any] = {}   # the headline numbers, e.g. value_a, value_b, change
    columns: list[str] = []
    rows: list[dict[str, Any]] = []
    row_count: int = 0             # rows the query returned (rows may be cut to TOOL_MAX_ROWS)
    sql: list[str] = []            # every query that produced these numbers
    tables_used: list[str] = []
    note: str = ""                 # warnings such as "no data for these filters"
    error: str = ""


# ---------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------

def parse_period(text: str) -> tuple[date, date, str]:
    """
    Turn a period into (start, end_exclusive, label).
      "2026-10"                   -> the whole of October 2026
      "2026-10-01..2026-10-15"    -> 1 to 15 October, both days included
    End is "exclusive" (the first day NOT included) so months of any length work the same way.
    """
    text = text.strip()
    try:
        if ".." in text:
            a, b = text.split("..")
            start, last = date.fromisoformat(a.strip()), date.fromisoformat(b.strip())
            if last < start:
                raise ToolError(f"Period '{text}' ends before it starts.")
            return start, last + timedelta(days=1), text
        year, month = (int(x) for x in text.split("-"))
        start = date(year, month, 1)
        end = date(year + month // 12, month % 12 + 1, 1)
        return start, end, text
    except (ValueError, TypeError):
        raise ToolError(f"Period '{text}' is not understood. Use 'YYYY-MM' or 'YYYY-MM-DD..YYYY-MM-DD'.")


# ---------------------------------------------------------------------------
# Looking things up in the semantic layer
# ---------------------------------------------------------------------------

def q(name: str) -> str:
    return f'"{name}"'


def resolve_table(con: duckdb.DuckDBPyConnection, table: str) -> str:
    """Use the cleaned table (clean_orders) when it exists, otherwise the raw one."""
    clean = f"{config.CLEAN_TABLE_PREFIX}{table}"
    return clean if clean in database.list_tables(con) else table


def get_metric(context: DatasetContext, name: str) -> MetricDef:
    metric = context.metric(name)
    if metric is None:
        known = ", ".join(m.name for m in context.metrics)
        raise ToolError(f"Unknown metric '{name}'. Available metrics: {known}.")
    return metric


def get_dimension(context: DatasetContext, name: str) -> ColumnInfo:
    """Find a dimension by 'column' or 'table.column'. Only dimension or status columns can be grouped by."""
    allowed = context.columns_with_role("dimension", "status")
    if "." in name:
        table, column = name.split(".", 1)
        found = [c for c in allowed if c.table == table and c.column == column]
    else:
        found = [c for c in allowed if c.column == name]
    if len(found) == 1:
        return found[0]
    options = ", ".join(f"{c.table}.{c.column}" for c in allowed)
    if len(found) > 1:
        raise ToolError(f"'{name}' is in several tables; write it as table.column. Options: {options}.")
    raise ToolError(f"Unknown dimension '{name}'. Dimensions you can group by: {options}.")


def time_column(context: DatasetContext, metric: MetricDef) -> str:
    info = context.table(metric.table)
    if info is None or not info.time_column:
        raise ToolError(f"Metric '{metric.name}' is on table '{metric.table}', which has no time column.")
    return info.time_column


def join_keys(context: DatasetContext, metric_table: str, dim_table: str) -> tuple[str, str]:
    """(column in the metric's table, column in the dimension's table) from an approved relationship."""
    for r in context.relationships:
        if r.from_table == metric_table and r.to_table == dim_table:
            return r.from_column, r.to_column
        if r.from_table == dim_table and r.to_table == metric_table:
            return r.to_column, r.from_column
    raise ToolError(f"There is no approved join between '{metric_table}' and '{dim_table}'.")


def _attach(context: DatasetContext, con, metric: MetricDef, dim: ColumnInfo, alias: str, n: int) -> tuple[str, str, str | None]:
    """(select expression, join SQL, extra table) that adds one dimension to the metric's rows as `alias`."""
    if dim.table == metric.table:
        return f"m.{q(dim.column)} AS {alias}", "", None
    m_key, d_key = join_keys(context, metric.table, dim.table)
    d_table = resolve_table(con, dim.table)
    join = (f" LEFT JOIN (SELECT {q(d_key)} AS join_key, ANY_VALUE({q(dim.column)}) AS value "
            f"FROM {d_table} GROUP BY {q(d_key)}) AS d{n} ON m.{q(m_key)} = d{n}.join_key")
    return f"d{n}.value AS {alias}", join, d_table


def metric_base_sql(con, context: DatasetContext, metric: MetricDef, dimension: ColumnInfo | None = None,
                    filters: list["Filter"] | None = None) -> tuple[str, list[str]]:
    """
    A WITH clause named "base": the metric's table, plus a column called
    "segment" holding the dimension when one is asked for, and columns f0, f1, ...
    holding each filter's dimension (Day 6), so a tool can say "Pune only".

    If a dimension lives in another table (category is in products, revenue
    in orders), it is joined in through the approved relationship. The other
    table is first reduced to one row per key (ANY_VALUE ... GROUP BY key), so
    a duplicate key there can never double count the metric. Analogy: a VLOOKUP
    that always returns exactly one match.
    """
    m_table = resolve_table(con, metric.table)
    selects, joins, tables = ["m.*"], "", [m_table]
    wanted = ([("segment", dimension)] if dimension is not None else []) + \
             [(f"f{i}", f.dimension) for i, f in enumerate(filters or [])]
    for n, (alias, dim) in enumerate(wanted):
        select, join, extra = _attach(context, con, metric, dim, alias, n)
        selects.append(select)
        joins += join
        if extra and extra not in tables:
            tables.append(extra)
    return f"WITH base AS (SELECT {', '.join(selects)} FROM {m_table} AS m{joins})", tables


# ---------------------------------------------------------------------------
# Filters (Day 6): "only Pune", "only delivery partner DP03"
#
# An analyst never stops at "Pune fell". The next question is always "within
# Pune, what fell?", which needs the same tools on a slice of the data. A filter
# is {dimension: value} or {dimension: [values]}, e.g. {"city": "Pune"}.
# ---------------------------------------------------------------------------

class Filter(BaseModel):
    dimension: ColumnInfo
    values: list[str]

    @property
    def label(self) -> str:
        return f"{self.dimension.column} = {' or '.join(self.values)}"


def parse_filters(context: DatasetContext, filters: dict | None) -> list[Filter]:
    """{"city": "Pune"} -> [Filter(city, ["Pune"])], checking every dimension name."""
    out = []
    for name, values in (filters or {}).items():
        values = values if isinstance(values, list) else [values]
        if not values:
            raise ToolError(f"Filter '{name}' has no values.")
        out.append(Filter(dimension=get_dimension(context, name), values=[str(v) for v in values]))
    return out


def filters_where(filters: list[Filter]) -> str:
    """' AND CAST(f0 AS VARCHAR) IN ('Pune')' for each filter (text compare, so numbers and dates work too)."""
    sql = ""
    for i, f in enumerate(filters):
        listed = ", ".join("'" + v.replace("'", "''") + "'" for v in f.values)
        sql += f" AND CAST(f{i} AS VARCHAR) IN ({listed})"
    return sql


def filters_label(filters: list[Filter]) -> str:
    """'city = Pune; partner = DP03', or '' for no filters."""
    return "; ".join(f.label for f in filters)


def period_filter(metric: MetricDef, time_col: str, start: date, end: date, filters: list[Filter] | None = None) -> str:
    """WHERE conditions for one period plus the metric's own business filter (and any Day 6 filters)."""
    where = f"{q(time_col)} >= DATE '{start}' AND {q(time_col)} < DATE '{end}'"
    if metric.filter:
        where += f" AND ({metric.filter})"
    return where + filters_where(filters or [])


# ---------------------------------------------------------------------------
# Running SQL safely and tidying the result
# ---------------------------------------------------------------------------

def clean_value(v: Any) -> Any:
    """Make a value safe to store as JSON: dates as text, Decimals as floats, NaN as None, 4 decimals max."""
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, float):
        return None if math.isnan(v) else round(v, 4)
    return v


def run_query(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[list[str], list[dict[str, Any]], str]:
    """
    Check SQL with the guard, run it, and return (columns, rows, sql_that_ran).
    Even our own template SQL goes through the guard: the metric expressions
    and filters inside it were written by the AI, so they get checked too.
    """
    check = sql_guard.validate_sql(sql, database.get_catalog(con))
    if not check.ok:
        raise ToolError(f"Query rejected by the SQL guard: {check.error}")
    try:
        cursor = con.execute(check.sql)
    except duckdb.Error as e:
        raise ToolError(f"Query failed: {str(e).splitlines()[0]}")
    columns = [d[0] for d in cursor.description]
    rows = [{c: clean_value(v) for c, v in zip(columns, row)} for row in cursor.fetchall()]
    return columns, rows, check.sql


def pct_change(a: float | None, b: float | None) -> float | None:
    """% change from a to b, or None when a is zero or missing (a % of nothing is meaningless)."""
    if a in (None, 0) or b is None:
        return None
    return round(100 * (b - a) / abs(a), 2)


def contribution_pts(change: float | None, total_a: float | None) -> float | None:
    """
    Day 6: a part's change as percentage points of the STARTING total.

        Pune changed by -8.77M; total revenue in October was 87.7M
        -> Pune contributed -8.77 / 87.7 = -10.0 points to revenue growth.

    Unlike "share of the change", these always add up to the total % change
    (-6.7% = -10.0 points from Pune + 3.3 points from everyone else), never go
    above 100% when parts move in opposite directions, and read the way a
    finance team talks: "Pune took 10 points off growth".
    """
    if change is None or not total_a:
        return None
    return round(100 * change / abs(total_a), 2)
