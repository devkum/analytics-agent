"""
dashboard/tables.py: tables written for people. No AI here.

Tool results keep exact numbers (-8686220.6) because code checks findings
against them. People should never have to read that. This file turns a tool
result into the same rows with every number written the way the report writes
it (-8.69M, 9,203, -6.3%), using one formatter (core/formatting.py).

  formatted_rows()  a tool result's rows, every number formatted, for the app's tables

Analogy: the exact values stay in the cells; this is the cell formatting.
"""

from core.formatting import format_change, format_value
from schemas.context import DatasetContext
from tools.base import ToolResult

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
