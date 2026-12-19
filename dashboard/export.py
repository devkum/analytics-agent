"""
dashboard/export.py: the interactive dashboard file. No AI here, so it costs nothing.

One self-contained HTML file, like the report, for exploring the clean data.
Day 6: it has tabs, like the pages of a Power BI report, made from the data:

  Overview        the headline KPIs and trends of every subject area
  one tab per     each main table with a time column and metrics on it
  subject area    (Orders, Subscriptions, Product usage, Support tickets ...):
                  KPI cards with a small trend, each metric over time, what
                  changed between two months by each dimension (with "where the
                  losses / gains came from"), totals by dimension, a table view
  Data quality    the score before and after cleaning, the issues and what was done

Every chart has a one-line takeaway above it, written by code from the numbers
(no AI). A month picker chooses which two months to compare; each tab has
filters for its dimensions. It opens offline and can be emailed: no server,
no accounts.

How it stays honest without a database inside the file:

  1. Code pre-aggregates the clean tables into a small summary table, a "cube":
     one row per month x dimension values, holding each metric's total.
     Analogy: a pivot table's cache, built once from the source data.
  2. Long tails are folded into "Other" (the top 8 values of each dimension are
     kept), so the file stays small.
  3. The page only ADDS UP those totals when you change a filter.

Adding up is only correct for some metrics, so each metric gets a kind:

  sum    additive metrics (revenue, order count): totals add up across cells
  avg    AVG(x) metrics: the cube keeps SUM(x) and COUNT(x), and the page
         divides them, which gives the exact average for any filter
  fixed  everything else (distinct customers, ratios): shown per month for the
         whole data only, never filtered, and the page says so

Every number comes from the approved semantic layer's metric definitions, run
read-only through the SQL guard, like the tools.
"""

import json
import re
from datetime import datetime
from pathlib import Path

import plotly.offline
from jinja2 import Environment, FileSystemLoader, select_autoescape

from core import database, sql_guard
from core.naming import label
from reports.style import BASE_CSS, font_css
from schemas.context import DatasetContext, MetricDef
from tools.base import ToolError, clean_value, join_keys, q, resolve_table

MAX_DIMENSIONS = 3   # filters beyond three make the cube (and the page) too big to be useful
TOP_VALUES = 8       # values kept per dimension; the rest become "Other"
OTHER, BLANK = "Other", "(blank)"
TEMPLATES = Path(__file__).parent / "templates"
LOWER_IS_BETTER = ("cancel", "return", "refund", "churn", "delay", "late", "error", "complaint", "ticket",
                   "cost", "time_to", "duration", "wait")   # a rise in these is bad news: shown in the accent colour
AVG = re.compile(r"^\s*AVG\s*\((.+)\)\s*$", re.IGNORECASE | re.DOTALL)


def metric_kind(m: MetricDef) -> str:
    if m.additive:
        return "sum"
    return "avg" if AVG.match(m.expression) else "fixed"


def base_table(context: DatasetContext) -> str | None:
    """The table most metrics are on (and that has a time column): the dashboard is built around it."""
    timed = {t.table for t in context.tables if t.time_column}
    counts = {}
    for m in context.metrics:
        if m.table in timed:
            counts[m.table] = counts.get(m.table, 0) + 1
    return max(counts, key=counts.get) if counts else None


def pick_dimensions(context: DatasetContext, table: str) -> list:
    """Up to MAX_DIMENSIONS dimension columns that live in, or join to, the base table."""
    picked = []
    for c in context.columns_with_role("dimension") + context.columns_with_role("status"):
        if c.table != table:
            try:
                join_keys(context, table, c.table)
            except ToolError:
                continue
        picked.append(c)
        if len(picked) == MAX_DIMENSIONS:
            break
    return picked


def base_sql(con, context: DatasetContext, table: str, dims: list) -> str:
    """A WITH clause named base: the clean table plus columns dim0, dim1, ... (joined in when needed)."""
    source = resolve_table(con, table)
    selects, joins = ["m.*"], []
    for i, d in enumerate(dims):
        if d.table == table:
            selects.append(f"m.{q(d.column)} AS dim{i}")
        else:
            m_key, d_key = join_keys(context, table, d.table)
            joins.append(f"LEFT JOIN (SELECT {q(d_key)} AS k, ANY_VALUE({q(d.column)}) AS v "
                         f"FROM {resolve_table(con, d.table)} GROUP BY {q(d_key)}) AS j{i} ON m.{q(m_key)} = j{i}.k")
            selects.append(f"j{i}.v AS dim{i}")
    return f"WITH base AS (SELECT {', '.join(selects)} FROM {source} AS m {' '.join(joins)})"


