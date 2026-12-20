"""
run_demo.py: the whole pipeline from the terminal, approving every checkpoint
automatically. Use the web app (streamlit run app.py) to review and edit at the
checkpoints instead.

    python run_demo.py                      # e-commerce demo, Haiku (cheap), the demo question
    python run_demo.py --demo saas          # the SaaS demo (asks why MRR fell in November)
    python run_demo.py --model sonnet       # better reasoning, about 20x the cost
    python run_demo.py --question "Which acquisition channel brings the highest-value customers?"
    python run_demo.py --data path/to/csvs  # your own CSV folder (pair it with --question)
    python run_demo.py --quality-only       # free: load, profile and the data quality report, no AI
    python run_demo.py --data path/to/csvs --quality-only   # a free quality check of any CSV folder

Steps:
  1-5. load and profile the CSVs, semantic layer, quality checks, cleaning, analysis plan
  6.   the analytics agent calls tools and hands in findings (if it runs out of
       tool calls with items unanswered, it continues once, like Continue in the app)
  7.   KPI cards, and Claude picks a chart per finding
  8.   Claude drafts the report's words with {n1} placeholders that code fills in
  Output in runs/<run_id>/: report_1.html (Ctrl+P saves a PDF), report_1.pptx,
  dashboard.html (filters, no AI) and log.jsonl.

Needs an API key in .env (except --quality-only). A Haiku run costs a few cents.
"""

import argparse
import json
from pathlib import Path

import config
import orchestrator
from agents.report_agent import fill
from core import database, dq_checks
from core.formatting import format_value
from core.llm import LLM, LLMError

QUESTION = ("Why did revenue decline in November compared with October, "
            "and which cities and product categories drove it?")
