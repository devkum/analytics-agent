"""
core/dq_checks.py: fixed, repeatable data quality checks, plus a quality score.

No AI here. "How many rows have an empty city?" has one exact answer, and it
must be the same every time, so code counts it. The AI only EXPLAINS
each issue in business terms and suggests fixes; it never does the counting.

The checks are generic: they work on any tables, not just e-commerce. They
find what to check from the data itself (column types and names):

  nulls            empty cells in any column
  duplicate_rows   rows that are exact copies of another row
  duplicate_keys   the same id with different details (e.g. two versions of order O000123). Not
                   raised when a line number tells the rows apart: an order paid in two parts has
                   payment 1 and payment 2, which is how the table is meant to look
  negative_values  numbers below zero (may be valid, e.g. refunds, so medium severity)
  outliers         numbers wildly larger than almost all others (more than 5x the 99th percentile)
  unusual_values   statistically unusual numbers, by two standard rules that must agree:
                   beyond the IQR fences (Q1 - 3 x IQR, Q3 + 3 x IQR) and a robust z-score above 3.5.
                   These may be genuine (one huge order), so the issue says "check before removing";
                   the action "Cap at the 1st and 99th percentile" limits their pull without losing rows.
  future_dates     dates after today
  orphan_keys      ids that point at nothing (an order for a product that isn't in products)
  date_order       an "after" date before its "before" date (needs a rule you provide)

How "id" columns are recognised: the name ends in "_id". A table's first column
is treated as its key if it ends in "_id" and at least 95% of its values are
unique. When two tables share a key name, the one named after it owns it
(order_id belongs to orders). The semantic layer (AI + your review) confirms keys and joins.
"""

import math
from datetime import date

import duckdb

from core.ingestion import is_date_type, is_numeric_type
from schemas.context import TableProfile
from schemas.quality import DateOrderRule, DQIssue, DQReport

# How much each severity counts in the quality score.
SEVERITY_WEIGHTS = {"high": 1.0, "medium": 0.5, "low": 0.25}

EXAMPLES = 5  # how many example values to keep per issue


def q(name: str) -> str:
    """Wrap a name in double quotes so SQL accepts any column name."""
    return f'"{name}"'


def is_id_column(name: str) -> bool:
    return name.lower().endswith("_id")


def make_issue(check, table, column, severity, rows, total, examples, description,
               condition: str | None = None, key: str | None = None) -> DQIssue:
    return DQIssue(
        row_condition=condition,
        key_column=key,
        check=check,
        table=table,
        column=column,
        severity=severity,
        rows_affected=int(rows),
        pct_affected=round(100 * rows / total, 2) if total else 0.0,
        example_values=[str(v) for v in examples][:EXAMPLES],
        description=description,
    )


# ---------------------------------------------------------------------------
# Single-table checks
# ---------------------------------------------------------------------------

def check_nulls(con, profile: TableProfile) -> list[DQIssue]:
    issues = []
    for col in profile.columns:
        if col.null_count == 0:
            continue
        if is_id_column(col.name):
            severity = "high"    # a row without its id can't be joined or counted properly
        elif col.null_pct >= 1:
            severity = "medium"
        else:
            severity = "low"
        issues.append(make_issue(
            "nulls", profile.table_name, col.name, severity, col.null_count, profile.row_count, [],
            f"{col.null_count:,} rows ({col.null_pct}%) have no value in {col.name}.",
            condition=f"t.{q(col.name)} IS NULL",
        ))
    return issues


def check_duplicate_rows(con, profile: TableProfile) -> list[DQIssue]:
    t = profile.table_name
    distinct_rows = con.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT * FROM {t})").fetchone()[0]
    extra = profile.row_count - distinct_rows
    if extra == 0:
        return []
    # Group by every column: a group with more than one row is a set of exact copies.
    all_cols = ", ".join(q(c) for c in profile.column_names())
    first_col = q(profile.columns[0].name)
    examples = [r[0] for r in con.execute(
        f"SELECT {first_col} FROM {t} GROUP BY {all_cols} HAVING COUNT(*) > 1 LIMIT {EXAMPLES}"
    ).fetchall()]
    return [make_issue(
        "duplicate_rows", t, None, "high", extra, profile.row_count, examples,
        f"{extra:,} rows are exact copies of another row; they would be double counted.",
    )]


