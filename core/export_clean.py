"""
core/export_clean.py: download the cleaned data, with a cleaning log (Day 6). No AI here.

After checkpoint 2 the clean tables live inside the run's DuckDB file, which
only this app can open. This file packs them into one ZIP you can take
anywhere (Excel, Sheets, Power BI, another tool):

  clean_<table>.csv     every clean table, dq_flag_ columns included, so rows you
                        chose to "keep and flag" can still be filtered out later
  cleaning_log.csv      one row per cleaning step: who proposed it, your decision,
                        rows dropped / flagged / filled or changed, and the exact SQL
  CLEANING_LOG.md       the same story for people: quality score before and after,
                        each step in plain words, and the issues left alone on purpose

Analogy: the "working papers" an auditor attaches to a cleaned dataset, so anyone
can see what was done to it and redo it.
"""

import csv
import io
import zipfile
from datetime import datetime

import config
from core import database
from core.cleaning import FLAG_PREFIX


def step_effect(step, flag_added: bool) -> dict:
    """Rows dropped, flagged, and filled or changed by one applied step, from what code measured."""
    before, after, changed = step.rows_before or 0, step.rows_after or 0, step.rows_changed or 0
    if flag_added:
        return {"rows_dropped": 0, "rows_flagged": changed, "rows_filled_or_changed": 0}
    dropped = max(0, before - after)
    return {"rows_dropped": dropped, "rows_flagged": 0, "rows_filled_or_changed": max(0, changed - dropped)}


def log_rows(state, con) -> list[dict]:
    rows, current = [], {}   # current: the table each step read from (the raw table, or the previous step's output)
    columns = lambda t: [d[0] for d in con.execute(f"SELECT * FROM {t} LIMIT 0").description]
    for s in state.steps:
        flag_added = False
        if s.output_table:
            before, after = columns(current.get(s.table, s.table)), columns(s.output_table)
            flag_added = len(after) == len(before) + 1 and after[-1].lower().startswith(FLAG_PREFIX)
            current[s.table] = s.output_table
        effect = step_effect(s, flag_added) if s.output_table else {"rows_dropped": 0, "rows_flagged": 0,
                                                                     "rows_filled_or_changed": 0}
        rows.append({
            "step": s.step_id, "table": s.table, "title": s.title,
            "proposed_by": "you" if s.step_id.startswith("u") else "Claude",
            "decision": s.status, "applied": "yes" if s.output_table else "no",
            "rows_before": s.rows_before if s.output_table else "", "rows_after": s.rows_after if s.output_table else "",
            **effect, "why": s.why, "sql": s.sql,
            "original_sql": s.original_sql if s.original_sql != s.sql else "", "error": s.error,
        })
    return rows


def markdown_log(state, rows: list[dict]) -> str:
    lines = [f"# Cleaning log, run {state.run_id}", "",
             f"Exported {datetime.now():%d %b %Y, %H:%M}. The raw data was never changed: each applied step built a "
             f"new table from the one before it.", ""]
    if state.dq_report is not None and state.after_report is not None:
        lines += [f"Quality score: **{state.dq_report.quality_score}** before cleaning, "
                  f"**{state.after_report.quality_score}** after.", ""]
    lines += ["## Tables", "", "| Table | Raw rows | Clean rows |", "|---|---:|---:|"]
    lines += [f"| {t} | {info['raw_rows']:,} | {info['clean_rows']:,} |" for t, info in state.clean_summary.items()]
    lines += ["", "## Steps", ""]
    for r in rows:
        state_word = "applied" if r["applied"] == "yes" else f"not applied ({r['decision']})"
        lines.append(f"### {r['step']}. {r['title']} ({r['table']}, proposed by {r['proposed_by']}, {state_word})")
        lines.append("")
        if r["why"]:
            lines.append(r["why"])
            lines.append("")
        if r["applied"] == "yes":
            lines.append(f"Rows dropped: {r['rows_dropped']:,} · flagged: {r['rows_flagged']:,} · "
                         f"filled or changed: {r['rows_filled_or_changed']:,}")
            lines.append("")
        lines += ["```sql", r["sql"], "```", ""]
    if state.not_fixed:
        lines += ["## Issues left alone on purpose", ""]
        lines += [f"- Issue {x.issue_number}: {x.reason}" for x in state.not_fixed]
        lines.append("")
    lines += ["## Flag columns", "",
              f"Columns starting with `{FLAG_PREFIX}` mark rows you chose to keep and flag (true = the row had "
              "the issue). Filter on them to include or exclude those rows.", ""]
    return "\n".join(lines)


def clean_data_zip(state) -> bytes:
    """The ZIP file's bytes: every clean table as CSV, plus the cleaning log as CSV and Markdown."""
    buffer = io.BytesIO()
    with database.get_reader(state.db_path) as con, zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        tables = set(database.list_tables(con))
        for t in state.clean_summary or {}:
            name = f"{config.CLEAN_TABLE_PREFIX}{t}"
            source = name if name in tables else t
            df = con.execute(f"SELECT * FROM {source}").df()
            z.writestr(f"{name}.csv", df.to_csv(index=False))
        rows = log_rows(state, con)
        out = io.StringIO()
        fields = ["step", "table", "title", "proposed_by", "decision", "applied", "rows_before", "rows_after",
                  "rows_dropped", "rows_flagged", "rows_filled_or_changed", "why", "sql", "original_sql", "error"]
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
        z.writestr("cleaning_log.csv", out.getvalue())
        z.writestr("CLEANING_LOG.md", markdown_log(state, rows))
    return buffer.getvalue()
