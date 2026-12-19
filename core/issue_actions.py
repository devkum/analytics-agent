"""
core/issue_actions.py: your own action for each data quality issue (Day 5). No AI here.

At checkpoint 2, Claude proposes cleaning steps for some issues and leaves
others alone. Here every issue gets a choice you make in the app, so nobody
has to fix the raw CSV files and upload them again:

  leave     Leave as is           nothing changes (the default)
  exclude   Exclude these rows    drop the affected rows (for duplicates: keep one copy)
  flag      Keep and flag them    keep every row, add a true/false column dq_flag_...
                                  marking the affected ones, so you can filter later
  fill      Fill with a default   for empty cells only: put a value you type in them
  cap       Cap at 1st/99th pct   Day 7, for unusual numbers: values below the 1st percentile become the
                                  1st percentile, above the 99th become the 99th ("winsorizing"). Every row
                                  stays; extreme values just stop dragging averages and totals around.
  sql       Write my own SQL      start from the "exclude" SQL and edit it

Code writes the SQL from the issue's row_condition (written by the check that
found it, e.g. t."city" IS NULL), so the action targets exactly the rows the
check counted. Each action becomes an ordinary cleaning step (u1, u2, ...): it
goes through the same SQL guard, is measured the same way (rows changed), and
can be reverted on the next screen like Claude's steps.

Analogy: the "Remove duplicates", filter and "Find and replace" buttons in a
spreadsheet, except each click is written down as a step you can undo.
"""

import re
from pathlib import Path

from core import cleaning, database
from schemas.context import TableProfile
from schemas.quality import CleaningStep, DQIssue

ACTIONS = {
    "leave": "Leave as is",
    "exclude": "Exclude these rows",
    "flag": "Keep and flag them",
    "fill": "Fill with a default",
    "cap": "Cap at the 1st and 99th percentile",
    "sql": "Write my own SQL",
}


def actions_for(issue: DQIssue) -> list[str]:
    """Which actions make sense for this issue. Fill only applies to empty cells."""
    if issue.check == "duplicate_rows":
        return ["leave", "exclude", "flag", "sql"]
    options = ["leave", "exclude", "flag"]
    if issue.check == "nulls":
        options.append("fill")
    if issue.check in ("outliers", "unusual_values") and issue.column:
        options.append("cap")
    return options + ["sql"]


def label_for(issue: DQIssue, action: str) -> str:
    if action == "exclude" and issue.check in ("duplicate_rows", "duplicate_keys"):
        return "Keep one copy, drop the rest"
    return ACTIONS[action]


def flag_column(issue: DQIssue) -> str:
    """dq_flag_negative_values_amount: what the flag column is called."""
    name = f"{cleaning.FLAG_PREFIX}{issue.check}_{issue.column or 'rows'}".lower()
    return re.sub(r"[^a-z0-9_]", "_", name)


def q(name: str) -> str:
    return f'"{name}"'


def sql_literal(value: str) -> str:
    """Text typed by a person as a safe SQL string: O'Brien -> 'O''Brien'."""
    return "'" + value.replace("'", "''") + "'"


def action_sql(issue: DQIssue, action: str, profile: TableProfile, value: str = "") -> str:
    """The cleaning SQL for one action. Reads from {input}, like every cleaning step."""
    cols = ", ".join(q(c) for c in profile.column_names())
    if action == "exclude" or action == "sql":
        if issue.check == "duplicate_rows":
            return "SELECT DISTINCT * FROM {input}"
        if issue.check == "duplicate_keys":
            k = q(issue.key_column)
            return f"SELECT * FROM {{input}} QUALIFY ROW_NUMBER() OVER (PARTITION BY {k} ORDER BY {k}) = 1"
        return f"SELECT * FROM {{input}} AS t WHERE NOT COALESCE(({issue.row_condition}), FALSE)"
    if action == "flag":
        if issue.check == "duplicate_rows":
            return (f"SELECT *, ROW_NUMBER() OVER (PARTITION BY {cols}) > 1 AS {flag_column(issue)} FROM {{input}}")
        return f"SELECT *, COALESCE(({issue.row_condition}), FALSE) AS {flag_column(issue)} FROM {{input}} AS t"
    if action == "fill":
        dtype = next(c.data_type for c in profile.columns if c.name == issue.column)
        c = q(issue.column)
        return f"SELECT * REPLACE (COALESCE({c}, CAST({sql_literal(value)} AS {dtype})) AS {c}) FROM {{input}}"
    if action == "cap":
        low, high = (float(x) for x in value.split(","))
        c = q(issue.column)
        dtype = next(col.data_type for col in profile.columns if col.name == issue.column)
        return (f"SELECT * REPLACE (CAST(LEAST(GREATEST({c}, {low!r}), {high!r}) AS {dtype}) AS {c}) "
                f"FROM {{input}}")
    raise ValueError(f"No SQL for action '{action}'.")


def cap_limits(issue: DQIssue, db_path: Path | None = None) -> str:
    """The 1st and 99th percentile of the issue's column in the raw table, as 'low,high' for action 'cap'."""
    c = q(issue.column)
    with database.get_reader(db_path) as con:
        low, high = con.execute(f"SELECT QUANTILE_CONT({c}, 0.01), QUANTILE_CONT({c}, 0.99) FROM "
                                f"{q(issue.table)}").fetchone()
    return f"{float(low)},{float(high)}"


def build_step(number: int, issue: DQIssue, action: str, profiles: list[TableProfile], value: str = "",
               sql: str | None = None, db_path: Path | None = None) -> CleaningStep:
    """
    Your action as a cleaning step, already checked and measured (as if it ran alone
    on the raw table). sql overrides the code-written SQL ("Write my own SQL").
    """
    profile = next(p for p in profiles if p.table_name == issue.table)
    if action == "cap" and not re.fullmatch(r"\s*-?[\d.eE+-]+\s*,\s*-?[\d.eE+-]+\s*", value or ""):
        value = cap_limits(issue, db_path)
    written = action_sql(issue, "exclude" if action == "sql" else action, profile, value)
    final = (sql or written).strip()
    where = f"{issue.table}.{issue.column}" if issue.column else issue.table
    step = CleaningStep(
        step_id=f"u{number}", table=issue.table, sql=final, original_sql=written,
        title=f"{label_for(issue, action)}: {issue.check.replace('_', ' ')} in {where}",
        why=f"Your action for issue {number}: {issue.description}", fixes_issues=[number], status="approved",
    )
    with database.get_reader(db_path) as con:
        return cleaning.check_step(step, con)
