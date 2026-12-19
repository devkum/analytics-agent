"""
schemas/quality.py: the agreed shape of data quality results.

DQIssue is one problem found by a check (e.g. "orders.city is empty in 630 rows").
DQReport is the full list plus an overall quality score.
DateOrderRule describes a business rule like "a delivery can't happen before its order".

Day 2 added the AI's issue explanations and CleaningStep (a proposed fix,
waiting for your approval) at the bottom.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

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
    # Day 5: a SQL condition, written by code, that is TRUE for exactly the affected rows.
    # The table is called t, e.g. 't."city" IS NULL'. The in-app actions (exclude, flag)
    # are built from it. None for exact duplicate rows, which no single condition can pick out.
    row_condition: str | None = None
    key_column: str | None = None   # for duplicate_keys: the id column that repeats
    # Day 6: Claude's recommended action for this issue (you still decide), checked by code
    # against the actions that make sense for it (core/issue_actions.actions_for).
    recommended_action: str = ""        # leave | exclude | flag | fill | cap, or "" if none
    recommended_value: str = ""         # for fill: the default value Claude suggests
    recommendation_reason: str = ""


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


# ---------------------------------------------------------------------------
# Day 2: what Claude adds to the data quality report
# ---------------------------------------------------------------------------

class IssueExplanation(BaseModel):
    issue_number: int = Field(description="The number of the issue in the list you were given.")
    explanation: str = Field(description="One or two sentences: what this means for the business and for analysis.")
    recommended_action: Literal["leave", "exclude", "flag", "fill", "cap"] = Field(default="leave", description=(
        "What you recommend doing with the affected rows. leave: valid data or too small to matter. exclude: drop "
        "the rows (for duplicates: keep one copy). flag: keep them but add a true/false column marking them. "
        "fill: put a default value in empty cells (only for empty values). cap: only for unusual or outlier "
        "numbers: limit values to the 1st and 99th percentile, keeping every row."))
    fill_value: str = Field(default="", description="Only for fill: the default to use, e.g. 'Unknown'.")
    action_reason: str = Field(default="", description="One short sentence: why this action, and its trade-off.")


class IssueExplanations(BaseModel):
    """Claude's reply to the quality agent: one explanation per issue."""

    items: list[IssueExplanation]


class ProposedStep(BaseModel):
    """One cleaning step as Claude proposes it (before code checks it)."""

    table: str = Field(description="The table this step cleans.")
    title: str = Field(description="Short name, e.g. 'Remove exact duplicate orders'.")
    why: str = Field(description="One or two sentences: why, and what the trade-off is.")
    sql: str = Field(description="One SELECT that reads from {input} and returns the same columns in the same order.")
    fixes_issues: list[int] = Field(description="Numbers of the issues this step fixes.")


class SkippedIssue(BaseModel):
    issue_number: int
    reason: str = Field(description="Why no cleaning step is proposed for this issue.")


class CleaningProposal(BaseModel):
    """Claude's reply to the transform agent."""

    steps: list[ProposedStep]
    not_fixed: list[SkippedIssue] = Field(description="Issues deliberately left alone, with the reason.")


StepStatus = Literal["proposed", "approved", "edited", "rejected", "reverted"]


class CleaningStep(BaseModel):
    """
    A cleaning step as the app tracks it: Claude's proposal, plus what code
    measured and what you decided. Steps never change the raw tables: each
    applied step writes its own new table (clean_<table>_<step_id>), so any
    step can be undone by rebuilding without it.
    """

    step_id: str                     # s1, s2, ...
    table: str
    title: str
    why: str
    sql: str                         # the SQL that will run ({input} = the table before this step)
    original_sql: str                # what Claude proposed, kept for the audit trail
    fixes_issues: list[int] = []
    status: StepStatus = "proposed"  # approved and edited both mean "you said yes"
    rows_before: int | None = None   # rows in the input table
    rows_after: int | None = None    # rows in the output table
    rows_changed: int | None = None  # rows removed or modified by this step
    output_table: str | None = None  # set once the step has been applied
    error: str = ""                  # why code rejected the SQL, if it did

    @property
    def accepted(self) -> bool:
        return self.status in ("approved", "edited")
