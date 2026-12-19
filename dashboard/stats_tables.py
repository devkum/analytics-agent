"""
dashboard/stats_tables.py: readable tables for the Day 7 statistical-lens tools. No AI here.

Same idea as dashboard/tables.py: the exact values stay in the tool result; this is the cell formatting,
with headers in words and a one-line takeaway written by code from the tool's own verdict.

  check_change      "Is the change real?"           change, verdict, likely range of the true difference
  outlier_effect    "With and without unusual values"
  mix_vs_rate       "Mix or rate?"                  each group's share and own value, both effects
  expected_range    "Compared with its normal range"
  calendar_check    "The calendar effect"           per weekday, plus the per-day change in the line
  unusual_points    "Unusual days" (only the flagged ones)
  pareto            "How concentrated"              running share
  correlation       "Do they move together?"
  active_users      "Active per month: new and returning"
  retention_cohort  "Retention by cohort"           % still active k periods later
  funnel            "Funnel"                        step, how many, % of start, % of previous
"""

from core.formatting import format_change, format_period, format_value
from core.naming import label, value_text, words
from tools.base import ToolResult

STATS_TOOLS = {"check_change", "outlier_effect", "mix_vs_rate", "expected_range", "calendar_check",
               "unusual_points", "pareto", "correlation", "active_users", "retention_cohort", "funnel"}


def _unit(r: ToolResult, context) -> str:
    m = context.metric(r.args.get("metric", "")) if context and r.args.get("metric") else None
    return m.unit if m else ""


def _p(period) -> str:
    return format_period(str(period)[:10]) if period else ""


