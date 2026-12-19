"""
tools/stats_tools.py: the statistical lens (Day 7). Tools that work on ANY dataset, like tools/generic.py.

SQL fetches summary numbers (counts, averages, variances, per-day values); core/stats.py does the maths.
Every result carries its SQL, so every number can be traced, and a plain-words verdict, so Claude
quotes the verdict instead of interpreting a p-value itself.

  check_change     is a change real or could it be noise? (the right test for the kind of metric)
  outlier_effect   does the conclusion survive without the extreme values?
  mix_vs_rate      did an average move because each group changed, or because the mix of groups changed?
  expected_range   is this period's value outside what is normal for this metric?
  calendar_check   is the change just a calendar effect (31 vs 30 days, more weekends)?
  unusual_points   which days, weeks or months stand out from their own recent past?
  pareto           how concentrated is a metric: how few segments make 80% of it?
  correlation      do two metrics move together (across segments or over time)?

Product analytics (they need an activity table with an id column and a time column):
  active_users     distinct active ids per day, week or month: new vs returning
  retention_cohort of the ids that started in a month (or week), what share were still active k periods later?
  funnel           of the ids that did step 1, how many went on to step 2, 3, ...?

Analogy: the "Data Analysis ToolPak" in Excel (t-test, descriptive statistics, histogram), wired to the
approved metric definitions so nobody computes revenue a different way for a test.
"""

import re
from datetime import date, timedelta

import duckdb

import config
from core import stats
from schemas.context import DatasetContext
from tools.base import (
    ToolError, ToolResult, get_dimension, get_metric, metric_base_sql, parse_filters, parse_period, pct_change,
    period_filter, q, resolve_table, run_query, time_column,
)
from tools.generic import BLANK, NO_DATA, _metric_value, _segments, _with_filters, find_count_metric, turning_points

AVG_OF = re.compile(r"^\s*AVG\s*\((.+)\)\s*$", re.I | re.S)
SUM_OR_AVG_OF_COLUMN = re.compile(r"^\s*(SUM|AVG)\s*\(\s*\"?([A-Za-z_][\w]*)\"?\s*\)\s*$", re.I)


def _round(d: dict) -> dict:
    """Round floats for reading (p-values keep 4 significant figures, so 0.00012 doesn't become 0)."""
    out = {}
    for k, v in d.items():
        if isinstance(v, float):
            out[k] = float(f"{v:.4g}") if k == "p_value" else round(v, 4)
        else:
            out[k] = v
    return out


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days)]


def _daily(con, context, m, start: date, end: date, fs) -> tuple[dict[date, float], str]:
    """The metric per calendar day in [start, end): {day: value}, days with no rows left out."""
    t = time_column(context, m)
    base, _ = metric_base_sql(con, context, m, filters=fs)
    sql = (f"{base} SELECT CAST({q(t)} AS DATE) AS day, {m.expression} AS value FROM base "
           f"WHERE {period_filter(m, t, start, end, fs)} GROUP BY 1 ORDER BY 1")
    _, rows, ran = run_query(con, sql)
    return {date.fromisoformat(str(r["day"])[:10]): r["value"] for r in rows if r["value"] is not None}, ran


def _filled(daily: dict[date, float], start: date, end: date, additive: bool) -> list[float]:
    """Per-day values for every day in the period. For sums and counts a day with no rows is 0."""
    return [daily.get(d, 0.0) if additive else daily[d] for d in _days(start, end) if additive or d in daily]


# ---------------------------------------------------------------------------
# Is it real?
# ---------------------------------------------------------------------------

