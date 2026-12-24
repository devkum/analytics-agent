"""
agents/analytics_agent.py: the analytics agent.

Two parts:

  propose_plan()  one call: Claude reads your question and the semantic layer
                  and proposes 3-6 steps. You review and edit them at
                  checkpoint 3 before any tool runs.

  run_analysis()  the agent LOOP. Unlike the other agents (one call each), here
                  Claude decides what to do next, many times:

                    1. Send Claude the instructions, the semantic layer, the
                       question, the approved plan and the list of tools.
                    2. Claude replies with a tool request ("breakdown_by revenue
                       by city, Oct vs Nov").
                    3. CODE runs the tool (read-only, through the SQL guard) and
                       sends back the result, trimmed, with an id like t3.
                    4. Repeat until Claude calls submit_findings, or a limit is hit.
                    5. Code checks every number in the findings against the
                       cited tool result (core/provenance.py). Claude gets a
                       separate chance to fix each kind of problem: the format,
                       the numbers, the writing style.

                  Analogy: a junior analyst at a desk with a fixed set of
                  approved reports they can run. They choose which report to
                  run next; they can't type numbers in themselves.

Limits that keep it safe and cheap (all in config.py):
  step cap           about 2 tool calls per plan step and per analyst
                     instruction, plus 3 spare, never more than MAX_TOOL_CALLS (30).
                     When it is hit, Continue adds more calls to the same conversation.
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
from core.writing import finding_problems
from schemas.analysis import CHECKS, AnalysisPlan, AnalysisResult, ProvenanceIssue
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
    cap: int = 0          # This run's step cap (scales with the plan; Continue raises it)
    messages: list = field(default_factory=list)   # the whole conversation, kept so Continue can resume it
    system: str = ""
    draft: tuple[AnalysisResult, list[ProvenanceIssue]] | None = None   # findings sent back for a fix, kept in case the run stops
    reviews: list = field(default_factory=list)    # "Question this" checks (agents/review_agent.Review)

    @property
    def results_by_id(self) -> dict[str, ToolResult]:
        return {c.call_id: c.result for c in self.tool_calls}

    @property
    def unanswered(self) -> list[str]:
        """What the agent said it didn't get to (empty when it covered everything)."""
        return list(self.result.unanswered) if self.result is not None else []

    @property
    def can_continue(self) -> bool:
        """True if more tool calls could help: something is unanswered, or the run stopped at a limit."""
        return bool(self.unanswered) or self.stopped in ("step_cap", "turn_limit", "no_submit", "budget")


def analyst_items(plan: AnalysisPlan) -> list[str]:
    """The analyst's own instructions, one per line ('- ' bullets from the app)."""
    lines = [ln.strip().lstrip("-").strip() for ln in plan.analyst_notes.splitlines()]
    return [ln for ln in lines if ln]


def step_cap(plan: AnalysisPlan) -> int:
    """
    The step cap for this plan: about two tool calls per plan step and per analyst
    instruction, plus a few spare, between MIN_TOOL_CALLS and the MAX_TOOL_CALLS ceiling.
    Why scale it: a fixed cap of 10 gave a 3-step plan and a 9-item plan the same
    allowance, so the analyst's own extra steps were the ones left unanswered.
    """
    items = len(plan.steps) + len(analyst_items(plan))
    wanted = config.TOOL_CALLS_PER_ITEM * items + config.TOOL_CALLS_SPARE
    return min(config.MAX_TOOL_CALLS, max(config.MIN_TOOL_CALLS, wanted))


def estimate_continue_cost(run: AgentRun, extra: int) -> float:
    """Rough cost of `extra` more tool calls: the average cost per call so far in this run, times extra (+1 to submit)."""
    per_call = run.cost_usd / max(1, len(run.tool_calls))
    return per_call * (extra + 1)


