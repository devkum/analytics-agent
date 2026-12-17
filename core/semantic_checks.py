"""
core/semantic_checks.py: code checks the semantic layer that Claude proposed.

Claude can make mistakes: name a column that doesn't exist, write metric SQL
that doesn't run, or invent a join that barely matches. So before you even
see the proposal, code tests every part of it against the real database.

  errors    must be fixed before you can approve (the app blocks the button)
  warnings  worth reading, but allowed

This is also where code (not Claude) measures each join's MATCH RATE: the
share of rows whose key finds a partner in the other table. Analogy: the %
of a VLOOKUP column that doesn't come back as #N/A.
"""

import re

import duckdb

from core import sql_guard
from core.database import get_catalog
from core.ingestion import is_date_type
from schemas.context import ContextCheck, DatasetContext

LOW_MATCH_WARNING = 0.95  # below this, warn
LOW_MATCH_ERROR = 0.50    # below this, the join is almost certainly wrong


def q(name: str) -> str:
    return f'"{name}"'


def non_additive_reason(expression: str) -> str | None:
    """
    Why a metric can't be additive, judged from its SQL, or None if it can be.
    Additive means the segment values add up to the total (city A + city B = all).
      COUNT(DISTINCT customer_id)  a customer who buys in two cities is counted in both
      AVG(...)                     averages of segments don't add up to the overall average
      SUM(a) / SUM(b)              neither do ratios
    """
    sql = " ".join(expression.upper().split())
    if re.search(r"COUNT\s*\(\s*DISTINCT", sql) or "APPROX_COUNT_DISTINCT" in sql:
        return "it counts distinct values, and one value can appear in several segments"
    if re.search(r"\b(AVG|MEDIAN|QUANTILE\w*|PERCENTILE\w*|MIN|MAX)\s*\(", sql):
        return "averages, medians, minimums and maximums of segments don't add up to the total"
    if "/" in sql:
        return "it is a ratio, and ratios of segments don't add up to the total"
    return None


def metric_test_sql(table: str, expression: str, filter_sql: str | None) -> str:
    """The SQL used to test a metric: compute it once over the whole table."""
    where = f" WHERE {filter_sql}" if filter_sql else ""
    return f"SELECT {expression} AS value FROM {table}{where}"


