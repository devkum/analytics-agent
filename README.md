# Analytics Agent

Upload raw CSVs from any business, ask a question in plain English, and get back
a validated dataset, the SQL behind every number, a data quality report, and a
management report. The AI explains and chooses; code calculates and checks.

> Status: **Day 2 of the build**. Claude now proposes the semantic layer and the
> cleaning SQL, you review both in a web app, and eight analysis tools run on the
> clean tables. The analytics agent loop comes on Day 3.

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

# 4. Run the automated tests (free: they never call the real API)
pytest

# 5. Day 2: put your API key in .env (copy .env.example), check it, then start the app
python check_setup.py
streamlit run app.py
# or run every Day 2 stage from the terminal, approving everything automatically:
python run_day2.py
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
| `core/llm.py` | The one place that calls Claude: structured output, one retry, cost logging |
| `core/semantic_checks.py` | Code checks Claude's semantic layer and measures join match rates |
| `core/cleaning.py` | Checks, applies and reverts cleaning steps; raw tables never change |
| `agents/` | Small functions that call Claude once and return a checked Pydantic object |
| `prompts/` | The instructions each agent sends to Claude, as plain Markdown |
| `tools/` | Analysis tools (compare, breakdown, decompose, trend, ...) that build SQL from the semantic layer |
| `orchestrator.py` | Runs the stages in order and records each checkpoint decision |
| `app.py` | The Streamlit web app with checkpoints 1 and 2 |
| `run_day2.py` | Day 2 from the terminal, auto-approving each checkpoint |
| `check_setup.py` | One tiny Claude call to confirm your API key works |
| `tests/` | Automated checks that the code does what we claim |
| `docs/DECISIONS.md` | Short records of each design decision and why |

## Ground rules of the design

1. No number is ever invented: every number comes from SQL or Python.
2. The AI interprets and picks tools; it never does the maths.
3. Any SQL the AI writes is checked by the SQL guard and runs on a read-only connection.
4. Every step passes a typed object (Pydantic) to the next, never loose text.
5. Every action is logged.