# How sure we want to be that a column is a line number before trusting it.
LINE_NUMBER_SHARE = 0.99      # share of ids whose lines must run 1, 2, 3...
MIN_REPEATED_IDS = 10         # with fewer repeated ids than this, a match could be luck


def line_number_column(con, profile: TableProfile, key: str) -> str | None:
    """
    The column that numbers the lines within each id, if there is one: payment_sequential in a
    payments table, line 1 and line 2 of an invoice. The id then repeats on purpose, and the
    row's real key is the pair (id, line number).

    Decided from the values, not the column's name. For a whole-number column, code checks that
      - no id has the same number twice, and
      - for at least 99% of all ids, and of the ids that repeat, the numbers run 1, 2, 3...
    A quantity or a price fails this, so a genuine duplicate id is still reported.
    """
    t, k = profile.table_name, q(key)
    for col in profile.columns:
        if col.name == key or is_id_column(col.name) or "INT" not in col.data_type.upper():
            continue
        c = q(col.name)
        repeated, clashes, in_order, repeated_in_order, ids = con.execute(f"""
            SELECT COUNT(*) FILTER (WHERE lines > 1),
                   COUNT(*) FILTER (WHERE different < lines),
                   COUNT(*) FILTER (WHERE runs),
                   COUNT(*) FILTER (WHERE runs AND lines > 1),
                   COUNT(*)
            FROM (SELECT COUNT(*) AS lines, COUNT(DISTINCT {c}) AS different,
                         MIN({c}) = 1 AND MAX({c}) = COUNT(*) AS runs
                  FROM (SELECT DISTINCT * FROM {t}) WHERE {k} IS NOT NULL GROUP BY {k})""").fetchone()
        if (repeated >= MIN_REPEATED_IDS and clashes == 0 and in_order >= LINE_NUMBER_SHARE * ids
                and repeated_in_order >= LINE_NUMBER_SHARE * repeated):
            return col.name
    return None


def key_column(con, profile: TableProfile) -> str | None:
    """
    The table's key (its "row id"): the first column, if its name ends in _id
    and at least 95% of rows have their own value. Exact duplicate rows are
    ignored when counting, since they are reported separately. Else None.
    An id whose rows are told apart by a line number is not a key on its own, so that is None too.
    """
    first = profile.columns[0]
    if not is_id_column(first.name) or profile.row_count == 0:
        return None
    distinct_rows = con.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT * FROM {profile.table_name})").fetchone()[0]
    if first.distinct_count < 0.95 * distinct_rows:
        return None
    if first.distinct_count < distinct_rows and line_number_column(con, profile, first.name):
        return None
    return first.name


def check_duplicate_keys(con, profile: TableProfile) -> list[DQIssue]:
    """Same id, different details. (Exact copies are already reported by duplicate_rows.)"""
    key = key_column(con, profile)
    if key is None:
        return []
    t, k = profile.table_name, q(key)
    rows = con.execute(
        f"SELECT {k} FROM (SELECT DISTINCT * FROM {t}) GROUP BY {k} HAVING COUNT(*) > 1"
    ).fetchall()
    if not rows:
        return []
    return [make_issue(
        "duplicate_keys", t, key, "high", len(rows), profile.row_count, [r[0] for r in rows],
        f"{len(rows):,} {key} values appear with different details in more than one row.",
        condition=f"t.{k} IN (SELECT {k} FROM (SELECT DISTINCT * FROM {t}) GROUP BY {k} HAVING COUNT(*) > 1)",
        key=key,
    )]


def check_negative_values(con, profile: TableProfile) -> list[DQIssue]:
    issues = []
    t = profile.table_name
    for col in profile.columns:
        if not is_numeric_type(col.data_type) or is_id_column(col.name):
            continue
        c = q(col.name)
        count = con.execute(f"SELECT COUNT(*) FROM {t} WHERE {c} < 0").fetchone()[0]
        if count:
            examples = [r[0] for r in con.execute(f"SELECT {c} FROM {t} WHERE {c} < 0 LIMIT {EXAMPLES}").fetchall()]
            issues.append(make_issue(
                "negative_values", t, col.name, "medium", count, profile.row_count, examples,
                f"{count:,} rows have a negative {col.name}. This may be valid (e.g. refunds) or an entry error.",
                condition=f"t.{c} < 0",
            ))
    return issues