def check_change(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, period_a: str,
                 period_b: str, filters: dict | None = None) -> ToolResult:
    """
    Is the change between two periods bigger than normal random variation? Picks the right test:
      - an average of 0/1 values (late rate, conversion): two-proportion z-test, row by row
      - any other average (order value, delivery days): Welch's t-test, row by row
      - a count of events (orders, tickets): Poisson rate test, per day (so 31 vs 30 days is fair)
      - anything else (revenue, MRR, ratios): Welch's t-test on the per-day values: is the gap bigger
        than the usual day-to-day swings?
    """
    m = get_metric(context, metric)
    fs = parse_filters(context, filters)
    a_s, a_e, label_a = parse_period(period_a)
    b_s, b_e, label_b = parse_period(period_b)
    va, _, _, tables, sql_a = _metric_value(con, context, m, period_a, fs)
    vb, _, _, _, sql_b = _metric_value(con, context, m, period_b, fs)
    sql = [sql_a, sql_b]
    t = time_column(context, m)
    base, _ = metric_base_sql(con, context, m, filters=fs)
    inner = AVG_OF.match(m.expression)
    if inner:
        x = inner.group(1)
        summ = (f"COUNT(({x})) AS n, AVG(({x})::DOUBLE) AS mean, VAR_SAMP(({x})::DOUBLE) AS var, "
                f"COUNT(*) FILTER (WHERE ({x}) NOT IN (0, 1)) AS non_binary, SUM(({x})::DOUBLE) AS hits")
        _, ra, s1 = run_query(con, f"{base} SELECT {summ} FROM base WHERE {period_filter(m, t, a_s, a_e, fs)}")
        _, rb, s2 = run_query(con, f"{base} SELECT {summ} FROM base WHERE {period_filter(m, t, b_s, b_e, fs)}")
        sql += [s1, s2]
        ra, rb = ra[0], rb[0]
        if (ra["non_binary"] or 0) == 0 and (rb["non_binary"] or 0) == 0:
            test = stats.proportion_test(int(ra["hits"] or 0), ra["n"] or 0, int(rb["hits"] or 0), rb["n"] or 0)
            method = "compared the two rates row by row (two-proportion z-test)"
        else:
            test = stats.welch_from_summary(ra["mean"], ra["var"] or 0, ra["n"] or 0,
                                            rb["mean"], rb["var"] or 0, rb["n"] or 0)
            method = "compared the averages row by row (Welch's t-test)"
    else:
        da, s1 = _daily(con, context, m, a_s, a_e, fs)
        db, s2 = _daily(con, context, m, b_s, b_e, fs)
        sql += [s1, s2]
        days_a, days_b = (a_e - a_s).days, (b_e - b_s).days
        periodic = len(da) < 0.5 * days_a or len(db) < 0.5 * days_b   # weekly or monthly data, not daily
        if periodic and min(len(da), len(db)) < 3 and not m.expression.strip().upper().startswith("COUNT("):
            # Monthly data (one invoice date per month): there are no swings inside a period to compare against.
            test = {"method": "none", "p_value": None,
                    "verdict": "can't test at this grain: the data has one or two dates per period, so compare "
                               "with earlier periods instead (expected range)"}
            method = "no test: too few dates in a period to measure normal variation"
        elif periodic and not m.expression.strip().upper().startswith("COUNT("):
            # Weekly data: compare the weekly values themselves (no zero-filled days in between).
            test = stats.welch_test(list(da.values()), list(db.values()))
            test["per_date_a"], test["per_date_b"] = test.pop("mean_a", None), test.pop("mean_b", None)
            method = (f"compared the values of each date in the data ({len(da)} and {len(db)} dates; Welch's "
                      f"t-test). With so few dates only a large gap can show up as real")
        elif m.additive and m.expression.strip().upper().startswith("COUNT("):
            test = stats.count_test(sum(da.values()), sum(db.values()), days_a, days_b)
            test["per_day_a"], test["per_day_b"] = test.pop("rate_a", None), test.pop("rate_b", None)
            method = "compared the counts per day, allowing for normal random variation (Poisson rate test)"
        else:
            test = stats.welch_test(_filled(da, a_s, a_e, m.additive), _filled(db, b_s, b_e, m.additive))
            test["per_day_a"], test["per_day_b"] = test.pop("mean_a", None), test.pop("mean_b", None)
            method = "compared the day-by-day values of the two periods (Welch's t-test): is the gap bigger than the usual daily swings?"
    p = test.get("p_value")
    summary = _round({"metric": metric, "period_a": label_a, "period_b": label_b, "value_a": va, "value_b": vb,
                      "pct_change": pct_change(va, vb), "test": test.get("method"), "method": method,
                      "p_value": p, "verdict": test.get("verdict"), "significant": p is not None and p < 0.05,
                      **{k: v for k, v in test.items() if k in ("difference", "ci_low", "ci_high", "n_a", "n_b",
                                                                "per_day_a", "per_day_b", "per_date_a", "per_date_b",
                                                                "rate_a", "rate_b")}})
    _with_filters({}, summary, fs)
    row = {"test": summary["test"], "p_value": summary["p_value"], "verdict": summary["verdict"],
           "difference": summary.get("difference"), "ci_low": summary.get("ci_low"), "ci_high": summary.get("ci_high")}
    return ToolResult(tool="check_change", args={"metric": metric, "period_a": period_a, "period_b": period_b,
                                                 "filters": filters},
                      summary=summary, columns=list(row), rows=[row], row_count=1, sql=sql, tables_used=tables,
                      note=("p_value: how often random noise alone would give a gap this big if nothing had "
                            "changed. ci_low to ci_high: the range the true difference very likely sits in (95%)."))


# ---------------------------------------------------------------------------
# Outliers: does the answer survive without them?
# ---------------------------------------------------------------------------

def _fence(con, base: str, where: str, col: str) -> tuple[str, float, float] | None:
    """The unusual-values rule from the data check (core/dq_checks.py), on the rows in `where`."""
    c = q(col)
    _, r, _ = run_query(con, f"{base} SELECT COUNT({c}) AS n, COUNT(*) FILTER (WHERE {c} < 0) AS negative, "
                             f"QUANTILE_CONT({c}, 0.1) AS p10, MEDIAN({c}) AS p50, QUANTILE_CONT({c}, 0.9) AS p90 "
                             f"FROM base WHERE {where}")
    r = r[0]
    if not r["n"] or r["n"] < 30:
        return None
    logged = stats.use_log_scale(r["n"], r["negative"], r["p10"] or 0, r["p50"] or 0, r["p90"] or 0)
    x = f"LN(1 + {c})" if logged else c
    cond_rows = f"{where} AND {c} >= 0" if logged else where
    _, f, _ = run_query(con, f"{base} SELECT QUANTILE_CONT({x}, 0.25) AS q1, QUANTILE_CONT({x}, 0.75) AS q3, "
                             f"MEDIAN({x}) AS med, MAD({x}) AS mad FROM base WHERE {cond_rows}")
    fences = stats.outlier_fences_from(f[0]["q1"], f[0]["q3"], f[0]["med"], f[0]["mad"])
    if fences is None:
        return None
    low, high = fences
    condition = f"({x} < {low!r} OR {x} > {high!r})" + (f" AND {c} >= 0" if logged else "")
    if logged:
        import math
        low, high = math.exp(low) - 1, math.exp(high) - 1
    return condition, low, high