MODELS = {"sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
SAAS_QUESTION = "Why did MRR fall in November compared with October, and which regions and plans drove it?"


def heading(text: str) -> None:
    print("\n" + "=" * 78 + f"\n{text}\n" + "=" * 78)


def quality_report(folder: Path) -> None:
    """The free part: load, profile and run the fixed quality checks. No Claude calls."""
    heading("LOAD AND PROFILE")
    state = orchestrator.start_run(folder)
    for p in state.profiles:
        print(f"  {p.table_name:<24} {p.row_count:>10,} rows  {len(p.columns):>3} columns")
    heading("DATA QUALITY REPORT")
    with database.get_reader(state.db_path) as con:
        report = dq_checks.run_all_checks(con, state.profiles, logger=state.logger)
    order = {"high": 0, "medium": 1, "low": 2}
    for i in sorted(report.issues, key=lambda i: (order[i.severity], -i.rows_affected)):
        print(f"  [{i.severity}] {i.description}")
    print(f"\nChecks run: {len(report.checks_run)}   Issues found: {len(report.issues)}")
    print(f"Quality score: {report.quality_score} / 100")
    print(f"Run log: {state.logger.path.relative_to(config.PROJECT_ROOT)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the whole pipeline and write the HTML report.")
    parser.add_argument("--model", choices=MODELS, default="haiku")
    parser.add_argument("--question", default=None, help="Defaults to the demo's own question")
    parser.add_argument("--demo", choices=["ecommerce", "saas"], default="ecommerce")
    parser.add_argument("--data", default=None, help="A folder of your own CSVs instead of a demo")
    parser.add_argument("--budget", type=float, default=config.RUN_BUDGET_USD, help="US dollars for the whole run")
    parser.add_argument("--quality-only", action="store_true", help="Load, profile and check quality only (no AI, free)")
    args = parser.parse_args()
    model = MODELS[args.model]
    if args.data:
        folder = Path(args.data)
        if not list(folder.glob("*.csv")):
            print(f"No CSV files in {folder}.")
            return
    elif args.demo == "saas":
        from data.generate_saas import generate as generate_saas
        folder = config.SAAS_DATA_DIR
        if not list(folder.glob("*.csv")):
            generate_saas(folder)
    else:
        folder = config.RAW_DATA_DIR
        if not list(folder.glob("*.csv")):
            from data.generate_ecommerce import generate
            generate(folder)
    if args.quality_only:
        quality_report(folder)
        return
    args.question = args.question or (SAAS_QUESTION if args.demo == "saas" else QUESTION)

    heading("1-5. LOAD, SEMANTIC LAYER, QUALITY, CLEANING, PLAN (all auto-approved)")
    state = orchestrator.start_run(folder)
    try:
        llm = LLM(logger=state.logger, budget_usd=args.budget)
        orchestrator.propose_semantics(state, llm)
        if not state.context_check.ok:
            print("The semantic layer has errors; fix them in the app.", *state.context_check.errors, sep="\n  ")
            return
        orchestrator.approve_semantics(state, state.context, state.context, auto=True)
        orchestrator.propose_quality(state, llm)
        for s in state.steps:
            s.status = "rejected" if s.error else "approved"
        orchestrator.apply_cleaning(state, auto=True)
        orchestrator.propose_plan(state, llm, args.question, model)
        orchestrator.approve_plan(state, state.plan, state.plan, auto=True)
        print(f"Run {state.run_id}. Plan: " + " | ".join(s.step for s in state.plan.steps))
    except LLMError as e:
        print(f"\nStopped: {e}")
        return

    heading("6. THE AGENT AT WORK")

    def show(kind, info):
        if kind == "tool":
            mark = "FAILED " + info["error"] if info["error"] else "ok"
            print(f"  {info['call_id']}: {info['name']}({json.dumps(info['args'])})  {mark}")

    run = orchestrator.run_analysis(state, llm, model, on_event=show)
    print(f"\nEnded: {run.stopped}. {run.message}  ({len(run.tool_calls)} of {run.cap} tool calls)")
    if run.can_continue and run.stopped != "budget":
        print("Still unanswered:", *run.unanswered, sep="\n  - ")
        print(f"Continuing with {config.CONTINUE_TOOL_CALLS} more tool calls...")
        orchestrator.continue_analysis(state, llm, on_event=show)
        print(f"Ended: {run.stopped}. {run.message}")
    if run.result is None:
        print("No findings, so no report.")
        return

    heading("7. KPI CARDS AND CHARTS")
    try:
        orchestrator.propose_charts(state, llm)
        for k in state.kpis:
            print(f"  {k.metric:<22} {format_value(k.value_b, k.unit):>10} in {k.period_b}  "
                  f"(was {format_value(k.value_a, k.unit)}, {format_value(k.pct_change, 'percent')})")
        for n, f in enumerate(run.result.findings, start=1):
            spec = state.charts.get(n)
            chart = f"{spec.chart_type} of {spec.source}: '{spec.title}'" if spec else "no chart"
            print(f"  Finding {n}: {chart}")

        heading("8. REPORT DRAFT  -- checkpoint 4, auto-approved")
        orchestrator.draft_report(state, llm)
    except LLMError as e:
        print(f"\nStopped: {e}")
        return
    draft = state.report_draft
    print(fill(draft.title, state.report_numbers).upper())
    print(*[f"  {i}. {fill(t, state.report_numbers)}" for i, t in enumerate(draft.key_takeaways, start=1)], sep="\n")
    print(fill(draft.executive_summary, state.report_numbers))
    print(*[f"  - {fill(r, state.report_numbers)}" for r in draft.recommendations], sep="\n")
    for p in state.report_problems:
        print(f"  CHECK: {p}")
    keep = list(range(1, len(run.result.findings) + 1))
    path = orchestrator.approve_report(state, draft, draft, keep, state.charts, auto=True, cost_usd=llm.total_cost_usd)

    heading("COST")
    for stage, cost in llm.cost_by_stage.items():
        print(f"  {stage:<22} ${cost:.4f}")
    print(f"  {'total':<22} ${llm.total_cost_usd:.4f} of a ${llm.budget_usd:.2f} budget ({llm.calls} calls)")
    dashboard = orchestrator.export_dashboard(state)
    print(f"\nReport:     {path.relative_to(config.PROJECT_ROOT)}   (open it in your browser)")
    print(f"Slides:     {state.slides_path.relative_to(config.PROJECT_ROOT)}   (PowerPoint, Google Slides or Keynote)")
    print(f"Dashboard:  {dashboard.relative_to(config.PROJECT_ROOT)}   (filters, no AI)")
    print(f"Run log: {state.logger.path.relative_to(config.PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