def check_outliers(con, profile: TableProfile) -> list[DQIssue]:
    """Values more than 5 times the 99th percentile: almost always typos or placeholder codes like 999999."""
    issues = []
    t = profile.table_name
    for col in profile.columns:
        if not is_numeric_type(col.data_type) or is_id_column(col.name):
            continue
        c = q(col.name)
        p99 = con.execute(f"SELECT QUANTILE_CONT(ABS({c}), 0.99) FROM {t}").fetchone()[0]
        if not p99:
            continue
        limit = 5 * p99
        count = con.execute(f"SELECT COUNT(*) FROM {t} WHERE ABS({c}) > ?", [limit]).fetchone()[0]
        if count:
            examples = [r[0] for r in con.execute(
                f"SELECT DISTINCT {c} FROM {t} WHERE ABS({c}) > ? LIMIT {EXAMPLES}", [limit]).fetchall()]
            issues.append(make_issue(
                "outliers", t, col.name, "low", count, profile.row_count, examples,
                f"{count:,} rows have {col.name} above {limit:,.0f} (5x the 99th percentile of {p99:,.0f}).",
                condition=f"ABS(t.{c}) > {limit!r}",
            ))
    return issues


def nice(v: float) -> str:
    """A number for a sentence: 478,900 or 2.62, never 4.789e+05."""
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}"


def check_unusual_values(con, profile: TableProfile) -> list[DQIssue]:
    """
    Numbers far outside the usual spread. A value is unusual when BOTH standard rules agree:
      IQR fence   below Q1 - 3 x IQR or above Q3 + 3 x IQR (IQR = width of the middle half of values)
      robust z    more than 3.5 'typical deviations' from the median (MAD-based, so outliers can't hide themselves)
    The fences come from core/stats.py; DuckDB only supplies Q1, Q3, the median and the MAD.
    """
    from core.stats import outlier_fences_from, use_log_scale

    issues = []
    t = profile.table_name
    for col in profile.columns:
        if not is_numeric_type(col.data_type) or is_id_column(col.name):
            continue
        c = q(col.name)
        # Placeholder values (more than 5x the 99th percentile) are the 'outliers' check's job: leave them out
        # here, so they are neither counted twice nor allowed to stretch the fences.
        p99 = float(con.execute(f"SELECT QUANTILE_CONT(ABS({c}), 0.99) FROM {t}").fetchone()[0] or 0)
        sane = f"ABS({c}) <= {5 * p99!r}" if p99 else "TRUE"
        # Lopsidedness measured from percentiles (p10, median, p90), so the outliers being hunted can't fake it.
        n, distinct, negative, p10, p50, p90 = con.execute(
            f"SELECT COUNT({c}), COUNT(DISTINCT {c}), COUNT(*) FILTER (WHERE {c} < 0), QUANTILE_CONT({c}, 0.1), "
            f"MEDIAN({c}), QUANTILE_CONT({c}, 0.9) FROM {t} WHERE {sane}").fetchone()
        p10, p50, p90 = (float(v or 0) for v in (p10, p50, p90))
        if not n or n < 30 or distinct < 10:
            continue   # too few rows, or a code/rating column (1-5 stars) where "unusual" means nothing
        # Money, seats and usage are naturally lopsided (many small values, a few big ones). For positive,
        # skewed columns the fences are set on the log scale, where 'big but normal' values sit inside them.
        # (Negative values are the 'negative_values' check's job; zeros are fine: LN(1 + value).)
        logged = use_log_scale(n, negative, p10, p50, p90)
        x = f"LN(1 + {c})" if logged else c
        if logged:
            sane += f" AND {c} >= 0"
        q1, q3, med, mad = (None if v is None else float(v) for v in con.execute(
            f"SELECT QUANTILE_CONT({x}, 0.25), QUANTILE_CONT({x}, 0.75), MEDIAN({x}), MAD({x}) FROM {t} "
            f"WHERE {sane}").fetchone())
        fences = outlier_fences_from(q1, q3, med, mad)
        if fences is None:
            continue
        low, high = fences
        tx = x.replace(c, "t." + c)
        condition = f"(({tx} < {low!r} OR {tx} > {high!r}) AND {sane.replace(c, 't.' + c)})"
        if logged:
            low, high, med = math.exp(low) - 1, math.exp(high) - 1, math.exp(med) - 1
        count = con.execute(f"SELECT COUNT(*) FROM {t} AS t WHERE {condition}").fetchone()[0]
        if count:
            examples = [r[0] for r in con.execute(
                f"SELECT DISTINCT {c} FROM {t} AS t WHERE {condition} ORDER BY ABS({c} - {med!r}) DESC "
                f"LIMIT {EXAMPLES}").fetchall()]
            issues.append(make_issue(
                "unusual_values", t, col.name, "low", count, profile.row_count, examples,
                f"{count:,} rows have {col.name} far outside the usual range ({nice(low)} to {nice(high)}; median "
                f"{nice(med)}). They may be genuine, so check before removing; capping limits their pull on "
                f"averages and totals without dropping rows.",
                condition=condition,
            ))
    return issues


