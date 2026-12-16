"""
schemas/quality.py: the agreed shape of data quality results.

DQIssue is one problem found by a check (e.g. "orders.city is empty in 630 rows").
DQReport is the full list plus an overall quality score.
DateOrderRule describes a business rule like "a delivery can't happen before its order".

Day 2 adds CleaningStep (a proposed fix, waiting for your approval) to this file.
"""

from typing import Any, Literal

from pydantic import BaseModel

Severity = Literal["high", "medium", "low"]


class DQIssue(BaseModel):
    check: str                 # which check found it, e.g. "nulls", "duplicate_rows"
    table: str
    column: str | None = None  # None when the issue is about whole rows
    severity: Severity
    rows_affected: int
    pct_affected: float        # rows_affected as a % of the table's rows
    example_values: list[Any] = []
    description: str           # plain-English summary written by code
    explanation: str = ""      # business meaning, filled in by the AI on Day 2


class DQReport(BaseModel):
    issues: list[DQIssue]
    checks_run: list[str]                # every check that ran, including ones that found nothing
    quality_score: float                 # 0 to 100, higher is cleaner
    score_by_table: dict[str, float]
    total_cells: int
    weighted_bad_cells: float


class DateOrderRule(BaseModel):
    """
    "later_column must not be before earlier_column", optionally across two tables
    joined on join_column. Example: delivery.delivered_at >= orders.order_date.
    """

    earlier_table: str
    earlier_column: str
    later_table: str
    later_column: str
    join_column: str | None = None  # needed when the two columns are in different tables