def plan_as_text(plan: AnalysisPlan) -> str:
    """The approved plan as text for Claude, including anything the analyst added."""
    text = f"Question type: {plan.question_type}\n\n" + "\n".join(
        f"{n}. {s.step} (tool: {s.tool or 'your choice'})" for n, s in enumerate(plan.steps, start=1))
    if plan.checks:   # The statistical lens, chosen at the plan step and approved by the reviewer
        text += "\n\nStatistical checks to run (on the main change and the main driver only):\n" + "\n".join(
            f"- {c}: {CHECKS[c]}" for c in plan.checks)
    if plan.analyst_notes.strip():
        text += (
            "\n\nThe analyst added these instructions from their knowledge of the business. They take priority "
            "over the steps above: work through them FIRST, and say in your findings what you found for each one "
            "(or that the data can't show it):\n" + plan.analyst_notes.strip()
        )
    return text


def limit_notes(run: AgentRun, llm) -> list[str]:
    """Reminders added after tool results when the agent is close to a limit."""
    notes = []
    used = len(run.tool_calls)
    left = run.cap - used
    if left <= 0:
        notes.append(f"You have used all {run.cap} tool calls. Call submit_findings now with what you have, "
                     "and list anything you did not get to in unanswered.")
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
    run = AgentRun(question=question, plan=plan, model=model, cap=step_cap(plan))
    # The start of every request, identical on every turn so it can be cached:
    # tools, then the system text (instructions + semantic layer).
    run.system = (load_prompt("analytics_agent") + "\n\n## Business context\n"
                  + context_as_text(context, data_coverage(context, db_path)))
    run.messages = [{"role": "user", "content": (
        f"Question: {question}\n\nApproved plan:\n{plan_as_text(plan)}\n\n"
        f"You may make at most {run.cap} tool calls, then call submit_findings."
    )}]
    if logger:
        logger.log("analysis_started", question=question, model=model, plan=plan.model_dump(),
                   max_tool_calls=run.cap, budget_usd=llm.budget_usd)
    return agent_loop(run, context, llm, db_path, logger, on_event)


def owed_results(messages: list, note: str) -> list[dict]:
    """
    The API needs an answer to every tool request in Claude's last message before
    the conversation can go on. When a run stopped (findings accepted, or a limit),
    those answers were never sent; this writes them.
    """
    last = messages[-1] if messages else None
    if not last or last["role"] != "assistant":
        return []
    blocks = [b for b in last["content"] if getattr(b, "type", None) == "tool_use"]
    return [{"type": "tool_result", "tool_use_id": b.id,
             "content": "Findings received." if b.name == SUBMIT else note} for b in blocks]


def continue_analysis(run: AgentRun, extra: int, context: DatasetContext, llm, db_path: Path | None = None,
                      logger=None, on_event: Callable[[str, dict], None] | None = None) -> AgentRun:
    """
    The reviewer clicked Continue: give the same conversation `extra` more tool calls.
    Claude still has every earlier result (t1, t2, ...), so nothing is re-run, and the
    new tool calls carry on numbering from there.
    """
    run.cap += extra
    todo = run.unanswered
    text = (f"The reviewer gave you {extra} more tool calls (up to {run.cap} in total). "
            + ("Cover what is still unanswered:\n" + "\n".join(f"- {t}" for t in todo) + "\n" if todo else
               "Finish the analysis. ")
            + "Then call submit_findings again with the COMPLETE set of findings: keep the earlier ones that still "
              "hold and add the new ones.")
    # Fixes the reviewer accepted since then are news to Claude: without this it would hand the old version back.
    fixed = [r for r in run.reviews if r.status == "accepted"]
    if fixed:
        text += ("\n\nThe reviewer questioned some findings and accepted these corrected versions. Use them, not your "
                 "earlier wording (ids like q1t1 are the checks that were run, and you may cite them):\n"
                 + "\n".join(r.after.model_dump_json() for r in fixed)
                 + f"\nThe answer now reads: {run.result.answer}\nThe data notes now read: {json.dumps(run.result.caveats)}")
    for r in run.reviews:
        if r.status == "proposed":
            r.status = "superseded"   # the findings are about to be rewritten, so this fix no longer fits
    owed = owed_results(run.messages, "Not run: the step cap was reached.")
    if run.messages and run.messages[-1]["role"] == "user" and isinstance(run.messages[-1]["content"], list):
        run.messages[-1]["content"].append({"type": "text", "text": text})   # never two user turns in a row
    else:
        run.messages.append({"role": "user", "content": owed + [{"type": "text", "text": text}]})
    run.stopped, run.message = "", ""
    if logger:
        logger.log("analysis_continued", extra_tool_calls=extra, cap=run.cap, unanswered=todo)
    return agent_loop(run, context, llm, db_path, logger, on_event)