def run(con, sql: str) -> list[tuple]:
    """Our own SQL still goes through the guard (the metric expressions inside were written by Claude)."""
    check = sql_guard.validate_sql(sql, database.get_catalog(con), add_limit=False)
    if not check.ok:
        raise ToolError(f"Dashboard query rejected by the SQL guard: {check.error}")
    return con.execute(check.sql).fetchall()


def fact_tables(context: DatasetContext) -> list[str]:
    """Day 6: every table with a time column and at least one metric, most metrics first: one tab each."""
    timed = {t.table for t in context.tables if t.time_column}
    counts: dict[str, int] = {}
    for m in context.metrics:
        if m.table in timed:
            counts[m.table] = counts.get(m.table, 0) + 1
    return sorted(counts, key=lambda t: -counts[t])


def build_cube(context: DatasetContext, db_path: Path | None = None, table: str | None = None) -> dict:
    """The summary table one tab adds up, plus everything it needs to label it."""
    table = table or base_table(context)
    if table is None:
        raise ValueError("No metric is on a table with a time column, so there is nothing to put over time.")
    time_col = context.table(table).time_column
    month = f"strftime(date_trunc('month', {q(time_col)}), '%Y-%m')"
    metrics = [m for m in context.metrics if m.table == table]
    skipped = [m.name for m in context.metrics if m.table != table]

    with database.get_reader(db_path) as con:
        dims = pick_dimensions(context, table)
        base = base_sql(con, context, table, dims)
        dim_cols = "".join(f", dim{i}" for i in range(len(dims)))

        # The top values of each dimension by row count; the rest are folded into "Other".
        keep = []
        for i in range(len(dims)):
            rows = run(con, f"{base} SELECT dim{i}, COUNT(*) FROM base GROUP BY 1 ORDER BY 2 DESC LIMIT {TOP_VALUES + 1}")
            values = [BLANK if v is None else str(v) for v, _ in rows]
            keep.append(values if len(values) <= TOP_VALUES else values[:TOP_VALUES])

        def fold(i, v):
            v = BLANK if v is None else str(v)
            return v if v in keep[i] else OTHER

        cells: dict[tuple, dict] = {}   # (month, dim values...) -> {measure: total}
        fixed: dict[str, dict] = {}
        # Rows per cell, so the page can tell a part-covered month (data ending mid-month) from a real fall.
        for row in run(con, f"{base} SELECT {month}{dim_cols}, COUNT(*) FROM base GROUP BY ALL"):
            if row[0] is not None:
                cell = (row[0], *[fold(i, v) for i, v in enumerate(row[1:-1])])
                cells.setdefault(cell, {})["__rows"] = cells.get(cell, {}).get("__rows", 0) + row[-1]
        for m in metrics:
            kind = metric_kind(m)
            where = f" WHERE {m.filter}" if m.filter else ""
            if kind == "fixed":
                rows = run(con, f"{base} SELECT {month}, {m.expression} FROM base{where} GROUP BY 1 ORDER BY 1")
                fixed[m.name] = {mo: clean_value(v) for mo, v in rows if mo}
                continue
            if kind == "sum":
                measures = [(m.name, m.expression)]
            else:   # AVG(x) is kept as SUM(x) and COUNT(x), so any filter gives the exact average
                inner = AVG.match(m.expression).group(1)
                measures = [(m.name + "__sum", f"SUM({inner})"), (m.name + "__n", f"COUNT({inner})")]
            for key, expression in measures:
                rows = run(con, f"{base} SELECT {month}{dim_cols}, {expression} FROM base{where} GROUP BY ALL")
                for row in rows:
                    if row[0] is None:
                        continue
                    cell = (row[0], *[fold(i, v) for i, v in enumerate(row[1:-1])])
                    totals = cells.setdefault(cell, {})
                    totals[key] = totals.get(key, 0) + (clean_value(row[-1]) or 0)

    months = sorted({c[0] for c in cells} | {mo for f in fixed.values() for mo in f})
    dim_values = [sorted({c[i + 1] for c in cells}, key=lambda v: (v == OTHER, v)) for i in range(len(dims))]
    measure_keys = [k for m in metrics if metric_kind(m) != "fixed"
                    for k in ([m.name] if metric_kind(m) == "sum" else [m.name + "__sum", m.name + "__n"])] + ["__rows"]
    rows = [[months.index(c[0]), *[dim_values[i].index(v) for i, v in enumerate(c[1:])],
             *[round(t.get(k, 0), 4) for k in measure_keys]] for c, t in sorted(cells.items())]
    info = context.table(table)
    return {
        "table": table,
        "title": label(table),
        "description": info.description if info else "",
        "months": months,
        "dimensions": [{"name": f"{d.table}.{d.column}", "label": label(d.column),
                        "values": dim_values[i]} for i, d in enumerate(dims)],
        "metrics": [{"name": m.name, "label": label(m.name), "unit": m.unit,
                     "kind": metric_kind(m), "description": m.description,
                     "lower": m.unit in ("days", "hours", "minutes") or any(w in m.name.lower() for w in LOWER_IS_BETTER)}
                    for m in metrics],
        "measures": measure_keys,
        "rows": rows,
        "fixed": fixed,
        "skipped_metrics": skipped,
    }


