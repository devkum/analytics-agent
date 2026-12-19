"""
Tests for the in-app action per data quality issue (Day 5). No AI involved.

Uses the demo data, which has planted problems (duplicates, empty cities,
unknown products, negative and placeholder amounts, deliveries before orders).
Every action for every issue must produce SQL that passes the guard, and the
row counts must match what the check counted.
"""

import pytest

import config
from core import cleaning, database, dq_checks
from core.issue_actions import actions_for, build_step, flag_column
from data.generate_ecommerce import generate
from orchestrator import start_run
from schemas.context import DatasetContext
from tests.test_pipeline import ECOMMERCE_CONTEXT


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    raw = tmp_path_factory.mktemp("raw")
    generate(raw)
    old = config.RUNS_DIR
    config.RUNS_DIR = tmp_path_factory.mktemp("runs")
    try:
        state = start_run(raw)
        context = DatasetContext.model_validate(ECOMMERCE_CONTEXT)
        with database.get_reader(state.db_path) as con:
            report = dq_checks.run_all_checks(con, state.profiles, context.date_rules)
        yield state, report
    finally:
        config.RUNS_DIR = old


def test_every_action_for_every_issue_passes_the_checks(demo):
    state, report = demo
    assert {i.check for i in report.issues} >= {"nulls", "duplicate_rows", "orphan_keys", "negative_values",
                                                 "outliers", "date_order"}
    for n, issue in enumerate(report.issues, start=1):
        for action in actions_for(issue):
            if action == "leave":
                continue
            step = build_step(n, issue, action, state.profiles, value="Unknown", db_path=state.db_path)
            assert step.error == "", (issue.check, action, step.error)
            if action in ("exclude", "flag") and issue.check not in ("duplicate_keys", "date_order"):
                assert step.rows_changed == issue.rows_affected, (issue.check, action)   # exactly the rows found


def test_flag_adds_one_column_and_keeps_every_row(demo):
    state, report = demo
    n, issue = next((n, i) for n, i in enumerate(report.issues, 1) if i.check == "negative_values")
    step = build_step(n, issue, "flag", state.profiles, db_path=state.db_path)
    assert step.rows_after == step.rows_before                     # nothing removed
    assert flag_column(issue) in step.sql and step.step_id == f"u{n}"
    step.status = "approved"
    cleaning.rebuild([step], state.db_path)
    with database.get_reader(state.db_path) as con:
        flagged = con.execute(f"SELECT COUNT(*) FROM clean_{issue.table} WHERE {flag_column(issue)}").fetchone()[0]
    assert flagged == issue.rows_affected


def test_fill_only_for_empty_cells_and_your_own_sql_is_guarded(demo):
    state, report = demo
    n, nulls = next((n, i) for n, i in enumerate(report.issues, 1) if i.check == "nulls")
    assert "fill" in actions_for(nulls)
    assert "fill" not in actions_for(next(i for i in report.issues if i.check == "negative_values"))
    filled = build_step(n, nulls, "fill", state.profiles, value="O'Unknown", db_path=state.db_path)
    assert filled.error == "" and "'O''Unknown'" in filled.sql   # a quote typed by a person can't break the SQL
    bad = build_step(n, nulls, "sql", state.profiles, sql="DELETE FROM {input}", db_path=state.db_path)
    assert bad.error                                              # same guard as Claude's SQL


def test_claude_recommends_an_action_and_code_checks_it(tiny_context):
    """Day 6: a recommendation per issue is kept only if that action makes sense for the issue."""
    from agents.quality_agent import explain_issues
    from schemas.quality import DQIssue, DQReport
    from tests.fakes import FakeLLM
    issues = [DQIssue(check="nulls", table="orders", column="city", severity="medium", rows_affected=3,
                      pct_affected=1.0, description="empty"),
              DQIssue(check="negative_values", table="orders", column="amount", severity="low", rows_affected=2,
                      pct_affected=0.5, description="negative"),
              DQIssue(check="duplicate_rows", table="orders", severity="high", rows_affected=4, pct_affected=1.2,
                      description="dupes")]
    report = DQReport(issues=issues, checks_run=[], quality_score=90, score_by_table={}, total_cells=1,
                      weighted_bad_cells=0)
    llm = FakeLLM(answers=[{"items": [
        {"issue_number": 1, "explanation": "e", "recommended_action": "fill", "fill_value": "Unknown",
         "action_reason": "Keeps the revenue in totals."},
        {"issue_number": 2, "explanation": "e", "recommended_action": "fill", "fill_value": "0"},   # fill: not for negatives
        {"issue_number": 3, "explanation": "e", "recommended_action": "exclude", "action_reason": "Exact copies."},
    ]}])
    explain_issues(report, tiny_context, llm)
    assert (issues[0].recommended_action, issues[0].recommended_value) == ("fill", "Unknown")
    assert issues[1].recommended_action == ""            # rejected by code: fill only applies to empty cells
    assert issues[2].recommended_action == "exclude" and issues[2].recommendation_reason == "Exact copies."
