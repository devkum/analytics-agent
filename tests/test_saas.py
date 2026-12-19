"""
Day 6: the second demo dataset, a SaaS subscription business (data/generate_saas.py).

The same pipeline and tools as the e-commerce demo, with nothing changed: that
is the point. The tests check the planted story can be found with the tools,
including the drill-down that separates cause from coincidence.
"""

import pytest

import config
import orchestrator
from data.generate_saas import generate
from tests.fakes import FakeLLM
from tests.saas_context import SAAS_CONTEXT
from tools.registry import run_tool

OCT_NOV = {"period_a": "2026-10", "period_b": "2026-11"}


@pytest.fixture(scope="module")
def saas(tmp_path_factory):
    raw = tmp_path_factory.mktemp("saas")
    generate(raw)
    old = config.RUNS_DIR
    config.RUNS_DIR = tmp_path_factory.mktemp("runs")
    try:
        llm = FakeLLM([SAAS_CONTEXT, {"items": [{"issue_number": n, "explanation": "E."} for n in range(1, 40)]},
                       {"steps": [], "not_fixed": []}])
        s = orchestrator.start_run(raw)
        orchestrator.propose_semantics(s, llm)
        orchestrator.approve_semantics(s, s.context, s.context, auto=True)
        orchestrator.propose_quality(s, llm)
        orchestrator.apply_cleaning(s, auto=True)
        yield s
    finally:
        config.RUNS_DIR = old


def tool(s, name, **args):
    r = run_tool(name, args, s.context, s.db_path)
    assert r.error == "", r.error
    return r


def test_same_pipeline_works_on_a_different_business(saas):
    assert saas.context_check.ok, saas.context_check.errors
    checks = {(i.check, i.table) for i in saas.dq_report.issues}
    assert {("nulls", "accounts"), ("duplicate_rows", "subscriptions"), ("negative_values", "subscriptions"),
            ("orphan_keys", "product_usage"), ("date_order", "support_tickets")} <= checks


def test_planted_story_mrr_falls_because_of_emea_starter(saas):
    total = tool(saas, "compare_periods", metric="mrr", **OCT_NOV)
    assert total.summary["pct_change"] < 0                                    # MRR fell
    split = tool(saas, "decompose_metric", total_metric="mrr", **OCT_NOV)
    assert split.summary["count_effect"] < 0 < split.summary["average_effect"]   # fewer invoices, each worth more
    regions = tool(saas, "breakdown_by", metric="mrr", dimension="accounts.region", **OCT_NOV)
    assert regions.summary["top_segment"] == "EMEA"
    emea = tool(saas, "breakdown_by", metric="mrr", dimension="plan", filters={"accounts.region": "EMEA"}, **OCT_NOV)
    assert emea.summary["top_segment"] == "Starter"
    # the drill-down that proves it is the price change, not the plan: Starter outside EMEA held steady
    starter = tool(saas, "breakdown_by", metric="mrr", dimension="accounts.region", filters={"plan": "Starter"}, **OCT_NOV)
    others = [r for r in starter.rows if r["segment"] not in ("EMEA", "(blank)")]
    assert all(abs(r["pct_change"]) < 10 for r in others)
    assert starter.summary["pct_change_without_top"] > -2
