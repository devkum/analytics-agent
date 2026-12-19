"""
Day 7: the statistics engine (core/stats.py), the 'unusual values' data check and the cap action.

The expected numbers come from textbook values and Excel (T.DIST.2T, PERCENTILE.INC), so the
maths is checked against something other than itself.
"""

import random

import duckdb
import pytest

from core import stats
from core import dq_checks
from core.ingestion import profile_table
from core.issue_actions import action_sql, actions_for


def test_t_distribution_matches_the_tables():
    assert stats.t_two_sided_p(2.0, 10) == pytest.approx(0.0734, abs=1e-4)      # Excel: T.DIST.2T(2,10)
    assert stats.t_critical(10) == pytest.approx(2.228, abs=1e-3)               # the familiar 95% t value
    assert stats.t_critical(1000) == pytest.approx(1.962, abs=1e-3)             # close to the normal 1.96


def test_percentiles_skew_and_shape():
    values = [1, 2, 3, 4, 5, 6, 7, 8, 9, 100]
    d = stats.describe(values)
    assert d["median"] == 5.5 and d["p25"] == pytest.approx(3.25)                # Excel PERCENTILE.INC
    assert d["skew"] > 2 and "long tail of high values" in d["shape"] and "median" in d["shape"]
    assert "symmetric" in stats.describe([1, 2, 3, 4, 5, 6, 7])["shape"]


def test_outliers_need_both_rules_to_agree():
    random.seed(7)
    normal = [random.gauss(100, 10) for _ in range(200)]
    f = stats.outlier_fences(normal + [400, -150])
    assert f["outliers"] == 2                                                    # the two planted values only
    assert stats.outlier_fences(normal)["outliers"] == 0                         # a clean bell curve: none


def test_is_it_real_tests():
    # Late deliveries 5.3% -> 14.3% on 1,000 orders each: clearly real.
    p = stats.proportion_test(53, 1000, 143, 1000)
    assert p["p_value"] < 0.001 and p["verdict"].startswith("clear")
    # Orders per day 8,231 in 31 days vs 7,766 in 30 days: -2.5% a day, which random variation can produce.
    c = stats.count_test(8231, 7766, 31, 30)
    assert c["p_value"] > 0.05 and c["verdict"].startswith("could be noise")
    # Two groups with the same average: no difference found.
    w = stats.welch_test([10, 11, 9, 10, 12, 8], [10, 9, 11, 10, 8, 12])
    assert w["p_value"] > 0.5 and w["ci_low"] < 0 < w["ci_high"]


def test_expected_range_and_correlation():
    r = stats.expected_range([10, 11, 10.5, 9.8, 10.2, 10.7], 7.0)
    assert r["outside"] and "below" in r["verdict"]
    assert not stats.expected_range([10, 11, 10.5, 9.8, 10.2, 10.7], 10.4)["outside"]
    s = stats.spearman([1, 2, 3, 4, 5], [1, 4, 9, 16, 25])
    assert s["r"] == pytest.approx(1.0) and "positive" in s["strength"]


def test_unusual_values_check_and_cap_action():
    con = duckdb.connect()
    # 500 ordinary values around 100, plus two far outside them (but not placeholder-sized like 999999).
    random.seed(3)
    rows = [round(random.gauss(100, 10), 2) for _ in range(500)] + [250.0, -20.0]
    con.execute("CREATE TABLE orders (order_id VARCHAR, amount DOUBLE)")
    con.executemany("INSERT INTO orders VALUES (?, ?)", [(f"O{i}", v) for i, v in enumerate(rows)])
    issues = dq_checks.check_unusual_values(con, profile_table(con, "orders"))
    assert len(issues) == 1 and issues[0].rows_affected == 2                    # only the two planted values
    assert "cap" in actions_for(issues[0])
    sql = action_sql(issues[0], "cap", profile_table(con, "orders"), "70.0,130.0")
    capped = con.execute(sql.replace("{input}", "orders")).fetchall()
    assert len(capped) == 502 and max(v for _, v in capped) == 130.0           # every row kept, extremes limited


def test_lopsided_columns_use_log_fences():
    """Order values: many small, a few large. Large but normal values must not be flagged."""
    con = duckdb.connect()
    random.seed(5)
    con.execute("CREATE TABLE orders (order_id VARCHAR, amount DOUBLE)")
    con.executemany("INSERT INTO orders VALUES (?, ?)",
                    [(f"O{i}", round(random.lognormvariate(7, 0.8), 2)) for i in range(2000)])
    assert dq_checks.check_unusual_values(con, profile_table(con, "orders")) == []
