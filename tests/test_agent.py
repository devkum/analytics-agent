"""
Tests for the analytics agent loop (agents/analytics_agent.py), with a
scripted fake Claude on the tiny database (numbers in tests/conftest.py):
revenue October 1,000 -> November 1,500 (+500, +50%); Delhi +700, Pune -200.

They check the loop's plumbing and its limits, not Claude's judgement:
tools run and get ids, results are trimmed, wrong numbers are sent back once,
and the step cap and budget cap stop the run.
"""

import json

import pytest

import config
from agents.analytics_agent import SUBMIT, propose_plan, run_analysis, tool_definitions
from schemas.analysis import AnalysisPlan
from tests.fakes import FakeLLM, text, tool

PLAN = AnalysisPlan.model_validate({
    "question": "How did revenue change from 2026-10 to 2026-11, and which cities drove it?",
    "steps": [{"step": "Size the change", "tool": "compare_periods"},
              {"step": "Split it by city", "tool": "breakdown_by"}],
})
COMPARE = {"metric": "revenue", "period_a": "2026-10", "period_b": "2026-11"}
BY_CITY = {**COMPARE, "dimension": "city"}


def findings(numbers: list[dict], headline: str = "Revenue rose 50%.", detail: str = "") -> dict:
    return {"answer": "Revenue rose because Delhi grew.", "caveats": ["Tiny sample."],
            "not_established": ["Why Delhi grew: the data has no marketing information."], "next_questions": [],
            "findings": [{"headline": headline, "detail": detail,
                          "numbers": numbers, "confidence": "established"}]}


GOOD = [{"value": 50, "label": "revenue change %", "evidence": "t1"},
        {"value": 700, "label": "Delhi change", "evidence": "t2"},
        {"value": -200, "label": "Pune change", "evidence": "t2"}]


def test_plan_is_one_call_with_context_and_tools(tiny_db, tiny_context):
    llm = FakeLLM(answers=[PLAN.model_dump()])
    plan = propose_plan("Why did revenue change in November?", tiny_context, llm, "claude-haiku-5-5", tiny_db)
    assert plan == PLAN
    prompt = llm.prompts[0]
    assert "revenue" in prompt and "breakdown_by" in prompt
    assert "orders.order_date: 2026-10-01 to 2026-11-05" in prompt  # code tells Claude the date range


def test_happy_path_runs_tools_and_traces_every_number(tiny_db, tiny_context):
    llm = FakeLLM(turns=[
        [text("First, size the change."), tool("compare_periods", COMPARE)],
        [tool("breakdown_by", BY_CITY)],
        [tool(SUBMIT, findings(GOOD, detail="Delhi added 700 while Pune lost 200."))],
    ])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)

    assert run.stopped == "submitted" and run.provenance == []
    assert [c.call_id for c in run.tool_calls] == ["t1", "t2"]
    assert run.tool_calls[0].result.summary["change"] == 500.0
    assert run.tool_calls[0].reason == "First, size the change."
    assert run.result.findings[0].confidence == "established"

    # Claude got each result back as trimmed JSON with its id, and no SQL.
    sent_back = llm.chat_requests[1]["messages"][-1]["content"][0]
    data = json.loads(sent_back["content"])
    assert data["id"] == "t1" and "sql" not in data


def test_every_turn_sends_the_same_start_so_caching_works(tiny_db, tiny_context):
    llm = FakeLLM(turns=[[tool("compare_periods", COMPARE)], [tool(SUBMIT, findings(GOOD[:1]))]])
    run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    first, second = llm.chat_requests
    assert first["system"] == second["system"] and first["tools"] == second["tools"]
    assert second["messages"][0] == first["messages"][0]   # the conversation only grows at the end
    assert [t["name"] for t in tool_definitions()][-1] == SUBMIT


def test_untraced_number_is_sent_back_once_for_a_fix(tiny_db, tiny_context):
    wrong = [{"value": 1600, "label": "November revenue", "evidence": "t1"}]
    llm = FakeLLM(turns=[
        [tool("compare_periods", COMPARE)],
        [tool(SUBMIT, findings(wrong, headline="Revenue reached 1,600."))],
        [tool(SUBMIT, findings([{"value": 1500, "label": "November revenue", "evidence": "t1"}],
                               headline="Revenue reached 1,500."))],
    ])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)

    feedback = llm.chat_requests[2]["messages"][-1]["content"][0]
    assert feedback["is_error"] and "1600" in feedback["content"]
    assert run.stopped == "submitted" and run.provenance == []