def outlier_effect(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, period_a: str,
                   period_b: str, filters: dict | None = None) -> ToolResult:
    """
    The same comparison with and without unusually large or small values (the data check's rule: IQR fences
    and robust z agree). If the change keeps its direction and roughly its size, the conclusion is robust.
    """
    m = get_metric(context, metric)
    col = SUM_OR_AVG_OF_COLUMN.match(m.expression)
    if not col:
        raise ToolError(f"outlier_effect needs a metric that is SUM(column) or AVG(column); '{metric}' is "
                        f"{m.expression}. Use distribution on the column instead.")
    column = col.group(2)
    fs = parse_filters(context, filters)
    a_s, a_e, label_a = parse_period(period_a)
    b_s, b_e, label_b = parse_period(period_b)
    t = time_column(context, m)
    base, tables = metric_base_sql(con, context, m, filters=fs)
    both = f"(({period_filter(m, t, a_s, a_e, fs)}) OR ({period_filter(m, t, b_s, b_e, fs)}))"
    fence = _fence(con, base, both, column)
    sql = []
    rows = []
    for label, s, e in ((label_a, a_s, a_e), (label_b, b_s, b_e)):
        where = period_filter(m, t, s, e, fs)
        extra = f", COUNT(*) FILTER (WHERE {fence[0]}) AS unusual_rows, " \
                f"{m.expression.replace('(', '(CASE WHEN NOT (' + fence[0] + ') THEN ', 1).rstrip()[:-1]} END) AS without_unusual" \
            if fence else ", 0 AS unusual_rows, NULL AS without_unusual"
        _, r, ran = run_query(con, f"{base} SELECT {m.expression} AS with_all{extra} FROM base WHERE {where}")
        sql.append(ran)
        rows.append({"period": label, "with_all": r[0]["with_all"], "without_unusual": r[0]["without_unusual"]
                     if fence else r[0]["with_all"], "unusual_rows": r[0]["unusual_rows"]})
    with_pct = pct_change(rows[0]["with_all"], rows[1]["with_all"])
    without_pct = pct_change(rows[0]["without_unusual"], rows[1]["without_unusual"])
    holds = (with_pct is not None and without_pct is not None and (with_pct >= 0) == (without_pct >= 0)
             and abs(without_pct - with_pct) <= max(1.0, 0.25 * abs(with_pct)))
    summary = _round({"metric": metric, "column": column, "period_a": label_a, "period_b": label_b,
                      "pct_change_with_all": with_pct, "pct_change_without_unusual": without_pct,
                      "unusual_rows": sum(r["unusual_rows"] or 0 for r in rows),
                      "low_fence": fence[1] if fence else None, "high_fence": fence[2] if fence else None,
                      "conclusion_holds": holds,
                      "verdict": ("no unusual values found" if not fence or not sum(r["unusual_rows"] or 0 for r in rows)
                                  else "the change holds without the unusual values" if holds
                                  else "the change depends on a few unusual values")})
    _with_filters({}, summary, fs)
    return ToolResult(tool="outlier_effect", args={"metric": metric, "period_a": period_a, "period_b": period_b,
                                                   "filters": filters},
                      summary=summary, columns=["period", "with_all", "without_unusual", "unusual_rows"],
                      rows=rows, row_count=2, sql=sql, tables_used=tables)


# ---------------------------------------------------------------------------
# Mix vs rate
# ---------------------------------------------------------------------------

def mix_vs_rate(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, dimension: str,
                period_a: str, period_b: str, weight_metric: str | None = None,
                filters: dict | None = None) -> ToolResult:
    """
    An average or rate moved. Did each group's own rate change (rate effect), or did the mix shift toward
    groups with higher or lower rates (mix effect)? The two add up exactly to the change.
      mix effect  = sum over groups of (share in B - share in A) x rate in A
      rate effect = sum over groups of share in B x (rate in B - rate in A)
    Shares are each group's share of the weight: rows for an AVG metric, otherwise the matching count
    (orders for average order value).
    """
    m = get_metric(context, metric)
    if m.additive:
        raise ToolError(f"'{metric}' adds up across groups, so it has no mix effect. Use breakdown_by for it; "
                        f"mix_vs_rate is for averages and rates (e.g. average order value, late rate).")
    fs = parse_filters(context, filters)
    rows, ran, tables, label_a, label_b = _segments(con, context, m, dimension, period_a, period_b, fs)
    sql = [ran]
    weight_name = weight_metric
    if weight_metric or not AVG_OF.match(m.expression):
        weight_name = weight_metric or find_count_metric(context, m)
        if not weight_name:
            raise ToolError(f"Give weight_metric: the count that '{metric}' is an average over "
                            f"(for average order value, the order count).")
        w, ran2, _, _, _ = _segments(con, context, get_metric(context, weight_name), dimension, period_a, period_b, fs)
        sql.append(ran2)
        by = {r["segment"]: r for r in w}
        for r in rows:
            r["weight_a"], r["weight_b"] = by.get(r["segment"], {}).get("value_a"), by.get(r["segment"], {}).get("value_b")
    else:
        for r in rows:
            r["weight_a"], r["weight_b"] = r["rows_a"], r["rows_b"]
    wa, wb = sum(r["weight_a"] or 0 for r in rows), sum(r["weight_b"] or 0 for r in rows)
    if not wa or not wb:
        return ToolResult(tool="mix_vs_rate", args={"metric": metric, "dimension": dimension}, note=NO_DATA, sql=sql)
    va, _, _, _, s3 = _metric_value(con, context, m, period_a, fs)
    vb, _, _, _, s4 = _metric_value(con, context, m, period_b, fs)
    sql += [s3, s4]
    mix = rate = 0.0
    out = []
    for r in rows:
        sa, sb = (r["weight_a"] or 0) / wa, (r["weight_b"] or 0) / wb
        ra = r["value_a"] if r["value_a"] is not None else r["value_b"]
        rb = r["value_b"] if r["value_b"] is not None else ra
        m_eff, r_eff = (sb - sa) * (ra or 0), sb * ((rb or 0) - (ra or 0))
        mix, rate = mix + m_eff, rate + r_eff
        out.append({"segment": r["segment"] if r["segment"] is not None else BLANK,
                    "share_a_pct": round(100 * sa, 2), "share_b_pct": round(100 * sb, 2),
                    "rate_a": r["value_a"], "rate_b": r["value_b"],
                    "mix_effect": round(m_eff, 4), "rate_effect": round(r_eff, 4)})
    out.sort(key=lambda r: abs(r["mix_effect"]) + abs(r["rate_effect"]), reverse=True)
    rebuilt_a = sum(o["share_a_pct"] / 100 * (o["rate_a"] or 0) for o in out)
    exact = va is not None and abs(rebuilt_a - va) <= 0.01 * max(abs(va), 1e-9)
    change = (vb or 0) - (va or 0)
    summary = _round({"metric": metric, "dimension": dimension, "period_a": label_a, "period_b": label_b,
                      "value_a": va, "value_b": vb, "change": change, "pct_change": pct_change(va, vb),
                      "mix_effect": mix, "rate_effect": rate, "weight": weight_name or "rows",
                      "mix_share_of_change_pct": round(100 * mix / change, 1) if change else None,
                      "verdict": ("mostly a mix shift: the groups' own rates changed less than their weights"
                                  if abs(mix) > abs(rate) else
                                  "mostly a rate change: the groups' own rates moved, not just the mix")})
    _with_filters({}, summary, fs)
    return ToolResult(tool="mix_vs_rate", args={"metric": metric, "dimension": dimension, "period_a": period_a,
                                                "period_b": period_b, "weight_metric": weight_metric, "filters": filters},
                      summary=summary, columns=list(out[0]) if out else [], rows=out[: config.TOOL_MAX_ROWS],
                      row_count=len(out), sql=sql, tables_used=tables,
                      note="" if exact else ("The groups' weighted rates don't rebuild the overall value exactly, "
                                             "so read the split as approximate."))


