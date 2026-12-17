"""
dashboard/kpis.py: the KPI row at the top of the dashboard and the report. No AI here.

A KPI card is one metric from the approved semantic layer: its value in the
latest complete month, the month before, and the % change. Analogy: the
"headline numbers" row at the top of a management pack.

The numbers come from the same compare_periods tool the agent uses, run through
run_tool(), so they are read-only, logged, and carry their SQL like any other
number in the app.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from core import database
from schemas.context import DatasetContext
from tools.base import resolve_table
from tools.registry import run_tool

MAX_CARDS = 4


@dataclass
class KPI:
    metric: str
    description: str
    unit: str
    period_a: str
    period_b: str
    value_a: float | None
    value_b: float | None
    pct_change: float | None
    sql: list[str] = field(default_factory=list)


def month_label(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def latest_complete_months(context: DatasetContext, db_path: Path | None = None) -> tuple[str, str] | None:
    """
    The last complete month in the data and the month before, e.g. ("2026-10", "2026-11").
    A month counts as complete if the data reaches its last day; otherwise the
    month before is used, so a half month is never compared with a full one.
    """
    tables = [t for t in context.tables if t.time_column]
    metric_tables = {m.table for m in context.metrics}
    tables = [t for t in tables if t.table in metric_tables] or tables
    if not tables:
        return None
    t = tables[0]
    with database.get_reader(db_path) as con:
        last = con.execute(f'SELECT CAST(MAX("{t.time_column}") AS DATE) FROM {resolve_table(con, t.table)}').fetchone()[0]
    if last is None:
        return None
    if (last + timedelta(days=1)).month == last.month:   # the data stops before the month ends
        last = last.replace(day=1) - timedelta(days=1)
    previous = last.replace(day=1) - timedelta(days=1)
    return month_label(previous), month_label(last)


def kpi_cards(context: DatasetContext, db_path: Path | None = None, logger=None,
              periods: tuple[str, str] | None = None) -> list[KPI]:
    """One KPI per metric (at most MAX_CARDS, additive totals first), for the latest complete month vs the one before."""
    periods = periods or latest_complete_months(context, db_path)
    if periods is None:
        return []
    a, b = periods
    metrics = sorted(context.metrics, key=lambda m: not m.additive)[:MAX_CARDS]
    cards = []
    for m in metrics:
        result = run_tool("compare_periods", {"metric": m.name, "period_a": a, "period_b": b}, context, db_path, logger)
        if result.error:
            continue
        s = result.summary
        cards.append(KPI(metric=m.name, description=m.description, unit=m.unit, period_a=a, period_b=b,
                         value_a=s["value_a"], value_b=s["value_b"], pct_change=s["pct_change"], sql=result.sql))
    return cards