def test_problems_left_after_the_fix_round_are_flagged_not_hidden(tiny_db, tiny_context):
    wrong = [{"value": 1600, "label": "November revenue", "evidence": "t1"}]
    llm = FakeLLM(turns=[
        [tool("compare_periods", COMPARE)],
        [tool(SUBMIT, findings(wrong, headline="Revenue reached 1,600."))],
        [tool(SUBMIT, findings(wrong, headline="Revenue reached 1,600."))],
    ])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    assert run.stopped == "submitted"
    assert any(i.severity == "error" and i.value == 1600 for i in run.provenance)
    assert "could not be traced" in run.message


def test_tool_error_goes_back_to_claude_who_corrects_it(tiny_db, tiny_context):
    llm = FakeLLM(turns=[
        [tool("compare_periods", {**COMPARE, "metric": "sales"})],   # no such metric
        [tool("compare_periods", COMPARE)],
        [tool(SUBMIT, findings([{"value": 50, "label": "change %", "evidence": "t2"}]))],
    ])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    first_reply = llm.chat_requests[1]["messages"][-1]["content"][0]
    assert first_reply["is_error"] and "Unknown metric 'sales'" in first_reply["content"]
    assert run.stopped == "submitted"


def test_step_cap_warns_then_stops(tiny_db, tiny_context, monkeypatch):
    monkeypatch.setattr(config, "MAX_TOOL_CALLS", 3)
    llm = FakeLLM(turns=[[tool("compare_periods", COMPARE)] for _ in range(6)])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)

    assert len(run.tool_calls) == 3
    assert run.stopped == "step_cap" and run.result is None
    reminders = [b["text"] for r in llm.chat_requests for m in r["messages"] if m["role"] == "user"
                 and isinstance(m["content"], list) for b in m["content"] if b.get("type") == "text"]
    assert any("tool call(s) left" in r for r in reminders)
    assert any("used all 3 tool calls" in r for r in reminders)


def test_budget_cap_warns_at_80_percent_then_stops(tiny_db, tiny_context):
    # Each fake call costs $0.30 of a $1.00 budget: calls 1-4 happen ($1.20), the 5th is refused.
    llm = FakeLLM(turns=[[tool("compare_periods", COMPARE)] for _ in range(6)], cost_per_call=0.30)
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)

    assert run.stopped == "budget" and "budget" in run.message
    assert run.cost_usd == pytest.approx(1.20)
    last_user = llm.chat_requests[-1]["messages"][-1]["content"]
    assert any("budget is nearly used" in b.get("text", "") for b in last_user)


def test_reminds_once_if_claude_stops_without_submitting(tiny_db, tiny_context):
    llm = FakeLLM(turns=[[text("I think Delhi did it.")], [text("Still thinking.")]])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    assert run.stopped == "no_submit"
    assert "submit_findings" in llm.chat_requests[1]["messages"][-1]["content"]


