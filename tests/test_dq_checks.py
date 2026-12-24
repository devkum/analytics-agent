"""
Tests for core/dq_checks.py, on tiny hand-made tables where we know the
right answer in advance (like checking a formula on a 5-row example).
"""

import duckdb
import pytest

from core import dq_checks
from core.ingestion import profile_table
from schemas.quality import DateOrderRule


@pytest.fixture
def con():
    """A throwaway in-memory database with small, deliberately messy tables."""
    con = duckdb.connect()  # no file name = lives in memory only, gone after the test
    con.execute("""
        CREATE TABLE products AS SELECT * FROM (VALUES
            ('P1', 'Toys', 10.0),
            ('P2', 'Books', 20.0)
        ) t(product_id, category, price)
    """)
    con.execute("""
        CREATE TABLE orders AS SELECT * FROM (VALUES
            ('O1', 'P1', 'Pune',  100.0, DATE '2026-10-01'),
            ('O2', 'P2', NULL,    200.0, DATE '2026-10-02'),   -- missing city
            ('O3', 'P9', 'Delhi', 150.0, DATE '2026-10-03'),   -- unknown product P9
            ('O4', 'P1', 'Delhi', -50.0, DATE '2026-10-04'),   -- negative amount
            ('O5', 'P2', 'Pune',  120.0, DATE '2026-10-05'),
            ('O5', 'P2', 'Pune',  120.0, DATE '2026-10-05')    -- exact duplicate of the row above
        ) t(order_id, product_id, city, amount, order_date)
    """)
    con.execute("""
        CREATE TABLE delivery AS SELECT * FROM (VALUES
            ('O1', TIMESTAMP '2026-10-03 10:00'),
            ('O2', TIMESTAMP '2026-09-30 10:00')               -- delivered before it was ordered
        ) t(order_id, delivered_at)
    """)
    yield con
    con.close()


def profiles_for(con, *tables):
    return [profile_table(con, t) for t in tables]


def test_nulls_are_counted(con):
    issues = dq_checks.check_nulls(con, profile_table(con, "orders"))
    assert len(issues) == 1
    assert issues[0].column == "city"
    assert issues[0].rows_affected == 1


def test_exact_duplicate_rows_are_counted(con):
    issues = dq_checks.check_duplicate_rows(con, profile_table(con, "orders"))
    assert issues[0].rows_affected == 1  # one extra copy of O5


def test_duplicate_keys_ignore_exact_copies(con):
    # O5 appears twice but both rows are identical, which duplicate_rows already reports.
    assert dq_checks.check_duplicate_keys(con, profile_table(con, "orders")) == []


def test_duplicate_keys_find_same_id_with_different_details():
    con = duckdb.connect()
    con.execute("CREATE TABLE items AS SELECT 'I' || range AS item_id, range AS qty FROM range(100)")
    con.execute("INSERT INTO items VALUES ('I7', 999)")  # I7 now has two different versions
    issues = dq_checks.check_duplicate_keys(con, profile_table(con, "items"))
    assert issues[0].example_values == ["I7"]


def test_negative_values_are_found(con):
    issues = dq_checks.check_negative_values(con, profile_table(con, "orders"))
    assert issues[0].rows_affected == 1
    assert issues[0].example_values == ["-50.0"]


def test_orphan_product_is_found_and_owner_is_chosen_by_name(con):
    # Both orders.order_id and delivery.order_id are unique, but "orders" is
    # named after order_id, so orders owns it and delivery is checked against it.
    owners = dq_checks.owner_tables(con, profiles_for(con, "orders", "products", "delivery"))
    assert owners["order_id"] == "orders"
    assert owners["product_id"] == "products"

    issues = dq_checks.check_orphan_keys(con, profiles_for(con, "orders", "products", "delivery"))
    assert len(issues) == 1
    assert issues[0].table == "orders" and issues[0].column == "product_id"
    assert issues[0].example_values == ["P9"]


def test_date_order_across_tables(con):
    rule = DateOrderRule(
        earlier_table="orders", earlier_column="order_date",
        later_table="delivery", later_column="delivered_at", join_column="order_id",
    )
    issues = dq_checks.check_date_order(con, rule, profiles_for(con, "orders", "delivery"))
    assert issues[0].rows_affected == 1


def test_outliers_flag_placeholder_values():
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT range::DOUBLE AS amount FROM range(1, 1001)")  # 1..1000
    con.execute("INSERT INTO t VALUES (999999)")
    issues = dq_checks.check_outliers(con, profile_table(con, "t"))
    assert issues[0].rows_affected == 1


def test_clean_data_scores_100():
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT * FROM (VALUES ('A1', 1.0), ('A2', 2.0)) v(item_id, value)")
    report = dq_checks.run_all_checks(con, [profile_table(con, "t")])
    assert report.issues == []
    assert report.quality_score == 100.0
    assert len(report.checks_run) > 0  # checks ran, they just found nothing


def test_quality_score_formula(con):
    report = dq_checks.run_all_checks(con, profiles_for(con, "orders", "products"))
    # orders: 6 rows x 5 cols + products: 2 x 3 = 36 cells.
    # Issues: null city (medium 0.5) + duplicate row (high 1) + negative (medium 0.5) + orphan (high 1) = 3.0
    assert report.total_cells == 36
    assert report.weighted_bad_cells == 3.0
    assert report.quality_score == round(100 * (1 - 3.0 / 36), 2)


def payments(extra: str = ""):
    """1,000 orders, 20 of them paid in two parts, in the shape of the public Olist payments file."""
    con = duckdb.connect()
    con.execute(f"""CREATE TABLE payments AS
        SELECT 'O' || (CASE WHEN r < 1000 THEN r ELSE r - 1000 END) AS order_id,
               CASE WHEN r < 1000 THEN 1 ELSE 2 END AS payment_number, r * 1.5 AS amount FROM range(1020) t(r)""")
    if extra:
        con.execute(extra)
    return con


def test_an_id_that_repeats_with_line_numbers_is_not_a_duplicate():
    """An order paid in two parts has payment 1 and payment 2: the id repeats on purpose."""
    con = payments()
    profile = profile_table(con, "payments")
    assert dq_checks.line_number_column(con, profile, "order_id") == "payment_number"
    assert dq_checks.check_duplicate_keys(con, profile) == []
    assert dq_checks.owner_tables(con, [profile]) == {}      # and the table doesn't own order_id


def test_real_duplicates_are_still_found():
    # The same payment number twice for one order: the line number no longer explains the repeats.
    con = payments("INSERT INTO payments VALUES ('O1', 2, 999.0)")
    assert dq_checks.check_duplicate_keys(con, profile_table(con, "payments"))
    # A quantity is a whole number too, but it doesn't run 1, 2, 3 within each id.
    con = duckdb.connect()
    con.execute("CREATE TABLE orders AS SELECT 'O' || (r % 1000) AS order_id, (r % 7) + 1 AS quantity FROM range(1020) t(r)")
    assert dq_checks.check_duplicate_keys(con, profile_table(con, "orders"))[0].rows_affected == 20
