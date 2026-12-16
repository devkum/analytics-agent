"""
run_day1.py: the Day 1 milestone, all the pieces working together.

    python run_day1.py

It will:
  1. load every CSV in data/raw/ into DuckDB
  2. print a profile of every table
  3. run the data quality checks and print the report and score
  4. show the SQL guard approving one query and rejecting two
Everything it does is also written to runs/<run_id>/log.jsonl.
"""

import pandas as pd

import config
from core import database, dq_checks, ingestion
from core.logger import RunLogger
from core.sql_guard import validate_sql
from schemas.quality import DateOrderRule

pd.set_option("display.width", 160)
pd.set_option("display.max_colwidth", 60)

# Business rules the code can't guess on its own. On Day 2 the AI will
# propose rules like this from the data, and you will approve them.
DATE_RULES = [
    DateOrderRule(
        earlier_table="orders", earlier_column="order_date",
        later_table="delivery", later_column="delivered_at",
        join_column="order_id",
    ),
]


def heading(text: str) -> None:
    print("\n" + "=" * 78 + f"\n{text}\n" + "=" * 78)


def main() -> None:
    logger = RunLogger()
    logger.log("run_started", step="day1")

    # 1. Load -----------------------------------------------------------------
    heading("1. LOADING CSV FILES INTO DUCKDB")
    tables = ingestion.load_csvs(config.RAW_DATA_DIR, logger=logger)
    print(f"Loaded {len(tables)} tables into {config.DATABASE_PATH.name}: {', '.join(tables)}")

    # 2. Profile --------------------------------------------------------------
    heading("2. TABLE PROFILES")
    profiles = ingestion.profile_all()
    for p in profiles:
        print(f"\n{p.table_name}: {p.row_count:,} rows, {len(p.columns)} columns")
        rows = [
            {
                "column": c.name,
                "type": c.data_type,
                "null %": c.null_pct,
                "distinct": c.distinct_count,
                "min": "" if c.min_value is None else str(c.min_value),
                "max": "" if c.max_value is None else str(c.max_value),
                "examples": ", ".join(str(v) for v in c.sample_values[:3]),
            }
            for c in p.columns
        ]
        print(pd.DataFrame(rows).to_string(index=False))
        logger.log("table_profiled", table=p.table_name, rows=p.row_count)

    # 3. Data quality ---------------------------------------------------------
    heading("3. DATA QUALITY REPORT")
    with database.get_reader() as con:
        report = dq_checks.run_all_checks(con, profiles, DATE_RULES, logger=logger)

    order = {"high": 0, "medium": 1, "low": 2}
    issues = sorted(report.issues, key=lambda i: (order[i.severity], -i.rows_affected))
    print(pd.DataFrame(
        [
            {
                "severity": i.severity,
                "check": i.check,
                "table.column": f"{i.table}.{i.column or '*'}",
                "rows": i.rows_affected,
                "%": i.pct_affected,
                "examples": ", ".join(i.example_values[:2]),
            }
            for i in issues
        ]
    ).to_string(index=False))
    print("\nIn plain English:")
    for i in issues:
        print(f"  [{i.severity}] {i.description}")
    print(f"\nChecks run: {len(report.checks_run)}   Issues found: {len(report.issues)}")
    print(f"Quality score: {report.quality_score} / 100   by table: {report.score_by_table}")

    # 4. SQL guard ------------------------------------------------------------
    heading("4. SQL GUARD DEMO")
    with database.get_reader() as con:
        catalog = database.get_catalog(con)

        good_sql = """
            SELECT strftime(order_date, '%Y-%m') AS month,
                   COUNT(*) AS orders,
                   ROUND(SUM(amount)) AS revenue
            FROM orders
            WHERE order_date >= DATE '2026-10-01'
            GROUP BY month ORDER BY month
        """
        check = validate_sql(good_sql, catalog)
        print(f"APPROVED. The guard added a LIMIT and returned:\n  {check.sql}\n")
        print(con.execute(check.sql).df().to_string(index=False))
        print("(Raw data, before cleaning: duplicates and bad rows are still in here.)")
        logger.log("guard_check", sql=good_sql, ok=True)

        for bad_sql in ["DROP TABLE orders", "SELECT revenue FROM orders"]:
            check = validate_sql(bad_sql, catalog)
            print(f"\nREJECTED: {bad_sql}\n  reason: {check.error}")
            logger.log("guard_check", sql=bad_sql, ok=False, error=check.error)

    logger.log("run_finished", step="day1")
    print(f"\nRun log written to {logger.path.relative_to(config.PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