def test_analyst_instructions_reach_claude_and_steps_may_leave_the_tool_open(tiny_db, tiny_context):
    data = PLAN.model_dump()
    data["analyst_notes"] = "Check whether Pune's drop is linked to the delivery partner."
    data["steps"].append({"step": "Look at new vs returning customers", "tool": ""})
    plan = AnalysisPlan.model_validate(data)
    llm = FakeLLM(turns=[[tool(SUBMIT, findings([], headline="Revenue rose."))]])
    run_analysis("Why?", plan, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    first = llm.chat_requests[0]["messages"][0]["content"]
    assert "Check whether Pune's drop is linked to the delivery partner." in first
    assert "take priority" in first
    assert "3. Look at new vs returning customers (tool: your choice)" in first


def test_claude_cannot_fill_the_analyst_box(tiny_db, tiny_context):
    llm = FakeLLM(answers=[{**PLAN.model_dump(), "analyst_notes": "I, Claude, wrote this."}])
    plan = propose_plan("Why?", tiny_context, llm, "claude-haiku-5-5", tiny_db)
    assert plan.analyst_notes == ""


def test_step_cap_scales_with_the_plan():
    """About 2 calls per plan step and per analyst instruction, plus 3 spare, within 6..30."""
    from agents.analytics_agent import step_cap
    assert step_cap(PLAN) == 7                                            # 2 steps -> 2x2+3
    notes = "\n".join(f"- instruction {i}" for i in range(3))
    assert step_cap(PLAN.model_copy(update={"analyst_notes": notes})) == 13   # 5 items -> 2x5+3
    big = PLAN.model_copy(update={"steps": PLAN.steps * 20})
    assert step_cap(big) == config.MAX_TOOL_CALLS                         # the hard ceiling


def test_continue_resumes_the_same_conversation(tiny_db, tiny_context, monkeypatch):
    """The cap is hit with a step unanswered; Continue adds calls and keeps t1."""
    from agents.analytics_agent import continue_analysis, estimate_continue_cost
    monkeypatch.setattr(config, "MIN_TOOL_CALLS", 1)
    monkeypatch.setattr(config, "TOOL_CALLS_PER_ITEM", 0)
    monkeypatch.setattr(config, "TOOL_CALLS_SPARE", 1)                    # cap = 1 tool call
    first = findings([{"value": 50, "label": "revenue change %", "evidence": "t1"}])
    first["unanswered"] = ["Split it by city"]
    llm = FakeLLM(turns=[
        [tool("compare_periods", COMPARE)],
        [tool(SUBMIT, first)],
        [tool("breakdown_by", BY_CITY)],                                  # after Continue
        [tool(SUBMIT, findings(GOOD))],
    ], cost_per_call=0.01)
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    assert run.cap == 1 and run.unanswered == ["Split it by city"] and run.can_continue
    assert estimate_continue_cost(run, 6) == pytest.approx(0.02 * 7)      # $0.02 so far for 1 call

    continue_analysis(run, 6, tiny_context, llm, tiny_db)
    assert run.cap == 7 and run.stopped == "submitted" and not run.unanswered
    assert [c.call_id for c in run.tool_calls] == ["t1", "t2"]            # numbering carries on
    resumed = llm.chat_requests[2]["messages"][-1]["content"]
    assert resumed[0]["type"] == "tool_result" and resumed[0]["content"] == "Findings received."
    assert "Split it by city" in resumed[-1]["text"]
    assert run.provenance == [] and len(run.result.findings[0].numbers) == 3


def test_each_kind_of_problem_gets_its_own_fix_chance(tiny_db, tiny_context):
    """A formatting slip must not use up the chance to fix a number (this happened in a real run)."""
    broken = {k: v for k, v in findings(GOOD).items() if k != "next_questions"}
    unlisted = findings(GOOD, detail="Delhi reached 1,400.")
    fixed = findings(GOOD + [{"value": 1400, "label": "Delhi, November", "evidence": "t2"}], detail="Delhi reached 1,400.")
    llm = FakeLLM(turns=[
        [tool("compare_periods", COMPARE), tool("breakdown_by", BY_CITY)],
        [tool(SUBMIT, broken)], [tool(SUBMIT, unlisted)], [tool(SUBMIT, fixed)],
    ])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    feedback = llm.chat_requests[3]["messages"][-1]["content"][0]["content"]
    assert "'1,400' is written in the finding" in feedback and "It may be in the result of t2" in feedback
    assert run.stopped == "submitted" and run.provenance == []


def test_findings_are_kept_if_the_budget_ends_during_a_fix(tiny_db, tiny_context):
    wrong = [{"value": 1600, "label": "November revenue", "evidence": "t1"}]
    llm = FakeLLM(turns=[[tool("compare_periods", COMPARE)],
                         [tool(SUBMIT, findings(wrong, headline="Revenue reached 1,600."))]], cost_per_call=0.5)
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    assert run.stopped == "budget" and run.result is not None
    assert run.provenance[0].value == 1600 and "last findings Claude handed in" in run.message


def test_the_log_keeps_every_result_with_its_id(tiny_db, tiny_context, tmp_path):
    from core.logger import RunLogger
    logger = RunLogger(runs_dir=tmp_path)
    llm = FakeLLM(turns=[[tool("breakdown_by", BY_CITY)], [tool(SUBMIT, findings([], headline="Revenue rose."))]])
    run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db, logger)
    call = next(e for e in map(json.loads, logger.path.read_text().splitlines()) if e["event"] == "tool_call")
    assert call["call_id"] == "t1" and {r["segment"]: r["change"] for r in call["rows"]} == {"Delhi": 700, "Pune": -200}
