"""
schemas/context.py: the agreed shape of a table "profile".

A Pydantic model is like a form with required fields and types. If code tries
to fill it with the wrong thing (text where a number should be, a missing
field), Pydantic raises an error straight away instead of letting bad data
flow into the next step. These models are the "contracts" between steps.

Day 2 adds DatasetContext and MetricDef (the semantic layer) to this file.
"""

from typing import Any

from pydantic import BaseModel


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
