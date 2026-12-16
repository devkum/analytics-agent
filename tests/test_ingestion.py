"""
Tests for loading, profiling and the gated writer, using a temporary folder
(tmp_path is a fresh empty folder pytest creates for each test).
"""

import duckdb
import pytest

from core import database, ingestion


@pytest.fixture
def db(tmp_path):
    """Write two small CSVs, load them, and return the database path."""
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    (csv_dir / "Sales Data.csv").write_text("sale_id,region,amount\nS1,North,10.5\nS2,,20\nS3,South,30\n")
    (csv_dir / "regions.csv").write_text("region,manager\nNorth,Asha\nSouth,Ben\n")
    db_path = tmp_path / "test.duckdb"
    ingestion.load_csvs(csv_dir, db_path)
    return db_path


def test_csvs_become_tables_with_safe_names(db):
    with database.get_reader(db) as con:
        assert database.get_catalog(con) == {
            "sales_data": {"sale_id", "region", "amount"},
            "regions": {"region", "manager"},
        }


def test_profile_counts_rows_nulls_and_range(db):
    profiles = {p.table_name: p for p in ingestion.profile_all(db)}
    sales = profiles["sales_data"]
    assert sales.row_count == 3
    region = next(c for c in sales.columns if c.name == "region")
    assert region.null_count == 1
    amount = next(c for c in sales.columns if c.name == "amount")
    assert (amount.min_value, amount.max_value) == (10.5, 30.0)


def test_reader_cannot_write(db):
    with database.get_reader(db) as con:
        with pytest.raises(duckdb.Error):
            con.execute("DELETE FROM sales_data")


def test_writer_creates_clean_table_and_leaves_raw_untouched(db):
    rows = database.write_clean_table("clean_sales", "SELECT * FROM sales_data WHERE region IS NOT NULL", db)
    assert rows == 2
    with database.get_reader(db) as con:
        assert con.execute("SELECT COUNT(*) FROM sales_data").fetchone()[0] == 3  # raw unchanged


def test_writer_refuses_non_clean_names_and_unsafe_sql(db):
    with pytest.raises(ValueError, match="clean_"):
        database.write_clean_table("sales_data", "SELECT 1", db)
    with pytest.raises(ValueError, match="SQL guard"):
        database.write_clean_table("clean_x", "DELETE FROM sales_data", db)
