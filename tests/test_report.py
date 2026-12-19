"""
Tests for the report (Day 4): placeholders are filled by code, typed digits and
unknown placeholders are caught, and the HTML report holds what was approved.
Uses FakeLLM and the demo data, so it is free.
"""

import json

import pytest

import config
import orchestrator
from agents.report_agent import ReportNumber, check_draft, check_text, fill, number_catalogue
from dashboard.charts import default_spec
from data.generate_ecommerce import generate
from schemas.analysis import AnalysisResult, ProvenanceIssue
from schemas.report import ReportDraft
from tests.fakes import FakeLLM, text, tool
from tests.test_pipeline import CLEANING, ECOMMERCE_CONTEXT

NUMBERS = [ReportNumber("n1", 97412345.0, "revenue, 2026-10", "97.4M", "KPI card"),
           ReportNumber("n2", -6.27, "revenue change %", "-6.3%", "finding 1, t1")]


def test_fill_and_check():
    assert fill("Revenue fell {n2} from {n1}.", NUMBERS) == "Revenue fell 6.3% from 97.4M."   # Day 6: no double negative
    assert fill("A change of {n2}.", NUMBERS) == "A change of -6.3%."
    assert check_text("Revenue fell {n2} in November 2026.", NUMBERS) == []  # years are not measurements
    assert check_text("Partner DP03 slowed down.", NUMBERS) == []             # ids with digits are fine
    problems = check_text("Revenue fell 6.3% and {n7} orders.", NUMBERS)
    assert any("{n7} is not in the numbers list" in p for p in problems)
    assert any("'6.3'" in p for p in problems)
    draft = ReportDraft(title="Revenue fell", executive_summary="By {n2}.", recommendations=["Fix 3 cities."])
    assert check_draft(draft, NUMBERS) == ["Recommendation 1: '3' was typed as digits instead of a placeholder, "
                                           "so it isn't traced to a result."]


def test_catalogue_leaves_out_untraced_numbers_and_dropped_findings():
    result = AnalysisResult.model_validate({
        "answer": "a", "caveats": [], "not_established": [], "next_questions": [],
        "findings": [{"headline": "h", "detail": "", "confidence": "established",
                      "numbers": [{"value": 10, "label": "good", "evidence": "t1"},
                                  {"value": 99, "label": "bad", "evidence": "t1"}]},
                     {"headline": "h2", "detail": "", "confidence": "likely",
                      "numbers": [{"value": 5, "label": "dropped", "evidence": "t2"}]}],
    })
    failed = [ProvenanceIssue(finding=1, value=99.0, evidence="t1", problem="not in t1")]
    numbers = number_catalogue(result, failed, keep=[1])
    assert [(n.key, n.value) for n in numbers] == [("n1", 10)]


# ---------------------------------------------------------------------------
# The whole Day 4 flow on the demo data
# ---------------------------------------------------------------------------

OCT_NOV = {"period_a": "2026-10", "period_b": "2026-11"}
PLAN = {"question": "Why did revenue fall from 2026-10 to 2026-11?",
        "steps": [{"step": "Size it", "tool": "compare_periods"}, {"step": "By city", "tool": "breakdown_by"}]}


def submit(messages):
    """Read the real results of t1 and t2 and cite them, like a well-behaved Claude."""
    results = [json.loads(block["content"]) for block in messages[-1]["content"] if block.get("type") == "tool_result"]
    t1, t2 = results
    worst = min(t2["rows"], key=lambda r: r["change"])
    return [tool("submit_findings", {
        "answer": "Revenue fell, mostly in one city.", "caveats": ["Synthetic data."],
        "not_established": ["Why the city fell."], "next_questions": ["Check delivery partners."],
        "findings": [
            {"headline": f"Revenue changed by {t1['summary']['pct_change']}%.", "detail": "", "confidence": "established",
             "numbers": [{"value": t1["summary"]["pct_change"], "label": "revenue change %", "evidence": "t1"}]},
            {"headline": f"{worst['segment']} lost the most revenue.", "detail": "", "confidence": "established",
             "numbers": [{"value": worst["change"], "label": f"{worst['segment']} revenue change", "evidence": "t2"}]},
        ],
    })]


