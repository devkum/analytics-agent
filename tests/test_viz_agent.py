"""
Tests for the viz agent (Day 4): Claude's chart picks are used when they pass
code's checks, replaced by code's default when they don't. Uses FakeLLM, so free.
"""

from agents.viz_agent import candidate_specs, cited_ids, propose_charts
from schemas.analysis import AnalysisResult
from tests.fakes import FakeLLM
from tools.registry import run_tool

OCT_NOV = {"period_a": "2026-10", "period_b": "2026-11"}


def setup(tiny_db, tiny_context):
    results = {
        "t1": run_tool("compare_periods", {"metric": "revenue", **OCT_NOV}, tiny_context, tiny_db),
        "t2": run_tool("breakdown_by", {"metric": "revenue", "dimension": "city", **OCT_NOV}, tiny_context, tiny_db),
    }
    finding = lambda headline, refs, confidence="established": {
        "headline": headline, "detail": "", "confidence": confidence,
        "numbers": [{"value": v, "label": "x", "evidence": e} for v, e in refs]}
    result = AnalysisResult.model_validate({
        "answer": "Revenue rose.", "caveats": [], "not_established": [], "next_questions": [],
        "findings": [
            finding("Revenue rose by 500.", [(500, "t1")]),
            finding("Delhi drove the rise; Pune fell.", [(700, "t2"), (-200, "t2"), (500, "t1")]),
            finding("We can't tell why.", [], "not_established"),
        ],
    })
    return result, results


def test_good_picks_are_used_and_bad_ones_replaced(tiny_db, tiny_context):
    result, results = setup(tiny_db, tiny_context)
    llm = FakeLLM([{"charts": [
        # finding 1: a column that doesn't exist -> code's default chart for t1 instead
        {"finding": 1, "chart_type": "bar", "source": "t1", "x": "period", "y": ["revenue"], "title": "Bad"},
        # finding 2: a good pick (each city's change), kept as is
        {"finding": 2, "chart_type": "bar", "source": "t2", "x": "segment", "y": ["change"],
         "title": "Delhi grew, Pune shrank"},
        # finding 9 doesn't exist -> ignored
        {"finding": 9, "chart_type": "bar", "source": "t2", "x": "segment", "y": ["change"], "title": "?"},
    ]}])
    charts = propose_charts(result, results, llm)
    assert set(charts) == {1, 2}                  # finding 3 was skipped by Claude: no chart
    assert charts[1].y == ["value"] and charts[1].title != "Bad"
    assert charts[2].title == "Delhi grew, Pune shrank"
    assert llm.stages == ["charts"]
    # Claude saw the columns of the results each finding cites
    assert "columns ['segment', 'value_a', 'value_b'" in llm.prompts[0]


def test_a_chart_must_use_a_result_the_finding_cites(tiny_db, tiny_context):
    result, results = setup(tiny_db, tiny_context)
    llm = FakeLLM([{"charts": [
        {"finding": 1, "chart_type": "bar", "source": "t2", "x": "segment", "y": ["change"], "title": "Off topic"},
    ]}])
    charts = propose_charts(result, results, llm)
    assert charts[1].source == "t1"               # finding 1 only cites t1


def test_candidates_for_checkpoint_4(tiny_db, tiny_context):
    result, results = setup(tiny_db, tiny_context)
    assert cited_ids(result, 2) == ["t2", "t1"]
    assert [s.source for s in candidate_specs(result, 2, results)] == ["t2", "t1"]
    assert candidate_specs(result, 3, results) == []
