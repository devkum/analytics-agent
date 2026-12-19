"""
Tests for the Day 6 house style check (core/writing.py) and how the agent and the
report use it. The tiny database numbers are in tests/conftest.py.
"""

from agents.analytics_agent import SUBMIT, run_analysis
from core.writing import style_problems
from tests.fakes import FakeLLM, tool
from tests.test_agent import COMPARE, GOOD, PLAN, findings


def test_first_person_and_share_of_change_are_caught():
    assert style_problems("Pune's drop explains the decline.") == []
    problems = style_problems("I could not run the split, so I took the numbers from separate comparisons.")
    assert len(problems) == 1 and "first person" in problems[0]
    assert "share_of_losses" in style_problems("Pune's change is 149% of the net change.")[0]
    assert "share_of_losses" in style_problems("Pune was {n4} of the total change.")[0]
    assert "jargon" in style_problems("Pune took 9.9 pts off.")[0]
    assert "double negative" in style_problems("Revenue fell -6.4% in November.")[0]
    assert style_problems("Of the revenue lost, 95% came from Pune; growth elsewhere made back 38%.") == []
    assert "Filler" in style_problems("It is worth noting that revenue fell.")[0]
    assert style_problems("Status and US revenue grew.") == []
    assert "capitals (MRR)" in style_problems("Mrr fell in November.")[0]     # no false alarms on 'status' or 'US'


def test_agent_gets_one_chance_to_fix_its_writing(tiny_db, tiny_context):
    llm = FakeLLM(turns=[
        [tool("compare_periods", COMPARE)],
        [tool(SUBMIT, findings(GOOD[:1], headline="I found that revenue rose 50%."))],
        [tool(SUBMIT, findings(GOOD[:1], headline="Revenue rose 50%."))],
    ])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    feedback = llm.chat_requests[2]["messages"][-1]["content"][0]
    assert feedback["is_error"] and "house style" in feedback["content"] and "first person" in feedback["content"]
    assert run.stopped == "submitted" and run.provenance == []


def test_writing_problems_left_are_shown_as_warnings(tiny_db, tiny_context):
    bad = findings(GOOD[:1], headline="I found that revenue rose 50%.")
    llm = FakeLLM(turns=[[tool("compare_periods", COMPARE)], [tool(SUBMIT, bad)], [tool(SUBMIT, bad)]])
    run = run_analysis("Why?", PLAN, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    assert run.stopped == "submitted"
    assert [i.severity for i in run.provenance] == ["warning"] and run.provenance[0].problem.startswith("Writing:")


def test_question_type_reaches_the_agent(tiny_db, tiny_context):
    plan = PLAN.model_copy(update={"question_type": "comparison"})
    llm = FakeLLM(turns=[[tool(SUBMIT, findings([], headline="Delhi leads."))]])
    run_analysis("Which city leads?", plan, tiny_context, llm, "claude-haiku-5-5", tiny_db)
    assert "Question type: comparison" in llm.chat_requests[0]["messages"][0]["content"]