@pytest.fixture(scope="module")
def state(tmp_path_factory):
    raw = tmp_path_factory.mktemp("raw")
    generate(raw)
    old = config.RUNS_DIR
    config.RUNS_DIR = tmp_path_factory.mktemp("runs")
    llm = FakeLLM([
        ECOMMERCE_CONTEXT,
        {"items": [{"issue_number": n, "explanation": "Explained."} for n in range(1, 40)]},
        CLEANING,
        PLAN,
        {"charts": [{"finding": 2, "chart_type": "bar", "source": "t2", "x": "segment", "y": ["change"],
                     "title": "Pune lost the most"}]},
        # first report draft types a digit -> code sends it back once; the second draft is clean
        {"title": "Revenue fell", "executive_summary": "Revenue fell 6% in November.", "recommendations": ["Ask why."]},
        {"title": "Pune drove November's revenue drop", "executive_summary": "Revenue fell by {n1}, led by a {n2} "
         "change in Pune.", "recommendations": ["Ask the delivery team about Pune.", "Recheck in December."]},
    ], turns=[[text("Sizing it."), tool("compare_periods", {"metric": "revenue", **OCT_NOV}),
               tool("breakdown_by", {"metric": "revenue", "dimension": "city", **OCT_NOV})], submit])
    try:
        s = orchestrator.start_run(raw)
        orchestrator.propose_semantics(s, llm)
        orchestrator.approve_semantics(s, s.context, s.context, auto=True)
        orchestrator.propose_quality(s, llm)
        for step in s.steps:
            step.status = "approved"
        orchestrator.apply_cleaning(s, auto=True)
        orchestrator.propose_plan(s, llm, "Why did revenue fall?", "fake")
        orchestrator.approve_plan(s, s.plan, s.plan, auto=True)
        orchestrator.run_analysis(s, llm, "fake")
        orchestrator.propose_charts(s, llm)
        orchestrator.draft_report(s, llm)
        s.llm = llm
        yield s
    finally:
        config.RUNS_DIR = old


def test_charts_and_kpis(state):
    assert state.analysis.stopped == "submitted" and state.analysis.provenance == []
    assert state.charts[2].title == "Pune lost the most"
    assert 1 not in state.charts                              # Claude skipped finding 1
    assert state.kpis and state.kpis[0].period_b == "2026-11"  # the demo data ends with a complete November


def test_draft_was_retried_once_and_is_clean(state):
    assert state.llm.stages.count("report") == 2
    assert state.report_problems == []
    assert "Pune" in fill(state.report_draft.executive_summary, state.report_numbers)
    assert "{n" not in fill(state.report_draft.executive_summary, state.report_numbers)


def test_report_html_holds_what_was_approved(state):
    proposed = state.report_draft
    edited = proposed.model_copy(update={"recommendations": [*proposed.recommendations, "Look again in 2 weeks."]})
    path = orchestrator.approve_report(state, proposed, edited, keep=[2], charts=state.charts, cost_usd=0.0123)
    html = path.read_text(encoding="utf-8")
    assert path.name == "report_1.html"   # Day 6: one file per analysis
    assert "Pune drove November&#39;s revenue drop" in html          # the title (HTML-escaped)
    assert state.report_numbers[0].display in html                 # a placeholder filled with its number
    assert "Pune lost the most revenue." in html                   # the kept finding
    assert "Revenue fell by" not in html.split('<section class="finding">', 1)[1].split("Recommendations")[0]  # finding 1 was dropped
    assert "1 finding(s) were left out" in html
    assert "plotly" in html.lower()                                 # the chart, with its library inside
    assert "SELECT" in html and "Appendix" in html                  # the SQL behind every result
    assert "Quality score" in html and "approved by reviewer" in html
    assert "$0.0123" in html
    # the reviewer's edit typed a digit: flagged and logged, but the reviewer decides
    assert state.report_problems and "'2'" in state.report_problems[0]
    log = state.logger.path.read_text()
    assert '"checkpoint": "report"' in log and '"dropped_findings": [1]' in log and '"report_built"' in log


def test_report_needs_a_finding(state):
    with pytest.raises(ValueError):
        orchestrator.approve_report(state, state.report_draft, state.report_draft, keep=[], charts={})


