"""
core/cleaning.py: check, apply and undo cleaning steps. No AI in this file.

Claude proposes each cleaning step as one SELECT that reads from a
placeholder, {input}, meaning "the table as it is before this step". For
example:

    SELECT DISTINCT * FROM {input}                        -- remove exact duplicates
    SELECT * FROM {input} WHERE amount >= 0               -- drop negative amounts

Steps for the same table run in order, like formulas in a column where each
cell refers to the one above it:

    orders  ->  clean_orders_s1  ->  clean_orders_s2  ->  clean_orders (final)

The raw table is never changed. The final clean_<table> is what analysis
uses. Undoing a step is simple: mark it reverted and REBUILD every clean
table from the raw data, replaying only the steps still approved. Rebuilding
from scratch is slower than patching, but it can't leave things half-done,
and on tables of this size it takes about a second.
"""

from pathlib import Path

import duckdb

import config
from core import database, dq_checks, sql_guard
from core.ingestion import profile_table
from schemas.quality import CleaningProposal, CleaningStep, DateOrderRule, DQReport

INPUT = "{input}"
FLAG_PREFIX = "dq_flag_"   # Day 5: the only kind of column a cleaning step may add


def steps_from_proposal(proposal: CleaningProposal) -> list[CleaningStep]:
    """Turn Claude's proposal into tracked steps s1, s2, ..."""
    return [
        CleaningStep(
            step_id=f"s{i}", table=p.table, title=p.title, why=p.why,
            sql=p.sql.strip(), original_sql=p.sql.strip(), fixes_issues=p.fixes_issues,
        )
        for i, p in enumerate(proposal.steps, start=1)
    ]


def raw_tables(con: duckdb.DuckDBPyConnection) -> list[str]:
    return [t for t in database.list_tables(con) if not t.startswith(config.CLEAN_TABLE_PREFIX)]


def _columns_of(con, sql_or_table: str) -> list[str]:
    """Column names a query (or table) returns, without fetching any rows."""
    source = sql_or_table if sql_or_table.lstrip().upper().startswith(("SELECT", "WITH")) else f"SELECT * FROM {sql_or_table}"
    return [d[0] for d in con.execute(f"SELECT * FROM ({source}) LIMIT 0").description]


def check_step(step: CleaningStep, con: duckdb.DuckDBPyConnection, input_table: str | None = None) -> CleaningStep:
    """
    Check one step's SQL and measure its effect, WITHOUT writing anything.
    Fills step.error, or rows_before / rows_after / rows_changed.

    input_table: the table {input} stands for. Defaults to the raw table, so a
    preview shows the step's effect "if it ran alone on the raw data".
    """
    step.error = ""
    step.rows_before = step.rows_after = step.rows_changed = None
    tables = raw_tables(con)
    if step.table not in tables:
        step.error = f"Table '{step.table}' does not exist. Tables: {', '.join(tables)}."
        return step
    if INPUT not in step.sql:
        step.error = "The SQL must read from {input} (the table before this step), e.g. SELECT * FROM {input} WHERE ..."
        return step

    source = input_table or step.table
    sql = step.sql.replace(INPUT, source)
    guard = sql_guard.validate_sql(sql, database.get_catalog(con), add_limit=False)
    if not guard.ok:
        step.error = guard.error
        return step

    try:
        before_cols = _columns_of(con, source)
        after_cols = _columns_of(con, guard.sql)
        # Day 5: one checked exception to "same columns": a "keep and flag" step may add ONE
        # true/false column at the end, named dq_flag_..., marking the rows it found.
        flag = (len(after_cols) == len(before_cols) + 1 and after_cols[-1].lower().startswith(FLAG_PREFIX)
                and [c.lower() for c in before_cols] == [c.lower() for c in after_cols[:-1]])
        if flag:
            step.rows_before = con.execute(f"SELECT COUNT(*) FROM {source}").fetchone()[0]
            step.rows_after = con.execute(f"SELECT COUNT(*) FROM ({guard.sql})").fetchone()[0]
            step.rows_changed = con.execute(
                f'SELECT COUNT(*) FROM ({guard.sql}) WHERE "{after_cols[-1]}"').fetchone()[0]   # rows flagged
            return step
        if [c.lower() for c in before_cols] != [c.lower() for c in after_cols]:
            step.error = (
                f"A cleaning step must keep the same columns in the same order. "
                f"Before: {', '.join(before_cols)}. After: {', '.join(after_cols)}. "
                "Use SELECT * with WHERE, or SELECT * REPLACE (expression AS column) to fix values."
            )
            return step
        step.rows_before = con.execute(f"SELECT COUNT(*) FROM {source}").fetchone()[0]
        step.rows_after = con.execute(f"SELECT COUNT(*) FROM ({guard.sql})").fetchone()[0]
        # Rows that are in the input but not (identically) in the output: removed or modified.
        step.rows_changed = con.execute(
            f"SELECT COUNT(*) FROM (SELECT * FROM {source} EXCEPT ALL SELECT * FROM ({guard.sql}))"
        ).fetchone()[0]
    except duckdb.Error as e:
        step.error = f"The SQL failed to run: {str(e).splitlines()[0]}"
    return step