def agent_loop(run: AgentRun, context: DatasetContext, llm, db_path, logger, on_event) -> AgentRun:
    """The loop itself, shared by a first run and by Continue."""
    cost_before = llm.total_cost_usd
    say = on_event or (lambda kind, info: None)
    log = logger.log if logger else (lambda *a, **k: None)
    tools = tool_definitions()
    messages = run.messages

    # One chance to fix each kind of problem. They are separate on purpose: a formatting slip must
    # not use up the chance to fix a number.
    fixes_left = {"format": 1, "numbers": 1, "writing": 1}
    run.draft = None
    nudges_left = 1          # one reminder if Claude stops without submitting
    refusal_turns_left = 1   # one turn of refused tool calls after the step cap, then we stop
    max_turns = run.turns + (run.cap - len(run.tool_calls)) + 7

    while not run.stopped:
        if run.turns >= max_turns:
            run.stopped, run.message = "turn_limit", f"Stopped after {run.turns} turns without findings."
            break
        run.turns += 1
        try:
            response = llm.chat(stage="agent", system=run.system, messages=messages, tools=tools, model=run.model)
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
                reply = handle_submit(req, run, fixes_left, log)
                if run.stopped:
                    break  # accepted (or given up on): the loop ends
                replies.append(reply)
            elif len(run.tool_calls) >= run.cap:
                refused = True
                replies.append({"type": "tool_result", "tool_use_id": req.id, "is_error": True,
                                "content": "Step cap reached: no more tool calls. Call submit_findings now."})
            else:
                replies.append(run_one_tool(req, said, run, context, db_path, logger, say))

        if refused and not run.stopped:
            if refusal_turns_left == 0:
                run.stopped = "step_cap"
                run.message = f"Stopped at the step cap ({run.cap} tool calls) without findings."
                messages.append({"role": "user", "content": replies})   # answered, so Continue can resume
                break
            refusal_turns_left -= 1

        if not run.stopped:
            # Send the results back (plus any limit reminders) and go round again.
            notes = [{"type": "text", "text": n} for n in limit_notes(run, llm)]
            messages.append({"role": "user", "content": replies + notes})

    if run.stopped != "submitted" and run.draft is not None:
        # The run stopped while Claude was still correcting its findings: show the last version, flagged.
        run.result, run.provenance = run.draft
        run.message += (" These are the last findings Claude handed in, before it finished correcting them. "
                        + check_message(run.provenance))
    run.cost_usd += llm.total_cost_usd - cost_before
    if run.stopped == "submitted" and run.unanswered:
        run.message += f" {len(run.unanswered)} item(s) of the plan were not answered; you can continue the analysis."
    log("analysis_finished", stopped=run.stopped, message=run.message, turns=run.turns,
        tool_calls=len(run.tool_calls), cap=run.cap, cost_usd=round(run.cost_usd, 5),
        unanswered=run.unanswered, provenance_issues=[i.model_dump() for i in run.provenance])
    return run


def run_one_tool(req, said: str, run: AgentRun, context, db_path, logger, say) -> dict:
    """Run one tool Claude asked for, record it as t1, t2, ... and return the trimmed result for Claude."""
    call_id = f"t{len(run.tool_calls) + 1}"
    started = time.perf_counter()
    args = dict(req.input)
    result = run_tool(req.name, args, context, db_path, logger, call_id=call_id)
    run.tool_calls.append(ToolCall(call_id=call_id, name=req.name, args=args, result=result, reason=said))
    say("tool", {"call_id": call_id, "name": req.name, "args": args, "error": result.error,
                 "seconds": round(time.perf_counter() - started, 2)})
    reply = {"type": "tool_result", "tool_use_id": req.id, "content": result_for_ai(call_id, result)}
    if result.error:
        reply["is_error"] = True  # tells Claude the call failed, so it can correct it
    return reply


