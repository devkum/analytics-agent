"""
core/ingestion.py: load CSV files into DuckDB and profile every column.

No AI here. Reading a file and counting empty cells has exactly one correct
answer, so plain code does it. This is the "first look at the data" an analyst
does before any analysis: how many rows, what types, how many blanks, what
range of values.
"""

from pathlib import Path

import duckdb

import config
from core.database import get_reader
from schemas.context import ColumnProfile, TableProfile


def table_name_from_file(path: Path) -> str:
    """orders.csv -> orders. Spaces and dashes become underscores so SQL accepts the name."""
    name = path.stem.lower().replace(" ", "_").replace("-", "_")
    return "".join(ch for ch in name if ch.isalnum() or ch == "_")


def load_csvs(csv_dir: Path, db_path: Path | None = None, logger=None) -> list[str]:
    """
    Load every .csv file in csv_dir into its own table. Returns the table names.

    Loading replaces any table of the same name, so re-running is safe.
    DuckDB's read_csv_auto looks at the file and guesses each column's type
    (number, date, text) on its own.
    """
    db_path = Path(db_path or config.DATABASE_PATH)
    csv_files = sorted(Path(csv_dir).glob("*.csv"))
    if not csv_files:
        raise FileNotFoundError(f"No CSV files found in {csv_dir}. Did you run the data generator?")

    loaded = []
    # "with" closes the connection automatically at the end of the block.
    with duckdb.connect(str(db_path)) as con:
        for csv_path in csv_files:
            table = table_name_from_file(csv_path)
            # The "?" is a placeholder: DuckDB inserts the file path safely.
            con.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM read_csv_auto(?)", [str(csv_path)])
            rows = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            loaded.append(table)
            if logger:
                logger.log("table_loaded", table=table, file=csv_path.name, rows=rows)
    return loaded


def profile_table(con: duckdb.DuckDBPyConnection, table: str) -> TableProfile:
    """Build a TableProfile: row count, and per column the type, nulls, distinct values, min, max, samples."""
    row_count = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    columns = con.execute(f"DESCRIBE {table}").fetchall()  # one row per column: (name, type, ...)

    profiles = []
    for column_name, data_type, *_ in columns:
        col = f'"{column_name}"'  # double quotes let SQL handle any column name safely
        null_count, distinct_count = con.execute(
            f"SELECT COUNT(*) - COUNT({col}), COUNT(DISTINCT {col}) FROM {table}"
        ).fetchone()

        # Min and max only make sense for numbers and dates, not free text.
        min_value = max_value = None
        if is_numeric_type(data_type) or is_date_type(data_type):
            min_value, max_value = con.execute(f"SELECT MIN({col}), MAX({col}) FROM {table}").fetchone()

        samples = [
            row[0]
            for row in con.execute(
                f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL LIMIT {config.PROFILE_SAMPLE_VALUES}"
            ).fetchall()
        ]

        profiles.append(
            ColumnProfile(
                name=column_name,
                data_type=data_type,
                null_count=null_count,
                null_pct=round(100 * null_count / row_count, 2) if row_count else 0.0,
                distinct_count=distinct_count,
                min_value=min_value,
                max_value=max_value,
                sample_values=samples,
            )
        )
    return TableProfile(table_name=table, row_count=row_count, columns=profiles)


def profile_all(db_path: Path | None = None) -> list[TableProfile]:
    """
    Profile every raw table in the database, using a read-only connection.
    Tables made by cleaning (clean_...) are skipped: they are outputs, not inputs.
    """
    with get_reader(db_path) as con:
        tables = [row[0] for row in con.execute("SHOW TABLES").fetchall()]
        return [profile_table(con, t) for t in tables if not t.startswith(config.CLEAN_TABLE_PREFIX)]


# Small helpers to recognise column types by name.
NUMERIC_TYPES = (
    "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "DOUBLE", "FLOAT", "REAL", "DECIMAL",
    "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT",
)


def is_numeric_type(data_type: str) -> bool:
    return data_type.upper().startswith(NUMERIC_TYPES)


def is_date_type(data_type: str) -> bool:
    return data_type.upper().startswith(("DATE", "TIMESTAMP"))
