"""
Day 7: the statistical-lens tools on the two demo datasets, where the planted story is known:
  e-commerce: Pune revenue collapsed in November (a real change); the overall -6.4% is partly calendar.
  SaaS: EMEA Starter accounts that started in October churned (a weak cohort).
"""

import pytest

import config
import orchestrator
from data.generate_ecommerce import generate as generate_ecommerce
from data.generate_saas import generate as generate_saas
from tests.fakes import FakeLLM
from tests.saas_context import SAAS_CONTEXT
from tests.test_pipeline import CLEANING, ECOMMERCE_CONTEXT
from tools.registry import run_tool

OCT_NOV = {"period_a": "2026-10", "period_b": "2026-11"}


def build(tmp_path_factory, generate, context, cleaning):
    raw = tmp_path_factory.mktemp("raw")
    generate(raw)
    old = config.RUNS_DIR
    config.RUNS_DIR = tmp_path_factory.mktemp("runs")
    llm = FakeLLM([context, {"items": [{"issue_number": n, "explanation": "E."} for n in range(1, 40)]}, cleaning])
    s = orchestrator.start_run(raw)
    orchestrator.propose_semantics(s, llm)
    orchestrator.approve_semantics(s, s.context, s.context, auto=True)
    orchestrator.propose_quality(s, llm)
    for step in s.steps:
        step.status = "approved"
    orchestrator.apply_cleaning(s, auto=True)
    config.RUNS_DIR = old
    return s


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    return build(tmp_path_factory, generate_ecommerce, ECOMMERCE_CONTEXT, CLEANING)


@pytest.fixture(scope="module")
def saas(tmp_path_factory):
    return build(tmp_path_factory, generate_saas, SAAS_CONTEXT, {"steps": [], "not_fixed": []})


def tool(s, name, **args):
    r = run_tool(name, args, s.context, s.db_path)
    assert r.error == "", r.error
    return r


def test_is_it_real_picks_the_right_test(shop):
    pune = tool(shop, "check_change", metric="revenue", filters={"city": "Pune"}, **OCT_NOV).summary
    assert pune["significant"] and pune["verdict"].startswith("clear") and pune["ci_high"] < 0   # Pune: real
    total = tool(shop, "check_change", metric="revenue", **OCT_NOV).summary
    assert "day-by-day" in total["method"] and not total["significant"]       # overall: within daily swings
    orders = tool(shop, "check_change", metric="order_count", **OCT_NOV).summary
    assert orders["test"] == "Poisson rate test"
    aov = tool(shop, "check_change", metric="avg_order_value", **OCT_NOV).summary
    assert aov["test"] == "Welch t-test" and aov["n_a"] > 1000                # row by row, not per day


def test_calendar_explains_part_of_a_monthly_drop(shop):
    s = tool(shop, "calendar_check", metric="revenue", **OCT_NOV).summary
    assert s["days_a"] == 31 and s["days_b"] == 30
    assert s["per_day_pct_change"] > s["pct_change"]                          # per day, the drop is smaller
    assert s["calendar_effect_pct"] < 0


def test_mix_and_rate_add_up_and_outliers_rerun(shop):
    s = tool(shop, "mix_vs_rate", metric="avg_order_value", dimension="city", **OCT_NOV).summary
    assert s["mix_effect"] + s["rate_effect"] == pytest.approx(s["change"], abs=0.5)
    o = tool(shop, "outlier_effect", metric="revenue", **OCT_NOV).summary
    assert o["conclusion_holds"] and o["pct_change_with_all"] == pytest.approx(-6.42, abs=0.05)