def quality_summary(state) -> dict | None:
    """Day 6: the Data quality tab: score before and after, each issue and what was done about it."""
    before, after = getattr(state, "dq_report", None), getattr(state, "after_report", None)
    if before is None:
        return None
    actions = getattr(state, "issue_actions", {}) or {}
    steps = getattr(state, "steps", []) or []
    fixed_by = {n: st.title for st in steps if st.accepted for n in st.fixes_issues}
    issues = []
    for n, i in enumerate(before.issues, start=1):
        chosen = actions.get(n, {}).get("action", "")
        done = fixed_by.get(n) or {"exclude": "Rows excluded", "flag": "Kept and flagged", "fill": "Filled with a default",
                                    "sql": "Fixed with edited SQL"}.get(chosen, "Left as it is")
        issues.append({"check": label(i.check), "where": f"{label(i.table)}" + (f" · {label(i.column)}" if i.column else ""),
                       "severity": i.severity, "rows": i.rows_affected, "pct": round(i.pct_affected, 2),
                       "what": i.description, "done": done})
    return {
        "before": before.quality_score, "after": after.quality_score if after else None,
        "issues": issues,
        "steps": [{"title": st.title, "table": label(st.table), "status": st.status, "rows_before": st.rows_before,
                   "rows_after": st.rows_after, "rows_changed": st.rows_changed} for st in steps if st.accepted],
    }


def headline(context) -> str:
    """The page title: the first sentence of the dataset summary, cut short (e.g. "An online retailer")."""
    text = (context.domain_summary or "").strip()
    first = re.split(r"(?<=[.;:])\s|,\s| with | that | selling ", text, maxsplit=1)[0].rstrip(".;:")
    return first if 3 <= len(first) <= 60 else "Data dashboard"


def build_dashboard(state, path: Path | None = None) -> Path:
    """Write runs/<run_id>/dashboard.html from the clean tables and the approved semantic layer."""
    tables = fact_tables(state.context)
    if not tables:
        raise ValueError("No metric is on a table with a time column, so there is nothing to put over time.")
    pages = [build_cube(state.context, state.db_path, t) for t in tables]
    data = {"pages": pages, "quality": quality_summary(state)}
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
    html = env.get_template("dashboard.html.j2").render(
        title="Data dashboard", headline=headline(state.context),
        summary=state.context.domain_summary, run_id=state.run_id,
        generated=datetime.now().strftime("%d %b %Y, %H:%M"),
        # "</" inside a <script> would end it early, so it is written as "<\/" (same text to JavaScript).
        data_json=json.dumps(data, separators=(",", ":")).replace("</", "<\\/"),
        plotly_js=plotly.offline.get_plotlyjs(),
        fonts=font_css(), base_css=BASE_CSS,
    )
    path = path or state.logger.path.parent / "dashboard.html"
    path.write_text(html, encoding="utf-8")
    if getattr(state, "logger", None):
        state.logger.log("dashboard_built", path=str(path), tabs=[p["title"] for p in pages],
                         cells=sum(len(p["rows"]) for p in pages))
    return path