def preview_all(steps: list[CleaningStep], db_path: Path | None = None) -> list[CleaningStep]:
    with database.get_reader(db_path) as con:
        for step in steps:
            check_step(step, con)
    return steps


def edit_step(step: CleaningStep, new_sql: str, db_path: Path | None = None) -> CleaningStep:
    """You changed a step's SQL. It goes through exactly the same checks as Claude's SQL."""
    step.sql = new_sql.strip()
    if step.sql != step.original_sql and step.status in ("proposed", "approved"):
        step.status = "edited"
    with database.get_reader(db_path) as con:
        return check_step(step, con)


def rebuild(steps: list[CleaningStep], db_path: Path | None = None, logger=None) -> dict[str, dict]:
    """
    Throw away every clean_* table and rebuild them from the raw tables,
    running the accepted steps in order. Returns, per table, raw vs clean row counts.
    """
    with database.get_reader(db_path) as con:
        old = [t for t in database.list_tables(con) if t.startswith(config.CLEAN_TABLE_PREFIX)]
        tables = raw_tables(con)
    for t in old:
        database.drop_clean_table(t, db_path)

    current = {t: t for t in tables}  # which table holds the latest version of each raw table
    for step in steps:
        step.output_table = None
        if not step.accepted:
            continue
        with database.get_reader(db_path) as con:
            check_step(step, con, input_table=current.get(step.table))
        if step.error:
            if logger:
                logger.log("cleaning_step_failed", step=step.step_id, error=step.error)
            continue
        out = f"{config.CLEAN_TABLE_PREFIX}{step.table}_{step.step_id}"
        database.write_clean_table(out, step.sql.replace(INPUT, current[step.table]), db_path)
        step.output_table = out
        current[step.table] = out
        if logger:
            logger.log(
                "cleaning_step_applied", step=step.step_id, table=step.table, status=step.status,
                sql=step.sql, rows_before=step.rows_before, rows_after=step.rows_after, rows_changed=step.rows_changed,
            )

    # The final clean_<table> for EVERY raw table, so analysis always has one place to look.
    summary = {}
    for t in tables:
        rows = database.write_clean_table(f"{config.CLEAN_TABLE_PREFIX}{t}", f"SELECT * FROM {current[t]}", db_path)
        with database.get_reader(db_path) as con:
            raw_rows = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        summary[t] = {"raw_rows": raw_rows, "clean_rows": rows, "built_from": current[t]}
    if logger:
        logger.log("clean_tables_built", summary=summary)
    return summary


def revert(steps: list[CleaningStep], step_id: str, db_path: Path | None = None, logger=None) -> dict[str, dict]:
    """Undo one step: mark it reverted and rebuild without it (later steps are replayed)."""
    step = next(s for s in steps if s.step_id == step_id)
    step.status = "reverted"
    if logger:
        logger.log("cleaning_step_reverted", step=step_id)
    return rebuild(steps, db_path, logger)


def reapply(steps: list[CleaningStep], step_id: str, db_path: Path | None = None, logger=None) -> dict[str, dict]:
    """
    Change your mind the other way: a step you rejected or reverted is approved
    after all. Mark it accepted and rebuild, so it runs in its original place in the order.
    """
    step = next(s for s in steps if s.step_id == step_id)
    step.status = "edited" if step.sql != step.original_sql else "approved"
    if logger:
        logger.log("cleaning_step_reapplied", step=step_id)
    return rebuild(steps, db_path, logger)


def after_cleaning_report(db_path: Path | None = None, date_rules: list[DateOrderRule] | None = None) -> DQReport:
    """
    Run the SAME quality checks on the clean tables, for a before/after score.

    Trick: the checks recognise tables by name (order_id belongs to "orders"),
    so we copy each clean_<table> into a temporary in-memory database under its
    original name and check that copy. The real database is opened read-only.
    """
    path = str(db_path or config.DATABASE_PATH)
    with duckdb.connect() as mem:  # in memory, gone when the block ends
        mem.execute(f"ATTACH '{path}' AS src (READ_ONLY)")
        names = [r[0] for r in mem.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_catalog = 'src'"
        ).fetchall()]
        raw = [n for n in names if not n.startswith(config.CLEAN_TABLE_PREFIX)]
        for t in raw:
            source = f"{config.CLEAN_TABLE_PREFIX}{t}" if f"{config.CLEAN_TABLE_PREFIX}{t}" in names else t
            mem.execute(f"CREATE TABLE {t} AS SELECT * FROM src.{source}")
        mem.execute("DETACH src")
        profiles = [profile_table(mem, t) for t in raw]
        return dq_checks.run_all_checks(mem, profiles, date_rules)