def test_powerpoint_export(state):
    """Day 6: a business deck: title, executive summary, one slide per finding, next steps, appendix."""
    from pptx import Presentation

    keep = [1, 2]
    charts = {**state.charts, 1: default_spec(1, "t1", state.analysis.results_by_id["t1"])}
    orchestrator.approve_report(state, state.report_draft, state.report_draft, keep=keep, charts=charts)
    deck = Presentation(str(state.slides_path))
    assert state.slides_path.name == "report_1.pptx"
    texts = lambda slide: " ".join(sh.text_frame.text for sh in slide.shapes if sh.has_text_frame)
    titles = [texts(s) for s in deck.slides]
    assert "Pune drove November" in titles[0]                             # title slide: the main conclusion
    assert "EXECUTIVE SUMMARY" in titles[1] and "Revenue" in titles[1]    # summary with the KPI cards
    finding = deck.slides[3]
    assert texts(finding).replace("\n", " ").startswith("FINDING 2 Pune lost the most revenue")   # label, then the action title
    assert "Pune lost the most revenue." not in texts(finding)
    assert "WHAT IT MEANS" in texts(finding)
    assert any("Recommended next steps" in t for t in titles)
    assert any("Appendix" in t for t in titles) and any("Data notes and method" in t for t in titles)
    charts_on = [sh for sh in finding.shapes if sh.has_chart]
    assert charts_on                                                      # a real, editable chart
    # the chart holds the tool result's own numbers (Edit Data in PowerPoint shows them)
    worst = min(state.analysis.results_by_id["t2"].rows, key=lambda r: r["change"])
    assert worst["change"] in list(charts_on[0].chart.plots[0].series[0].values)
    tables = [sh for s in deck.slides for sh in s.shapes if sh.has_table]
    assert any(t.table.cell(0, 0).text == "Metric" for t in tables)       # supporting tables in the appendix
    # Day 6: a finding that splits the change by city gets a "where the losses / gains came from" slide
    assert any("Where the losses came from" in t and "Where the gains came from" in t for t in titles)
    # every page but the navy title and divider slides carries a page number in the footer
    assert " 02" in texts(deck.slides[1])
    # Space Grotesk titles, Inter text, whole-EMU positions, and negative bars that stay coloured
    fonts = {r.font.name for s in deck.slides for sh in s.shapes if sh.has_text_frame
             for p in sh.text_frame.paragraphs for r in p.runs}
    assert fonts <= {"Space Grotesk", "Inter"} and "Space Grotesk" in fonts
    for s in deck.slides:
        for sh in s.shapes:
            assert all(isinstance(v, int) for v in (sh.left, sh.top, sh.width, sh.height))
            if sh.has_chart:
                xml = sh.chart._chartSpace.xml
                assert xml.count("<c:dPt>") <= xml.count('<c:invertIfNegative val="0"/>')


