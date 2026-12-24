"""
agents/review_agent.py: "Question this", a second look at one finding.

You read a finding, something looks off ("the source shows 193, why does this say
86?") and you ask. What happens then:

  1. CODE runs every query of this analysis again and compares the results with the
     stored ones. If the finding's own results no longer match, the clean data has
     changed since, and it stops there without spending anything on Claude.
  2. CLAUDE investigates in a fresh, short conversation: it sees the finding, its
     source results and their SQL, and may run up to 5 new queries (config.py).
  3. CLAUDE commits to a verdict: correct, wrong (with a corrected finding) or
     "the data can't settle it".
  4. CODE checks every number in the reply, exactly like the original findings.
     A correction with a number that doesn't trace can't be accepted.
  5. YOU accept or reject the correction. Nothing changes before that.

Why not let Claude correct itself silently? AI models tend to agree when they are
challenged, so a right number could be "fixed" into a wrong one. Here the prompt
says a challenge is not evidence, the numbers must trace, and you have the last word.

Analogy: a referee's video review. Same footage, a second look, a verdict with a
reason, and the original call stands unless the footage shows it was wrong.

Results of the new queries are called q1t1, q1t2, ... (question 1, query 1), so they
never clash with the analysis's own t1, t2, ...
"""

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pydantic import ValidationError

import config
from agents.analytics_agent import (
    AgentRun, ToolCall, context_as_text, data_coverage, format_problems, inline_refs, number_feedback,
    tool_definitions, writing_feedback, writing_issues,
)
from core.llm import LLMError, load_prompt
from core.provenance import check_findings, listed_issues, text_issues, text_numbers, trace_all
from core.writing import style_problems
from schemas.analysis import AnalysisResult, Finding, ProvenanceIssue
from schemas.context import DatasetContext
from schemas.review import ReviewResult
from tools.base import ToolResult
from tools.registry import result_for_ai, run_tool

SUBMIT = "submit_review"


@dataclass
class Review:
    """One questioned finding: what you asked, what was checked, the verdict and what you decided."""

    number: int                   # 1, 2, ... within this analysis
    finding: int                  # which finding (1-based) when you asked
    question: str
    before: Finding               # the finding as it was when you asked
    status: str = ""              # answered | proposed | accepted | rejected | superseded | blocked | stopped
    result: ReviewResult | None = None
    after: Finding | None = None  # the corrected version, if Claude proposed one
    message: str = ""             # why it stopped or can't be accepted, in plain words
    issues: list[ProvenanceIssue] = field(default_factory=list)   # number and style problems left in the reply
    reran: list[str] = field(default_factory=list)                # the finding's sources that code ran again
    tool_calls: list[ToolCall] = field(default_factory=list)      # the new queries (q1t1, ...)
    cost_usd: float = 0.0

    @property
    def verdict(self) -> str:
        return self.result.verdict if self.result else ""


# ---------------------------------------------------------------------------
# Step 1: run the queries again (code only)
# ---------------------------------------------------------------------------

def same_value(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        try:
            return math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=1e-4)
        except (TypeError, ValueError):
            return False
    return a == b


def same_record(a: dict, b: dict) -> bool:
    return a.keys() == b.keys() and all(same_value(a[k], b[k]) for k in a)


def same_result(old: ToolResult, new: ToolResult) -> bool:
    """The same numbers, whatever order the rows came back in."""
    if bool(old.error) != bool(new.error) or old.row_count != new.row_count or len(old.rows) != len(new.rows):
        return False
    plain = lambda s: {k: v for k, v in s.items() if k != "sample_rows"}   # example rows, not numbers
    if not same_record(plain(old.summary), plain(new.summary)):
        return False
    left = list(new.rows)
    for row in old.rows:
        match = next((i for i, r in enumerate(left) if same_record(row, r)), None)
        if match is None:
            return False
        left.pop(match)
    return True