def format_problems(e: ValidationError) -> str:
    """What didn't fit the required shape, in one line for Claude and the log."""
    return "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()[:10])


def writing_issues(result: AnalysisResult) -> list[ProvenanceIssue]:
    """House style problems (no "I", no "% of the change", no filler), in the same shape as the number problems."""
    return [ProvenanceIssue(finding=n, value="", evidence="", problem=f"Writing: {p}", severity="warning")
            for n, p in finding_problems(result)]


def check_message(issues: list[ProvenanceIssue]) -> str:
    """One line on how the number check went."""
    if not issues:
        return "Every number was traced to a tool result."
    errors = sum(1 for i in issues if i.severity == "error")
    return f"{errors} number(s) could not be traced and {len(issues) - errors} warning(s); they are flagged below."


def number_feedback(issues: list[ProvenanceIssue]) -> str:
    """The number problems, written so Claude can fix them."""
    listed = "\n".join(f"- {f'Finding {i.finding}' if i.finding else 'Answer or notes'}: {i.problem}" for i in issues)
    return ("Code checked every number against the cited tool results and found problems:\n" + listed +
            "\nFor each one: list it with the id of the tool result that contains it, or, if it is a simple "
            "calculation, list it with its calculation and inputs. Numbers in the answer or the data notes go in "
            "other_numbers. The hints are guesses by code: check them. If the number is wrong, correct it. If it "
            "is not a measurement (a time window, for example), write it in words. If you need a number no result "
            "contains, call a tool that returns it.\n")


def writing_feedback(issues: list[ProvenanceIssue]) -> str:
    listed = "\n".join(f"- {'Answer or notes' if i.finding == 0 else f'Finding {i.finding}'}: {i.problem}" for i in issues)
    return "The writing breaks the house style:\n" + listed + "\nRewrite those parts.\n"


def handle_submit(req, run: AgentRun, fixes_left: dict[str, int], log) -> dict:
    """
    Check a submit_findings call. If the findings are accepted (with any
    remaining problems flagged for the reviewer), run.stopped is set and the
    loop ends. Otherwise returns the problems to send back to Claude, and uses
    up the chance for that kind of problem (fixes_left).
    """
    try:
        result = AnalysisResult.model_validate(req.input)
    except ValidationError as e:
        problems = format_problems(e)
        log("findings_rejected", reason="format", problems=problems)
        if fixes_left["format"] > 0:
            fixes_left["format"] -= 1
            return {"type": "tool_result", "tool_use_id": req.id, "is_error": True,
                    "content": f"The findings did not fit the required format: {problems}. Fix and submit again."}
        run.stopped, run.message = "error", f"Findings were not in the required format: {problems}"
        return {}

    issues = check_findings(result, run.results_by_id)
    writing = writing_issues(result)
    if (issues and fixes_left["numbers"] > 0) or (writing and fixes_left["writing"] > 0):
        log("findings_rejected", reason="provenance" if issues else "writing",
            issues=[i.model_dump() for i in issues + writing])
        content = ""
        if issues:
            fixes_left["numbers"] -= 1
            content += number_feedback(issues)
        if writing:
            fixes_left["writing"] -= 1
            content += writing_feedback(writing)
        run.draft = (result, issues + writing)
        return {"type": "tool_result", "tool_use_id": req.id, "is_error": True,
                "content": content + "Then call submit_findings again."}
    issues += writing

    run.result, run.provenance, run.draft = result, issues, None
    run.stopped = "submitted"
    run.message = check_message(issues)
    log("findings_submitted", result=result.model_dump(), provenance_issues=[i.model_dump() for i in issues])
    return {}
