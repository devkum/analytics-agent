"""
schemas/context.py: the agreed shape of a table "profile".

A Pydantic model is like a form with required fields and types. If code tries
to fill it with the wrong thing (text where a number should be, a missing
field), Pydantic raises an error straight away instead of letting bad data
flow into the next step. These models are the "contracts" between steps.

Day 2 added the semantic layer models (DatasetContext and its parts) at the bottom.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from schemas.quality import DateOrderRule


class ColumnProfile(BaseModel):
    """Summary statistics for one column, like a column's row in a data dictionary."""

    name: str
    data_type: str             # e.g. VARCHAR (text), DOUBLE (decimal number), DATE
    null_count: int            # how many cells are empty
    null_pct: float            # empty cells as a % of all rows
    distinct_count: int        # how many different values appear
    min_value: Any = None      # smallest value (numbers and dates only)
    max_value: Any = None      # largest value (numbers and dates only)
    sample_values: list[Any] = []  # a few example values


class TableProfile(BaseModel):
    """A profile of one table: its size plus a ColumnProfile per column."""

    table_name: str
    row_count: int
    columns: list[ColumnProfile]

    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]


# ---------------------------------------------------------------------------
# The semantic layer (Day 2)
#
# A "semantic layer" is the business meaning of the data, written down once:
# what each table and column means, how tables join, and how each metric is
# calculated. Analogy: the "definitions" tab every good KPI workbook has, so
# that "revenue" means the same thing on every sheet.
#
# Claude proposes it from the profiles (it never sees the raw data), code
# checks it, and you review and edit it before anything else uses it.
# The Field(description=...) texts are sent to Claude as part of the schema,
# so they double as instructions.
# ---------------------------------------------------------------------------

ColumnRole = Literal["id", "timestamp", "measure", "dimension", "status", "text"]


class ColumnInfo(BaseModel):
    table: str
    column: str
    role: ColumnRole = Field(description=(
        "id: identifies a row or points to another table. timestamp: a date or time. "
        "measure: a number you sum or average (amount, quantity). dimension: something you group by "
        "(city, category, plan). status: a state or outcome (delivered, cancelled). text: free text."
    ))
    description: str = Field(description="One short sentence on what the column means in business terms.")


class TableInfo(BaseModel):
    table: str
    grain: str = Field(description="What one row means, e.g. 'one row per order'.")
    description: str
    time_column: str | None = Field(
        default=None, description="The main date column used to place rows in time, or null if there is none."
    )


class Relationship(BaseModel):
    """A join: from_table.from_column points to to_table.to_column (like a VLOOKUP key)."""

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    match_rate: float | None = Field(
        default=None, description="Leave null: code measures this from the data."
    )


class MetricDef(BaseModel):
    """
    A business metric written as SQL, e.g. revenue = SUM(amount) WHERE status = 'delivered'.
    Tools later expand a metric name into exactly this SQL, so every number
    built on "revenue" uses the same, approved definition.
    """

    name: str = Field(description="Short snake_case name, e.g. revenue, order_count, avg_order_value.")
    description: str
    table: str = Field(description="The one table the metric is calculated from.")
    expression: str = Field(description="A SQL aggregate over that table's columns, e.g. SUM(amount) or COUNT(DISTINCT order_id).")
    filter: str | None = Field(
        default=None, description="Optional SQL condition on that table, e.g. status = 'delivered'. Null for none."
    )
    unit: str = Field(description="currency, count, percent, ratio, days, or another plain word.")
    additive: bool = Field(description=(
        "True if segment values add up to the total (sums and counts). "
        "False for averages, ratios and distinct counts of things that can appear in several segments."
    ))


class DatasetContext(BaseModel):
    """Everything later steps need to know about the meaning of the data."""

    domain_summary: str = Field(description="Two sentences: what business this data seems to describe.")
    tables: list[TableInfo]
    columns: list[ColumnInfo]
    relationships: list[Relationship]
    metrics: list[MetricDef]
    default_grain: Literal["day", "week", "month"] = Field(
        description="The time bucket that best suits the data's date range."
    )
    date_rules: list[DateOrderRule] = Field(description=(
        "Pairs of dates where one must not come before the other, e.g. delivery after order. "
        "Use join_column when the two dates are in different tables."
    ))

    # Small helpers so other code doesn't repeat these lookups.
    def table(self, name: str) -> TableInfo | None:
        return next((t for t in self.tables if t.table == name), None)

    def metric(self, name: str) -> MetricDef | None:
        return next((m for m in self.metrics if m.name == name), None)

    def columns_with_role(self, *roles: str) -> list[ColumnInfo]:
        return [c for c in self.columns if c.role in roles]


class ContextCheck(BaseModel):
    """What code found when it checked a DatasetContext against the real data."""

    errors: list[str] = []    # must be fixed before approval (e.g. a metric's SQL doesn't run)
    warnings: list[str] = []  # worth a look, but allowed (e.g. a join only matches 93% of rows)

    @property
    def ok(self) -> bool:
        return not self.errors