def test_follow_up_keeps_the_first_analysis_and_combines(state):   # runs last: it changes the shared state
    """Day 6: a follow-up never replaces the first analysis; findings from both make one combined report."""
    from reports.combined import combine, build_combined

    first = state.analysis
    orchestrator.start_follow_up(state, "Why did DP03 slow down?")
    assert state.analysis is None and state.analysis_number == 2
    assert [a.number for a in state.analyses] == [1] and state.analyses[0].analysis is first
    assert state.question == "Why did DP03 slow down?"
    # pretend the follow-up ran: reuse the first run as analysis 2's results
    state.analysis = first
    both = orchestrator.all_analyses(state)
    run, charts, kpis, draft, keep = combine(both, [(2, 1), (1, 1)])
    assert keep == [1, 2] and run.result.findings[0].numbers[0].evidence.startswith("a2.")
    assert set(run.results_by_id) >= {r.evidence for f in run.result.findings for r in f.numbers}
    html, pptx = build_combined(state, both, [(1, 1), (2, 1)])
    assert html.exists() and pptx.exists() and "Combined findings from 2 analyses" in html.read_text(encoding="utf-8")

    # Story mode: Claude proposes the storyline, code checks it, and the report follows it.
    from agents.story_agent import plan_problems, propose_story
    from reports.combined import build_story
    from schemas.story import StoryPlan
    n1, n2 = len(both[0].analysis.result.findings), len(both[1].analysis.result.findings)
    items = [{"analysis": 1, "finding": 1, "role": "overall"},
             {"analysis": 2, "finding": 2, "role": "follow_up", "link": "To see why, the follow-up looked at partners."}]
    dropped = [{"analysis": a, "finding": f, "reason": "It repeats a stronger finding."}
               for a, n in ((1, n1), (2, n2)) for f in range(1, n + 1) if (a, f) not in {(1, 1), (2, 2)}]
    good = {"relationship": "one_story", "main_analysis": 1, "title": "Pune drove the decline",
            "summary": "Revenue fell because of Pune. The follow-up points to delivery partner DP03.",
            "groups": [{"topic": "Revenue decline", "question": "Why did revenue fall?", "items": items}],
            "dropped": dropped}
    bad = {**good, "dropped": dropped[1:], "summary": "Revenue fell 6% because of Pune."}   # one missing, a digit
    problems = plan_problems(StoryPlan(**bad), both)
    assert any("missing" in p for p in problems) and any("typed number" in p for p in problems)
    plan, problems = propose_story(both, FakeLLM([bad, good]), state.logger)   # one retry fixes it
    assert plan is not None and problems == []
    html, pptx = build_story(state, both, plan)
    text = html.read_text(encoding="utf-8")
    assert "Pune drove the decline" in text and "To see why, the follow-up looked at partners." in text
    assert "Also checked:" in text and "Follow-up" in text
    assert propose_story(both, FakeLLM([bad, bad]))[0] is None   # still wrong: caller uses the manual order
    # Separate topics: an Overview tab plus one tab per topic, and a divider slide per topic in the deck.
    split = {**good, "relationship": "separate_topics", "groups": [
        {"topic": "Revenue decline", "question": "Why did revenue fall?", "items": items[:1]},
        {"topic": "Delivery partners", "question": "Why did DP03 slow down?", "items": [{**items[1], "link": ""}]}]}
    html, pptx = build_story(state, both, StoryPlan(**split))
    text = html.read_text(encoding="utf-8")
    assert "Overview" in text and "Delivery partners" in text and "srcdoc" in text
    from pptx import Presentation
    slides = [" ".join(sh.text_frame.text for sh in sl.shapes if sh.has_text_frame) for sl in Presentation(str(pptx)).slides]
    assert sum("TOPIC" in t for t in slides) == 2
    # Tabs chosen but Claude made one group: one tab per analysis.
    from reports.combined import tabs_by_analysis
    regrouped = tabs_by_analysis(StoryPlan(**{**good, "relationship": "separate_topics"}), both)
    assert [g.topic for g in regrouped.groups] == ["Analysis 1", "Analysis 2"]
    # 'Update the story': Claude must use exactly the reviewer's picks.
    from agents.story_agent import revise_story
    picks = [(1, 1), (2, 2), (1, 2)]
    revised = {**good, "groups": [{"topic": "Revenue decline", "question": "Why?", "items": [
        *items, {"analysis": 1, "finding": 2, "role": "follow_up", "link": "Then the mix."}]}],
        "dropped": [d for d in dropped if (d["analysis"], d["finding"]) != (1, 2)]}
    new, problems = revise_story(both, StoryPlan(**good), picks, FakeLLM([good, revised]))   # first ignores picks
    assert problems == [] and len(new.groups[0].items) == 3
    # Switching back to analysis 1 saves analysis 2 first; numbers are never reused.
    orchestrator.switch_to(state, 1)
    assert state.analysis_number == 1 and [a.number for a in state.analyses] == [2]
    orchestrator.archive_current(state)
    assert [a.number for a in state.analyses] == [1, 2] and state.analysis_number == 3


def test_signs_and_shares_read_like_a_person_wrote_them():
    # No double negatives after "cutting ... by" or "fallen only"; shares in whole %; zero has no sign.
    assert fill("fewer invoices, cutting MRR by {n2}", NUMBERS) == "fewer invoices, cutting MRR by 6.3%"
    assert fill("MRR would have fallen only {n2}", NUMBERS) == "MRR would have fallen only 6.3%"
    from core.formatting import format_change, format_value, unit_from_label
    assert unit_from_label("EMEA share of MRR lost (%)") == "share"
    assert format_value(74.3, "share") == "74%"
    assert format_change(0.01, "percent") == "0.0%" and format_change(-0.01, "percent") == "0.0%"


def test_long_tables_shrink_then_continue_on_the_next_slide():
    """A table too tall for its slide: font steps down, then splits; headers repeat, the Total stays last."""
    from dashboard.tables import SummaryTable
    from reports.slides import LEFT_W, Inches, fit_table
    rows = [["Paid", "November invoice paid (retained)", "239", "180K"]] * 20 + [["Total", "", "500", "400K"]]
    t = SummaryTable(title="t", header=["Status", "Outcome", "Accounts", "MRR"], rows=rows,
                     numeric=[False, False, True, True])
    size, parts = fit_table(t, LEFT_W, Inches(4))
    assert size == 10 and len(parts) >= 2
    assert sum(len(p.rows) for p in parts) == len(rows) and parts[-1].rows[-1][0] == "Total"
    assert all(p.header == t.header for p in parts) and len(parts[-1].rows) > 1
    short = SummaryTable(title="t", header=t.header, rows=rows[:3], numeric=t.numeric)
    assert fit_table(short, LEFT_W, Inches(4)) == (12, [short])
