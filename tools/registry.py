"""
tools/registry.py: the list of tools the AI may use, and one safe way to run them.

Each tool is registered with:
  - a description: Claude reads this to decide WHEN to use the tool, so it
    says what question the tool answers, not how it works
  - an input model (Pydantic): the exact arguments allowed, with types
  - the Python function that does the work

run_tool() is the single door every tool call goes through: it checks the
arguments, runs the tool on a read-only connection, catches mistakes, and
logs the call. The agent loop (Day 3) calls run_tool() for every tool Claude
asks for, and the app's "Try a tool" panel uses it too.

result_for_ai() is the Day 3 cost control: it trims a result down to what
Claude needs to read before it goes into the conversation.
"""

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, Field, ValidationError

import config

from core import database
from schemas.context import DatasetContext
from tools import generic
from tools.base import ToolError, ToolResult

PERIOD_HELP = "'YYYY-MM' for a month, or 'YYYY-MM-DD..YYYY-MM-DD' for a date range (both days included)."


class DescribeTableArgs(BaseModel):
    table: str = Field(description="Table name from the semantic layer.")


class RunSqlArgs(BaseModel):
    sql: str = Field(description="One read-only SELECT query in DuckDB SQL. Name every output column in words "
                                 "(COUNT(*) AS orders, not n), and label periods with real dates "
                                 "('Before 1 Nov 2026', 'From 1 Nov 2026'), never A/B.")
    title: str = Field(description="What the result shows, as a table title a manager understands, e.g. "
                                   "'Pune orders by status, before and after 1 Nov 2026'.")


FILTER_HELP = ("Optional. Only count rows where a dimension has these values, e.g. {\"city\": \"Pune\"} or "
               "{\"city\": [\"Pune\", \"Delhi\"]}. Use it to drill into a segment: 'within Pune, by partner'.")


class CompareArgs(BaseModel):
    metric: str = Field(description="Metric name from the semantic layer.")
    period_a: str = Field(description="The earlier period. " + PERIOD_HELP)
    period_b: str = Field(description="The later period. " + PERIOD_HELP)
    filters: dict[str, str | list[str]] | None = Field(default=None, description=FILTER_HELP)


class BreakdownArgs(CompareArgs):
    dimension: str = Field(description="Dimension to split by, as 'column' or 'table.column'.")
    count_metric: str | None = Field(default=None, description=(
        "Optional additive count (e.g. order_count). When given, each segment's change is also split into a "
        "volume effect (more or fewer transactions) and a value effect (bigger or smaller ones)."))


class DecomposeArgs(BaseModel):
    total_metric: str = Field(description="An additive total, e.g. revenue.")
    count_metric: str | None = Field(default=None, description="An additive count, e.g. order_count. Found automatically if left out.")
    period_a: str = Field(description="The earlier period. " + PERIOD_HELP)
    period_b: str = Field(description="The later period. " + PERIOD_HELP)
    filters: dict[str, str | list[str]] | None = Field(default=None, description=FILTER_HELP)


class TrendArgs(BaseModel):
    metric: str
    start: str = Field(description="First period. " + PERIOD_HELP)
    end: str = Field(description="Last period. " + PERIOD_HELP)
    grain: Literal["day", "week", "month"] | None = Field(default=None, description="Defaults to the dataset's grain.")
    filters: dict[str, str | list[str]] | None = Field(default=None, description=FILTER_HELP)


class DistributionArgs(BaseModel):
    column: str = Field(description="A measure column, as 'column' or 'table.column'.")
    period: str | None = Field(default=None, description="Optional. " + PERIOD_HELP)


class TopNArgs(BaseModel):
    metric: str
    dimension: str
    period: str = Field(description=PERIOD_HELP)
    n: int = Field(default=10, ge=1, le=50)
    order: Literal["top", "bottom"] = "top"
    filters: dict[str, str | list[str]] | None = Field(default=None, description=FILTER_HELP)


