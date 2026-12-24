"""
Clicks through the whole web app in a test, with a fake Claude.

Streamlit's AppTest runs app.py without a browser and lets the test click
buttons and tick boxes like a user would. This checks every stage renders
and the checkpoints work, without spending anything on the API.
"""

import json

import pytest
from streamlit.testing.v1 import AppTest

import config
import orchestrator
from data.generate_ecommerce import generate
from tests.fakes import FakeLLM, text, tool
from tests.test_pipeline import CLEANING, ECOMMERCE_CONTEXT


def click(at, label):
    next(b for b in at.button if b.label == label).click()
    at.run()
    assert not at.exception, at.exception


PLAN = {"question": "How did revenue change from 2026-10 to 2026-11, and which cities drove it?",
        "steps": [{"step": "Size the change", "tool": "compare_periods"},
                  {"step": "Split it by city", "tool": "breakdown_by"}]}
COMPARE = {"metric": "revenue", "period_a": "2026-10", "period_b": "2026-11"}


def submit_from_result(messages):
    """A scripted Claude turn that reads t1's real result and cites its numbers correctly."""
    t1 = json.loads(messages[-1]["content"][0]["content"])
    change = t1["summary"]["pct_change"]
    return [tool("submit_findings", {
        "answer": "Revenue fell in November.", "caveats": [], "not_established": [], "next_questions": [],
        "findings": [{"headline": f"Revenue changed by {change}%.", "detail": "",
                      "numbers": [{"value": change, "label": "change %", "evidence": "t1"}],
                      "confidence": "established"}],
    })]


CHARTS = {"charts": [{"finding": 1, "chart_type": "bar", "source": "t1", "x": "period", "y": ["value"],
                       "title": "Revenue fell in November"}]}
REPORT = {"title": "Revenue fell in November", "executive_summary": "Revenue changed by {n1} in November.",
          "recommendations": ["Find out which cities fell."]}
AGENT_TURNS = [[text("Sizing the change."), tool("compare_periods", COMPARE)], submit_from_result]


