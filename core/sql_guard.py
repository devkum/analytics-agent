"""
core/sql_guard.py: checks any SQL before it is allowed to run.

Later, the AI will write SQL. AI-written SQL can be wrong (a column that does
not exist) or dangerous (DELETE, DROP, reading files from the computer). So
every query passes through validate_sql() first. Analogy: a reviewer who reads
every query before it touches the database and sends back a clear reason when
it is rejected.

How it works: sqlglot "parses" the SQL text, i.e. turns it into a tree of parts
(SELECT, FROM, the columns, the functions...). We then inspect that tree
instead of searching the text for words, which is much harder to fool. For
example, a text search for "DROP" would wrongly block a column named
"dropoff_city", and could be tricked by odd spacing or comments.

The rules:
  1. Exactly one statement (no "SELECT ...; DROP TABLE ...").
  2. It must be a query that reads: SELECT, WITH ... SELECT, or UNION of SELECTs.
  3. Nothing that writes or changes settings anywhere inside it
     (INSERT, UPDATE, DELETE, DROP, CREATE, ALTER, COPY, ATTACH, PRAGMA, SET, ...).
  4. No functions that read files or the system (read_csv, read_parquet, glob, getenv, ...).
  5. Every table must exist in the database.
  6. Every column must exist in the tables it comes from.
  7. If there is no LIMIT, add one, so a query can't return millions of rows.

This guard is one of several safety layers. The analysis connection is also
read-only, so even if something slipped past here, the database refuses writes.
"""

import sqlglot
from pydantic import BaseModel
from sqlglot import exp

import config


class GuardResult(BaseModel):
    """The verdict on one SQL query."""

    ok: bool                  # True means safe to run
    sql: str = ""             # the query to actually run (with LIMIT added if needed)
    error: str = ""           # if rejected, a reason written so the AI can fix its query
    tables_used: list[str] = []


# Statement types that change data, the database, or settings. Looked up by
# name so the list keeps working across sqlglot versions.
FORBIDDEN_NODE_NAMES = [
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "TruncateTable",
    "Copy", "Attach", "Detach", "Pragma", "Set", "Install", "Use", "Command",
]
FORBIDDEN_NODES = tuple(getattr(exp, name) for name in FORBIDDEN_NODE_NAMES if hasattr(exp, name))

# Function names (or name beginnings) that reach outside the database.
BLOCKED_FUNCTION_PREFIXES = (
    "read_", "glob", "sniff_csv", "parquet_", "getenv", "query", "load", "install",
    "duckdb_", "pragma_", "current_setting", "sqlite_", "postgres_", "mysql_",
    "iceberg_", "delta_", "http",
)

# The kinds of statement we accept at the top.
ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)


def reject(message: str) -> GuardResult:
    return GuardResult(ok=False, error=message)


def function_name(node: exp.Func) -> str:
    """The lower-case name of a SQL function in the tree, e.g. 'sum' or 'read_csv'."""
    if isinstance(node, exp.Anonymous):  # a function sqlglot doesn't know by name
        return str(node.name).lower()
    return node.sql_name().lower()


def validate_sql(
    sql: str,
    catalog: dict[str, set[str]],
    max_rows: int = config.MAX_QUERY_ROWS,
    add_limit: bool = True,
) -> GuardResult:
    """
    Check one SQL query against the rules above.

    catalog: the real tables and their columns, e.g. {"orders": {"order_id", "amount"}}
             (get it with core.database.get_catalog).
    """
    catalog = {t.lower(): {c.lower() for c in cols} for t, cols in catalog.items()}

    # --- Rule 1 and 2: parse it, exactly one reading statement ---------------
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.ParseError as e:
        return reject(f"The SQL could not be parsed: {str(e).splitlines()[0]}")

    if len(statements) != 1:
        return reject(f"Exactly one statement is allowed, found {len(statements)}.")
    tree = statements[0]

    if not isinstance(tree, ALLOWED_ROOTS):
        return reject(f"Only SELECT queries are allowed, this is a {tree.key.upper()} statement.")

    # --- Rule 3: nothing that writes, anywhere inside -------------------------
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            return reject(f"{type(node).__name__.upper()} is not allowed; queries may only read data.")

    # --- Rule 4: no file or system functions ----------------------------------
    for func in tree.find_all(exp.Func):
        name = function_name(func)
        if name.startswith(BLOCKED_FUNCTION_PREFIXES):
            return reject(f"The function {name}() is not allowed; query the loaded tables instead.")

    # --- Rule 5: every table must exist ---------------------------------------
    # Names defined inside the query itself (WITH x AS (...)) are not real tables.
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    subquery_aliases = {sq.alias.lower() for sq in tree.find_all(exp.Subquery) if sq.alias}
    derived_names = cte_names | subquery_aliases

    alias_to_table: dict[str, str] = {}  # e.g. {"o": "orders", "orders": "orders"}
    tables_used: list[str] = []
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            # Something like FROM read_csv('file.csv') or FROM range(10): a function, not a table.
            return reject("Only loaded tables can appear in FROM, not functions.")
        name = table.name.lower()
        if name in cte_names:
            derived_names.add(table.alias_or_name.lower())   # WITH act AS (...) ... FROM act AS a: 'a' is derived too
            continue
        if name not in catalog:
            known = ", ".join(sorted(catalog)) or "(none)"
            return reject(f"Table '{table.name}' does not exist. Available tables: {known}.")
        alias_to_table[table.alias_or_name.lower()] = name
        if name not in tables_used:
            tables_used.append(name)

    # --- Rule 6: every column must exist --------------------------------------
    # Names given with AS (e.g. SUM(amount) AS revenue) can be reused in ORDER BY.
    output_aliases = {a.alias.lower() for a in tree.find_all(exp.Alias)}
    columns_in_scope = set().union(*(catalog[t] for t in tables_used)) if tables_used else set()

    for column in tree.find_all(exp.Column):
        if isinstance(column.this, exp.Star):  # o.* is fine
            continue
        col = column.name.lower()
        qualifier = column.table.lower()

        if qualifier:
            # A column written as alias.column, e.g. o.amount
            if qualifier in derived_names:
                continue  # comes from a sub-query we built; it was checked there
            if qualifier not in alias_to_table:
                return reject(f"'{column.table}' in '{column.sql()}' is not a table or alias in this query.")
            real_table = alias_to_table[qualifier]
            if col not in catalog[real_table]:
                known = ", ".join(sorted(catalog[real_table]))
                return reject(f"Column '{column.name}' does not exist in table '{real_table}'. Its columns are: {known}.")
        else:
            # A plain column name: must belong to one of the tables used, or be an alias.
            if col in columns_in_scope or col in output_aliases:
                continue
            if derived_names:
                continue  # may come from a WITH/sub-query output; can't be sure, so allow
            known = ", ".join(sorted(columns_in_scope)) or "(none)"
            return reject(f"Column '{column.name}' does not exist in the tables used. Available columns: {known}.")

    # --- Rule 7: make sure there is a LIMIT -----------------------------------
    if add_limit:
        limit = tree.args.get("limit")
        if limit is None:
            tree = tree.limit(max_rows)
        else:
            value = limit.expression
            if isinstance(value, exp.Literal) and value.is_int and int(value.this) > max_rows:
                tree = tree.limit(max_rows)

    return GuardResult(ok=True, sql=tree.sql(dialect="duckdb"), tables_used=tables_used)
