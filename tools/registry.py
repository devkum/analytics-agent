"""
tools/registry.py: the list of tools the AI may use, and one safe way to run them.

Each tool is registered with:
  - a description: Claude reads this to decide WHEN to use the tool, so it
    says what question the tool answers, not how it works
  - an input model (Pydantic): the exact arguments allowed, with types
  - the Python function that does the work

run_tool() is the single door every tool call goes through: it checks the
arguments, runs the tool on a read-only connection, catches mistakes, and
logs the call. The agent loop calls run_tool() for every tool Claude
asks for, and the app's "Try a tool" panel uses it too.

result_for_ai() is a cost control: it trims a result down to what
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
from tools import generic, stats_tools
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


# --- The statistical lens -------------------------------------------------------------------

class CheckArgs(BaseModel):
    metric: str
    period_a: str = Field(description="The earlier period. " + PERIOD_HELP)
    period_b: str = Field(description="The later period. " + PERIOD_HELP)
    filters: dict[str, str | list[str]] | None = Field(default=None, description=FILTER_HELP)


class MixArgs(CheckArgs):
    dimension: str = Field(description="The groups whose mix may have shifted, as 'column' or 'table.column'.")
    weight_metric: str | None = Field(default=None, description=(
        "Optional: the additive count the metric is an average over (order_count for average order value). "
        "Found automatically when left out."))


class ExpectedArgs(BaseModel):
    metric: str
    period: str = Field(description="The period to judge. " + PERIOD_HELP)
    history: int = Field(default=6, ge=4, le=24, description="How many earlier periods of the same length make the baseline.")
    filters: dict[str, str | list[str]] | None = Field(default=None, description=FILTER_HELP)


class UnusualArgs(TrendArgs):
    pass


class ParetoArgs(BaseModel):
    metric: str
    dimension: str
    period: str = Field(description=PERIOD_HELP)
    filters: dict[str, str | list[str]] | None = Field(default=None, description=FILTER_HELP)


class CorrelationArgs(BaseModel):
    metric_x: str
    metric_y: str
    start: str = Field(description="First period. " + PERIOD_HELP)
    end: str = Field(description="Last period. " + PERIOD_HELP)
    dimension: str | None = Field(default=None, description="Compare across the segments of this dimension...")
    grain: Literal["day", "week", "month"] | None = Field(default=None, description="...or over time at this grain. Give one of the two.")


ENTITY_HELP = "The id column that identifies who is active, e.g. account_id or user_id."
CONDITION_HELP = ("Optional SQL condition on the table's columns that makes a row count as activity, e.g. "
                  "'sessions > 0'. Leave empty if every row is activity.")


class ActiveArgs(BaseModel):
    table: str = Field(description="An activity table with a time column (usage, events, orders).")
    entity_column: str = Field(description=ENTITY_HELP)
    start: str = Field(description="First period. " + PERIOD_HELP)
    end: str = Field(description="Last period. " + PERIOD_HELP)
    grain: Literal["day", "week", "month"] = "month"
    condition: str | None = Field(default=None, description=CONDITION_HELP)


class RetentionArgs(BaseModel):
    table: str = Field(description="An activity table with a time column (usage, events, orders).")
    entity_column: str = Field(description=ENTITY_HELP)
    start: str = Field(description="First cohort period. " + PERIOD_HELP)
    end: str = Field(description="Last cohort period. " + PERIOD_HELP)
    grain: Literal["week", "month"] = "month"
    periods: int = Field(default=6, ge=1, le=12, description="How many periods after the first to follow each cohort.")
    condition: str | None = Field(default=None, description=CONDITION_HELP)


class FunnelArgs(BaseModel):
    table: str = Field(description="An events table with a time column.")
    entity_column: str = Field(description=ENTITY_HELP)
    step_column: str = Field(description="The column holding the event name, e.g. event or status.")
    steps: list[str] = Field(description="The event names in funnel order, e.g. ['signup', 'trial_start', 'paid'].")
    start: str = Field(description="First period. " + PERIOD_HELP)
    end: str = Field(description="Last period. " + PERIOD_HELP)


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
    Tool("distribution", "Percentiles (1st to 99th), a histogram, the shape in words (symmetric or lopsided, "
         "and so whether the median is the fairer 'typical' value), how much the top 1% of rows holds, and how "
         "many values are unusual. Use it when an average may be pulled by a few big values.",
         DistributionArgs, stats_tools.distribution),
    Tool("top_n", "The top or bottom segments of a dimension by a metric in one period.", TopNArgs, generic.top_n),
    Tool("check_change", "Is a change real, or could it be random noise? Runs the right test for the metric "
         "(rates: two-proportion test; averages: t-test; counts: Poisson test per day; totals: day-by-day "
         "t-test) and returns a p-value, a 95% range for the difference and a verdict in words. Use it before "
         "calling a change or a segment's change 'established'.", CheckArgs, stats_tools.check_change),
    Tool("outlier_effect", "The same comparison with and without unusually large or small values. Says "
         "whether the change holds without them. Use it when a total or average may be driven by a few rows.",
         CheckArgs, stats_tools.outlier_effect),
    Tool("mix_vs_rate", "Splits the change in an average or rate (average order value, late rate) into a mix "
         "effect (the weight shifted between groups) and a rate effect (each group's own value changed). Use it "
         "whenever an average moved.", MixArgs, stats_tools.mix_vs_rate),
    Tool("expected_range", "Is one period's value outside what is normal for this metric, judged from the "
         "periods just before it? Use it to say whether a change is unusual or just normal ups and downs.",
         ExpectedArgs, stats_tools.expected_range),
    Tool("calendar_check", "How much of a change is the calendar: per-day change (31 vs 30 days) and what the "
         "later period would have been on the earlier period's weekday pattern. Use it for any month-on-month "
         "change in a total.", CheckArgs, stats_tools.calendar_check),
    Tool("unusual_points", "Days, weeks or months that stand out from their own recent past (days compare with "
         "the same weekday). Use it to find when something broke, or one-off spikes.", UnusualArgs,
         stats_tools.unusual_points),
    Tool("pareto", "How concentrated a metric is: segments from biggest to smallest with running share, and how "
         "few make 80% of the total. Use it for 'who matters most' questions.", ParetoArgs, stats_tools.pareto),
    Tool("correlation", "Do two metrics move together, across the segments of a dimension or over time? Pearson "
         "and Spearman with p-values. A correlation is never proof of cause.", CorrelationArgs,
         stats_tools.correlation),
    Tool("active_users", "Distinct active ids (users, accounts) per day, week or month, split into new and "
         "returning. Product analytics.", ActiveArgs, stats_tools.active_users),
    Tool("retention_cohort", "Cohorts by first activity: of the ids that started in each month (or week), the "
         "share active again 1, 2, ... periods later. Product analytics: retention and churn.", RetentionArgs,
         stats_tools.retention_cohort),
    Tool("funnel", "Of the ids that did step 1, how many went on to each later step, in order. Product "
         "analytics: conversion.", FunnelArgs, stats_tools.funnel),
    Tool("run_sql", "Runs one read-only SELECT. Use it only when no other tool fits; it is checked by the SQL guard "
         "and limited to 1,000 rows.", RunSqlArgs, generic.run_sql),
]}


def run_tool(name: str, args: dict, context: DatasetContext, db_path: Path | None = None, logger=None,
             call_id: str = "") -> ToolResult:
    """
    Validate the arguments, run the tool read-only, and log it. Never raises for
    a bad request: the problem comes back in result.error, written so the AI
    (or you) can correct the call and try again. The log keeps the call's id (t3) and
    its rows, so any number in a finding can be checked later from the log alone.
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
            "tool_call", call_id=call_id, tool=name, args=args, seconds=round(time.perf_counter() - started, 3),
            sql=result.sql, row_count=result.row_count, summary=result.summary,
            columns=result.columns, rows=result.rows, note=result.note, error=result.error,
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