def check_context(context: DatasetContext, con: duckdb.DuckDBPyConnection) -> ContextCheck:
    """
    Check every table, column, join, metric and date rule in the context.
    Also fills in each relationship's match_rate. Uses whatever connection
    you pass; give it a read-only one.
    """
    catalog = get_catalog(con)
    raw_tables = {t for t in catalog if not t.startswith("clean_")}
    check = ContextCheck()
    err, warn = check.errors.append, check.warnings.append

    def column_exists(table: str, column: str) -> bool:
        return table.lower() in catalog and column.lower() in catalog[table.lower()]

    def column_type(table: str, column: str) -> str:
        return con.execute(
            "SELECT data_type FROM information_schema.columns WHERE table_name = ? AND column_name = ?",
            [table, column],
        ).fetchone()[0]

    # --- Tables ----------------------------------------------------------------
    described = {t.table for t in context.tables}
    for t in context.tables:
        if t.table not in raw_tables:
            err(f"Table '{t.table}' does not exist. Tables: {', '.join(sorted(raw_tables))}.")
            continue
        if t.time_column:
            if not column_exists(t.table, t.time_column):
                err(f"Time column '{t.table}.{t.time_column}' does not exist.")
            elif not is_date_type(column_type(t.table, t.time_column)):
                err(f"Time column '{t.table}.{t.time_column}' is not a date or timestamp.")
    for missing in sorted(raw_tables - described):
        warn(f"Table '{missing}' has no description in the semantic layer.")

    # --- Columns -----------------------------------------------------------------
    described_cols = set()
    for c in context.columns:
        if not column_exists(c.table, c.column):
            err(f"Column '{c.table}.{c.column}' does not exist.")
        described_cols.add((c.table.lower(), c.column.lower()))
    for table in sorted(raw_tables & {t.lower() for t in described}):
        for column in sorted(catalog[table]):
            if (table, column) not in described_cols:
                warn(f"Column '{table}.{column}' has no role or description.")

    # --- Relationships (joins), with match rate measured by code -------------------
    for r in context.relationships:
        label = f"{r.from_table}.{r.from_column} -> {r.to_table}.{r.to_column}"
        if not (column_exists(r.from_table, r.from_column) and column_exists(r.to_table, r.to_column)):
            err(f"Join {label} uses a column that does not exist.")
            continue
        total, matched = con.execute(f"""
            SELECT COUNT(*),
                   COUNT(*) FILTER (WHERE f.{q(r.from_column)} IN (SELECT {q(r.to_column)} FROM {r.to_table}))
            FROM {r.from_table} f
            WHERE f.{q(r.from_column)} IS NOT NULL
        """).fetchone()
        r.match_rate = round(matched / total, 4) if total else 0.0
        if r.match_rate < LOW_MATCH_ERROR:
            err(f"Join {label} matches only {r.match_rate:.1%} of rows, so it is probably wrong.")
        elif r.match_rate < LOW_MATCH_WARNING:
            warn(f"Join {label} matches {r.match_rate:.1%} of rows; the rest point at nothing.")

    # --- Metrics: each one must pass the SQL guard AND actually run ---------------
    names = [m.name for m in context.metrics]
    for dup in sorted({n for n in names if names.count(n) > 1}):
        err(f"Metric name '{dup}' is used more than once.")
    for m in context.metrics:
        if not m.name.replace("_", "").isalnum() or not m.name[:1].isalpha():
            err(f"Metric name '{m.name}' should be snake_case letters, digits and underscores.")
        if m.table not in raw_tables:
            err(f"Metric '{m.name}' uses table '{m.table}', which does not exist.")
            continue
        info = context.table(m.table)
        if info is None or not info.time_column:
            warn(f"Metric '{m.name}' is on table '{m.table}', which has no time column, so it can't be compared over time.")

        reason = non_additive_reason(m.expression)
        if m.additive and reason:
            err(f"Metric '{m.name}' is marked additive, but {reason}. Untick additive.")

        sql = metric_test_sql(m.table, m.expression, m.filter)
        guard = sql_guard.validate_sql(sql, catalog)
        if not guard.ok:
            err(f"Metric '{m.name}' SQL is not valid: {guard.error}")
            continue
        try:
            rows = con.execute(guard.sql).fetchall()
        except duckdb.Error as e:
            err(f"Metric '{m.name}' SQL failed to run: {str(e).splitlines()[0]}")
            continue
        if len(rows) != 1:
            err(f"Metric '{m.name}' must give one number for the whole table (use SUM, COUNT, AVG...), got {len(rows)} rows.")
        elif not isinstance(rows[0][0], (int, float)) and rows[0][0] is not None:
            # DuckDB may return Decimal for some sums; that's still a number.
            if type(rows[0][0]).__name__ != "Decimal":
                err(f"Metric '{m.name}' must return a number, got {rows[0][0]!r}.")

    # --- Date rules ------------------------------------------------------------------
    for rule in context.date_rules:
        label = f"{rule.later_table}.{rule.later_column} >= {rule.earlier_table}.{rule.earlier_column}"
        if not (column_exists(rule.earlier_table, rule.earlier_column) and column_exists(rule.later_table, rule.later_column)):
            err(f"Date rule {label} uses a column that does not exist.")
        elif rule.earlier_table != rule.later_table and not (
            rule.join_column
            and column_exists(rule.earlier_table, rule.join_column)
            and column_exists(rule.later_table, rule.join_column)
        ):
            err(f"Date rule {label} is across two tables, so it needs a join_column that exists in both.")

    return check