def test_baseline_pareto_correlation_and_distribution(shop):
    assert tool(shop, "expected_range", metric="revenue", period="2026-11", history=4).summary["periods"] == 4
    p = tool(shop, "pareto", metric="revenue", dimension="city", period="2026-11")
    assert p.rows[-1]["cumulative_share_pct"] == pytest.approx(100, abs=0.01) and p.summary["segments_for_80pct"] >= 1
    c = tool(shop, "correlation", metric_x="revenue", metric_y="order_count", start="2026-06", end="2026-11",
             dimension="city").summary
    assert c["pearson_r"] > 0.9 and "not that one causes" in tool(
        shop, "correlation", metric_x="revenue", metric_y="order_count", start="2026-06", end="2026-11",
        dimension="city").note
    d = tool(shop, "distribution", column="orders.amount").summary
    assert "lopsided" in d["shape"] and d["p99"] > d["p95"] and d["unusual_values"] >= 0
    u = tool(shop, "unusual_points", metric="revenue", start="2026-06", end="2026-11", grain="day").summary
    assert u["unusual_points"] < 0.1 * u["points"]                            # strict: a few days, not dozens


def test_product_tools_find_the_weak_october_cohort(saas):
    r = tool(saas, "retention_cohort", table="product_usage", entity_column="account_id", start="2026-06",
             end="2026-11", periods=3, condition="sessions > 0").summary
    assert r["worst_cohort"] == "2026-10-01"                                   # the EMEA Starter churners
    a = tool(saas, "active_users", table="product_usage", entity_column="account_id", start="2026-06",
             end="2026-11", condition="sessions > 0")
    assert all(row["active"] == row["new"] + row["returning"] for row in a.rows)
    weekly = tool(saas, "check_change", metric="sessions", **OCT_NOV).summary
    assert "each date in the data" in weekly["method"]                         # weekly data: no zero-filled days
    monthly = tool(saas, "check_change", metric="mrr", **OCT_NOV).summary
    assert monthly["p_value"] is None and "earlier periods" in monthly["verdict"]


def test_funnel_counts_only_steps_in_order(tmp_path):
    import duckdb
    from schemas.context import DatasetContext
    db = tmp_path / "events.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE events (user_id VARCHAR, event VARCHAR, event_at DATE)")
        con.executemany("INSERT INTO events VALUES (?, ?, ?)", [
            ("u1", "signup", "2026-10-01"), ("u1", "trial", "2026-10-02"), ("u1", "paid", "2026-10-05"),
            ("u2", "signup", "2026-10-01"), ("u2", "trial", "2026-10-03"),
            ("u3", "signup", "2026-10-02"),
            ("u4", "trial", "2026-10-01"), ("u4", "signup", "2026-10-04")])    # trial before signup: not in order
    ctx = DatasetContext.model_validate({
        "domain_summary": "An app.", "default_grain": "day", "relationships": [], "metrics": [], "date_rules": [],
        "tables": [{"table": "events", "grain": "one row per event", "description": "Events", "time_column": "event_at"}],
        "columns": [{"table": "events", "column": c, "role": r, "description": c}
                    for c, r in (("user_id", "id"), ("event", "dimension"), ("event_at", "timestamp"))]})
    r = run_tool("funnel", {"table": "events", "entity_column": "user_id", "step_column": "event",
                            "steps": ["signup", "trial", "paid"], "start": "2026-10", "end": "2026-10"}, ctx, db)
    assert r.error == "", r.error
    assert [row["entities"] for row in r.rows] == [4, 2, 1]
    assert r.summary["biggest_drop_before"] == "trial"


def test_stats_results_get_readable_tables(shop):
    from dashboard.stats_tables import stats_table
    r = tool(shop, "check_change", metric="revenue", filters={"city": "Pune"}, **OCT_NOV)
    t = stats_table("t9", r, shop.context)
    assert t.title.startswith("Is the change real? Revenue (city = Pune)")
    assert [row[0] for row in t.rows][:3] == ["Change", "Likely range of the true difference, per day (95%)", "Verdict"]
    assert "p_value" not in str(t.rows) and t.sources == ["t9"]
    mix = stats_table("t3", tool(shop, "mix_vs_rate", metric="avg_order_value", dimension="city", **OCT_NOV), shop.context)
    assert mix.header[-2:] == ["Mix effect", "Rate effect"] and mix.rows[-1][0] == "Total"