def rerun_sources(run: AgentRun, finding: Finding, context: DatasetContext, db_path: Path | None,
                  logger=None) -> tuple[dict[str, ToolResult], str]:
    """
    Run the analysis's queries again. Returns (the finding's own results, fresh; what changed, '' if nothing).
    A custom query that the finding doesn't cite may legitimately return other rows
    (LIMIT without ORDER BY), so only those are allowed to differ.
    """
    cited = [s for ref in finding.numbers for s in ref.sources]
    fresh, changed = {}, []
    for call in run.tool_calls:
        if call.result.error:
            continue
        new = run_tool(call.name, call.args, context, db_path)
        if not same_result(call.result, new) and (call.call_id in cited or call.name != "run_sql"):
            changed.append(call.call_id)
        if call.call_id in cited:
            fresh[call.call_id] = new
    if logger:
        logger.log("sources_rechecked", cited=list(fresh), queries=len(run.tool_calls), changed=changed)
    return fresh, ", ".join(changed)


# ---------------------------------------------------------------------------
# Applying a correction (used to check it, and again when you accept it)
# ---------------------------------------------------------------------------

def apply_correction(result: AnalysisResult, finding: int, review: ReviewResult) -> AnalysisResult:
    """A copy of the findings with the correction in place. The original is not touched."""
    new = result.model_copy(deep=True)
    if review.corrected_finding is not None:
        new.findings[finding - 1] = review.corrected_finding.model_copy(deep=True)
    if review.corrected_answer.strip():
        new.answer = review.corrected_answer.strip()
    if review.corrected_caveats:
        new.caveats = list(review.corrected_caveats)
    new.other_numbers += [r.model_copy(deep=True) for r in review.other_numbers]
    return new


def new_issues(run: AgentRun, finding: int, review: ReviewResult, results: dict[str, ToolResult]) -> list[ProvenanceIssue]:
    """Number problems the correction would bring in: any in the finding itself, and new ones in the answer or notes."""
    known = {(i.finding, str(i.value), i.problem) for i in check_findings(run.result, results)}
    return [i for i in check_findings(apply_correction(run.result, finding, review), results)
            if i.finding == finding or (i.finding, str(i.value), i.problem) not in known]


def explanation_issues(review: ReviewResult, before: Finding, question: str,
                       results: dict[str, ToolResult]) -> list[ProvenanceIssue]:
    """
    Number problems in the explanation. It may repeat numbers from your question and from
    the finding you questioned ("the finding said 1,600"): those are quotes, not claims.
    """
    quoted = [v for _, v, _ in text_numbers(f"{question} {before.headline} {before.detail}")]
    quoted += [r.value for r in before.numbers]
    return (listed_issues(0, review.numbers, results)
            + text_issues(0, review.explanation, [r.value for r in review.numbers], results,
                          "the explanation", allowed=quoted))


# ---------------------------------------------------------------------------
# Steps 2 to 4: Claude investigates, code checks
# ---------------------------------------------------------------------------

def review_tools() -> list[dict]:
    """The analysis tools, with submit_review in place of submit_findings."""
    return tool_definitions()[:-1] + [{
        "name": SUBMIT,
        "description": "Hand in your verdict on the questioned finding. Call it once, when you are done.",
        "input_schema": inline_refs(ReviewResult.model_json_schema()),
    }]


def case_as_text(run: AgentRun, finding: int, question: str, fresh: dict[str, ToolResult]) -> str:
    """Everything Claude needs to judge the finding."""
    f = run.result.findings[finding - 1]
    checked = [f"- {ref.value} ({ref.label}): " + (t.how if t.ok else f"PROBLEM: {t.problem}")
               for ref, t in zip(f.numbers, trace_all(f.numbers, run.results_by_id))]
    checked += [f"- PROBLEM: {i.problem}" for i in run.provenance if i.finding == finding and i.severity == "warning"]
    sources = [result_for_ai(cid, r) + "\nSQL: " + " ; ".join(r.sql) for cid, r in fresh.items()]
    others = [f"- {o.headline}" for n, o in enumerate(run.result.findings, start=1) if n != finding]
    return "\n\n".join([
        f"Business question: {run.question}",
        f"## The finding being questioned\n{f.model_dump_json(exclude_none=True)}",
        "## Code's check of its numbers\n" + ("\n".join(checked) or "- It lists no numbers."),
        "## Its source results, run again just now (they match the originals)\n" + ("\n\n".join(sources) or "None cited."),
        "## The rest of the analysis\nAnswer: " + run.result.answer
        + "\nData notes:\n" + ("\n".join(f"- {c}" for c in run.result.caveats) or "- none")
        + "\nOther findings:\n" + ("\n".join(others) or "- none"),
        f"## The reviewer's question\n<question>\n{question}\n</question>",
        f"You may run at most {config.REVIEW_MAX_QUERIES} new queries, then call {SUBMIT}.",
    ])