# ---------------------------------------------------------------------------
# Baselines, calendar and unusual points
# ---------------------------------------------------------------------------

def _earlier_periods(period: str, history: int) -> list[str]:
    """The `history` periods of the same length just before `period`, oldest first."""
    s, e, _ = parse_period(period)
    out = []
    if ".." not in period:
        y, mth = s.year, s.month
        for _ in range(history):
            y, mth = (y, mth - 1) if mth > 1 else (y - 1, 12)
            out.append(f"{y:04d}-{mth:02d}")
    else:
        length = (e - s).days
        for k in range(1, history + 1):
            ws = s - timedelta(days=length * k)
            out.append(f"{ws}..{ws + timedelta(days=length - 1)}")
    return list(reversed(out))


def expected_range(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, period: str,
                   history: int = 6, filters: dict | None = None) -> ToolResult:
    """Is this period's value outside what is normal for the metric, judged from the periods just before it?"""
    m = get_metric(context, metric)
    fs = parse_filters(context, filters)
    if not 4 <= history <= 24:
        raise ToolError("history must be between 4 and 24 periods.")
    rows, sql, tables = [], [], []
    for p in _earlier_periods(period, history) + [period]:
        v, n, label, tables, ran = _metric_value(con, context, m, p, fs)
        sql.append(ran)
        if n:
            rows.append({"period": label, "value": v, "row_count": n})
    if not rows or rows[-1]["period"] != parse_period(period)[2]:
        return ToolResult(tool="expected_range", args={"metric": metric, "period": period}, note=NO_DATA, sql=sql)
    result = stats.expected_range([r["value"] for r in rows[:-1]], rows[-1]["value"])
    summary = _round({"metric": metric, "period": rows[-1]["period"], **result})
    _with_filters({}, summary, fs)
    return ToolResult(tool="expected_range", args={"metric": metric, "period": period, "history": history,
                                                   "filters": filters},
                      summary=summary, columns=["period", "value", "row_count"], rows=rows, row_count=len(rows),
                      sql=sql, tables_used=tables,
                      note="Normal range = typical value (median of the earlier periods) +- 3 robust deviations.")


WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def calendar_check(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, period_a: str,
                   period_b: str, filters: dict | None = None) -> ToolResult:
    """
    How much of a change is just the calendar? Months have 28-31 days and different numbers of weekends.
    Gives the change per day, and what period B would have been on period A's weekday pattern alone.
    """
    m = get_metric(context, metric)
    fs = parse_filters(context, filters)
    a_s, a_e, label_a = parse_period(period_a)
    b_s, b_e, label_b = parse_period(period_b)
    da, s1 = _daily(con, context, m, a_s, a_e, fs)
    db, s2 = _daily(con, context, m, b_s, b_e, fs)
    rows = []
    for i, name in enumerate(WEEKDAYS):
        a_days = [d for d in _days(a_s, a_e) if d.weekday() == i]
        b_days = [d for d in _days(b_s, b_e) if d.weekday() == i]
        a_vals = [da.get(d, 0.0) if m.additive else da.get(d) for d in a_days]
        b_vals = [db.get(d, 0.0) if m.additive else db.get(d) for d in b_days]
        a_vals, b_vals = [v for v in a_vals if v is not None], [v for v in b_vals if v is not None]
        rows.append({"weekday": name, "days_a": len(a_days), "days_b": len(b_days),
                     "average_a": round(sum(a_vals) / len(a_vals), 4) if a_vals else None,
                     "average_b": round(sum(b_vals) / len(b_vals), 4) if b_vals else None})
    days_a, days_b = (a_e - a_s).days, (b_e - b_s).days
    summary = {"metric": metric, "period_a": label_a, "period_b": label_b, "days_a": days_a, "days_b": days_b}
    if m.additive:
        total_a, total_b = sum(da.values()), sum(db.values())
        expected_b = sum((r["average_a"] or 0) * r["days_b"] for r in rows)
        summary.update({
            "total_a": total_a, "total_b": total_b, "pct_change": pct_change(total_a, total_b),
            "per_day_a": total_a / days_a, "per_day_b": total_b / days_b,
            "per_day_pct_change": pct_change(total_a / days_a, total_b / days_b),
            "expected_b_from_calendar": expected_b, "calendar_effect_pct": pct_change(total_a, expected_b),
            "change_after_calendar_pct": pct_change(expected_b, total_b),
        })
        summary["verdict"] = ("the calendar explains little of the change" if abs(summary["calendar_effect_pct"] or 0)
                              < 0.25 * abs(summary["pct_change"] or 0) or abs(summary["calendar_effect_pct"] or 0) < 0.5
                              else "a real part of the change is just the calendar (days and weekdays)")
    weekday_avgs = [r["average_a"] for r in rows if r["average_a"] is not None]
    if weekday_avgs and min(weekday_avgs) > 0:
        summary["weekday_spread_pct"] = round(100 * (max(weekday_avgs) / min(weekday_avgs) - 1), 2)
    summary = _round(summary)
    _with_filters({}, summary, fs)
    return ToolResult(tool="calendar_check", args={"metric": metric, "period_a": period_a, "period_b": period_b,
                                                   "filters": filters},
                      summary=summary, columns=list(rows[0]), rows=rows, row_count=7, sql=[s1, s2])


def unusual_points(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, start: str, end: str,
                   grain: str | None = None, filters: dict | None = None) -> ToolResult:
    """
    Days, weeks or months that stand out from their own recent past: each point is compared with the
    8 points before it (for days: the same weekday in the 8 weeks before, so Sundays meet Sundays), and
    flagged beyond 3.5 robust deviations (stricter than expected_range's 3, because many points are judged).
    """
    m = get_metric(context, metric)
    grain = grain or context.default_grain
    if grain not in ("day", "week", "month"):
        raise ToolError("grain must be day, week or month.")
    fs = parse_filters(context, filters)
    s, _, _ = parse_period(start)
    _, e, _ = parse_period(end)
    t = time_column(context, m)
    base, tables = metric_base_sql(con, context, m, filters=fs)
    sql = (f"{base} SELECT CAST(date_trunc('{grain}', {q(t)}) AS DATE) AS period, {m.expression} AS value, "
           f"COUNT(*) AS row_count FROM base WHERE {period_filter(m, t, s, e, fs)} GROUP BY 1 ORDER BY 1")
    _, points, ran = run_query(con, sql)
    points = [p for p in points if p["value"] is not None]
    edge = turning_points(points).get("partial_periods_left_out", [])
    points = [p for p in points if p["period"] not in edge]
    rows = []
    for i, p in enumerate(points):
        history = ([x["value"] for x in points[max(0, i - 56):i]
                    if date.fromisoformat(str(x["period"])[:10]).weekday()
                    == date.fromisoformat(str(p["period"])[:10]).weekday()][-8:]
                   if grain == "day" else [x["value"] for x in points[max(0, i - 8):i]])
        r = stats.expected_range(history, p["value"], width=3.5)
        rows.append({"period": p["period"], "value": p["value"], "typical": r.get("typical"),
                     "low": r.get("low"), "high": r.get("high"), "unusual": bool(r.get("outside")),
                     "direction": ("above" if p["value"] > (r.get("high") or 0) else "below") if r.get("outside") else ""})
    rows = [_round(r) for r in rows]
    flagged = [r for r in rows if r["unusual"]]
    summary = {"metric": metric, "grain": grain, "points": len(rows), "unusual_points": len(flagged),
               "first_unusual": flagged[0]["period"] if flagged else None,
               "unusual": [{"period": r["period"], "value": r["value"], "typical": r["typical"],
                            "direction": r["direction"]} for r in flagged[:10]]}
    _with_filters({}, summary, fs)
    return ToolResult(tool="unusual_points", args={"metric": metric, "start": start, "end": end, "grain": grain,
                                                   "filters": filters},
                      summary=summary, columns=["period", "value", "typical", "low", "high", "unusual", "direction"],
                      rows=rows[-config.TOOL_MAX_ROWS * 4:], row_count=len(rows), sql=[ran], tables_used=tables,
                      note=("Each point is compared with its own recent past; the first points have too little "
                            "history to judge." if rows else NO_DATA))


# ---------------------------------------------------------------------------
# Concentration and relationships
# ---------------------------------------------------------------------------

