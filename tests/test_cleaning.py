"""
Tests for cleaning: the checks on each step, applying, editing and reverting,
the before/after quality score, and the two agents (with FakeLLM).
"""

import pytest

from agents.quality_agent import explain_issues
from agents.transform_agent import propose_cleaning
from core import cleaning, database, dq_checks
from core.ingestion import profile_all
from schemas.context import DatasetContext
from schemas.quality import CleaningStep, DateOrderRule
from tests.conftest import context_dict, make_db
from tests.fakes import FakeLLM

MESSY = [
    ("O1", "P1", "Pune", 100.0, "delivered", "2026-10-01"),     # exact duplicate of O1
    ("O11", "P1", "Pune", -40.0, "delivered", "2026-11-06"),    # negative amount
    ("O12", "P2", None, 80.0, "delivered", "2026-11-07"),       # missing city
    ("O13", "P9", "Delhi", 60.0, "delivered", "2026-11-08"),    # product P9 doesn't exist
]


@pytest.fixture
def messy_db(tmp_path):
    return make_db(tmp_path / "messy.duckdb", extra_orders=MESSY)


def step(step_id, sql, table="orders", status="approved"):
    return CleaningStep(step_id=step_id, table=table, title=step_id, why="", sql=sql, original_sql=sql, status=status)


def count(db, table):
    with database.get_reader(db) as con:
        return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# --- Checking a single step ---------------------------------------------------

def test_preview_measures_rows_without_writing(messy_db):
    s = step("s1", "SELECT DISTINCT * FROM {input}")
    with database.get_reader(messy_db) as con:  # read-only: preview can't write
        cleaning.check_step(s, con)
    assert s.error == ""
    assert (s.rows_before, s.rows_after, s.rows_changed) == (14, 13, 1)


def test_fixing_values_counts_as_changed_rows(messy_db):
    s = step("s1", "SELECT * REPLACE (COALESCE(city, 'Unknown') AS city) FROM {input}")
    with database.get_reader(messy_db) as con:
        cleaning.check_step(s, con)
    assert s.rows_after == s.rows_before and s.rows_changed == 1


@pytest.mark.parametrize("sql, message", [
    ("SELECT * FROM orders WHERE amount > 0", "{input}"),                  # no placeholder
    ("SELECT order_id FROM {input}", "same columns"),                     # drops columns
    ("DELETE FROM {input} WHERE amount < 0", "Only SELECT"),               # writes
    ("SELECT * FROM {input} WHERE amont > 0", "does not exist"),           # typo
])
def test_bad_steps_are_rejected_with_a_reason(messy_db, sql, message):
    s = step("s1", sql)
    with database.get_reader(messy_db) as con:
        cleaning.check_step(s, con)
    assert message in s.error


# --- Applying, editing, reverting ----------------------------------------------

def test_rebuild_chains_steps_and_never_touches_raw(messy_db):
    steps = [
        step("s1", "SELECT DISTINCT * FROM {input}"),
        step("s2", "SELECT * FROM {input} WHERE amount >= 0"),
        step("s3", "SELECT * FROM {input} WHERE amount > 1000000", status="rejected"),  # ignored
    ]
    summary = cleaning.rebuild(steps, messy_db)

    assert summary["orders"] == {"raw_rows": 14, "clean_rows": 12, "built_from": "clean_orders_s2"}
    assert summary["products"]["built_from"] == "products"  # no steps: copied as is
    assert count(messy_db, "orders") == 14                  # raw untouched
    assert steps[1].rows_before == 13                       # s2 ran on s1's output
    assert steps[2].output_table is None


def test_revert_rebuilds_without_the_step(messy_db):
    steps = [step("s1", "SELECT DISTINCT * FROM {input}"), step("s2", "SELECT * FROM {input} WHERE amount >= 0")]
    cleaning.rebuild(steps, messy_db)
    summary = cleaning.revert(steps, "s1", messy_db)

    assert steps[0].status == "reverted"
    assert summary["orders"]["clean_rows"] == 13  # duplicate is back, negative still removed
    with database.get_reader(messy_db) as con:
        tables = database.list_tables(con)
    assert "clean_orders_s1" not in tables