def shape_problem(review: ReviewResult, before: Finding) -> str:
    """A verdict that contradicts itself: 'wrong' without a correction, or with an unchanged one."""
    if review.verdict != "wrong":
        return ""
    if review.corrected_finding is None:
        return "The verdict is 'wrong' but corrected_finding is empty. Hand in the corrected finding, or change the verdict."
    if review.corrected_finding == before:
        return "The corrected finding is identical to the original. Change what is wrong, or change the verdict."
    return ""


def question_finding(run: AgentRun, finding: int, question: str, context: DatasetContext, llm, model: str,
                     db_path: Path | None = None, logger=None,
                     on_event: Callable[[str, dict], None] | None = None) -> Review:
    """
    Check one finding against your question. Never changes the finding: the Review it
    returns is added to run.reviews, and orchestrator.accept_correction applies it if you say so.
    Never raises for limits or API errors: review.status is 'stopped' and review.message says why.
    """
    say = on_event or (lambda kind, info: None)
    log = logger.log if logger else (lambda *a, **k: None)
    before = run.result.findings[finding - 1].model_copy(deep=True)
    review = Review(number=len(run.reviews) + 1, finding=finding, question=question, before=before)
    run.reviews.append(review)
    log("finding_questioned", review=review.number, finding=finding, question=question, model=model,
        before=before.model_dump())

    fresh, changed = rerun_sources(run, before, context, db_path, logger)
    review.reran = list(fresh)
    say("rerun", {"calls": review.reran, "changed": changed})
    if changed:
        review.status = "stopped"
        review.message = (f"The clean data or its definitions have changed since this analysis: {changed} now give(s) "
                          "different numbers. Run the analysis again instead of correcting one finding. Claude was not asked.")
        log("finding_reviewed", review=review.number, finding=finding, status=review.status, message=review.message)
        return review

    spent_before = llm.total_cost_usd
    try:
        investigate(review, run, case_as_text(run, finding, question, fresh), context, llm, model, db_path, logger, say)
    except LLMError as e:   # includes the budget cap
        review.status, review.message = "stopped", str(e)
    review.cost_usd = llm.total_cost_usd - spent_before
    log("finding_reviewed", review=review.number, finding=finding, status=review.status, verdict=review.verdict,
        message=review.message, result=review.result.model_dump() if review.result else None,
        issues=[i.model_dump() for i in review.issues], queries=len(review.tool_calls),
        cost_usd=round(review.cost_usd, 5))
    return review


