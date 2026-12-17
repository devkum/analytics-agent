"""
Tests for the provenance check (core/provenance.py) and for trimming tool
results before Claude reads them (tools/registry.result_for_ai).
"""

import json

from core.provenance import check_findings, text_numbers
from schemas.analysis import AnalysisResult
from tools.base import ToolResult
from tools.registry import result_for_ai

# Two tool results, numbers chosen by hand.
RESULTS = {
    "t1": ToolResult(tool="compare_periods", args={}, summary={"value_a": 1000.0, "value_b": 1500.0,
                                                               "change": 500.0, "change_pct": 50.0}),
    "t2": ToolResult(tool="breakdown_by", args={}, columns=["segment", "change"],
                     rows=[{"segment": "Delhi", "change": 700.0}, {"segment": "Pune", "change": -200.0}]),
    "t3": ToolResult(tool="run_sql", args={}, error="Query rejected by the SQL guard"),
}


def result_with(headline: str, numbers: list[dict]) -> AnalysisResult:
    return AnalysisResult.model_validate({
        "answer": "Revenue rose.", "caveats": [], "not_established": [], "next_questions": [],
        "findings": [{"headline": headline, "detail": "", "numbers": numbers, "confidence": "established"}],
    })


def test_traced_numbers_pass():
    r = result_with("Revenue rose 50% to 1,500.", [
        {"value": 50.0, "label": "change %", "evidence": "t1"},
        {"value": 1500, "label": "November revenue", "evidence": "t1"},
    ])
    assert check_findings(r, RESULTS) == []


def test_rounding_and_sign_are_allowed():
    # -200 written as "fell by 200", and 1,500 written as 1.5K.
    r = result_with("Pune fell by 200 while the total reached 1.5K.", [
        {"value": 200, "label": "Pune change", "evidence": "t2"},
        {"value": 1500, "label": "total", "evidence": "t1"},
    ])
    assert check_findings(r, RESULTS) == []


def test_invented_number_is_an_error():
    r = result_with("Revenue rose to 1,600.", [{"value": 1600, "label": "Nov revenue", "evidence": "t1"}])
    issues = check_findings(r, RESULTS)
    assert len(issues) == 1 and issues[0].severity == "error"
    assert "does not appear" in issues[0].problem


def test_wrong_or_failed_evidence_is_an_error():
    r = result_with("x", [{"value": 1500, "label": "a", "evidence": "t9"},
                          {"value": 1500, "label": "b", "evidence": "t3"}])
    problems = [i.problem for i in check_findings(r, RESULTS)]
    assert "no tool call 't9'" in problems[0]
    assert "failed" in problems[1]


def test_unlisted_number_in_text_is_a_warning():
    r = result_with("Revenue rose 50%, driven by 12 new stores.", [{"value": 50, "label": "%", "evidence": "t1"}])
    issues = check_findings(r, RESULTS)
    assert [(i.value, i.severity) for i in issues] == [("12", "warning")]


def test_dates_and_years_are_not_measurements():
    assert text_numbers("Between 2026-10 and 2026-11 (in 2026)") == []
    written, value, _ = text_numbers("revenue of 97.4M")[0]
    assert written == "97.4M" and value == 97_400_000


def test_result_for_ai_trims_rows_and_drops_sql():
    rows = [{"segment": f"city_{i}", "change": float(i)} for i in range(50)]
    full = ToolResult(tool="breakdown_by", args={}, columns=["segment", "change"], rows=rows,
                      row_count=50, sql=["SELECT ... a long query ..."])
    text = result_for_ai("t4", full, max_rows=20)
    data = json.loads(text)
    assert data["id"] == "t4" and len(data["rows"]) == 20
    assert "first 20 of 50 rows" in data["note"]
    assert "sql" not in data
    # A tight character limit halves the rows until it fits.
    small = json.loads(result_for_ai("t4", full, max_rows=20, max_chars=600))
    assert len(small["rows"]) < 20 and len(json.dumps(small)) <= 700