def pareto(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric: str, dimension: str, period: str,
           filters: dict | None = None) -> ToolResult:
    """How concentrated is a metric? Segments from biggest to smallest with their running share of the total."""
    m = get_metric(context, metric)
    if not m.additive:
        raise ToolError(f"'{metric}' doesn't add up across segments, so it has no share of a total.")
    dim = get_dimension(context, dimension)
    fs = parse_filters(context, filters)
    s, e, label = parse_period(period)
    base, tables = metric_base_sql(con, context, m, dim, fs)
    _, rows, ran = run_query(con, f"{base} SELECT segment, {m.expression} AS value FROM base "
                                  f"WHERE {period_filter(m, time_column(context, m), s, e, fs)} GROUP BY 1 "
                                  f"ORDER BY value DESC NULLS LAST")
    rows = [r for r in rows if r["value"] is not None]
    total = sum(r["value"] for r in rows)
    if not rows or total <= 0:
        return ToolResult(tool="pareto", args={"metric": metric, "dimension": dimension, "period": period},
                          note=NO_DATA, sql=[ran])
    running = 0.0
    for i, r in enumerate(rows, start=1):
        r["segment"] = BLANK if r["segment"] is None else r["segment"]
        running += r["value"]
        r["share_pct"] = round(100 * r["value"] / total, 2)
        r["cumulative_share_pct"] = round(100 * running / total, 2)
        r["rank"] = i
    to_80 = next(r["rank"] for r in rows if r["cumulative_share_pct"] >= 80)
    top_fifth = max(1, round(len(rows) * 0.2))
    summary = {"metric": metric, "dimension": dimension, "period": label, "segments": len(rows), "total": total,
               "segments_for_80pct": to_80, "share_of_segments_for_80pct": round(100 * to_80 / len(rows), 1),
               "top_20pct_segments_share_pct": rows[top_fifth - 1]["cumulative_share_pct"]}
    _with_filters({}, summary, fs)
    return ToolResult(tool="pareto", args={"metric": metric, "dimension": dimension, "period": period,
                                           "filters": filters},
                      summary=_round(summary), columns=["rank", "segment", "value", "share_pct", "cumulative_share_pct"],
                      rows=rows[: config.TOOL_MAX_ROWS], row_count=len(rows), sql=[ran], tables_used=tables)


def correlation(con: duckdb.DuckDBPyConnection, context: DatasetContext, metric_x: str, metric_y: str,
                start: str, end: str, dimension: str | None = None, grain: str | None = None) -> ToolResult:
    """
    Do two metrics move together? Across the segments of a dimension (cities: more tickets, less revenue?)
    or over time (weeks: more sessions, more upgrades?). Pearson (straight-line) and Spearman (rank) both.
    """
    if bool(dimension) == bool(grain):
        raise ToolError("Give either dimension (compare across segments) or grain (compare over time), not both.")
    s, _, _ = parse_period(start)
    _, e, _ = parse_period(end)
    values, sql, tables = {}, [], []
    for name in (metric_x, metric_y):
        m = get_metric(context, name)
        t = time_column(context, m)
        dim = get_dimension(context, dimension) if dimension else None
        base, used = metric_base_sql(con, context, m, dim)
        key = "segment" if dim else f"CAST(date_trunc('{grain}', {q(t)}) AS DATE)"
        _, rows, ran = run_query(con, f"{base} SELECT {key} AS key, {m.expression} AS value FROM base "
                                      f"WHERE {period_filter(m, t, s, e)} GROUP BY 1 ORDER BY 1")
        values[name] = {r["key"]: r["value"] for r in rows}
        sql.append(ran)
        tables += [x for x in used if x not in tables]
    keys = [k for k in values[metric_x] if k in values[metric_y]
            and values[metric_x][k] is not None and values[metric_y][k] is not None]
    xs, ys = [values[metric_x][k] for k in keys], [values[metric_y][k] for k in keys]
    p, sp = stats.pearson(xs, ys), stats.spearman(xs, ys)
    rows = [{"key": BLANK if k is None else k, metric_x: values[metric_x][k], metric_y: values[metric_y][k]}
            for k in keys]
    summary = _round({"metric_x": metric_x, "metric_y": metric_y, "by": dimension or grain, "n": len(keys),
                      "pearson_r": p.get("r"), "pearson_p_value": p.get("p_value"),
                      "spearman_r": sp.get("r"), "spearman_p_value": sp.get("p_value"),
                      "strength": p.get("strength") or "", "verdict": p.get("verdict")})
    return ToolResult(tool="correlation", args={"metric_x": metric_x, "metric_y": metric_y, "start": start,
                                                "end": end, "dimension": dimension, "grain": grain},
                      summary=summary, columns=["key", metric_x, metric_y], rows=rows[: config.TOOL_MAX_ROWS * 4],
                      row_count=len(rows), sql=sql, tables_used=tables,
                      note="A correlation shows two things move together, not that one causes the other.")


# ---------------------------------------------------------------------------
# Product analytics
# ---------------------------------------------------------------------------

def _activity_table(con, context: DatasetContext, table: str, entity_column: str) -> tuple[str, str]:
    """Check the table and id column exist; return (table in the database, its time column)."""
    info = context.table(table)
    if info is None:
        raise ToolError(f"Unknown table '{table}'. Tables: {', '.join(t.table for t in context.tables)}.")
    if not info.time_column:
        raise ToolError(f"Table '{table}' has no time column, so activity over time can't be measured.")
    source = resolve_table(con, table)
    columns = {r[0] for r in con.execute(f"DESCRIBE {source}").fetchall()}
    if entity_column not in columns:
        raise ToolError(f"Table '{table}' has no column '{entity_column}'. Columns: {', '.join(sorted(columns))}.")
    return source, info.time_column


