"""
core/database.py: the only place that opens connections to the DuckDB database.

DuckDB is a small analytics database that lives in a single file
(analytics.duckdb). No server to install: Python opens the file directly.

There are two ways in, on purpose:

1. get_reader(): a READ-ONLY connection. All analysis uses this one. Even if a
   harmful query got past the SQL guard, the database itself would refuse to
   change anything. Analogy: a "view only" link to a shared spreadsheet.

2. write_clean_table(): the ONLY way to write after the raw data is loaded.
   It can only create new tables whose names start with "clean_", and only
   from a SELECT that passed the SQL guard. Raw tables are never modified, so
   you can always compare "before" and "after" cleaning.

(The raw CSV loading in core/ingestion.py is the one other writer; it runs
once, at the start, before any AI is involved.)
"""

from pathlib import Path

import duckdb

import config
from core import sql_guard


def get_reader(db_path: Path | None = None) -> duckdb.DuckDBPyConnection:
    """Open the database in read-only mode."""
    return duckdb.connect(str(db_path or config.DATABASE_PATH), read_only=True)


def get_catalog(con: duckdb.DuckDBPyConnection) -> dict[str, set[str]]:
    """
    List every table and its columns, e.g. {"orders": {"order_id", "amount", ...}}.
    The SQL guard uses this to reject queries that mention tables or columns
    that don't exist.
    """
    rows = con.execute(
        """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = 'main'
        """
    ).fetchall()
    catalog: dict[str, set[str]] = {}
    for table, column in rows:
        catalog.setdefault(table.lower(), set()).add(column.lower())
    return catalog


def write_clean_table(table_name: str, select_sql: str, db_path: Path | None = None) -> int:
    """
    Create (or replace) a table named clean_<something> from a SELECT query.
    Returns the number of rows in the new table.

    Two gates protect the raw data:
      - the name must start with "clean_"
      - the SELECT must pass the SQL guard (one read-only SELECT, real columns)
    """
    if not table_name.startswith(config.CLEAN_TABLE_PREFIX):
        raise ValueError(f"Refused: can only write tables starting with '{config.CLEAN_TABLE_PREFIX}', got '{table_name}'.")
    if not table_name.replace("_", "").isalnum():
        raise ValueError(f"Refused: table name '{table_name}' may only use letters, digits and underscores.")

    path = str(db_path or config.DATABASE_PATH)

    # Check the SELECT against the current tables, using a read-only connection.
    with duckdb.connect(path, read_only=True) as reader:
        catalog = get_catalog(reader)
    check = sql_guard.validate_sql(select_sql, catalog, add_limit=False)
    if not check.ok:
        raise ValueError(f"Refused by SQL guard: {check.error}")

    # Only now open a writable connection, run one CREATE TABLE ... AS SELECT, and close.
    with duckdb.connect(path) as writer:
        writer.execute(f"CREATE OR REPLACE TABLE {table_name} AS {check.sql}")
        return writer.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]


def drop_clean_table(table_name: str, db_path: Path | None = None) -> None:
    """Delete a clean_* table (used to undo cleaning). Refuses any other name, so raw data can't be dropped."""
    if not table_name.startswith(config.CLEAN_TABLE_PREFIX) or not table_name.replace("_", "").isalnum():
        raise ValueError(f"Refused: can only drop tables starting with '{config.CLEAN_TABLE_PREFIX}', got '{table_name}'.")
    with duckdb.connect(str(db_path or config.DATABASE_PATH)) as writer:
        writer.execute(f"DROP TABLE IF EXISTS {table_name}")


def list_tables(con: duckdb.DuckDBPyConnection) -> list[str]:
    return [row[0] for row in con.execute("SHOW TABLES").fetchall()]
