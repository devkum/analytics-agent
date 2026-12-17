"""
tools/registry.py: the list of tools the AI may use, and one safe way to run them.

Each tool is registered with:
  - a description: Claude reads this to decide WHEN to use the tool, so it
    says what question the tool answers, not how it works
  - an input model (Pydantic): the exact arguments allowed, with types
  - the Python function that does the work

run_tool() is the single door every tool call goes through: it checks the
arguments, runs the tool on a read-only connection, catches mistakes, and
logs the call. On Day 3 the agent loop will call run_tool() for every tool
Claude asks for; today the app's "Try a tool" panel uses it.
"""

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, Field, ValidationError

from core import database
from schemas.context import DatasetContext
from tools import generic
from tools.base import ToolError, ToolResult

PERIOD_HELP = "'YYYY-MM' for a month, or 'YYYY-MM-DD..YYYY-MM-DD' for a date range (both days included)."


class DescribeTableArgs(BaseModel):
    table: str = Field(description="Table name from the semantic layer.")


class RunSqlArgs(BaseModel):
    sql: str = Field(description="One read-only SELECT query in DuckDB SQL.")


class CompareArgs(BaseModel):
    metric: str = Field(description="Metric name from the semantic layer.")
    period_a: str = Field(description="The earlier period. " + PERIOD_HELP)
    period_b: str = Field(description="The later period. " + PERIOD_HELP)


class BreakdownArgs(CompareArgs):
    dimension: str = Field(description="Dimension to split by, as 'column' or 'table.column'.")


class DecomposeArgs(BaseModel):
    total_metric: str = Field(description="An additive total, e.g. revenue.")
    count_metric: str = Field(description="An additive count, e.g. order_count.")
    period_a: str = Field(description="The earlier period. " + PERIOD_HELP)
    period_b: str = Field(description="The later period. " + PERIOD_HELP)


class TrendArgs(BaseModel):
    metric: str
    start: str = Field(description="First period. " + PERIOD_HELP)
    end: str = Field(description="Last period. " + PERIOD_HELP)
    grain: Literal["day", "week", "month"] | None = Field(default=None, description="Defaults to the dataset's grain.")


class DistributionArgs(BaseModel):
    column: str = Field(description="A measure column, as 'column' or 'table.column'.")
    period: str | None = Field(default=None, description="Optional. " + PERIOD_HELP)


class TopNArgs(BaseModel):
    metric: str
    dimension: str
    period: str = Field(description=PERIOD_HELP)
    n: int = Field(default=10, ge=1, le=50)
    order: Literal["top", "bottom"] = "top"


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
    Tool("breakdown_by", "Splits a metric's change between two periods by one dimension, with each segment's "
         "share of the total change. Use it to find which segments (cities, categories...) drove a change.",
         BreakdownArgs, generic.breakdown_by),
    Tool("decompose_metric", "Splits the change in a total into a count effect and an average effect "
         "(revenue = orders x average order value). Use it to tell 'fewer orders' from 'smaller orders'.",
         DecomposeArgs, generic.decompose_metric),
    Tool("trend", "A metric per day, week or month over a range. Use it to see when a change started.",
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
