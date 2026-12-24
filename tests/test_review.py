"""
Tests for "Question this" (agents/review_agent.py and the two decisions in
orchestrator.py), with a scripted fake Claude on the tiny shop from conftest.py:
revenue October 1,000 -> November 1,500; Delhi +700, Pune -200.

They check what must hold whatever Claude says: nothing changes before you accept,
a correction with an untraced number can't be accepted, and an accepted one updates
everything that was built on the old version.
"""

import json

import duckdb
import pytest

import config
from agents.analytics_agent import continue_analysis, run_analysis
from agents.review_agent import SUBMIT, question_finding, review_tools
from core.logger import RunLogger
from dashboard.charts import default_spec
from orchestrator import RunState, accept_correction, reject_correction, switch_to, start_follow_up
from schemas.report import ReportDraft
from tests.fakes import FakeLLM, tool
from tests.test_agent import BY_CITY, COMPARE, GOOD, PLAN, findings

MODEL = "claude-haiku-5-5"
# Finding 1 is right about the numbers but blames the wrong city for the fall.
WRONG = findings([{"value": 200, "label": "Pune change", "evidence": "t2"}], headline="Delhi lost 200.")
PUNE = {"headline": "Pune lost 200.", "detail": "", "confidence": "established",
        "numbers": [{"value": -200, "label": "Pune revenue change", "evidence": "t2"}]}


def fix(finding=PUNE, **more) -> dict:
    return {"verdict": "wrong", "explanation": "The fall of 200 is in Pune, not Delhi.",
            "numbers": [{"value": 200, "label": "Pune change", "evidence": "t2"}], "corrected_finding": finding, **more}


@pytest.fixture
def state(tiny_db, tiny_context, tmp_path):
    llm = FakeLLM(turns=[[tool("compare_periods", COMPARE), tool("breakdown_by", BY_CITY)],
                         [tool("submit_findings", WRONG)]])
    run = run_analysis("Why?", PLAN, tiny_context, llm, MODEL, tiny_db)
    assert run.provenance == []
    return RunState(logger=RunLogger(runs_dir=tmp_path / "runs"), db_path=tiny_db, context=tiny_context, analysis=run,
                    question="Why?", plan=PLAN, plan_approved=True,
                    charts={1: default_spec(1, "t2", run.results_by_id["t2"]).model_copy(update={"title": "Delhi fell"})})


def ask(state, *turns, question="Is it really Delhi?", **llm):
    fake = FakeLLM(turns=list(turns), **llm)
    return question_finding(state.analysis, 1, question, state.context, fake, MODEL, state.db_path, state.logger), fake


def events(state) -> list[dict]:
    return [json.loads(line) for line in state.logger.path.read_text().splitlines()]


def test_claude_sees_the_finding_its_fresh_sources_and_the_sql(state):
    review, llm = ask(state, [tool(SUBMIT, {"verdict": "correct", "explanation": "The fall is 200."})])
    case = llm.chat_requests[0]["messages"][0]["content"]
    assert "Delhi lost 200." in case and "Is it really Delhi?" in case
    assert "SQL: WITH base" in case and '"id": "t2"' in case and "100 - 300 = -200" in case
    assert '"id": "t1"' not in case                                  # only the sources this finding cites
    assert review.reran == ["t2"] and review.status == "answered" and review.after is None
    assert [t["name"] for t in review_tools()][-1] == SUBMIT and "submit_findings" not in str(review_tools()[-1])


def test_a_correct_finding_cannot_be_changed_by_the_back_door(state):
    before = state.analysis.result.model_dump()
    review, _ = ask(state, [tool(SUBMIT, {**fix(), "verdict": "correct", "corrected_answer": "Something else."})])
    assert review.status == "answered" and review.after is None and review.result.corrected_answer == ""
    with pytest.raises(ValueError):
        accept_correction(state, review)
    assert state.analysis.result.model_dump() == before


def test_accepting_updates_the_finding_chart_and_report(state):
    state.report_draft = ReportDraft(title="Delhi fell", executive_summary="x", recommendations=[])
    review, _ = ask(state, [tool("top_n", {"metric": "revenue", "dimension": "city", "period": "2026-11", "n": 2})],
                    [tool(SUBMIT, fix(corrected_answer="Pune fell while Delhi grew."))])
    assert review.status == "proposed" and review.tool_calls[0].call_id == "q1t1"
    assert state.analysis.result.findings[0].headline == "Delhi lost 200."      # nothing changed yet

    cap = state.analysis.cap
    assert accept_correction(state, review) is True                            # True: a draft has to be written again
    run = state.analysis
    assert run.result.findings[0].headline == "Pune lost 200." and run.result.answer == "Pune fell while Delhi grew."
    assert "q1t1" in run.results_by_id and run.cap == cap + 1                  # the check doesn't use up the cap
    assert run.provenance == [] and "Every number was traced" in run.message
    assert state.charts[1].title != "Delhi fell"                               # the old title said the old thing
    assert state.report_draft is None and state.report_path is None
    logged = next(e for e in events(state) if e["event"] == "correction_accepted")
    assert logged["before"]["headline"] == "Delhi lost 200." and logged["after"]["headline"] == "Pune lost 200."
    with pytest.raises(ValueError):
        accept_correction(state, review)                                       # only once


