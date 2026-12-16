"""
Checks that the demo data really contains the story we planted. If someone
changes the generator and the story disappears, this test fails, so the demo
can't silently stop making sense.
"""

import duckdb
import pytest

from data.generate_ecommerce import generate


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    out = tmp_path_factory.mktemp("raw")
    generate(out)
    con = duckdb.connect()
    for name in ["orders", "products", "delivery"]:
        con.execute(f"CREATE TABLE {name} AS SELECT * FROM read_csv_auto('{out / (name + '.csv')}')")
    # A clean view of orders, so planted quality problems don't blur the story.
    con.execute("""
        CREATE VIEW good AS
        SELECT DISTINCT o.*, p.category FROM orders o JOIN products p USING (product_id)
        WHERE o.amount > 0 AND o.amount < 999999 AND o.city IS NOT NULL
    """)
    return con


def revenue(con, where=""):
    sql = f"SELECT month(order_date) AS m, SUM(amount) FROM good {where} GROUP BY 1"
    return dict(con.execute(sql).fetchall())


def test_november_revenue_is_below_october(con):
    by_month = revenue(con)
    assert by_month[11] < by_month[10]


def test_pune_electronics_falls_far_more_than_everything_else(con):
    pune_elec = revenue(con, "WHERE city = 'Pune' AND category = 'Electronics'")
    rest = revenue(con, "WHERE city <> 'Pune'")
    assert pune_elec[11] / pune_elec[10] < 0.5   # more than halved
    assert rest[11] / rest[10] > 0.95            # roughly flat elsewhere


def test_partner_dp03_gets_slow_in_november(con):
    sql = """
        SELECT partner_id, AVG(date_diff('hour', promised_at, delivered_at)) / 24 + 3
        FROM delivery WHERE month(promised_at) = 11 GROUP BY 1
    """
    avg_days = dict(con.execute(sql).fetchall())
    assert avg_days["DP03"] > 6
    assert avg_days["DP01"] < 4
