"""
Tests for the provenance check (core/provenance.py) and for trimming tool
results before Claude reads them (tools/registry.result_for_ai).
"""

import json

from core.provenance import check_findings, close_enough, text_numbers, trace, trace_all
from schemas.analysis import AnalysisResult, NumberRef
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


# --- Calculated numbers, and how each number was obtained --------------------------------------

# A breakdown in the shape breakdown_by returns: Self-serve went from 193 to 107 paid invoices.
BREAKDOWN = {"t5": ToolResult(
    tool="breakdown_by", args={}, summary={"total_a": 441, "total_b": 260, "total_change": -181, "gross_loss": 181},
    columns=["segment", "value_a", "value_b", "change", "share_of_losses_pct"],
    rows=[{"segment": "Self-serve", "value_a": 193, "value_b": 107, "change": -86, "share_of_losses_pct": 47.51},
          {"segment": "Sales", "value_a": 90, "value_b": 55, "change": -35, "share_of_losses_pct": 19.34}])}


def ref(value, label="a number", evidence="t5", **calculation) -> NumberRef:
    return NumberRef(value=value, label=label, evidence=evidence, calculation=calculation or None)


def calc(operation, *inputs) -> dict:
    return {"operation": operation, "inputs": [{"value": v, "evidence": e} for v, e in inputs]}


def test_the_arithmetic_behind_a_tool_number_is_shown():
    assert trace(ref(-86, "Self-serve change"), BREAKDOWN).how == "107 - 193 = -86"
    assert trace(ref(47.51, "Self-serve share of losses (%)"), BREAKDOWN).how == "86 / 181 x 100 = 47.51"
    assert trace(ref(193, "Self-serve invoices, October"), BREAKDOWN).how == "read from t5"


def test_a_count_must_match_exactly_or_be_a_true_rounding():
    assert not close_enough(443, 441) and close_enough(440, 441) and close_enough(5_020_000, 5_018_877)
    assert not trace(ref(186), BREAKDOWN).ok          # 193 is in the result, 186 is not


def test_a_calculation_is_repeated_by_code():
    good = ref(284, **calc("sum", (193, "t5"), (91, "t5")))
    assert "91, which does not appear" in trace(good, BREAKDOWN).problem      # every input must be real
    right = trace(ref(43.8, **calc("share", (193, "t5"), (441, "t5"))), BREAKDOWN)
    assert right.ok and right.how == "193 / 441 x 100 = 43.76"
    wrong = trace(ref(50, **calc("share", (193, "t5"), (441, "t5"))), BREAKDOWN)
    assert not wrong.ok and "193 / 441 x 100 = 43.76" in wrong.problem
    assert not trace(ref(1, **calc("share", (193, "t9"), (441, "t5"))), BREAKDOWN).ok
    assert "exactly two" in trace(ref(1, **calc("difference", (193, "t5"), (107, "t5"), (90, "t5"))), BREAKDOWN).problem


def test_a_calculation_can_use_an_earlier_calculated_number():
    both = ref(283, "Self-serve and Sales, October", **calc("sum", (193, "t5"), (90, "t5")))
    share = ref(64, "their share", **calc("share", (283, "calculated"), (441, "t5")))
    assert [t.ok for t in trace_all([both, share], BREAKDOWN)] == [True, True]
    assert [t.ok for t in trace_all([share, both], BREAKDOWN)] == [False, True]   # only numbers listed before it


def test_the_answer_and_the_data_notes_are_checked_too():
    r = result_with("Revenue rose 50%.", [{"value": 50, "label": "%", "evidence": "t1"}])
    r.answer, r.caveats = "Revenue rose 50%, or 500.", ["Pune lost 200.", "Data for 999 orders is missing."]
    issues = check_findings(r, RESULTS)
    assert [(i.finding, i.value) for i in issues] == [(0, "500"), (0, "200"), (0, "999")]
    assert "the answer" in issues[0].problem and "It may be in the result of t1" in issues[0].problem
    r.other_numbers = [NumberRef(value=500, label="change", evidence="t1"), NumberRef(value=-200, label="Pune", evidence="t2")]
    assert [i.value for i in check_findings(r, RESULTS)] == ["999"]


def test_a_comma_after_a_number_and_days_of_the_month_are_not_part_of_it():
    assert [w for w, *_ in text_numbers("Of the 441, 181, and 1,234,567 lost")] == ["441", "181", "1,234,567"]
    assert text_numbers("since 24 November, on 1 Nov 2026 and November 5, 2026") == []
    assert [w for w, *_ in text_numbers("from 12 markets, 73 November stoppers")] == ["12", "73"]