def stats_table(cid: str, r: ToolResult, context):
    """A SummaryTable for one statistical-lens result, or None for other tools."""
    from dashboard.tables import SummaryTable

    if r.tool not in STATS_TOOLS or r.error or not r.rows:
        return None
    s, unit = r.summary, _unit(r, context)
    metric = words(r.args.get("metric", "")) if r.args.get("metric") else ""

    def table(title, header, rows, numeric, driver="", note=""):
        return SummaryTable(title=title, header=header, rows=rows, numeric=numeric, driver=driver, note=note,
                            sources=[cid])

    if r.tool == "check_change":
        per = "per day" if s.get("per_day_a") is not None else "per date" if s.get("per_date_a") is not None else ""
        diff_unit = "percent" if s.get("rate_a") is not None else unit
        scale = 100 if s.get("rate_a") is not None else 1
        rows = [["Change", f"{format_value(s.get('value_a'), unit)} to {format_value(s.get('value_b'), unit)} "
                           f"({format_change(s.get('pct_change'), 'percent')})"]]
        if s.get("ci_low") is not None:
            rows.append([f"Likely range of the true difference{', ' + per if per else ''} (95%)",
                         f"{format_change(s['ci_low'] * scale, diff_unit)} to {format_change(s['ci_high'] * scale, diff_unit)}"])
        rows += [["Verdict", s.get("verdict", "").capitalize()], ["How it was tested", s.get("method", "")]]
        return table(f"Is the change real? {label(r.args['metric'])}{' (' + s['filter'] + ')' if s.get('filter') else ''}, "
                     f"{_p(s.get('period_a'))} vs {_p(s.get('period_b'))}", ["Check", "Result"], rows, [False, False])
    if r.tool == "outlier_effect":
        rows = [[_p(x["period"]), format_value(x["with_all"], unit), format_value(x["without_unusual"], unit),
                 format_value(x["unusual_rows"], "count")] for x in r.rows]
        rows.append(["Change", format_change(s.get("pct_change_with_all"), "percent"),
                     format_change(s.get("pct_change_without_unusual"), "percent"), ""])
        return table(f"{label(r.args['metric'])} with and without unusual values", ["Period", "All rows",
                     "Without unusual values", "Unusual rows"], rows, [False, True, True, True],
                     driver=s.get("verdict", "").capitalize() + ".")
    if r.tool == "mix_vs_rate":
        dim = label(r.args["dimension"].split(".")[-1])
        rows = [[value_text(x["segment"]), format_value(x["share_a_pct"], "share"), format_value(x["share_b_pct"], "share"),
                 format_value(x["rate_a"], unit), format_value(x["rate_b"], unit),
                 format_change(x["mix_effect"], unit), format_change(x["rate_effect"], unit)] for x in r.rows[:6]]
        rows.append(["Total", "100%", "100%", format_value(s.get("value_a"), unit), format_value(s.get("value_b"), unit),
                     format_change(s.get("mix_effect"), unit), format_change(s.get("rate_effect"), unit)])
        return table(f"{label(r.args['metric'])}: mix or rate? By {words(r.args['dimension'].split('.')[-1])}",
                     [dim, f"Share {_p(s.get('period_a'))}", f"Share {_p(s.get('period_b'))}",
                      f"{label(r.args['metric'])} {_p(s.get('period_a'))}", f"{label(r.args['metric'])} {_p(s.get('period_b'))}",
                      "Mix effect", "Rate effect"], rows, [False] + [True] * 6,
                     driver=s.get("verdict", "").capitalize() + ".",
                     note="Mix effect: from the shift in each group's share. Rate effect: from each group's own value. "
                          "The two add up to the change.")
    if r.tool == "expected_range":
        rows = [[_p(x["period"]), format_value(x["value"], unit)] for x in r.rows]
        driver = (f"{_p(s.get('period'))} is {s.get('verdict', '')}: normal is {format_value(s.get('low'), unit)} "
                  f"to {format_value(s.get('high'), unit)}." if s.get("low") is not None else s.get("verdict", ""))
        return table(f"{label(r.args['metric'])} compared with its normal range", ["Period", label(r.args["metric"])],
                     rows, [False, True], driver=driver)
    if r.tool == "calendar_check":
        rows = [[x["weekday"], str(x["days_a"]), str(x["days_b"]), format_value(x["average_a"], unit),
                 format_value(x["average_b"], unit)] for x in r.rows]
        driver = ""
        if s.get("per_day_pct_change") is not None:
            driver = (f"{_p(s.get('period_a'))} had {s['days_a']} days and {_p(s.get('period_b'))} {s['days_b']}. "
                      f"The total changed {format_change(s.get('pct_change'), 'percent')}; per day, "
                      f"{format_change(s.get('per_day_pct_change'), 'percent')}.")
        return table(f"{label(r.args['metric'])}: the calendar effect", ["Weekday", f"Days {_p(s.get('period_a'))}",
                     f"Days {_p(s.get('period_b'))}", f"Average {_p(s.get('period_a'))}", f"Average {_p(s.get('period_b'))}"],
                     rows, [False, True, True, True, True], driver=driver)
    if r.tool == "unusual_points":
        flagged = [x for x in r.rows if x.get("unusual")]
        g = r.args.get("grain", "")
        rows = [[format_period(str(x["period"])[:10], g), format_value(x["value"], unit),
                 format_value(x["typical"], unit), x["direction"]] for x in flagged[:12]] or [["None", "", "", ""]]
        return table(f"Unusual {g}s in {metric}", [g.title() or "Period", label(r.args["metric"]), "Typical", "Direction"],
                     rows, [False, True, True, False],
                     driver=f"{s.get('unusual_points', 0)} of {s.get('points', 0)} {g}s stand out from their own recent past.")
    if r.tool == "pareto":
        rows = [[str(x["rank"]), value_text(x["segment"]), format_value(x["value"], unit),
                 format_value(x["share_pct"], "share"), format_value(x["cumulative_share_pct"], "share")] for x in r.rows[:12]]
        return table(f"How concentrated {metric} is, by {words(r.args['dimension'].split('.')[-1])}, {_p(s.get('period'))}",
                     ["Rank", label(r.args["dimension"].split(".")[-1]), label(r.args["metric"]), "Share", "Running share"],
                     rows, [True, False, True, True, True],
                     driver=f"{s.get('segments_for_80pct')} of {s.get('segments')} make up 80% of the total.")
    if r.tool == "correlation":
        x, y = r.args["metric_x"], r.args["metric_y"]
        ux = context.metric(x).unit if context and context.metric(x) else ""
        uy = context.metric(y).unit if context and context.metric(y) else ""
        key = r.args.get("dimension") or r.args.get("grain") or "key"
        rows = [[value_text(_p(v["key"]) if r.args.get("grain") else v["key"]), format_value(v[x], ux),
                 format_value(v[y], uy)] for v in r.rows[:12]]
        return table(f"Do {words(x)} and {words(y)} move together?", [label(key.split(".")[-1]), label(x), label(y)],
                     rows, [False, True, True],
                     driver=f"{(s.get('strength') or '').split(' (')[0].capitalize()} link; {s.get('verdict', '')}. "
                            f"Moving together is not proof that one causes the other.")
    if r.tool == "active_users":
        rows = [[format_period(str(x["period"])[:10], r.args.get("grain", "")), format_value(x["active"], "count"),
                 format_value(x["new"], "count"), format_value(x["returning"], "count")] for x in r.rows[-12:]]
        return table(f"Active per {r.args.get('grain', 'period')}: new and returning", [r.args.get("grain", "Period").title(),
                     "Active", "New", "Returning"], rows, [False, True, True, True])
    if r.tool == "retention_cohort":
        ks = [c for c in r.columns if c.startswith("after_")]
        g = r.args.get("grain", "month")
        rows = [[format_period(x["cohort"], g if g == "month" else "week"), format_value(x["size"], "count")]
                + ["" if x.get(k) is None else format_value(x[k], "share") for k in ks] for x in r.rows[-12:]]
        driver = (f"Weakest cohort: {format_period(s['worst_cohort'], g)}, {format_value(s['worst_after_1_pct'], 'share')} "
                  f"still active after one {g} (average {format_value(s.get('average_after_1_pct'), 'share')})."
                  if s.get("worst_cohort") else "")
        return table(f"Retention by cohort (share still active after each {g})", ["Started", "Size"]
                     + [f"After {k.split('_')[1]}" for k in ks], rows, [False] + [True] * (len(ks) + 1), driver=driver,
                     note="Empty cells: the data ends before that point. The first cohort also holds everyone "
                          "already active when the data starts.")
    if r.tool == "funnel":
        rows = [[value_text(x["step"]), format_value(x["entities"], "count"), format_value(x["pct_of_start"], "share"),
                 format_value(x["pct_of_previous"], "share")] for x in r.rows]
        return table("Funnel", ["Step", "How many", "% of start", "% of previous step"], rows,
                     [False, True, True, True],
                     driver=f"{format_value(s.get('overall_conversion_pct'), 'share')} reach the last step; the biggest "
                            f"drop is before '{s.get('biggest_drop_before')}'.")
    return None