@pytest.fixture
def app(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    generate(raw)
    monkeypatch.setattr(config, "RAW_DATA_DIR", raw)
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    at = AppTest.from_file("../app.py", default_timeout=120)
    at.session_state["test_llm"] = FakeLLM(answers=[
        ECOMMERCE_CONTEXT,
        {"items": [{"issue_number": n, "explanation": "Explained."} for n in range(1, 40)]},
        CLEANING,
        PLAN,
        CHARTS,
        REPORT,
    ], turns=AGENT_TURNS)
    at.run()
    return at


def test_click_through_every_stage(app):
    at = app
    assert at.title[0].value == "1. Load your data"

    click(at, "Use the demo e-commerce data")
    assert at.title[0].value == "2. What's in the data"

    click(at, "Ask Claude to propose the semantic layer")
    assert "Checkpoint 1" in at.title[0].value
    assert any("no errors" in s.value for s in at.success)

    click(at, "Approve and continue")
    assert "Checkpoint 2" in at.title[0].value
    switches = lambda: [t for t in at.toggle if t.label == "Approve this step"]
    assert len(switches()) == 4
    click(at, "Approve all steps")
    assert all(t.value for t in switches())
    switches()[3].set_value(False)   # leave the fourth off (= rejected)
    at.run()
    assert any("Step 4 will be skipped" in i.value for i in at.info)

    click(at, "Apply the approved steps")
    assert at.title[0].value == "5. Clean data ready"
    steps = at.session_state["state"].steps
    assert [s.status for s in steps] == ["approved", "approved", "approved", "rejected"]

    click(at, "Apply")                # changed my mind: apply the skipped step after all
    assert steps[3].status == "approved" and steps[3].output_table

    click(at, "Back to checkpoint 2")  # go back: the switches show what was decided
    assert "Checkpoint 2" in at.title[0].value
    assert all(t.value for t in switches())
    switches()[3].set_value(False)
    # An action of your own for an issue: keep the rows and flag them
    actions = [b for b in at.selectbox if b.label == "Action"]
    assert len(actions) == len(at.session_state["state"].dq_report.issues)
    actions[0].set_value("flag")
    at.run()
    assert any("Impact preview: flags" in c.value for c in at.caption)
    click(at, "Apply the approved steps")
    state = at.session_state["state"]
    assert state.steps[3].status == "rejected"
    assert state.steps[-1].step_id == "u1" and state.steps[-1].output_table   # your action ran, last
    assert state.issue_actions[1]["action"] == "flag"

    click(at, "📊 Open dashboard")  # code-only, no Claude call; opens in a pop-up with its download button
    assert at.session_state["state"].dashboard_path.exists()

    click(at, "Run tool")  # breakdown_by with example arguments
    assert not at.error

    revert = next(b for b in at.button if b.label == "Revert")
    revert.click()
    at.run()
    assert at.session_state["state"].steps[0].status == "reverted"


def test_question_plan_and_findings(app):
    at = app
    click(at, "Use the demo e-commerce data")
    click(at, "Ask Claude to propose the semantic layer")
    click(at, "Approve and continue")
    click(at, "Apply the approved steps")
    click(at, "Continue: ask a question")
    assert at.title[0].value == "6. Ask a question"

    assert at.selectbox(key="model_label").value.startswith("Haiku")  # cheap model by default
    at.selectbox(key="model_label").set_value("Sonnet 5.5 (better reasoning)")
    at.run()
    click(at, "Propose an analysis plan")
    assert "Checkpoint 3" in at.title[0].value

    # The question box grows to fit, and the analyst can add their own instructions.
    box = lambda label: next(t for t in at.text_area if t.label == label)
    assert box("The question, as Claude understood it").value == PLAN["question"]
    box("Add your own instruction").input("Also compare delivery partners.")
    click(at, "Add to plan")
    assert any("Also compare delivery partners." in m.value for m in at.markdown)
    assert box("Add your own instruction").value == ""  # emptied, ready for the next one
    box("Add your own instruction").input("Compare new and returning customers.")  # typed, never "added"
    at.run()
    click(at, "Approve plan and run the analysis")
    assert at.title[0].value == "8. Findings"
    assert at.session_state["state"].plan.analyst_notes == (
        "- Also compare delivery partners.\n- Compare new and returning customers.")
    run = at.session_state["state"].analysis
    assert run.stopped == "submitted" and run.provenance == []
    assert run.model == "claude-sonnet-5-5"           # the sidebar switch reached the agent
    assert run.result.findings[0].numbers[0].value < 0  # the planted November drop
    assert any("Every number was traced" in s.value for s in at.success)
    # KPI cards from the semantic layer, and the chart Claude picked for finding 1
    assert [m.label for m in at.metric][3:6] == ["revenue", "order_count", "avg_order_value"]
    assert at.session_state["state"].charts[1].title == "Revenue fell in November"
    assert any("Drawn by code from tool call t1" in c.value for c in at.caption)
    # A readable table per finding, with the audit trail folded away under "Show sources"
    assert any("<table" in m.value and "Revenue" in m.value for m in at.markdown)
    assert any(e.label == "Show sources" for e in at.expander)
    timeline = next(d for d in at.dataframe if "event" in d.value.columns).value
    assert {"tool_call", "checkpoint_approved", "charts_chosen"} <= set(timeline["event"])


def test_report_checkpoint(app):
    at = app
    for label in ["Use the demo e-commerce data", "Ask Claude to propose the semantic layer", "Approve and continue",
                  "Apply the approved steps", "Continue: ask a question", "Propose an analysis plan",
                  "Approve plan and run the analysis", "Continue: draft the report"]:
        click(at, label)
    assert "Checkpoint 4" in at.title[0].value
    state = at.session_state["state"]
    pct = state.report_numbers[0].display
    assert any(f"Revenue changed by {pct} in November." in m.value for m in at.markdown)  # placeholder filled
    assert any("every number is a placeholder" in s.value for s in at.success)
    assert at.selectbox(key=f"chartpick_1_{at.session_state['version']}").value.startswith("Claude's pick")

    # The reviewer types a number by hand: code flags it, but the reviewer can still approve.
    summary = next(t for t in at.text_area if t.label == "Executive summary")
    summary.input("Revenue changed by {n1}, about 5 million.")
    at.run()
    assert any("'5 million'" in w.value for w in at.warning)

    click(at, "Approve and build the report")
    assert state.report_path is not None and state.report_path.exists()
    assert "about 5 million" in state.report_path.read_text(encoding="utf-8")
    assert any(b.label == "Download the report (HTML)" for b in at.get("download_button"))

    # Story mode: with two analyses, Claude proposes a storyline, you review it, then it is built.
    saved = orchestrator.current_as_saved(state)
    state.analyses, state.analysis_number = [saved], 2   # pretend this was analysis 1 and a follow-up ran
    n = len(state.analysis.result.findings)
    at.session_state["test_llm"].answers.append({
        "relationship": "one_story", "main_analysis": 1, "title": "Pune drove the decline",
        "summary": "Revenue fell because of Pune.",
        "groups": [{"topic": "Revenue", "question": "Why did revenue fall?", "items": [
            {"analysis": 1, "finding": 1, "role": "overall"},
            {"analysis": 2, "finding": 1, "role": "follow_up", "link": "The follow-up looked closer."}]}],
        "dropped": [{"analysis": a, "finding": f, "reason": "Repeats a stronger finding."}
                    for a in (1, 2) for f in range(2, n + 1)]})
    at.run()
    click(at, "Propose a storyline")
    assert any("Claude's verdict" in m.value for m in at.markdown)
    click(at, "Approve the storyline and build")
    html, pptx = state.combined_paths
    assert html.exists() and pptx.exists() and "Pune drove the decline" in html.read_text(encoding="utf-8")
    # Work on an earlier analysis again (e.g. to build its report): the current one is saved first.
    click(at, "Work on this analysis")
    state = at.session_state["state"]
    assert at.title[0].value == "8. Findings" and state.analysis_number == 1
    assert [a.number for a in state.analyses] == [2] and state.analyses[0].report_path is not None


def test_add_a_metric_in_plain_english(tmp_path, monkeypatch):
    """Describe a metric, Claude defines it, code checks it, you add it to the metrics table."""
    raw = tmp_path / "raw"
    generate(raw)
    monkeypatch.setattr(config, "RAW_DATA_DIR", raw)
    monkeypatch.setattr(config, "RUNS_DIR", tmp_path / "runs")
    at = AppTest.from_file("../app.py", default_timeout=120)
    metric = {"name": "cancelled_orders", "description": "Orders that were cancelled", "table": "orders",
              "expression": "COUNT(*)", "filter": "status = 'cancelled'", "unit": "count", "additive": True}
    at.session_state["test_llm"] = FakeLLM(answers=[
        ECOMMERCE_CONTEXT, {"verdict": "feasible", "explanation": "Uses the status column.", "metric": metric},
        {"answer": "Yes: revenue for each city adds up to the total."}])
    at.run()
    click(at, "Use the demo e-commerce data")
    click(at, "Ask Claude to propose the semantic layer")
    next(t for t in at.text_area if t.label == "Describe it").input("number of cancelled orders")
    click(at, "Ask Claude to define it")
    assert any("Feasible." in s.value for s in at.success)
    assert any("Sample value, computed by code" in c.value for c in at.caption)
    click(at, "Add to metrics")
    names = [m.name for m in at.session_state["state"].context.metrics]
    assert names[-1] == "cancelled_orders"
    assert at.session_state["state"].context_check.ok                 # the semantic checks ran again

    # The read-only Ask Claude box: the answer appears, and nothing in the semantic layer changed.
    before = at.session_state["state"].context.model_dump()
    next(t for t in at.text_input if t.label == "Your question").input("Is revenue additive?")
    click(at, "Ask")
    assert any("adds up to the total" in m.value for m in at.markdown)
    assert at.session_state["state"].context.model_dump() == before
    assert at.session_state["test_llm"].stages[-1] == "ask_claude"


def test_sidebar_steps_warn_only_when_a_change_makes_later_steps_stale(app):
    """View any finished step for free; a real change upstream warns, then redoes what depends on it."""
    at = app
    for label in ["Use the demo e-commerce data", "Ask Claude to propose the semantic layer", "Approve and continue",
                  "Approve all steps", "Apply the approved steps", "Continue: ask a question",
                  "Propose an analysis plan"]:
        click(at, label)
    next(t for t in at.text_area if t.label == "Add your own instruction").input("Compare delivery partners.")
    click(at, "Add to plan")
    click(at, "Approve plan and run the analysis")
    assert at.title[0].value == "8. Findings"
    calls = at.session_state["test_llm"].calls

    # Viewing checkpoint 1 and approving it unchanged costs nothing and clears nothing.
    click(at, "✓ 3. Semantic layer (checkpoint 1)")
    assert "Checkpoint 1" in at.title[0].value
    click(at, "Approve and continue")
    assert "Checkpoint 2" in at.title[0].value and not at.warning
    assert at.session_state["test_llm"].calls == calls                   # no Claude call
    assert at.session_state["state"].analysis is not None                 # findings still there
    assert all(t.value for t in at.toggle if t.label == "Approve this step")   # your switches, pre-filled

    # A real change to the cleaning warns, names what it clears, and only then redoes it.
    next(t for t in at.toggle if t.label == "Approve this step").set_value(False)
    at.run()
    click(at, "Apply the approved steps")
    assert any("clears the findings" in w.value for w in at.warning)
    assert at.session_state["state"].analysis is not None                 # nothing cleared before you say yes
    click(at, "Yes, redo the later steps")
    state = at.session_state["state"]
    assert state.analysis is None and state.steps[0].status == "rejected"
    assert "Checkpoint 3" in at.title[0].value                            # the plan is kept, ready to run again
    assert any("Compare delivery partners." in m.value for m in at.markdown)   # your instruction, pre-filled
    assert '"step_reopened"' in state.logger.path.read_text()


def test_open_dashboard_from_the_report_page(app):
    """An Open dashboard button next to the downloads builds the dashboard and opens it."""
    at = app
    for label in ["Use the demo e-commerce data", "Ask Claude to propose the semantic layer", "Approve and continue",
                  "Apply the approved steps", "Continue: ask a question", "Propose an analysis plan",
                  "Approve plan and run the analysis", "Continue: draft the report", "Approve and build the report"]:
        click(at, label)
    state = at.session_state["state"]
    assert state.dashboard_path is None                      # never built on the clean data page
    click(at, "📊 Open dashboard")
    assert state.dashboard_path is not None and state.dashboard_path.exists()


def test_saas_demo_loads(app, tmp_path, monkeypatch):
    """The second demo dataset loads from the same page, through the same pipeline."""
    monkeypatch.setattr(config, "SAAS_DATA_DIR", tmp_path / "saas")
    click(app, "Use the demo SaaS data")
    assert [p.table_name for p in app.session_state["state"].profiles] == [
        "accounts", "product_usage", "subscriptions", "support_tickets"]


def test_preview_data_popup(app):
    """The button beside each file opens its raw rows; a filter searches the whole file."""
    at = app
    click(at, "Use the demo e-commerce data")
    assert len([b for b in at.button if b.label == "Preview data"]) == len(at.session_state["state"].profiles)
    at.button(key="preview_orders").click()
    at.run()
    assert not at.exception and any("Showing the first 100 rows" in c.value for c in at.caption)
    rows = lambda: next(d.value for d in at.dataframe if "order_id" in d.value.columns and len(d.value) <= 100)
    assert len(rows()) == 100


def test_question_a_finding_then_accept_the_correction(app):
    """Question a finding on the report page, accept the fix: the finding and the report's words change."""
    at = app
    for label in ["Use the demo e-commerce data", "Ask Claude to propose the semantic layer", "Approve and continue",
                  "Apply the approved steps", "Continue: ask a question", "Propose an analysis plan",
                  "Approve plan and run the analysis"]:
        click(at, label)
    state, llm = at.session_state["state"], at.session_state["test_llm"]
    ref = state.analysis.result.findings[0].numbers[0].model_dump()

    # On the findings page: a question that turns out to have an answer, not a correction.
    llm.turns.append([tool("submit_review", {"verdict": "correct", "explanation": "The change is as the source shows."})])
    click(at, "Question this")
    next(t for t in at.text_area if t.label.startswith("What looks wrong")).input("Is this right?")
    click(at, "Check this finding")
    assert any("The finding is correct." in s.value for s in at.success)
    assert not any(b.label == "Accept the correction" for b in at.button)

    # On the report page: a correction, accepted. The report's words are written again.
    click(at, "Continue: draft the report")
    llm.turns.append([tool("submit_review", {
        "verdict": "wrong", "explanation": "The headline did not say the change was a fall.",
        "corrected_finding": {"headline": "Revenue fell in November.", "detail": "", "numbers": [ref],
                              "confidence": "likely"}})])
    llm.answers.append({**REPORT, "title": "The corrected title"})
    click(at, "Question this")
    next(t for t in at.text_area if t.label.startswith("What looks wrong")).input("Why not say it fell?")
    click(at, "Check this finding")
    assert any("Why not say it fell?" in e.label for e in at.expander)
    click(at, "Accept the correction")
    state = at.session_state["state"]
    assert state.analysis.result.findings[0].headline == "Revenue fell in November."
    assert "Checkpoint 4" in at.title[0].value and state.report_draft.title == "The corrected title"
    assert any("Finding 1 was corrected" in s.value for s in at.success)
    click(at, "Approve and build the report")
    assert "Revenue fell in November." in state.report_path.read_text(encoding="utf-8")