def active_users(con: duckdb.DuckDBPyConnection, context: DatasetContext, table: str, entity_column: str,
                 start: str, end: str, grain: str = "month", condition: str | None = None) -> ToolResult:
    """Distinct active ids per period (users, accounts), split into new (first time ever) and returning."""
    if grain not in ("day", "week", "month"):
        raise ToolError("grain must be day, week or month.")
    source, t = _activity_table(con, context, table, entity_column)
    s, _, _ = parse_period(start)
    _, e, _ = parse_period(end)
    cond = f" AND ({condition})" if condition else ""
    e_, t_ = q(entity_column), q(t)
    sql = (f"WITH act AS (SELECT DISTINCT {e_} AS entity, CAST(date_trunc('{grain}', {t_}) AS DATE) AS period "
           f"FROM {source} WHERE {e_} IS NOT NULL AND {t_} IS NOT NULL{cond}), "
           f"firsts AS (SELECT entity, MIN(period) AS first_period FROM act GROUP BY 1) "
           f"SELECT a.period, COUNT(*) AS value, COUNT(*) FILTER (WHERE f.first_period = a.period) AS new, "
           f"COUNT(*) FILTER (WHERE f.first_period < a.period) AS returning FROM act a JOIN firsts f USING (entity) "
           f"WHERE a.period >= DATE '{s}' AND a.period < DATE '{e}' GROUP BY 1 ORDER BY 1")
    _, rows, ran = run_query(con, sql)
    for r in rows:
        r["active"] = r.pop("value")
    tp = turning_points([{"period": r["period"], "value": r["active"], "row_count": r["active"]} for r in rows])
    summary = {"table": table, "entity": entity_column, "grain": grain, "periods": len(rows), **tp}
    if rows:
        summary.update({"latest_active": rows[-1]["active"], "latest_new": rows[-1]["new"]})
    return ToolResult(tool="active_users", args={"table": table, "entity_column": entity_column, "start": start,
                                                 "end": end, "grain": grain, "condition": condition},
                      summary=summary, columns=["period", "active", "new", "returning"], rows=rows,
                      row_count=len(rows), sql=[ran], tables_used=[source], note=NO_DATA if not rows else "")


def retention_cohort(con: duckdb.DuckDBPyConnection, context: DatasetContext, table: str, entity_column: str,
                     start: str, end: str, grain: str = "month", periods: int = 6,
                     condition: str | None = None) -> ToolResult:
    """
    Cohorts by first activity: of the ids first active in each month (or week), what share were active
    again 1, 2, ... periods later? Cells past the end of the data are left empty, not counted as zero.
    """
    if grain not in ("week", "month"):
        raise ToolError("grain must be week or month.")
    if not 1 <= periods <= 12:
        raise ToolError("periods must be between 1 and 12.")
    source, t = _activity_table(con, context, table, entity_column)
    s, _, _ = parse_period(start)
    _, e, _ = parse_period(end)
    cond = f" AND ({condition})" if condition else ""
    e_, t_ = q(entity_column), q(t)
    sql = (f"WITH act AS (SELECT DISTINCT {e_} AS entity, CAST(date_trunc('{grain}', {t_}) AS DATE) AS period "
           f"FROM {source} WHERE {e_} IS NOT NULL AND {t_} IS NOT NULL{cond}), "
           f"firsts AS (SELECT entity, MIN(period) AS cohort FROM act GROUP BY 1), "
           f"j AS (SELECT f.cohort, date_diff('{grain}', f.cohort, a.period) AS k, a.entity FROM act AS a "
           f"JOIN firsts AS f ON a.entity = f.entity) "
           f"SELECT cohort, k, COUNT(DISTINCT entity) AS entities, (SELECT MAX(period) FROM act) AS last_period "
           f"FROM j WHERE cohort >= DATE '{s}' AND cohort < DATE '{e}' AND k BETWEEN 0 AND {periods} "
           f"GROUP BY 1, 2 ORDER BY 1, 2")
    _, cells, ran = run_query(con, sql)
    if not cells:
        return ToolResult(tool="retention_cohort", args={"table": table}, note=NO_DATA, sql=[ran])
    last = date.fromisoformat(str(cells[0]["last_period"])[:10])
    by: dict[str, dict[int, int]] = {}
    for c in cells:
        by.setdefault(str(c["cohort"])[:10], {})[c["k"]] = c["entities"]
    rows, weighted = [], {k: [0, 0] for k in range(1, periods + 1)}
    for cohort, ks in sorted(by.items()):
        size = ks.get(0, 0)
        row = {"cohort": cohort, "size": size}
        cd = date.fromisoformat(cohort)
        for k in range(1, periods + 1):
            reach = (cd.year * 12 + cd.month + k <= last.year * 12 + last.month) if grain == "month" \
                else cd + timedelta(weeks=k) <= last
            row[f"after_{k}"] = round(100 * ks.get(k, 0) / size, 2) if reach and size else None
            if reach and size:
                weighted[k][0] += ks.get(k, 0)
                weighted[k][1] += size
        rows.append(row)
    avg = {k: round(100 * a / b, 2) for k, (a, b) in weighted.items() if b}
    with_1 = [r for r in rows if r.get("after_1") is not None]
    summary = {"table": table, "entity": entity_column, "grain": grain, "cohorts": len(rows),
               **{f"average_after_{k}_pct": v for k, v in avg.items()}}
    if with_1:
        best, worst = max(with_1, key=lambda r: r["after_1"]), min(with_1, key=lambda r: r["after_1"])
        summary.update({"best_cohort": best["cohort"], "best_after_1_pct": best["after_1"],
                        "worst_cohort": worst["cohort"], "worst_after_1_pct": worst["after_1"]})
    return ToolResult(tool="retention_cohort", args={"table": table, "entity_column": entity_column, "start": start,
                                                     "end": end, "grain": grain, "periods": periods,
                                                     "condition": condition},
                      summary=summary, columns=["cohort", "size"] + [f"after_{k}" for k in range(1, periods + 1)],
                      rows=rows, row_count=len(rows), sql=[ran], tables_used=[source],
                      note=(f"after_k = % of the cohort active again k {grain}s after its first {grain}. The first "
                            f"cohort also holds everyone already active when the data starts."))


