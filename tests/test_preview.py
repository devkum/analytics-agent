"""
Tests for the "Preview data" pop-up's queries (core/preview.py), on a small file of
300 rows, so a filter can match rows that are not among the first 100.
"""

from datetime import date

import duckdb
import pytest

from core.ingestion import profile_table
from core.preview import EMPTY, ColumnFilter, filter_kind, preview_rows, tick_list


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "p.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("""CREATE TABLE orders AS SELECT 'O' || r AS order_id,
            CASE WHEN r % 3 = 0 THEN 'Pune' WHEN r % 3 = 1 THEN 'Delhi' END AS city, r * 10.0 AS amount,
            TIMESTAMP '2026-10-01 18:30' + INTERVAL (r) DAY AS ordered_at FROM range(300) t(r)""")
    return path


def show(db, *filters):
    return preview_rows("orders", list(filters), db)


def test_first_100_rows_in_file_order(db):
    rows, matching = show(db)
    assert len(rows) == 100 and matching == 300 and rows["order_id"][0] == "O0"


def test_filters_search_the_whole_file(db):
    rows, matching = show(db, ColumnFilter("amount", "range", low=2500))
    assert matching == 50 and rows["order_id"][0] == "O250"        # row 251: not in the first 100


def test_each_kind_of_filter_and_combining_them(db):
    assert show(db, ColumnFilter("city", "values", values=["Pune"]))[1] == 100
    assert show(db, ColumnFilter("city", "values", values=["Pune", EMPTY]))[1] == 200
    assert show(db, ColumnFilter("order_id", "contains", text="o29"))[1] == 11     # O29 and O290 to O299
    day = ColumnFilter("ordered_at", "range", low=date(2026, 10, 1), high=date(2026, 10, 3))
    assert show(db, day)[1] == 3                                                   # all of 3 October counts
    assert show(db, day, ColumnFilter("city", "values", values=["Delhi"]))[1] == 1
    assert show(db, ColumnFilter("city", "values", values=[]), ColumnFilter("order_id", "contains"))[1] == 300


def test_typed_text_never_becomes_sql(db):
    assert show(db, ColumnFilter("order_id", "contains", text="'; DROP TABLE orders; --"))[1] == 0
    assert show(db)[1] == 300


def test_the_filter_fits_the_column(db):
    with duckdb.connect(str(db), read_only=True) as con:
        kinds = {c.name: filter_kind(c) for c in profile_table(con, "orders").columns}
    assert kinds == {"order_id": "contains", "city": "values", "amount": "range", "ordered_at": "range"}
    assert tick_list("orders", "city", db) == ["Delhi", "Pune", EMPTY]