def investigate(review: Review, run: AgentRun, case: str, context, llm, model, db_path, logger, say) -> None:
    """The loop: Claude runs queries until it hands in a verdict that passes the checks, or a limit is hit."""
    log = logger.log if logger else (lambda *a, **k: None)
    system = (load_prompt("review_finding") + "\n\n## Business context\n"
              + context_as_text(context, data_coverage(context, db_path)))
    messages = [{"role": "user", "content": case}]
    tools = review_tools()
    fixes_left = {"format": 1, "numbers": 1, "writing": 1}   # separate chances, as in the analysis

    for _ in range(config.REVIEW_MAX_QUERIES + 6):
        response = llm.chat(stage="question", system=system, messages=messages, tools=tools, model=model)
        messages.append({"role": "assistant", "content": response.content})
        requests = [b for b in response.content if b.type == "tool_use"]
        if not requests:
            messages.append({"role": "user", "content": f"Please call {SUBMIT} with your verdict."})
            continue
        replies = []
        for req in requests:
            if req.name == SUBMIT:
                problem = check_review(req.input, review, run, fixes_left)
                if not problem:
                    return
                log("review_sent_back", review=review.number, problem=problem)
                replies.append({"type": "tool_result", "tool_use_id": req.id, "is_error": True, "content": problem})
            elif len(review.tool_calls) >= config.REVIEW_MAX_QUERIES:
                replies.append({"type": "tool_result", "tool_use_id": req.id, "is_error": True,
                                "content": f"No more queries. Call {SUBMIT} with what you have."})
            else:
                call_id = f"q{review.number}t{len(review.tool_calls) + 1}"
                args = dict(req.input)
                result = run_tool(req.name, args, context, db_path, logger, call_id=call_id)
                said = " ".join(b.text for b in response.content if b.type == "text").strip()
                review.tool_calls.append(ToolCall(call_id=call_id, name=req.name, args=args, result=result, reason=said))
                say("tool", {"call_id": call_id, "name": req.name, "args": args, "error": result.error})
                replies.append({"type": "tool_result", "tool_use_id": req.id, "content": result_for_ai(call_id, result),
                                **({"is_error": True} if result.error else {})})
        messages.append({"role": "user", "content": replies})
    review.status, review.message = "stopped", "Claude did not reach a verdict within its limit. The finding is unchanged."


def check_review(raw: dict, review: Review, run: AgentRun, fixes_left: dict[str, int]) -> str:
    """
    Check a submitted verdict. Returns the problems to send back to Claude, or '' when the review
    is finished (its status is then set). Number problems still there after the fix chance block
    the correction: you see it and why, but there is nothing to accept.
    """
    try:
        result = ReviewResult.model_validate(raw)
        problem = shape_problem(result, review.before)
    except ValidationError as e:
        result, problem = None, format_problems(e)
    if problem:
        if fixes_left["format"] > 0:
            fixes_left["format"] -= 1
            return f"The review did not fit the required format: {problem} Fix it and call {SUBMIT} again."
        review.status, review.message = "stopped", "Claude's reply could not be used. The finding is unchanged."
        return ""

    if result.verdict != "wrong":   # nothing to correct, so nothing may be changed by the back door
        result = result.model_copy(update={"corrected_finding": None, "corrected_answer": "", "corrected_caveats": [],
                                           "other_numbers": []})
    results = {**run.results_by_id, **{c.call_id: c.result for c in review.tool_calls}}
    in_words = explanation_issues(result, review.before, review.question, results)
    in_fix = new_issues(run, review.finding, result, results) if result.verdict == "wrong" else []
    style = [ProvenanceIssue(finding=0, value="", evidence="", problem=f"Writing: {p}", severity="warning")
             for p in style_problems(result.explanation)]
    if result.verdict == "wrong":
        style += [i for i in writing_issues(apply_correction(run.result, review.finding, result))
                  if i.finding == review.finding or (i.finding == 0 and result.corrected_answer)]

    numbers = in_words + in_fix
    if (numbers and fixes_left["numbers"] > 0) or (style and fixes_left["writing"] > 0):
        content = ""
        if numbers:
            fixes_left["numbers"] -= 1
            content += number_feedback(numbers).replace("other_numbers.", "other_numbers, and numbers in the "
                                                        "explanation go in numbers.")
        if style:
            fixes_left["writing"] -= 1
            content += writing_feedback(style)
        return content + f"Then call {SUBMIT} again."

    review.result, review.issues = result, numbers + style
    if result.verdict != "wrong":
        review.status = "answered"
    else:
        review.after = result.corrected_finding
        review.status = "blocked" if in_fix else "proposed"
        if in_fix:
            review.message = ("Claude proposed a correction, but code could not trace every number in it, so it can't be "
                              "accepted. The finding is unchanged.")
    return ""