def test_rejecting_changes_nothing(state):
    before = state.analysis.result.model_dump()
    review, _ = ask(state, [tool(SUBMIT, fix())])
    reject_correction(state, review)
    assert review.status == "rejected" and state.analysis.result.model_dump() == before
    assert events(state)[-1]["event"] == "correction_rejected"


def test_a_correction_with_an_untraced_number_is_sent_back_then_blocked(state):
    invented = {**PUNE, "headline": "Pune lost 250.",
                "numbers": [{"value": -250, "label": "Pune revenue change", "evidence": "t2"}]}
    review, llm = ask(state, [tool(SUBMIT, fix(invented))], [tool(SUBMIT, fix(invented))])
    assert "does not appear in the result of t2" in llm.chat_requests[1]["messages"][-1]["content"][0]["content"]
    assert review.status == "blocked" and "can't be accepted" in review.message
    with pytest.raises(ValueError):
        accept_correction(state, review)


def test_the_answer_may_not_keep_a_number_the_correction_removed(state):
    state.analysis.result.answer = "Delhi lost 200."
    no_number = {**PUNE, "headline": "Pune fell.", "numbers": []}
    review, llm = ask(state, [tool(SUBMIT, fix(no_number))], [tool(SUBMIT, fix(no_number, corrected_answer="Pune fell."))])
    assert "'200' is written in the answer" in llm.chat_requests[1]["messages"][-1]["content"][0]["content"]
    assert review.status == "proposed"


def test_wrong_needs_a_real_correction(state):
    same = state.analysis.result.findings[0].model_dump()
    review, llm = ask(state, [tool(SUBMIT, fix(None))], [tool(SUBMIT, fix(same))])
    assert "corrected_finding is empty" in llm.chat_requests[1]["messages"][-1]["content"][0]["content"]
    assert review.status == "stopped" and state.analysis.result.findings[0].headline == "Delhi lost 200."


def test_a_number_quoted_from_your_question_is_not_a_claim(state):
    review, _ = ask(state, [tool(SUBMIT, {"verdict": "correct", "explanation": "186 is not in the source; 200 is.",
                                          "numbers": [{"value": 200, "label": "change", "evidence": "t2"}]})],
                    question="I saw 186, not 200")
    assert review.status == "answered" and review.issues == []


def test_queries_are_capped(state):
    turns = [[tool("compare_periods", COMPARE)] for _ in range(config.REVIEW_MAX_QUERIES + 1)]
    review, llm = ask(state, *turns, [tool(SUBMIT, {"verdict": "cannot_tell", "explanation": "The data has no reason."})])
    assert len(review.tool_calls) == config.REVIEW_MAX_QUERIES and review.status == "answered"
    assert "No more queries" in llm.chat_requests[-1]["messages"][-1]["content"][0]["content"]


def test_changed_data_stops_before_claude_is_asked(state):
    with duckdb.connect(str(state.db_path)) as con:
        con.execute("UPDATE orders SET amount = 150 WHERE order_id = 'O6'")
    review, llm = ask(state)
    assert review.status == "stopped" and "have changed since" in review.message and llm.calls == 0


def test_the_budget_cap_stops_a_check_politely(state):
    review, _ = ask(state, [tool("compare_periods", COMPARE)], cost_per_call=1.0)
    assert review.status == "stopped" and "budget" in review.message and review.cost_usd == 1.0


def test_an_accepted_correction_survives_switching_and_continuing(state):
    review, _ = ask(state, [tool("compare_periods", COMPARE)], [tool(SUBMIT, fix())])
    accept_correction(state, review)
    start_follow_up(state, "What about Books?")                    # the corrected analysis is saved...
    switch_to(state, 1)                                            # ...and comes back corrected
    assert state.analysis.result.findings[0].headline == "Pune lost 200." and state.analysis.reviews == [review]

    llm = FakeLLM(turns=[[tool("compare_periods", COMPARE)], [tool("submit_findings", findings(GOOD))]])
    run = continue_analysis(state.analysis, 2, state.context, llm, state.db_path)
    told = llm.chat_requests[0]["messages"][-1]["content"][-1]["text"]
    assert "accepted these corrected versions" in told and "Pune lost 200." in told
    ids = [c.call_id for c in run.tool_calls]
    assert ids == ["t1", "t2", "q1t1", "t4"] and len(set(ids)) == len(ids)


def test_a_second_open_proposal_is_overtaken(state):
    first, _ = ask(state, [tool(SUBMIT, fix())])
    second, _ = ask(state, [tool(SUBMIT, fix({**PUNE, "headline": "Only Pune lost 200."}))])
    accept_correction(state, first)
    assert second.status == "superseded"
    with pytest.raises(ValueError):
        accept_correction(state, second)