def test_reapply_brings_a_skipped_step_back_in_its_place(messy_db):
    steps = [step("s1", "SELECT DISTINCT * FROM {input}"), step("s2", "SELECT * FROM {input} WHERE amount >= 0")]
    steps[0].status = "rejected"
    cleaning.rebuild(steps, messy_db)
    summary = cleaning.reapply(steps, "s1", messy_db)

    assert steps[0].status == "approved" and steps[0].output_table == "clean_orders_s1"
    assert summary["orders"]["built_from"] == "clean_orders_s2"  # s1 then s2, original order kept


def test_edited_sql_is_checked_again(messy_db):
    s = step("s1", "SELECT DISTINCT * FROM {input}", status="proposed")
    cleaning.edit_step(s, "SELECT * FROM {input}; DROP TABLE orders", messy_db)
    assert s.status == "edited" and "one statement" in s.error

    cleaning.edit_step(s, "SELECT * FROM {input} WHERE amount >= 0", messy_db)
    assert s.error == "" and s.rows_changed == 1


def test_a_step_that_fails_is_skipped_not_applied(messy_db):
    steps = [step("s1", "SELECT * FROM {input} WHERE nope > 0")]
    summary = cleaning.rebuild(steps, messy_db)
    assert steps[0].error and steps[0].output_table is None
    assert summary["orders"]["clean_rows"] == 14


def test_writer_refuses_to_drop_raw_tables(messy_db):
    with pytest.raises(ValueError):
        database.drop_clean_table("orders", messy_db)


def test_quality_score_improves_after_cleaning(messy_db):
    rules = [DateOrderRule(earlier_table="orders", earlier_column="order_date",
                           later_table="delivery", later_column="delivered_at", join_column="order_id")]
    with database.get_reader(messy_db) as con:
        before = dq_checks.run_all_checks(con, profile_all(messy_db), rules)
    cleaning.rebuild([
        step("s1", "SELECT DISTINCT * FROM {input}"),
        step("s2", "SELECT * FROM {input} WHERE amount >= 0"),
        step("s3", "SELECT * REPLACE (COALESCE(city, 'Unknown') AS city) FROM {input}"),
        step("s4", "SELECT * FROM {input} WHERE product_id IN (SELECT product_id FROM products)"),
    ], messy_db)
    after = cleaning.after_cleaning_report(messy_db, rules)

    assert before.quality_score < 100
    assert after.issues == [] and after.quality_score == 100.0


# --- The two agents, with a fake Claude ----------------------------------------------

def test_agents_explain_and_propose(messy_db):
    with database.get_reader(messy_db) as con:
        report = dq_checks.run_all_checks(con, profile_all(messy_db))
    n = len(report.issues)
    context = DatasetContext.model_validate(context_dict())

    explain_llm = FakeLLM([{"items": [{"issue_number": i, "explanation": f"meaning {i}"} for i in range(1, n + 1)]}])
    explain_issues(report, context, explain_llm)
    assert all(i.explanation.startswith("meaning") for i in report.issues)
    # The prompt carries code's exact counts; Claude is told not to recount.
    assert "rows (" in explain_llm.prompts[0]

    proposal = {
        "steps": [
            {"table": "orders", "title": "Remove duplicates", "why": "double counting",
             "sql": "SELECT DISTINCT * FROM {input}", "fixes_issues": [1]},
            {"table": "orders", "title": "Broken step", "why": "", "sql": "SELECT * FROM orders", "fixes_issues": [2]},
        ],
        "not_fixed": [{"issue_number": 3, "reason": "could be refunds"}],
    }
    steps, _ = propose_cleaning(report, context, profile_all(messy_db), FakeLLM([proposal]), db_path=messy_db)
    assert steps[0].rows_changed == 1 and steps[0].error == ""
    assert "{input}" in steps[1].error          # shown to you with the reason, not silently dropped
    assert all(s.status == "proposed" for s in steps)  # nothing approved until you say so