def funnel(con: duckdb.DuckDBPyConnection, context: DatasetContext, table: str, entity_column: str,
           step_column: str, steps: list[str], start: str, end: str) -> ToolResult:
    """
    Of the ids that did step 1 in the period, how many went on to step 2 (at or after step 1), then step 3?
    Steps are values of step_column, e.g. event = 'signup', 'trial_start', 'paid'.
    """
    if not 2 <= len(steps) <= 8:
        raise ToolError("Give 2 to 8 steps.")
    source, t = _activity_table(con, context, table, entity_column)
    _activity_table(con, context, table, step_column)
    s, _, _ = parse_period(start)
    _, e, _ = parse_period(end)
    e_, t_, c_ = q(entity_column), q(t), q(step_column)
    firsts = ", ".join(
        f"MIN({t_}) FILTER (WHERE CAST({c_} AS VARCHAR) = '{x.replace(chr(39), chr(39) * 2)}') AS s{i}"
        for i, x in enumerate(steps))
    reached = []
    for i in range(len(steps)):
        chain = " AND ".join(["s0 IS NOT NULL"] + [f"s{k} IS NOT NULL AND s{k} >= s{k - 1}" for k in range(1, i + 1)])
        reached.append(f"COUNT(*) FILTER (WHERE {chain}) AS step_{i}")
    sql = (f"WITH e AS (SELECT {e_} AS entity, {firsts} FROM {source} WHERE {t_} >= DATE '{s}' AND {t_} < DATE '{e}' "
           f"AND {e_} IS NOT NULL GROUP BY 1) SELECT {', '.join(reached)} FROM e")
    _, r, ran = run_query(con, sql)
    counts = [r[0][f"step_{i}"] or 0 for i in range(len(steps))]
    rows = []
    for i, (name, n) in enumerate(zip(steps, counts)):
        prev = counts[i - 1] if i else n
        rows.append({"step": name, "entities": n, "pct_of_start": round(100 * n / counts[0], 2) if counts[0] else None,
                     "pct_of_previous": round(100 * n / prev, 2) if prev else None,
                     "lost_from_previous": (prev - n) if i else 0})
    drops = [(rows[i]["step"], rows[i]["lost_from_previous"]) for i in range(1, len(rows))]
    worst = max(drops, key=lambda x: x[1]) if drops else (None, 0)
    summary = {"table": table, "steps": len(steps), "started": counts[0], "finished": counts[-1],
               "overall_conversion_pct": rows[-1]["pct_of_start"], "biggest_drop_before": worst[0],
               "biggest_drop": worst[1]}
    return ToolResult(tool="funnel", args={"table": table, "entity_column": entity_column, "step_column": step_column,
                                           "steps": steps, "start": start, "end": end},
                      summary=summary, columns=list(rows[0]), rows=rows, row_count=len(rows), sql=[ran],
                      tables_used=[source], note=NO_DATA if not counts[0] else "")


# ---------------------------------------------------------------------------
# Distribution, with shape and outliers (Day 7 adds these to the Day 2 tool)
# ---------------------------------------------------------------------------

def distribution(con: duckdb.DuckDBPyConnection, context: DatasetContext, column: str,
                 period: str | None = None) -> ToolResult:
    """
    Percentiles and a histogram of a measure (generic.distribution), plus the shape in words, how much the
    top 1% of rows holds, and how many values are unusual by the data check's rule.
    """
    from tools import generic

    result = generic.distribution(con, context, column, period)
    if result.error or not result.summary.get("n"):
        return result
    table, col = (column.split(".", 1) if "." in column else (None, column))
    info = next(c for c in context.columns_with_role("measure") if c.column == col and (table is None or c.table == table))
    source = resolve_table(con, info.table)
    where = f"{q(col)} IS NOT NULL"
    if period:
        tc = context.table(info.table).time_column
        s, e, _ = parse_period(period)
        where += f" AND {q(tc)} >= DATE '{s}' AND {q(tc)} < DATE '{e}'"
    c = q(col)
    _, extra, ran = run_query(con, f"SELECT SKEWNESS({c}) AS skew, QUANTILE_CONT({c}, 0.01) AS p01, "
                                   f"QUANTILE_CONT({c}, 0.99) AS p99, SUM({c}) AS total FROM {source} WHERE {where}")
    x = extra[0]
    sm = result.summary
    base = f"WITH base AS (SELECT * FROM {source})"
    fence = _fence(con, base, where, col)
    unusual = 0
    if fence:
        _, u, ran2 = run_query(con, f"{base} SELECT COUNT(*) AS n FROM base WHERE {where} AND {fence[0]}")
        unusual = u[0]["n"]
        result.sql.append(ran2)
    _, top, ran3 = run_query(con, f"SELECT SUM(v) AS top_total FROM (SELECT {c} AS v FROM {source} WHERE {where} "
                                  f"ORDER BY {c} DESC LIMIT {max(1, sm['n'] // 100)})")
    result.sql += [ran, ran3]
    sm.update(_round({
        "p01": x["p01"], "p99": x["p99"], "skew": x["skew"] or 0.0,
        "shape": stats.shape_words(x["skew"] or 0.0, sm["mean"], sm["median"]),
        "top_1pct_share_of_total_pct": (round(100 * top[0]["top_total"] / x["total"], 2)
                                        if x["total"] and x["total"] > 0 and sm["min"] >= 0 else None),
        "unusual_values": unusual, "unusual_low_fence": fence[1] if fence else None,
        "unusual_high_fence": fence[2] if fence else None,
    }))
    return result
