"""
Tests for the semantic layer: the code checks (core/semantic_checks.py) and
the agent (agents/semantic_agent.py), using FakeLLM instead of real Claude.
"""

from agents.semantic_agent import profiles_as_text, propose_context
from core import database
from core.ingestion import profile_all
from core.semantic_checks import check_context
from schemas.context import DatasetContext
from tests.conftest import context_dict
from tests.fakes import FakeLLM


def check(db, ctx_dict):
    with database.get_reader(db) as con:
        return check_context(DatasetContext.model_validate(ctx_dict), con)


def test_correct_context_passes_and_match_rates_are_measured(tiny_db):
    ctx = DatasetContext.model_validate(context_dict())
    with database.get_reader(tiny_db) as con:
        result = check_context(ctx, con)
    assert result.errors == []
    rates = {f"{r.from_table}->{r.to_table}": r.match_rate for r in ctx.relationships}
    assert rates == {"orders->products": 1.0, "delivery->orders": 1.0}


def test_misspelled_column_is_an_error(tiny_db):
    d = context_dict()
    d["columns"][2]["column"] = "cty"
    assert any("orders.cty" in e for e in check(tiny_db, d).errors)


def test_metric_sql_that_does_not_run_is_an_error(tiny_db):
    d = context_dict()
    d["metrics"][0]["expression"] = "SUM(revenue)"  # no such column
    assert any("Metric 'revenue'" in e for e in check(tiny_db, d).errors)


def test_metric_that_is_not_an_aggregate_is_an_error(tiny_db):
    d = context_dict()
    d["metrics"][0]["expression"] = "amount"  # one value per row, not one number
    assert any("one number" in e for e in check(tiny_db, d).errors)


def test_distinct_count_marked_additive_is_an_error(tiny_db):
    d = context_dict()
    d["metrics"][1].update(expression="COUNT(DISTINCT order_id)", additive=True)
    errors = check(tiny_db, d).errors
    assert any("marked additive" in e and "distinct" in e for e in errors)
    d["metrics"][1]["additive"] = False  # unticking fixes it
    assert check(tiny_db, d).errors == []


def test_average_and_ratio_marked_additive_are_errors(tiny_db):
    d = context_dict()
    d["metrics"][2]["additive"] = True  # AVG(amount)
    d["metrics"][0].update(expression="SUM(amount) / COUNT(*)")  # a ratio, still marked additive
    errors = check(tiny_db, d).errors
    assert any("avg_order_value" in e and "average" in e for e in errors)
    assert any("ratio" in e for e in errors)


def test_dangerous_metric_sql_is_blocked_by_the_guard(tiny_db):
    d = context_dict()
    d["metrics"][0]["filter"] = "1=1; DROP TABLE orders"
    assert any("Metric 'revenue'" in e for e in check(tiny_db, d).errors)


def test_bad_join_is_an_error(tiny_db):
    d = context_dict()
    # city values never match product ids: 0% match
    d["relationships"].append({"from_table": "orders", "from_column": "city", "to_table": "products", "to_column": "product_id"})
    assert any("matches only 0.0%" in e for e in check(tiny_db, d).errors)


def test_time_column_must_be_a_date(tiny_db):
    d = context_dict()
    d["tables"][0]["time_column"] = "city"
    assert any("not a date" in e for e in check(tiny_db, d).errors)


def test_profiles_text_shows_columns_and_examples(tiny_db):
    text = profiles_as_text(profile_all(tiny_db))
    assert "TABLE orders (10 rows)" in text
    assert "status VARCHAR" in text and "delivered" in text


def test_agent_gives_claude_one_chance_to_fix_errors(tiny_db):
    bad = context_dict()
    bad["metrics"][0]["expression"] = "SUM(revenue)"
    good = context_dict()
    llm = FakeLLM([bad, good])

    context, result = propose_context(profile_all(tiny_db), llm, db_path=tiny_db)

    assert result.ok
    assert llm.stages == ["semantic_layer", "semantic_layer_fix"]
    # The second prompt quotes the exact error so Claude knows what to fix.
    assert "SUM(revenue)" in llm.prompts[1] or "Metric 'revenue'" in llm.prompts[1]
    assert context.metric("revenue").expression == "SUM(amount)"


def test_agent_makes_one_call_when_proposal_is_clean(tiny_db):
    llm = FakeLLM([context_dict()])
    context, result = propose_context(profile_all(tiny_db), llm, db_path=tiny_db)
    assert result.ok and llm.stages == ["semantic_layer"]
