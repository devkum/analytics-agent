"""
run_day3.py: the whole pipeline from the command line, approving every checkpoint
automatically, then asking the analytics agent one question.

    python run_day3.py                      # Haiku (cheap), the demo question
    python run_day3.py --model sonnet       # better reasoning, about 20x the cost
    python run_day3.py --question "Which acquisition channel brings the highest-value customers?"

Use the web app (streamlit run app.py) to review and edit at the checkpoints.
This script is the quick "does it all work end to end?" check. It prints the
plan, every tool call the agent makes, the findings with their traced numbers,
and what the run cost, stage by stage.

Needs an API key in .env. Expect roughly $0.10-$0.30 on Sonnet or a few cents
on Haiku; it can never spend more than the budget cap (config.RUN_BUDGET_USD).
"""

import argparse
import json

import config
import orchestrator
from core.llm import LLM, LLMError

QUESTION = ("Why did revenue decline in November compared with October, "
            "and which cities and product categories drove it?")
MODELS = {"sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}


def heading(text: str) -> None:
    print("\n" + "=" * 78 + f"\n{text}\n" + "=" * 78)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the pipeline and ask the analytics agent one question.")
    parser.add_argument("--model", choices=MODELS, default="haiku")
    parser.add_argument("--question", default=QUESTION)
    parser.add_argument("--budget", type=float, default=config.RUN_BUDGET_USD, help="US dollars for the whole run")
    args = parser.parse_args()
    model = MODELS[args.model]

    heading("1-4. LOAD, SEMANTIC LAYER, QUALITY, CLEANING (auto-approved)")
    state = orchestrator.start_run(config.RAW_DATA_DIR)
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
        print(f"Run {state.run_id}. Metrics: {', '.join(m.name for m in state.context.metrics)}")
        print(f"Quality score {state.dq_report.quality_score} -> {state.after_report.quality_score} "
              f"after {sum(s.accepted for s in state.steps)} cleaning steps")

        heading(f"5. ANALYSIS PLAN ({model})  -- checkpoint 3, auto-approved")
        orchestrator.propose_plan(state, llm, args.question, model)
        print(state.plan.question)
        for n, step in enumerate(state.plan.steps, start=1):
            print(f"  {n}. {step.step}  [{step.tool}]")
        orchestrator.approve_plan(state, state.plan, state.plan, auto=True)
    except LLMError as e:
        print(f"\nStopped: {e}")
        return

    heading("6. THE AGENT AT WORK")

    def show(kind, info):
        if kind == "tool":
            mark = "FAILED " + info["error"] if info["error"] else "ok"
            print(f"  {info['call_id']}: {info['name']}({json.dumps(info['args'])})  {mark}")

    run = orchestrator.run_analysis(state, llm, model, on_event=show)
    print(f"\nEnded: {run.stopped}. {run.message}")

    if run.result:
        heading("7. FINDINGS")
        print(run.result.answer)
        for n, f in enumerate(run.result.findings, start=1):
            print(f"\n{n}. [{f.confidence}] {f.headline}\n   {f.detail}")
            for r in f.numbers:
                print(f"     {r.value:>16,.2f}  {r.label}  (from {r.evidence})")
        for i in run.provenance:
            print(f"   {i.severity.upper()} in finding {i.finding}: {i.problem}")
        for title, items in [("Caveats", run.result.caveats), ("Not established", run.result.not_established),
                             ("Next questions", run.result.next_questions)]:
            if items:
                print(f"\n{title}:", *items, sep="\n  - ")

    heading("COST")
    for stage, cost in llm.cost_by_stage.items():
        print(f"  {stage:<22} ${cost:.4f}")
    print(f"  {'total':<22} ${llm.total_cost_usd:.4f} of a ${llm.budget_usd:.2f} budget "
          f"({llm.calls} calls; prompt caching saved ${llm.saved_by_cache_usd:.4f})")
    print(f"\nRun log: {state.logger.path.relative_to(config.PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
