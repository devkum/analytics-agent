# Reconclave

### Agents on the ground. Analyst in command.

**Ask a business question about your data. Get an answer an analyst would sign.**

Upload CSVs from any business and ask in plain English ("Why did revenue fall in November?"). Eleven specialised Claude agents read, plan and explain; Python and SQL do every calculation; you approve every step that matters. Out come traced findings, a data quality report, an HTML report, a PowerPoint deck and a dashboard.

![The report, the deck and the dashboard](docs/screenshots/outputs.png)

**Highlights**

- **Multi-agent, human-led:** 11 Claude agents, a Python orchestrator, 4 checkpoints where you decide.
- **No invented numbers:** code calculates, traces and fills in every figure; a SQL guard checks every query.
- **Cleaning you control:** Claude recommends a fix per issue with the SQL ready; you choose.
- **Analyst thinking built in:** where the losses and gains came from, drill-downs, and a statistical lens.
- **Keep digging:** follow-up questions, every analysis kept, combined into one report.
- **Ready to present:** a consulting-style report, deck and multi-tab dashboard.

---

## What a finding looks like

> **Revenue fell 6.4% in November. Of the revenue lost, 95% came from Pune.**
> Growth in other cities made back 38% of the loss. Without Pune, revenue would have grown 4.2%.
> About half of the overall drop is calendar (November has fewer days); per day, revenue fell 3.3%.
> Pune's fall of 58.5% is clearly real, not noise. Confidence: **Established**.

Every number above was calculated, checked and written into the sentence by code, not by the AI.

## How it works

```mermaid
flowchart LR
    A[Upload CSVs] --> B[Profile and<br/>quality checks]
    B --> C{{1. Review the<br/>semantic layer}}
    C --> D{{2. Approve the<br/>cleaning}}
    D --> E{{3. Approve the<br/>analysis plan}}
    E --> F[Agent runs<br/>analysis tools]
    F --> G{{4. Sign off<br/>the report}}
    G --> H[Report, deck,<br/>dashboard, clean data]
    G -. follow-up question .-> E
```

Hexagons are human checkpoints: nothing changes the data or reaches a report without your approval.

**A multi-agent workflow with 11 specialised Claude agents**

- 8 pipeline agents: semantic layer, data quality, cleaning, analysis plan, analytics, charts, report and storyline
- 3 helpers: one checks a finding you question, one defines metrics from plain English, one answers questions read-only

A plain Python orchestrator runs them in order, passing each agent's checked output to the next. Most agents make one call; the analytics and review agents loop through tools until they can answer.

| Stage | What happens | Agent | Who decides |
|---|---|---|---|
| Profile and quality | Loads and profiles every CSV, runs fixed quality checks, scores each table | None (code only) | Code |
| Semantic layer | Works out keys, joins and metrics; code tests every join's match rate | **Semantic** | You approve |
| Cleaning | Explains each issue, recommends an action, writes the SQL with a row preview | **Quality** + **Cleaning** | You choose per issue |
| Analysis plan | Turns the question into steps; picks statistical checks for the question type | **Planner** | You edit |
| Analysis | Calls 19 tools in a loop, drills into segments, rates each finding's confidence | **Analytics** (the loop) | Code checks every number |
| Report | Picks charts, writes the words with number placeholders, builds the storyline | **Chart**, **Report**, **Storyline** | You sign off |
| *(on request)* | Checks a questioned finding again on fresh query results and proposes a correction | **Review** | You accept or reject |
| *(on request)* | Turns a plain-English metric into a checked definition; answers questions | **Metric helper**, **Ask Claude** | You accept or ignore |

## Features

### Keep digging: one question leads to the next
- **Investigate further.** Claude suggests up to three follow-ups after each analysis; click one or type your own.
- **Nothing is lost.** Every analysis keeps its findings, report and deck; switch between them any time.
- **One report from many angles**, in the layout that fits. Claude suggests one, you can switch, and you review the storyline before it's built:
  - **One story:** Claude picks the findings that matter, main answer first, then the follow-ups that explain it; weaker ones go to "Also checked" with a reason.
  - **Separate topics, in tabs:** each analysis gets its own report tab behind an Overview, and its own deck section.
  - **Your own order:** pick the findings and their order yourself.

### Numbers you can trust
- **No invented numbers.** Claude writes `{n1}` placeholders; code fills them from tool results and rejects any number it can't trace.
- **Every calculation shown.** Open "Show sources" to see how a number was obtained (107 - 193 = -86). Code repeats the arithmetic, and checks the answer and data notes too.
- **Question any finding.** Claude checks it again with fresh queries and says correct, wrong or can't tell. A correction must pass the same number check, and changes nothing until you accept it.
- **A SQL guard on every query**, whoever wrote it: Claude, a tool or you. It parses the query's structure instead of searching for words.
  <details><summary>What the guard allows, and what happens on a rejection</summary>

  - one statement only, and only one that reads (SELECT)
  - nothing that writes or changes settings (INSERT, DELETE, DROP, ALTER...)
  - no reading files or system settings from inside a query
  - only tables and columns that really exist
  - a row limit, added automatically

  A rejected query comes back with a plain reason: Claude corrects it during analysis, and a rejected cleaning step is shown to you. Behind the guard, analysis runs on a read-only connection, so nothing can change the data. Parsing also means a column called "dropoff_city" isn't mistaken for DROP.
  </details>
- **Typed hand-offs.** Each step passes a checked Pydantic object to the next, never loose text.
- **Full run log.** Every tool call, result, error and cost goes into a JSON-lines log.
- **"Not established" is an answer.** Findings are Established, Likely or Not established, and the agent says when the data can't answer.

