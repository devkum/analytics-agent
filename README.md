# Analytics Agent

**Ask a business question about your data. Get an answer that an analyst would sign.**

Upload raw CSVs from any business, ask a question in plain English ("Why did revenue fall in November?"), and get back a checked dataset, a data quality report, findings in which every number is traced to the SQL that produced it, and a finished HTML report, PowerPoint deck and dashboard.

A team of specialised Claude agents reads, plans and explains. Python and SQL do every calculation. You approve every step that matters.

![The report, the deck and the dashboard](docs/screenshots/outputs.png)

---

## What a finding looks like

> **Revenue fell 6.4% in November. Of the revenue lost, 95% came from Pune.**
> Growth in other cities made back 38% of the loss. Without Pune, revenue would have grown 4.2%.
> About half of the overall drop is calendar (November has fewer days); per day, revenue fell 3.3%.
> Pune's fall of 58.5% is clearly real, not noise. Confidence: **Established**.

Every number above was calculated by code, checked against the tool result it cites, and written into the sentence by code, not by the AI.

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

The hexagons are human checkpoints. Nothing changes the data or reaches a report without your approval.

**A multi-agent workflow with 10 specialised Claude agents**

- 8 pipeline agents: semantic layer, data quality, cleaning, analysis plan, analytics, charts, report and storyline
- 2 helpers: one defines metrics from plain English, one answers questions read-only

A plain Python orchestrator runs them in order and passes each agent's checked output to the next, with your 4 checkpoints in between. Most agents make one call; the analytics agent loops through tools until it can answer.

| Stage | What happens | Agent | Who decides |
|---|---|---|---|
| Profile and quality | Loads every CSV, profiles each column, runs fixed quality checks and gives a score | None (code only) | Code |
| Semantic layer | Works out what each table means: keys, joins, metrics. Code tests every join's match rate | **Semantic agent** | You approve |
| Cleaning | Explains each issue and recommends an action, then writes the cleaning SQL with a preview of rows affected. Raw tables never change | **Quality agent** + **Cleaning agent** | You choose per issue |
| Analysis plan | Turns your question into steps and picks the statistical checks for that type of question | **Planner agent** | You edit |
| Analysis | Calls the 19 tools in a loop, drills into segments, and hands in findings with a confidence level | **Analytics agent** (the loop) | Code checks every number |
| Report | Picks a chart per finding, writes the words with number placeholders, orders several analyses into one story | **Chart**, **Report** and **Storyline agents** | You sign off |
| *(on request, at the checkpoints)* | Turn a plain-English metric into a checked definition; answer questions about what's on screen | **Metric helper**, **Ask Claude** (read-only) | You accept or ignore |

## Features

### Keep digging: one question leads to the next
- **Investigate further.** After every analysis, Claude suggests up to three follow-up questions. Click one, or type your own, and a new analysis starts from the same clean data.
- **Nothing is lost.** Every analysis keeps its own findings, report and deck, and you can switch between them at any time.
- **One report from many angles.** Combine any analyses into one report and deck, in the layout that fits:
  - **One story.** Claude reads every analysis, picks the findings that matter and orders them: the main answer first, then the follow-ups that explain it. Weaker findings move to "Also checked" with a reason.
  - **Separate topics, in tabs.** When the analyses answer different questions, each one gets its own tab in the report behind an Overview, and its own section with a divider slide in the deck.
  - **Your own order.** Skip Claude and pick the findings and their order yourself.

  Claude suggests the layout and you can switch it. You review the storyline before anything is built.

### Numbers you can trust
- **No invented numbers.** Claude writes `{n1}`-style placeholders; code fills them from tool results and rejects any number it cannot trace.
- **A SQL guard on every query.** Any SQL, whether Claude wrote it, a tool built it, or you edited it, is checked before it runs. The guard reads the query's structure rather than searching for words (so a column called "dropoff_city" isn't mistaken for DROP), and it allows:
  - exactly one statement, and only one that reads (SELECT)
  - nothing that writes or changes settings (no INSERT, DELETE, DROP, ALTER...)
  - no reading files or system settings from inside a query
  - only tables and columns that really exist
  - a row limit, added automatically

  A rejected query comes back with a plain reason. During analysis it goes back to Claude, which corrects it; a rejected cleaning step is shown to you with the reason. Behind the guard, the analysis runs on a read-only connection, so even a query that slipped through couldn't change the data.

- **Typed hand-offs.** Each step passes a checked Pydantic object to the next, never loose text.
- **Full run log.** Every tool call, result, error and cost is written to a JSON-lines log.
- **"Not established" is an answer.** Each finding is Established, Likely or Not established, and the agent says when the data cannot answer the question.

### Data quality and cleaning you control
- **Every issue found and counted by code.** Empty cells, duplicates, broken links between tables, impossible dates, unusual values (two statistical rules must agree), with a quality score per table.
- **Claude recommends, with the SQL ready.** For each issue, Claude explains what it means for the business, recommends an action, and drafts the cleaning step with its SQL already written. The recommendation comes pre-selected, and you can change it.
- **Your choice per issue:** leave it, exclude the rows, keep them but add a flag column, fill a default value, cap extreme values at the 1st and 99th percentile, or write your own SQL.
- **See the effect before you commit.** Each step shows the rows before and after and how many it changes, and the quality score is shown before and after cleaning. Every step, your own SQL included, passes the SQL guard.
- **Nothing is destroyed.** Raw tables never change. Cleaning builds new clean tables, and any step can be reverted.
- **Take it with you.** Download the clean tables as CSVs with a cleaning log listing every step, its SQL and the rows it changed.

