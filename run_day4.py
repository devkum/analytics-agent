"""
run_day4.py: the whole pipeline end to end, approving every checkpoint
automatically, and writing the HTML report.

    python run_day4.py                      # Haiku (cheap), the demo question
    python run_day4.py --model sonnet       # better reasoning, about 20x the cost
    python run_day4.py --question "Which acquisition channel brings the highest-value customers?"
    python run_day4.py --demo saas          # Day 6: the SaaS demo (asks why MRR fell in November)

It does everything run_day3.py does, then:
  7. works out the KPI cards and asks Claude to pick a chart per finding
  8. asks Claude to draft the report's words (with {n1} placeholders)
  -- checkpoint 4, auto-approved: every finding kept, Claude's charts used
  9. builds runs/<run_id>/report_1.html: open it in a browser, Ctrl+P saves a PDF

Day 5 additions: if the agent runs out of tool calls with items unanswered, it
continues once automatically (like clicking Continue in the app); the report
also comes as runs/<run_id>/report_1.pptx; and runs/<run_id>/dashboard.html is
the interactive dashboard (code only, free).

Day 6: --demo saas runs the second demo dataset, and the deck is the new
business-style PowerPoint (title, executive summary, a slide per finding,
next steps, appendix).

Use the web app (streamlit run app.py) to review and edit at the checkpoints.
Needs an API key in .env. Two more Haiku calls than Day 3: well under a cent.
"""

import argparse
import json

import config
import orchestrator
from agents.report_agent import fill
from core.formatting import format_value
from core.llm import LLM, LLMError

QUESTION = ("Why did revenue decline in November compared with October, "
            "and which cities and product categories drove it?")
MODELS = {"sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
SAAS_QUESTION = "Why did MRR fall in November compared with October, and which regions and plans drove it?"


def heading(text: str) -> None:
    print("\n" + "=" * 78 + f"\n{text}\n" + "=" * 78)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the whole pipeline and write the HTML report.")
    parser.add_argument("--model", choices=MODELS, default="haiku")
    parser.add_argument("--question", default=None, help="Defaults to the demo's own question")
    parser.add_argument("--demo", choices=["ecommerce", "saas"], default="ecommerce")
    parser.add_argument("--budget", type=float, default=config.RUN_BUDGET_USD, help="US dollars for the whole run")
    args = parser.parse_args()
    model = MODELS[args.model]
    if args.demo == "saas":
        from data.generate_saas import generate as generate_saas
        folder = config.SAAS_DATA_DIR
        if not list(folder.glob("*.csv")):
            generate_saas(folder)
    else:
        folder = config.RAW_DATA_DIR
        if not list(folder.glob("*.csv")):
            from data.generate_ecommerce import generate
            generate(folder)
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