### Data quality and cleaning you control
- **Preview the raw rows** of any file in a pop-up, with Excel-style filters that search the whole file.
- **Found and counted by code:** empty cells, duplicates, broken links between tables, impossible dates and unusual values (two statistical rules must agree), with a score per table.
- **Claude recommends, SQL ready.** It explains each issue in business terms and pre-selects an action with the cleaning SQL written.
- **Your call per issue:** leave, exclude rows, keep and flag, fill a default, cap at the 1st/99th percentile, or your own SQL.
- **See the effect first.** Rows before, after and changed per step; quality score before and after; every step through the SQL guard.
- **Nothing destroyed.** Raw tables never change; cleaning builds new tables and any step can be reverted.
- **Take it with you.** Clean tables as CSVs plus a cleaning log of every step, its SQL and the rows it changed.

### Analyst-grade thinking, built in
- **Where the losses and the gains came from.** Every "why did it change" splits fallers and risers (each adding to 100%), with a bridge chart whose "Other" row makes it sum to the total.
- **Drill-down** into the segment that moved, then break it down again.
- **Volume vs value, mix vs rate:** "fewer orders" vs "smaller orders"; "the mix shifted" vs "the rate changed".
- **A statistical lens, used with restraint:** significance tests (Welch t-test, proportion and rate tests), outliers (IQR and robust z must agree), expected range, calendar effects, unusual points, Pareto, correlation. Statistics adjust confidence and wording, and only become a finding if they change the answer.
- **Product analytics:** funnels, retention cohorts, and active users by day, week or month (new vs returning).
- **House style:** plain words, so-what first, no "I", numbers formatted one way (97.4M, -6.3%).

### Human-led by design
- **Four checkpoints:** semantic layer, cleaning, analysis plan, report.
- **Shape the plan.** Edit, add or delete steps, change the statistical checks, and add your own hypotheses ("check whether delivery partner DP03 is linked to the drop"). The agent answers yours first. Or ask for a new plan with feedback.
- **Define a metric in plain English.** Claude checks it against the real columns: feasible, feasible with caveats, or not possible (with why). Code then runs the SQL guard, checks it can't be summed wrongly, and shows one sample value before you add it.
- **Help at hand:** an info icon beside every reviewer term, and a read-only Ask Claude box at each checkpoint.
- **Go back freely** to any finished step; the app warns only if later steps would need rebuilding.

### Outputs ready to present
One clean, consulting-style look across all three: action titles that state the conclusion, charts sized to their content.
- **HTML report:** self-contained, with charts and the SQL behind each number.
- **PowerPoint deck:** native, editable charts and tables, with speaker notes.
- **Offline dashboard:** one HTML file, no AI or server, laid out like a multi-page Power BI report: an Overview tab, one tab per area of the data (KPIs, trends, losses and gains between periods), and a Data quality tab. Filters for the period and each tab's dimensions; a one-line takeaway above every chart.

### Any domain, controlled cost
- **Nothing hard-coded to one industry.** Demos: e-commerce (planted November revenue drop) and SaaS (planted MRR drop). Also run on the public Olist dataset (~100k real orders).
- **Cost controls:** Haiku by default, Sonnet with one switch; $1 budget cap per run (nudge at 80%) and a cost meter by stage; prompt caching and trimmed tool results; a tool-call limit that grows with the plan (6 to 30), with Continue if more is needed.

## Quick start

```bash
# 1. Create a virtual environment and install the libraries
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. Add your Claude API key (copy .env.example to .env), then check it
python check_setup.py

# 3. Start the app
streamlit run app.py

# Or run the whole pipeline from the terminal, approving every checkpoint automatically
python run_demo.py                          # e-commerce demo, Haiku
python run_demo.py --demo saas              # SaaS demo
python run_demo.py --question "Which plans lost the most MRR?" --model sonnet
python run_demo.py --data path/to/csvs --quality-only   # your own data, free check, no AI

# Run the tests (free: they never call the real API)
pytest
```

Outputs land in `runs/<run_id>/`: `report_1.html`, `report_1.pptx`, `dashboard.html` and the run log.

## Project structure

| Folder | What lives there |
|---|---|
| `app.py` | The Streamlit app, one screen per stage |
| `orchestrator.py` | Runs the stages in order and records each checkpoint decision |
| `agents/`, `prompts/` | The 11 agents, and their instructions as plain Markdown |
| `core/` | No AI: loading, quality checks, SQL guard, cleaning, statistics, provenance |
| `tools/` | The 19 analysis tools; each builds its SQL from the semantic layer |
| `schemas/` | Pydantic models for everything passed between steps |
| `dashboard/`, `reports/` | Charts, tables, the HTML report, the deck and the dashboard |
| `data/`, `tests/` | Demo data generators; 242 tests that run with a fake Claude, at no cost |
| `docs/` | [Architecture](docs/ARCHITECTURE.md) and [design decisions](docs/DECISIONS.md) |

Every folder has its own short README with a file-by-file guide.

## Design decisions

All 49 are in [docs/DECISIONS.md](docs/DECISIONS.md), grouped by theme. The main ones:

- **Agentic, without a framework.** Claude decides which tool to call next, reads the result, and keeps going until it can answer. The loop is plain Python, not LangChain or LangGraph, so every step is easy to read, test and debug.
- **The AI never does maths.** It picks tools and writes words; code calculates and fills in numbers.
- **Raw data is never changed.** Cleaning writes new tables, so every step can be undone.
- **Statistics serve the story.** A test that agrees with a finding raises its confidence quietly; it doesn't become a slide.

## Built with

Python · Claude API (Haiku and Sonnet) · DuckDB · Streamlit · Pydantic · sqlglot · Plotly · Jinja2 · python-pptx
