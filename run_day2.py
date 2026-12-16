"""
run_day2.py: the Day 2 pipeline from the command line, approving everything automatically.

    python run_day2.py

Use the web app (streamlit run app.py) to review and edit at the checkpoints.
This script is the quick "does it all work end to end?" check. It:
  1. loads data/raw/*.csv into a fresh database for this run
  2. asks Claude for the semantic layer and prints it (with code's checks)
  3. runs the quality checks; Claude explains them and proposes cleaning SQL
  4. applies every step that passed code's checks, then prints before/after scores
  5. runs three analysis tools on the clean data
Needs an API key in .env. Costs about one US cent on Claude Haiku.
"""

import pandas as pd

import config
import orchestrator
from core.llm import LLM, LLMError
from tools.registry import run_tool

pd.set_option("display.width", 160)
pd.set_option("display.max_colwidth", 70)


def heading(text: str) -> None:
    print("\n" + "=" * 78 + f"\n{text}\n" + "=" * 78)


def table(rows: list[dict]) -> None:
    print(pd.DataFrame(rows).to_string(index=False) if rows else "(none)")


def main() -> None:
    heading("1. LOAD AND PROFILE")
    state = orchestrator.start_run(config.RAW_DATA_DIR)
    print(f"Run {state.run_id}: {', '.join(p.table_name for p in state.profiles)}")
    try:
        llm = LLM(logger=state.logger)
    except LLMError as e:
        print(e)
        return

    heading("2. SEMANTIC LAYER (proposed by Claude, checked by code)")
    orchestrator.propose_semantics(state, llm)
    ctx = state.context
    print(ctx.domain_summary)
    print("\nTables:")
    table([t.model_dump() for t in ctx.tables])
    print("\nColumns:")
    table([c.model_dump() for c in ctx.columns])
    print("\nJoins (match rate measured by code):")
    table([r.model_dump() for r in ctx.relationships])
    print("\nMetrics:")
    table([m.model_dump() for m in ctx.metrics])
    print("\nDate rules:")
    table([r.model_dump() for r in ctx.date_rules])
    print(f"\nCode check: {len(state.context_check.errors)} errors, {len(state.context_check.warnings)} warnings")
    for e in state.context_check.errors:
        print(f"  ERROR   {e}")
    for w in state.context_check.warnings:
        print(f"  warning {w}")
    if not state.context_check.ok:
        print("\nStopping: the semantic layer has errors. Fix them in the app (streamlit run app.py).")
        return
    orchestrator.approve_semantics(state, ctx, ctx, auto=True)

    heading("3. DATA QUALITY: code counts, Claude explains")
    orchestrator.propose_quality(state, llm)
    for n, i in enumerate(state.dq_report.issues, start=1):
        print(f"{n}. [{i.severity}] {i.description}\n   Claude: {i.explanation}")
    print(f"\nQuality score before cleaning: {state.dq_report.quality_score}")

    heading("4. CLEANING STEPS: Claude proposes, code checks")
    for s in state.steps:
        verdict = f"REJECTED BY CODE: {s.error}" if s.error else f"changes {s.rows_changed:,} of {s.rows_before:,} rows"
        print(f"{s.step_id}. [{s.table}] {s.title}  ({verdict})\n    {s.sql}\n    why: {s.why}")
    for skipped in state.not_fixed:
        print(f"Not fixed: issue {skipped.issue_number}: {skipped.reason}")
    for s in state.steps:
        s.status = "rejected" if s.error else "approved"  # auto mode: accept what passed the checks
    orchestrator.apply_cleaning(state, auto=True)
    print("\nClean tables:")
    table([{"table": t, **v} for t, v in state.clean_summary.items()])
    print(f"\nQuality score: before {state.dq_report.quality_score}  ->  after {state.after_report.quality_score}")
    for i in state.after_report.issues:
        print(f"  still open: [{i.severity}] {i.description}")

    heading("5. TOOLS ON THE CLEAN DATA")
    total = next((m for m in ctx.metrics if m.additive and m.unit == "currency"), None)
    count = next((m for m in ctx.metrics if m.additive and m.unit == "count"), None)
    dim = next((c for c in ctx.columns_with_role("dimension") if c.table == (total.table if total else "")), None)
    if total and count and dim:
        months = run_tool("run_sql", {"sql": f"SELECT DISTINCT strftime({ctx.table(total.table).time_column}, '%Y-%m') AS m "
                                             f"FROM {total.table} ORDER BY m DESC LIMIT 2"}, ctx, state.db_path)
        b, a = [r["m"] for r in months.rows]
        calls = [
            ("compare_periods", {"metric": total.name, "period_a": a, "period_b": b}),
            ("decompose_metric", {"total_metric": total.name, "count_metric": count.name, "period_a": a, "period_b": b}),
            ("breakdown_by", {"metric": total.name, "dimension": f"{dim.table}.{dim.column}", "period_a": a, "period_b": b}),
        ]
        for name, args in calls:
            result = run_tool(name, args, ctx, state.db_path, state.logger)
            print(f"\n{name}({args})")
            print(f"  summary: {result.summary}" if not result.error else f"  ERROR: {result.error}")
            if result.rows and name != "compare_periods":
                table(result.rows[:8])
    else:
        print("Skipped: couldn't find a currency metric, a count metric and a dimension in the semantic layer.")

    print(f"\nClaude calls: {llm.calls}, estimated cost ${llm.total_cost_usd:.4f}")
    print(f"Run log: {state.logger.path.relative_to(config.PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
