"""
agents/analytics_agent.py: the analytics agent (Day 3).

Two parts:

  propose_plan()  one call: Claude reads your question and the semantic layer
                  and proposes 3-6 steps. You review and edit them at
                  checkpoint 3 before any tool runs.

  run_analysis()  the agent LOOP. Unlike the Day 2 agents (one call each), here
                  Claude decides what to do next, many times:

                    1. Send Claude the instructions, the semantic layer, the
                       question, the approved plan and the list of tools.
                    2. Claude replies with a tool request ("breakdown_by revenue
                       by city, Oct vs Nov").
                    3. CODE runs the tool (read-only, through the SQL guard) and
                       sends back the result, trimmed, with an id like t3.
                    4. Repeat until Claude calls submit_findings, or a limit is hit.
                    5. Code checks every number in the findings against the
                       cited tool result (core/provenance.py).

                  Analogy: a junior analyst at a desk with a fixed set of
                  approved reports they can run. They choose which report to
                  run next; they can't type numbers in themselves.

Limits that keep it safe and cheap (all in config.py):
  MAX_TOOL_CALLS     step cap: at most 10 tool calls per question
  RUN_BUDGET_USD     budget cap: Claude is told to wrap up at 80%, stopped at 100%
  prompt caching     the repeated start of the conversation is billed at a fraction
  result_for_ai()    each tool result is trimmed before Claude reads it
"""

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

import config
from core import database
from core.llm import BudgetExceeded, LLMError, load_prompt
from core.provenance import check_findings
from schemas.analysis import AnalysisPlan, AnalysisResult, ProvenanceIssue
from schemas.context import DatasetContext
from tools.base import ToolResult, resolve_table
from tools.registry import TOOLS, result_for_ai, run_tool

SUBMIT = "submit_findings"


# ---------------------------------------------------------------------------
# What Claude is told about the data and the tools
# ---------------------------------------------------------------------------

def data_coverage(context: DatasetContext, db_path: Path | None) -> list[str]:
    """The first and last date in each table's time column, worked out by code, e.g. so 'November' means 2026-11."""
    lines = []
    with database.get_reader(db_path) as con:
        for t in context.tables:
            if not t.time_column:
                continue
            source = resolve_table(con, t.table)
            first, last = con.execute(f'SELECT MIN("{t.time_column}"), MAX("{t.time_column}") FROM {source}').fetchone()
            lines.append(f"{t.table}.{t.time_column}: {first} to {last}")
    return lines


def context_as_text(context: DatasetContext, coverage: list[str]) -> str:
    """The semantic layer as compact text: what Claude needs, nothing more."""
    lines = [f"Business: {context.domain_summary}", "", "Tables:"]
    lines += [f"- {t.table}: {t.grain}. {t.description}" + (f" Time column: {t.time_column}." if t.time_column else "")
              for t in context.tables]
    lines += ["", "Metrics (use these names):"]
    lines += [f"- {m.name} ({m.unit}{', additive' if m.additive else ', not additive'}): {m.description}"
              for m in context.metrics]
    lines += ["", "Dimensions you can break down by:"]
    lines += [f"- {c.table}.{c.column}: {c.description}" for c in context.columns_with_role("dimension", "status")]
    lines += ["", "Measure columns:"]
    lines += [f"- {c.table}.{c.column}: {c.description}" for c in context.columns_with_role("measure")]
    lines += ["", f"Default time grain: {context.default_grain}", "Data covers:"]
    lines += [f"- {c}" for c in coverage]
    return "\n".join(lines)


