"""
Tests for defining a metric in plain English (Day 5), with a fake Claude.

On the tiny database: delivered revenue Sep none, Oct 1000, Nov 1500 (the
data stops on 5 Nov, so the sample compares September with October).
"""

from agents.metric_agent import check_metric, propose_metric
from core import ingestion
from schemas.context import MetricDef

PUNE = {"name": "pune_revenue", "description": "Delivered revenue from Pune", "table": "orders",
        "expression": "SUM(amount)", "filter": "status = 'delivered' AND city = 'Pune'", "unit": "currency",
        "additive": True}


def test_feasible_metric_is_checked_and_gets_a_sample_value(tiny_db, tiny_context):
    from tests.fakes import FakeLLM
    llm = FakeLLM(answers=[{"verdict": "feasible", "explanation": "Straightforward.", "metric": PUNE}])
    check = propose_metric("revenue from Pune only", tiny_context, ingestion.profile_all(tiny_db), llm, tiny_db)
    assert check.usable and check.errors == []
    assert check.sample == [("2026-09", None), ("2026-10", 300.0)]       # Pune October: 100 + 200
    assert "revenue from Pune only" in llm.prompts[0] and "orders:" in llm.prompts[0]   # real columns sent
    assert llm.stages == ["metric_definition"]


def test_code_catches_a_wrong_additive_flag_and_bad_sql(tiny_db, tiny_context):
    customers = MetricDef(name="customers", description="d", table="orders", expression="COUNT(DISTINCT city)",
                          unit="count", additive=True)
    errors, _, sample = check_metric(tiny_context, customers, tiny_db)
    assert any("marked additive" in e for e in errors) and sample == []
    broken = MetricDef(name="broken", description="d", table="orders", expression="SUM(profit)", unit="currency",
                       additive=True)
    assert check_metric(tiny_context, broken, tiny_db)[0]                # no such column


def test_not_possible_and_edits(tiny_db, tiny_context):
    from tests.fakes import FakeLLM
    llm = FakeLLM(answers=[
        {"verdict": "not_possible", "explanation": "There is no session table.", "metric": PUNE},
        {"verdict": "feasible", "explanation": "Now counts every order.",
         "metric": {**PUNE, "name": "order_count", "expression": "COUNT(*)", "filter": None, "unit": "count"}},
    ])
    profiles = ingestion.profile_all(tiny_db)
    nope = propose_metric("conversion rate", tiny_context, profiles, llm, tiny_db)
    assert nope.proposal.metric is None and not nope.usable              # a not-possible verdict never carries SQL
    edit = propose_metric("count cancelled orders too", tiny_context, profiles, llm, tiny_db,
                          existing=tiny_context.metric("order_count"))
    assert edit.usable                                                   # same name allowed when editing it
    assert edit.sample[1] == ("2026-10", 5)                             # October: 5 orders incl. the cancelled one
    assert "EDITING" in llm.prompts[1]
