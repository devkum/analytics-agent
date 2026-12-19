# Analytics Agent

Upload raw CSVs from any business, ask a question in plain English, and get back
a validated dataset, the SQL behind every number, a data quality report, and a
management report. The AI explains and chooses; code calculates and checks.

> Status: **Day 6 of the build: analysis that reads like an analyst wrote it.** Changes are
> explained the way a manager asks ("Revenue fell 6.4%. Of the revenue lost, 95% came from
> Pune; growth in other cities made back 38%. Without Pune, revenue would have grown 4.2%"),
> with "where the losses came from" and "where the gains came from" tables, the agent can drill into a segment with filters, the writing is checked for
> house style, charts are sized to their content, and the PowerPoint export is a clean
> business deck. Also: an Open dashboard button on the report page, a clean-data download
> with a cleaning log, Claude's recommended fix per quality issue, and a second demo dataset
> (a SaaS subscription business).
>
> Day 5: **review controls and exports.** Every quality issue gets
> an action you pick, metrics can be defined in plain English, an Ask Claude box and info
> icons help at each checkpoint, finished steps are clickable in the sidebar, and the
> results export to PowerPoint and to an offline dashboard with filters.
>
> Day 4: **the pipeline runs end to end.** Upload CSVs, review
> the semantic layer and the cleaning, ask a question, approve the plan, and the
> analytics agent hands in findings in which every number is traced to a tool result.
> Claude then picks a chart per finding (code checks and draws it), drafts the report
> with number placeholders that code fills in, and you sign it off at checkpoint 4
> before downloading a self-contained HTML report.

<!-- Screenshots: add docs/screenshots/*.png after your first live run (see the Day 4 guide). -->

## How much the AI decides

| Level | Who decides | In this project |
|---|---|---|
| L1, autonomous | the agent, no approval | reading data: profiling, aggregations, guarded SELECT queries, choosing the next tool |
| L2, approval required | the agent proposes, you approve | anything that changes data (cleaning), metric definitions, the analysis plan, the report |
| L3, human-led | you | ambiguous business definitions and the final conclusions that go to management |

In code this is one rule: actions that only read data run on their own; anything that
changes data, or goes to management, waits at a checkpoint.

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
# Day 3: the whole pipeline plus one question to the analytics agent
python run_day3.py                  # cheap test run on Haiku; add --model sonnet for Sonnet
# Day 4 to 6: everything, end to end: runs/<run_id>/report_1.html, report_1.pptx and dashboard.html
python run_day4.py
python run_day4.py --demo saas      # Day 6: the same pipeline on the SaaS demo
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
| `app.py` | The Streamlit web app, one screen per stage, checkpoints 1 to 4 |
| `run_day2.py` | Day 2 from the terminal, auto-approving each checkpoint |
| `check_setup.py` | One tiny Claude call to confirm your API key works |
| `agents/analytics_agent.py` | Day 3: the analysis plan and the agent loop (tools, limits, findings) |
| `core/provenance.py` | Checks every number in the findings against the tool result it cites |
| `schemas/analysis.py` | The plan, findings and confidence levels as Pydantic models |
| `run_day3.py` | Day 3 from the terminal: pipeline, plan, agent, findings and cost |
| `agents/viz_agent.py` | Day 4: Claude picks a chart per finding; code checks every pick |
| `dashboard/` | Charts drawn by code from tool results, and the KPI cards |
| `agents/report_agent.py` | Day 4: Claude writes the report's words with {n1} placeholders; code fills and checks them |
| `reports/` | The HTML report builder and its Jinja2 template |
| `core/formatting.py` | One way to write numbers everywhere (97.4M, -6.3%) |
| `dashboard/tables.py` | Day 5: findings as small spreadsheet-style tables with a driver line |
| `reports/slides.py` | Day 5: Export to PowerPoint, with native charts and tables |
| `dashboard/export.py` | Day 5: the offline dashboard file (KPIs, trends, breakdowns, filters) |
| `core/issue_actions.py` | Day 5: your action per quality issue (exclude, flag, fill, own SQL) |
| `agents/metric_agent.py` | Day 5: define or edit a metric in plain English; code checks it |
| `agents/helper_agent.py` | Day 5: the read-only Ask Claude box at each checkpoint |
| `core/glossary.py` | Day 5: the one-line meanings behind the info icons |
| `core/writing.py` | Day 6: the house style check (no "I", no "% of the change", no filler) |
| `core/export_clean.py` | Day 6: the clean data as a ZIP of CSVs with a cleaning log |
| `data/generate_saas.py` | Day 6: fake SaaS data (accounts, MRR, usage, tickets) with a planted MRR drop |
| `run_day4.py` | The whole pipeline from the terminal, ending with report_1.html (`--demo saas` for the SaaS data) |
| `tests/` | Automated checks that the code does what we claim |
| `docs/ARCHITECTURE.md` | The pipeline diagram, where things live, and the safety layers |
| `docs/DECISIONS.md` | Short records of each design decision and why |

## Ground rules of the design

1. No number is ever invented: every number comes from SQL or Python.
2. The AI interprets and picks tools; it never does the maths.
3. Any SQL the AI writes is checked by the SQL guard and runs on a read-only connection.
4. Every step passes a typed object (Pydantic) to the next, never loose text.
5. Every action is logged.
6. Every run has a budget cap, and the cost of each stage is shown.
7. Charts are drawn by code from tool results, and the report's numbers are filled in by code.
