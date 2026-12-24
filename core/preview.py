"""
core/preview.py: the "Preview data" pop-up on the profile page. No AI here.

Shows the first rows of a file exactly as it was loaded, before any cleaning,
with filters like Excel's column filters. Two things to know:

  - Filters search the WHOLE file, then the first 100 matching rows are shown.
    Filtering only the 100 rows on screen would hide matches further down.
  - Nothing typed into a filter becomes part of the SQL text. DuckDB receives the
    values separately (the "?" marks), so no value can change the query.

Three kinds of filter, picked from the column's type and its number of distinct values:
  range     from / to, for numbers and dates
  values    a tick list, for columns with few different values (city, status)
  contains  part of the text, for everything else (names, ids, comments)
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

import config
from core import database
from core.ingestion import is_date_type, is_numeric_type
from schemas.context import ColumnProfile

EMPTY = "(empty)"   # how a missing value appears in a tick list, like Excel's "(Blanks)"


@dataclass
class ColumnFilter:
    """One filter. Only the fields its kind needs are filled in."""

    column: str
    kind: str                       # range | values | contains
    low: Any = None
    high: Any = None
    values: list[str] | None = None
    text: str = ""


def q(name: str) -> str:
    """Wrap a name in double quotes so SQL accepts any column name."""
    return '"' + name.replace('"', '""') + '"'


def filter_kind(col: ColumnProfile) -> str:
    """Which kind of filter fits this column."""
    if is_date_type(col.data_type):
        return "range"
    if col.distinct_count <= config.PREVIEW_MAX_TICKS:
        return "values"
    return "range" if is_numeric_type(col.data_type) else "contains"


def conditions(filters: list[ColumnFilter]) -> tuple[str, list]:
    """The WHERE clause for these filters (all must hold) and the values that go with its "?" marks."""
    parts, values = [], []
    for f in filters:
        c = q(f.column)
        if f.kind == "values" and f.values:
            wanted = [v for v in f.values if v != EMPTY]
            either = [f"CAST({c} AS VARCHAR) IN ({', '.join('?' for _ in wanted)})"] if wanted else []
            either += [f"{c} IS NULL"] if EMPTY in f.values else []
            parts.append("(" + " OR ".join(either) + ")")
            values += wanted
        elif f.kind == "contains" and f.text.strip():
            parts.append(f"CONTAINS(LOWER(CAST({c} AS VARCHAR)), LOWER(?))")
            values.append(f.text.strip())
        elif f.kind == "range":
            # A date-and-time column is compared by its date, so "to 5 Nov" includes all of 5 November.
            side = f"CAST({c} AS DATE)" if hasattr(f.low if f.low is not None else f.high, "year") else c
            if f.low is not None:
                parts.append(f"{side} >= ?")
                values.append(f.low)
            if f.high is not None:
                parts.append(f"{side} <= ?")
                values.append(f.high)
    return (" WHERE " + " AND ".join(parts) if parts else ""), values


def preview_rows(table: str, filters: list[ColumnFilter] | None = None, db_path: Path | None = None,
                 limit: int = config.PREVIEW_ROWS) -> tuple[pd.DataFrame, int]:
    """(the first `limit` matching rows in file order, how many rows of the whole file match)."""
    where, values = conditions(filters or [])
    with database.get_reader(db_path) as con:
        rows = con.execute(f"SELECT * FROM {q(table)}{where} LIMIT {int(limit)}", values).df()
        matching = con.execute(f"SELECT COUNT(*) FROM {q(table)}{where}", values).fetchone()[0]
    return rows, matching


def tick_list(table: str, column: str, db_path: Path | None = None) -> list[str]:
    """Every value of a column for its tick list, sorted, with (empty) last if some cells are blank."""
    c = q(column)
    with database.get_reader(db_path) as con:
        texts = [r[0] for r in con.execute(
            f"SELECT CAST(v AS VARCHAR) FROM (SELECT DISTINCT {c} AS v FROM {q(table)} WHERE {c} IS NOT NULL) ORDER BY v"
        ).fetchall()]
        blanks = con.execute(f"SELECT COUNT(*) FROM {q(table)} WHERE {c} IS NULL").fetchone()[0]
    return texts + ([EMPTY] if blanks else [])