def check_future_dates(con, profile: TableProfile, today: date | None = None) -> list[DQIssue]:
    issues = []
    t = profile.table_name
    today = today or date.today()
    for col in profile.columns:
        if not is_date_type(col.data_type):
            continue
        c = q(col.name)
        count = con.execute(f"SELECT COUNT(*) FROM {t} WHERE CAST({c} AS DATE) > ?", [today]).fetchone()[0]
        if count:
            examples = [r[0] for r in con.execute(
                f"SELECT {c} FROM {t} WHERE CAST({c} AS DATE) > ? LIMIT {EXAMPLES}", [today]).fetchall()]
            issues.append(make_issue(
                "future_dates", t, col.name, "medium", count, profile.row_count, examples,
                f"{count:,} rows have a {col.name} after today ({today}).",
                condition=f"CAST(t.{c} AS DATE) > DATE '{today}'",
            ))
    return issues


# ---------------------------------------------------------------------------
# Checks across tables
# ---------------------------------------------------------------------------

def owner_tables(con, profiles: list[TableProfile]) -> dict[str, str]:
    """
    Decide which table "owns" each id, e.g. {"product_id": "products"}.

    A table can own an id if that id is its key. If several tables have the
    same key (orders.order_id and delivery.order_id are both unique), the one
    named after it wins: order_id -> orders. If none is named after it, we
    don't guess.
    """
    candidates: dict[str, list[str]] = {}
    for p in profiles:
        key = key_column(con, p)
        if key:
            candidates.setdefault(key, []).append(p.table_name)

    owners = {}
    for key, tables in candidates.items():
        if len(tables) == 1:
            owners[key] = tables[0]
            continue
        stem = key.lower().removesuffix("_id")  # "order_id" -> "order"
        named = [t for t in tables if t.lower() in (stem, stem + "s", stem + "es")]
        if len(named) == 1:
            owners[key] = named[0]
    return owners


def check_orphan_keys(con, profiles: list[TableProfile]) -> list[DQIssue]:
    """
    For each id owned by a table (e.g. products owns product_id), look at every
    other table with a column of the same name (orders.product_id) and count
    values that don't exist in the owner. Like a VLOOKUP that returns #N/A.
    """
    issues = []
    for key, parent in owner_tables(con, profiles).items():
        for child in profiles:
            if child.table_name == parent or key not in child.column_names():
                continue
            k = q(key)
            sql = (
                f"FROM {child.table_name} c WHERE c.{k} IS NOT NULL "
                f"AND c.{k} NOT IN (SELECT {k} FROM {parent} WHERE {k} IS NOT NULL)"
            )
            count = con.execute(f"SELECT COUNT(*) {sql}").fetchone()[0]
            if count:
                examples = [r[0] for r in con.execute(f"SELECT DISTINCT c.{k} {sql} LIMIT {EXAMPLES}").fetchall()]
                issues.append(make_issue(
                    "orphan_keys", child.table_name, key, "high", count, child.row_count, examples,
                    f"{count:,} rows in {child.table_name} point to a {key} that does not exist in {parent}.",
                    condition=f"t.{k} IS NOT NULL AND t.{k} NOT IN (SELECT {k} FROM {parent} WHERE {k} IS NOT NULL)",
                ))
    return issues