def inline_refs(schema: dict) -> dict:
    """Pydantic puts nested models under $defs and points to them with $ref; write them out in place instead."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in node.items() if k not in ("$defs", "title")}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def tool_definitions() -> list[dict]:
    """
    The tool list in the shape the Claude API expects: name, description and an
    input schema (built from each tool's Pydantic model). Always the same list in
    the same order, which matters for prompt caching: any change here would make
    the cached start of the conversation different.
    """
    tools = [{"name": t.name, "description": t.description, "input_schema": inline_refs(t.args_model.model_json_schema())}
             for t in TOOLS.values()]
    tools.append({
        "name": SUBMIT,
        "description": "Hand in your final answer and findings. Call it once, when you are done. Every number must "
                       "cite the id of the tool result it comes from.",
        "input_schema": inline_refs(AnalysisResult.model_json_schema()),
    })
    return tools


def tools_as_text() -> str:
    return "\n".join(f"- {t.name}: {t.description}" for t in TOOLS.values())


# ---------------------------------------------------------------------------
# Part 1: the plan (checkpoint 3)
# ---------------------------------------------------------------------------

def propose_plan(question: str, context: DatasetContext, llm, model: str, db_path: Path | None = None,
                 feedback: str = "", logger=None) -> AnalysisPlan:
    """One call: Claude turns your question into 3-6 steps for you to review."""
    prompt = (
        f"Question: {question}\n\n## Business context\n{context_as_text(context, data_coverage(context, db_path))}"
        f"\n\n## Tools\n{tools_as_text()}"
    )
    if feedback:
        prompt += f"\n\nThe reviewer gave this feedback on an earlier plan. Follow it:\n{feedback}"
    plan = llm.ask(stage="analysis_plan", system=load_prompt("analysis_plan"), prompt=prompt,
                   output_schema=AnalysisPlan, model=model)
    plan.analyst_notes = ""  # that box is yours, not Claude's
    if logger:
        logger.log("plan_proposed", question=question, plan=plan.model_dump())
    return plan


# ---------------------------------------------------------------------------
# Part 2: the agent loop
# ---------------------------------------------------------------------------

@dataclass
class ToolCall:
    """One tool the agent ran: what it asked for and what came back."""

    call_id: str          # t1, t2, ... (what findings cite)
    name: str
    args: dict
    result: ToolResult
    reason: str = ""      # the text Claude wrote just before asking, if any


@dataclass
class AgentRun:
    """Everything one analysis produced. Like the working papers behind a memo."""

    question: str
    plan: AnalysisPlan
    model: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    result: AnalysisResult | None = None
    provenance: list[ProvenanceIssue] = field(default_factory=list)
    stopped: str = ""     # submitted | step_cap | budget | no_submit | turn_limit | error
    message: str = ""     # a plain-English note on how it ended
    turns: int = 0
    cost_usd: float = 0.0

    @property
    def results_by_id(self) -> dict[str, ToolResult]:
        return {c.call_id: c.result for c in self.tool_calls}


def plan_as_text(plan: AnalysisPlan) -> str:
    """The approved plan as text for Claude, including anything the analyst added."""
    text = "\n".join(f"{n}. {s.step} (tool: {s.tool or 'your choice'})" for n, s in enumerate(plan.steps, start=1))
    if plan.analyst_notes.strip():
        text += (
            "\n\nThe analyst added these instructions from their knowledge of the business. They take priority "
            "over the steps above: follow them, and say in your findings what you found for each one "
            "(or that the data can't show it):\n" + plan.analyst_notes.strip()
        )
    return text


def limit_notes(run: AgentRun, llm) -> list[str]:
    """Reminders added after tool results when the agent is close to a limit."""
    notes = []
    used = len(run.tool_calls)
    left = config.MAX_TOOL_CALLS - used
    if left <= 0:
        notes.append(f"You have used all {config.MAX_TOOL_CALLS} tool calls. Call submit_findings now with what you have.")
    elif left <= 2:
        notes.append(f"{left} tool call(s) left. Plan to call submit_findings soon.")
    if llm.budget_share_used >= config.BUDGET_WARN_SHARE:
        notes.append("This run's budget is nearly used. Call submit_findings now with what you have.")
    return notes


def run_analysis(
    question: str,
    plan: AnalysisPlan,
    context: DatasetContext,
    llm,
    model: str,
    db_path: Path | None = None,
    logger=None,
    on_event: Callable[[str, dict], None] | None = None,
) -> AgentRun:
    """
    Run the agent loop for one question and an approved plan. Never raises for
    limits: how the run ended is in run.stopped and run.message.

    on_event: optional function the app passes in to show progress live,
              called as on_event("tool", {...}) after each tool runs.
    """
    run = AgentRun(question=question, plan=plan, model=model)
    cost_before = llm.total_cost_usd
    say = on_event or (lambda kind, info: None)
    log = logger.log if logger else (lambda *a, **k: None)

    # The start of every request, identical on every turn so it can be cached:
    # tools, then the system text (instructions + semantic layer).
    tools = tool_definitions()
    system = (load_prompt("analytics_agent") + "\n\n## Business context\n"
              + context_as_text(context, data_coverage(context, db_path)))
    messages: list[dict] = [{"role": "user", "content": (
        f"Question: {question}\n\nApproved plan:\n{plan_as_text(plan)}\n\n"
        f"You may make at most {config.MAX_TOOL_CALLS} tool calls, then call submit_findings."
    )}]
    log("analysis_started", question=question, model=model, plan=plan.model_dump(),
        max_tool_calls=config.MAX_TOOL_CALLS, budget_usd=llm.budget_usd)

    fix_rounds_left = 1      # one chance to fix findings that fail the checks
    nudges_left = 1          # one reminder if Claude stops without submitting
    refusal_turns_left = 1   # one turn of refused tool calls after the step cap, then we stop
    max_turns = config.MAX_TOOL_CALLS + 5

    while not run.stopped:
        if run.turns >= max_turns:
            run.stopped, run.message = "turn_limit", f"Stopped after {max_turns} turns without findings."
            break
        run.turns += 1
        try:
            response = llm.chat(stage="agent", system=system, messages=messages, tools=tools, model=model)
        except BudgetExceeded as e:
            run.stopped, run.message = "budget", str(e)
            break
        except LLMError as e:
            run.stopped, run.message = "error", str(e)
            break

        # Keep Claude's whole reply (text, thinking and tool requests) in the conversation.
        messages.append({"role": "assistant", "content": response.content})
        said = " ".join(b.text for b in response.content if b.type == "text").strip()
        requests = [b for b in response.content if b.type == "tool_use"]

        if not requests:
            if nudges_left:
                nudges_left -= 1
                messages.append({"role": "user", "content": "Please call submit_findings with your answer and findings."})
            else:
                run.stopped, run.message = "no_submit", "Claude stopped without handing in findings."
            continue

        replies = []
        refused = False
        for req in requests:
            if req.name == SUBMIT:
                reply = handle_submit(req, run, fix_rounds_left, log)
                if run.stopped:
                    break  # accepted (or given up on): the loop ends
                fix_rounds_left -= 1
                replies.append(reply)
            elif len(run.tool_calls) >= config.MAX_TOOL_CALLS:
                refused = True
                replies.append({"type": "tool_result", "tool_use_id": req.id, "is_error": True,
                                "content": "Step cap reached: no more tool calls. Call submit_findings now."})
            else:
                replies.append(run_one_tool(req, said, run, context, db_path, logger, say))

        if refused and not run.stopped:
            if refusal_turns_left == 0:
                run.stopped = "step_cap"
                run.message = f"Stopped at the step cap ({config.MAX_TOOL_CALLS} tool calls) without findings."
            refusal_turns_left -= 1

        if not run.stopped:
            # Send the results back (plus any limit reminders) and go round again.
            notes = [{"type": "text", "text": n} for n in limit_notes(run, llm)]
            messages.append({"role": "user", "content": replies + notes})

    run.cost_usd = llm.total_cost_usd - cost_before
    log("analysis_finished", stopped=run.stopped, message=run.message, turns=run.turns,
        tool_calls=len(run.tool_calls), cost_usd=round(run.cost_usd, 5),
        provenance_issues=[i.model_dump() for i in run.provenance])
    return run


def run_one_tool(req, said: str, run: AgentRun, context, db_path, logger, say) -> dict:
    """Run one tool Claude asked for, record it as t1, t2, ... and return the trimmed result for Claude."""
    call_id = f"t{len(run.tool_calls) + 1}"
    started = time.perf_counter()
    args = dict(req.input)
    result = run_tool(req.name, args, context, db_path, logger)
    run.tool_calls.append(ToolCall(call_id=call_id, name=req.name, args=args, result=result, reason=said))
    say("tool", {"call_id": call_id, "name": req.name, "args": args, "error": result.error,
                 "seconds": round(time.perf_counter() - started, 2)})
    reply = {"type": "tool_result", "tool_use_id": req.id, "content": result_for_ai(call_id, result)}
    if result.error:
        reply["is_error"] = True  # tells Claude the call failed, so it can correct it
    return reply


def handle_submit(req, run: AgentRun, fix_rounds_left: int, log) -> dict:
    """
    Check a submit_findings call. If the findings are accepted (with any
    remaining problems flagged for the reviewer), run.stopped is set and the
    loop ends. Otherwise returns the problems to send back to Claude.
    """
    try:
        result = AnalysisResult.model_validate(req.input)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:10])
        log("findings_rejected", reason="format", problems=problems)
        if fix_rounds_left > 0:
            return {"type": "tool_result", "tool_use_id": req.id, "is_error": True,
                    "content": f"The findings did not fit the required format: {problems}. Fix and submit again."}
        run.stopped, run.message = "error", f"Findings were not in the required format: {problems}"
        return {}

    issues = check_findings(result, run.results_by_id)
    if issues and fix_rounds_left > 0:
        log("findings_rejected", reason="provenance", issues=[i.model_dump() for i in issues])
        listed = "\n".join(f"- Finding {i.finding}: {i.problem}" for i in issues)
        return {"type": "tool_result", "tool_use_id": req.id, "is_error": True, "content": (
            "Code checked every number against the cited tool results and found problems:\n" + listed +
            "\nCorrect the numbers or their evidence ids (or remove the number from the text), then call "
            "submit_findings again. If you need a number no result contains, call a tool that returns it.")}

    run.result, run.provenance = result, issues
    run.stopped = "submitted"
    errors = sum(1 for i in issues if i.severity == "error")
    run.message = ("Every number was traced to a tool result." if not issues else
                   f"{errors} number(s) could not be traced and {len(issues) - errors} warning(s); they are flagged below.")
    log("findings_submitted", result=result.model_dump(), provenance_issues=[i.model_dump() for i in issues])
    return {}
