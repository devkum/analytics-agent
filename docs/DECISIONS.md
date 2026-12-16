# Decisions

One short entry per design decision: what we chose, what else we considered,
and why. These double as interview answers.

---

## D1. Plain Python, no agent framework
- **Chose:** our own small modules and (from Day 3) our own agent loop.
- **Considered:** LangChain, CrewAI, LangGraph, AutoGen.
- **Why:** when something breaks we debug our own 40 lines, not a framework.
  "I wrote the loop and the guardrails myself" is easier to explain and defend.

## D2. DuckDB as the database
- **Chose:** DuckDB, a database that lives in one file inside the project.
- **Considered:** SQLite (built for app records, slower for analytics), pandas only
  (no SQL to show, harder to guard), Postgres (needs a server).
- **Why:** fast GROUP BYs on millions of rows, reads CSVs directly, needs no
  server, and supports **read-only connections**, which is a safety layer.

## D3. Synthetic data with a planted cause
- **Chose:** a generator script (`data/generate_ecommerce.py`) with a fixed seed.
- **Considered:** a public Kaggle dataset.
- **Why:** we know the true answer (Pune Electronics volume fell, linked to slow
  delivery partner DP03), so we can *prove* the agent finds the real cause
  rather than a plausible story. `tests/test_generator.py` checks the story is
  still in the data.

## D4. The SQL guard parses SQL instead of searching for words
- **Chose:** sqlglot turns the SQL into a tree; we inspect the tree.
- **Considered:** a list of banned words ("DROP", "DELETE").
- **Why:** word lists both over-block (a column called `dropoff_city`) and
  under-block (comments, odd spacing, functions like `read_csv`). The tree knows
  exactly which part is a statement, a table, a column, or a function.

## D5. Two ways into the database: read-only reader and gated writer
- **Chose:** all analysis uses a read-only connection. The only writer after
  loading is `write_clean_table`, which can only create `clean_*` tables from a
  guarded SELECT.
- **Why:** defence in depth. If the guard ever misses something, the database
  itself still refuses to change data. Raw tables are never modified, so
  "before vs after cleaning" is always available.

## D6. Data quality checks are code, explanations will be AI
- **Chose:** fixed checks in `core/dq_checks.py` count every problem. On Day 2
  the AI only explains and ranks them.
- **Why:** counting has one right answer and must be repeatable. An AI might
  give a different count each time; code never does.

## D7. Checks are generic, business rules are inputs
- **Chose:** checks find what to test from column types and names (numbers,
  dates, columns ending in `_id`). Rules code can't guess (a delivery can't be
  before its order) are passed in as `DateOrderRule` objects.
- **Why:** the app must work for any industry. Day 2's semantic layer (AI plus
  your review) will propose these rules instead of us hard-coding them.

## D8. A simple, explainable quality score
- **Chose:** `100 x (1 - weighted bad cells / total cells)`, with weights
  high 1.0, medium 0.5, low 0.25.
- **Why:** anyone can recompute it by hand from the report. It is computed by
  code and shown with its breakdown, never estimated by the AI.
- **Limitation:** because it is per cell, a few hundred bad rows in a 50,000-row
  table still scores above 99. Read it alongside the issue list, not instead of it.

## D9. One wrapper for every Claude call, with structured output
- **Chose:** `core/llm.py` is the only file that talks to Claude. It asks for a reply
  in a Pydantic shape (the API's structured output), retries once with the error if
  the reply doesn't fit, and logs tokens, cost and time for every call.
- **Considered:** calling the API directly inside each agent; asking for JSON in the
  prompt and parsing it ourselves.
- **Why:** retries, logging and error messages are written once. Structured output
  means the reply's shape is enforced by the API, and Pydantic checks it again.

## D10. Code checks the AI's semantic layer before you see it
- **Chose:** every column, join, metric and date rule Claude proposes is tested
  against the real database. Metric SQL must pass the SQL guard and return one
  number. Join match rates are measured by code. If there are errors, Claude gets
  one retry with the exact error messages; then you review.
- **Why:** you review a proposal that is already known to run, and the time you
  spend goes on business meaning, not typos.

## D11. Cleaning steps read from {input} and keep the table's shape
- **Chose:** each step is one SELECT from the placeholder `{input}`, returning the
  same columns. Steps for a table chain: `orders -> clean_orders_s1 -> clean_orders_s2
  -> clean_orders`. Revert = mark the step reverted and rebuild everything from raw.
- **Considered:** UPDATE/DELETE statements on a copy; patching only the affected tables.
- **Why:** a SELECT can be checked by the same guard as any query, previewed without
  writing, and replayed in any order. Rebuilding from scratch can't leave a
  half-undone state, and takes about a second at this size.

## D12. Tools take names, not SQL
- **Chose:** tools such as `breakdown_by(metric, dimension, period_a, period_b)` take
  names from the approved semantic layer and build the SQL themselves. Dimensions in
  another table are joined through an approved relationship, reduced to one row per
  key first so a join can never double count. Arithmetic (change, share of change,
  count vs average effect) happens in Python. `run_sql` is the escape hatch.
- **Why:** template SQL is written and tested once, so its numbers are consistent.
  The AI can only pick from names that exist, which removes a whole class of
  hallucinated columns.

## D13. Each run gets its own database file
- **Chose:** `runs/<run_id>/analytics.duckdb` next to that run's log.
- **Why:** uploading a new dataset can't mix with tables from an earlier one, and a
  run's data and log stay together for debugging.