def check_date_order(con, rule: DateOrderRule, profiles: list[TableProfile]) -> list[DQIssue]:
    """Count rows where the 'later' date comes before the 'earlier' date."""
    later_total = next(p.row_count for p in profiles if p.table_name == rule.later_table)
    e, l = q(rule.earlier_column), q(rule.later_column)
    if rule.earlier_table == rule.later_table:
        base = f"FROM {rule.later_table} b WHERE b.{l} < b.{e}"
        pick = f"b.{e}, b.{l}"
        condition = f"t.{l} < t.{e}"
    else:
        j = q(rule.join_column)
        # DISTINCT on the earlier table so duplicate rows there don't double count.
        base = (
            f"FROM {rule.later_table} b "
            f"JOIN (SELECT DISTINCT {j}, {e} FROM {rule.earlier_table}) a ON a.{j} = b.{j} "
            f"WHERE b.{l} < a.{e}"
        )
        pick = f"b.{j}, a.{e}, b.{l}"
        condition = (f"t.{j} IN (SELECT b.{j} FROM {rule.later_table} b JOIN (SELECT DISTINCT {j}, {e} "
                     f"FROM {rule.earlier_table}) a ON a.{j} = b.{j} WHERE b.{l} < a.{e})")
    count = con.execute(f"SELECT COUNT(*) {base}").fetchone()[0]
    if not count:
        return []
    examples = [" / ".join(str(v) for v in r) for r in con.execute(f"SELECT {pick} {base} LIMIT {EXAMPLES}").fetchall()]
    return [make_issue(
        "date_order", rule.later_table, rule.later_column, "high", count, later_total, examples,
        f"{count:,} rows have {rule.later_table}.{rule.later_column} before "
        f"{rule.earlier_table}.{rule.earlier_column}, which should be impossible.",
        condition=condition,
    )]


# ---------------------------------------------------------------------------
# Run everything and score it
# ---------------------------------------------------------------------------

SINGLE_TABLE_CHECKS = [
    check_nulls,
    check_duplicate_rows,
    check_duplicate_keys,
    check_negative_values,
    check_outliers,
    check_unusual_values,
    check_future_dates,
]


def quality_score(issues: list[DQIssue], profiles: list[TableProfile]) -> tuple[float, dict[str, float], int, float]:
    """
    Score = 100 x (1 - weighted bad cells / total cells).

    Each issue marks rows_affected cells as bad, weighted by severity
    (high 1.0, medium 0.5, low 0.25). Total cells = rows x columns, summed
    over all tables. Simple and explainable: no AI involved.
    """
    def score_for(table_profiles):
        cells = sum(p.row_count * len(p.columns) for p in table_profiles)
        names = {p.table_name for p in table_profiles}
        bad = sum(SEVERITY_WEIGHTS[i.severity] * i.rows_affected for i in issues if i.table in names)
        return (round(max(0.0, 100 * (1 - bad / cells)), 2) if cells else 100.0), cells, bad

    overall, cells, bad = score_for(profiles)
    by_table = {p.table_name: score_for([p])[0] for p in profiles}
    return overall, by_table, cells, bad


def run_all_checks(
    con: duckdb.DuckDBPyConnection,
    profiles: list[TableProfile],
    date_rules: list[DateOrderRule] | None = None,
    logger=None,
) -> DQReport:
    issues: list[DQIssue] = []
    checks_run: list[str] = []

    for profile in profiles:
        for check in SINGLE_TABLE_CHECKS:
            found = check(con, profile)
            issues += found
            checks_run.append(f"{check.__name__.removeprefix('check_')}:{profile.table_name}")

    issues += check_orphan_keys(con, profiles)
    checks_run.append("orphan_keys:all_tables")

    for rule in date_rules or []:
        issues += check_date_order(con, rule, profiles)
        checks_run.append(f"date_order:{rule.later_table}.{rule.later_column}>={rule.earlier_table}.{rule.earlier_column}")

    score, by_table, cells, bad = quality_score(issues, profiles)
    report = DQReport(
        issues=issues, checks_run=checks_run, quality_score=score,
        score_by_table=by_table, total_cells=cells, weighted_bad_cells=bad,
    )
    if logger:
        logger.log("dq_checks_done", issues=len(issues), quality_score=score, checks_run=len(checks_run))
    return report