### Analyst-grade thinking, built in
- **Where the losses came from, where the gains came from.** Every "why did it change" breakdown splits fallers and risers, with shares that add up to 100% and a bridge (waterfall) chart with an "Other" row so it sums to the total.
- **Drill-down.** The agent filters into the segment that moved and breaks it down again.
- **Volume vs value, mix vs rate.** Splits a change into "fewer orders" vs "smaller orders", and "the mix shifted" vs "the rate changed".
- **A statistical lens, used with restraint.** Significance tests (Welch t-test, two-proportion and Poisson rate tests), outliers (IQR and robust z must agree), expected range from history, calendar effects, unusual points, Pareto, correlation. Statistics change the confidence and wording of a finding; they only become a finding of their own if they change the answer.
- **Product analytics tools.** Funnel, retention cohorts and active users by day, week or month (new vs returning).
- **House style.** Plain words, so-what first, no "I", no jargon, numbers formatted one way everywhere (97.4M, -6.3%).

### Human-led by design
- Four checkpoints: semantic layer, cleaning, analysis plan, report.
- **Shape the analysis plan.** Edit, add or delete Claude's steps (pick a tool or leave it to Claude), change the statistical checks, and add your own hypotheses in plain English, such as "check whether the drop is linked to delivery partner DP03". The agent works through your instructions first and reports on each one. Not happy? Ask for a new plan with your feedback.
- **Define a metric in plain English.** Type something like "repeat purchase rate: customers with 2+ orders in the month". Claude reads the real columns and replies **feasible**, **feasible with caveats** (it says what's missing or assumed), or **not possible with this data** (it says why). For a feasible metric, code then checks the definition the same way as everything else: the SQL guard, a check that it can't be summed wrongly (distinct counts and ratios can't simply be added up), and one test run that shows a sample value so you can see whether it looks sane. Nothing is added until you click. Editing an existing metric works the same way.
- An info icon beside every reviewer term, and a read-only "Ask Claude" box at each checkpoint.
- Go back to any finished step from the sidebar; the app warns only if later steps would need rebuilding.

### Outputs ready to share
**Designed to be presented, not just read.** The deck, report and dashboard share one clean, consulting-style look, with action titles that state the conclusion and charts sized to their content. They are ready to put in front of a manager as they are.

- **HTML report**, self-contained, with charts and the SQL behind each number.
- **PowerPoint deck** with action titles, native editable charts and tables, and speaker notes.
- **Offline dashboard**, as one HTML file that opens in any browser with no AI and no server. It is built like a multi-page Power BI report:
  - an Overview tab with the headline KPIs and trends
  - one tab per area of the data (e.g. Orders, Subscriptions, Usage), with KPI cards, trends, and "where the losses / gains came from" between two periods
  - a Data quality tab showing the score before and after cleaning
  - filters for the period and for each tab's dimensions (city, plan, channel...), with a one-line takeaway above every chart

### Works on any domain
Nothing is hard-coded to one industry. Two demo datasets are included:
- **E-commerce**: orders, customers, products and deliveries, with a planted November revenue drop.
- **SaaS**: accounts, MRR, usage and support tickets, with a planted MRR drop.

It has also been run on the public Olist Brazilian e-commerce dataset (about 100k real orders).

### Cost controls
- Haiku by default, Sonnet with one switch.
- A budget cap per run ($1 by default, a nudge at 80%), and a cost meter by stage.
- Prompt caching in the agent loop; tool results are trimmed before they reach Claude.
- A tool-call limit per analysis that grows with the plan (6 to 30), with a Continue button if more is needed.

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

# Run the tests (free: they never call the real API)
pytest
```

Outputs land in `runs/<run_id>/`: `report_1.html`, `report_1.pptx`, `dashboard.html` and the run log.

## Project structure

| Folder | What lives there |
|---|---|
| `app.py` | The Streamlit app, one screen per stage |
| `orchestrator.py` | Runs the stages in order and records each checkpoint decision |
| `core/` | Code with no AI: loading, quality checks, SQL guard, cleaning, statistics, provenance checks |
| `agents/` | Small functions that call Claude once (or in a loop, for analysis) and return a checked object |
| `prompts/` | The instructions sent to Claude, as plain Markdown |
| `tools/` | The 19 analysis tools; each builds its SQL from the semantic layer |
| `schemas/` | Pydantic models: the agreed shape of everything passed between steps |
| `dashboard/`, `reports/` | Charts, tables, the HTML report, the deck and the offline dashboard |
| `data/` | Generators for the two demo datasets |
| `tests/` | 211 automated tests, run with a fake Claude so they cost nothing |
| `docs/` | [Architecture](docs/ARCHITECTURE.md) and [design decisions](docs/DECISIONS.md) |

## Design decisions

The reasoning behind each choice is recorded in [docs/DECISIONS.md](docs/DECISIONS.md), grouped by theme: trust and safety, the AI's role, analysis method, statistics, human review, outputs, and cost. A few of the main ones:

- **Agentic, without a framework.** The analysis is a real agent: Claude decides which tool to call next, reads the result, and keeps going until it can answer. That loop is written in plain Python instead of LangChain or LangGraph, so every step is easy to read, test and debug.
- **The AI never does maths.** It picks tools and writes words; code calculates and fills in numbers.
- **Raw data is never changed.** Cleaning writes new `clean_*` tables, so every step can be undone.
- **Statistics serve the story.** A test that agrees with the finding raises confidence quietly; it does not become a slide.

## Built with

Python · Claude API (Haiku and Sonnet) · DuckDB · Streamlit · Pydantic · sqlglot · Plotly · Jinja2 · python-pptx