@dataclass
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    function: Callable[..., ToolResult]


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("describe_table", "Shows a table's columns, their roles and meaning, row count and sample rows. "
         "Use it to understand what is in the data.", DescribeTableArgs, generic.describe_table),
    Tool("compare_periods", "A metric in two periods, with absolute and % change. "
         "Use it first to size a change, e.g. 'how did revenue change November vs October?'", CompareArgs,
         generic.compare_periods),
    Tool("breakdown_by", "Splits a metric's change between two periods by one dimension. Each segment gets its "
         "effect on the total, as a % of the starting total (contribution_pts; these add up to the total % change); "
         "each falling segment gets its share of all losses (share_of_losses_pct, adds to 100%) and each growing "
         "segment its share of all gains; the summary gives the total, gross losses and gains, how much the gains "
         "made back, and the % change without the biggest mover. Add count_metric to split each "
         "segment's change into volume and value. Use it to find which segments drove a change.",
         BreakdownArgs, generic.breakdown_by),
    Tool("decompose_metric", "Splits the change in a total into a count effect and an average effect "
         "(revenue = orders x average order value), in currency and in percentage points, as one calculation. "
         "Use it to tell 'fewer orders' from 'smaller orders'.",
         DecomposeArgs, generic.decompose_metric),
    Tool("trend", "A metric per day, week or month over a range, with the peak, the low and the biggest move "
         "worked out. Use it to see when a change started.",
         TrendArgs, generic.trend),
    Tool("distribution", "Percentiles and a histogram of a measure column. Use it to see spread and outliers.",
         DistributionArgs, generic.distribution),
    Tool("top_n", "The top or bottom segments of a dimension by a metric in one period.", TopNArgs, generic.top_n),
    Tool("run_sql", "Runs one read-only SELECT. Use it only when no other tool fits; it is checked by the SQL guard "
         "and limited to 1,000 rows.", RunSqlArgs, generic.run_sql),
]}


def run_tool(name: str, args: dict, context: DatasetContext, db_path: Path | None = None, logger=None) -> ToolResult:
    """
    Validate the arguments, run the tool read-only, and log it. Never raises for
    a bad request: the problem comes back in result.error, written so the AI
    (or you) can correct the call and try again.
    """
    started = time.perf_counter()
    tool = TOOLS.get(name)
    if tool is None:
        result = ToolResult(tool=name, args=args, error=f"Unknown tool '{name}'. Tools: {', '.join(TOOLS)}.")
    else:
        try:
            clean_args = tool.args_model.model_validate(args).model_dump()
            with database.get_reader(db_path) as con:
                result = tool.function(con, context, **clean_args)
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())
            result = ToolResult(tool=name, args=args, error=f"Invalid arguments: {problems}")
        except ToolError as e:
            result = ToolResult(tool=name, args=args, error=str(e))

    if logger:
        logger.log(
            "tool_call", tool=name, args=args, seconds=round(time.perf_counter() - started, 3),
            sql=result.sql, row_count=result.row_count, summary=result.summary, note=result.note, error=result.error,
        )
    return result


def result_for_ai(call_id: str, result: ToolResult,
                  max_rows: int = config.TOOL_RESULT_ROWS_FOR_AI,
                  max_chars: int = config.TOOL_RESULT_CHARS_FOR_AI) -> str:
    """
    The text Claude reads for one tool result: the headline numbers, up to
    max_rows rows, and any note or error, as JSON, at most about max_chars long.

    Why trim? In the agent loop every result stays in the conversation, and the
    whole conversation is re-sent on each later turn. A 1,000-row result would be
    paid for again and again. The SQL is left out too (Claude didn't write it and
    doesn't need it). The full result and its SQL are kept in the app and the log,
    and the provenance check uses the full result.

    Analogy: sending your manager the top 20 rows with "full file attached",
    instead of pasting the whole export into the email.
    """
    payload = {
        "id": call_id, "tool": result.tool, "summary": result.summary,
        "columns": result.columns, "rows": result.rows[:max_rows],
        "row_count": result.row_count, "note": result.note, "error": result.error,
    }
    shown = len(payload["rows"])
    text = json.dumps(payload, default=str)
    while len(text) > max_chars and shown > 5:
        shown //= 2
        payload["rows"] = result.rows[:shown]
        text = json.dumps(payload, default=str)
    if shown < result.row_count:
        payload["note"] = (payload["note"] + " " if payload["note"] else "") + (
            f"Showing the first {shown} of {result.row_count} rows to save cost; ask a narrower question "
            "(e.g. top_n) if you need others.")
        text = json.dumps(payload, default=str)
    if len(text) > max_chars:
        text = text[:max_chars] + ' ... [cut: result too long]"}'
    return text
