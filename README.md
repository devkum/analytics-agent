# Analytics Agent

Upload raw CSVs from any business, ask a question in plain English, and get back
a validated dataset, the SQL behind every number, a data quality report, and a
management report. The AI explains and chooses; code calculates and checks.

> Status: **Day 1 of the build** (foundations, no AI yet). See the build plan for
> the full design.

## Quick start

```bash
# 1. Create and switch on a virtual environment (a private set of libraries for this project)
python -m venv .venv
source .venv/bin/activate          # Mac
# .venv\Scripts\activate           # Windows

# 2. Install the libraries listed in requirements.txt
pip install -r requirements.txt

# 3. Make the demo data, then run the Day 1 pipeline
python data/generate_ecommerce.py
python run_day1.py

# 4. Run the automated tests
pytest
```

## What is in the project so far

| Path | What it does |
|---|---|
| `config.py` | Every setting in one place (paths, row limits, model names) |
| `core/logger.py` | Writes a JSON-lines log of every event in a run |
| `data/generate_ecommerce.py` | Makes fake e-commerce data with a planted November revenue drop |
| `core/database.py` | Opens DuckDB safely: a read-only reader and a gated writer |
| `core/ingestion.py` | Loads CSVs into DuckDB and profiles every column |
| `core/sql_guard.py` | Checks any SQL before it runs: one SELECT only, real tables and columns only |
| `core/dq_checks.py` | Fixed data quality checks and a quality score |
| `schemas/` | Pydantic models: the agreed shape of the data passed between steps |
| `run_day1.py` | Day 1 milestone: load, profile, and print a data quality report |
| `tests/` | Automated checks that the code does what we claim |
| `docs/DECISIONS.md` | Short records of each design decision and why |

## Ground rules of the design

1. No number is ever invented: every number comes from SQL or Python.
2. The AI interprets and picks tools; it never does the maths.
3. Any SQL the AI writes is checked by the SQL guard and runs on a read-only connection.
4. Every step passes a typed object (Pydantic) to the next, never loose text.
5. Every action is logged.
