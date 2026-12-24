# Architecture

The system is an assembly line with one smart station: a fixed pipeline of
stages run by plain Python (`orchestrator.py`), where only the analytics stage
is an open-ended agent loop. The AI explains and chooses; code calculates and checks.

```
 CSV files
    │
    ▼
 1. Ingestion ──────────── code: load into DuckDB, profile every column
    ▼
 2. Semantic layer ─────── Claude (Haiku) proposes meanings, joins, metric SQL; code checks
    ▼                      ◆ CHECKPOINT 1: you review and edit
 3. Data quality ───────── code finds and counts issues; Claude explains them
    ▼
 4. Cleaning ───────────── Claude proposes SQL and recommends an action per issue;
    ▼                      code writes the action's SQL, checks it and previews the rows
                           ◆ CHECKPOINT 2: you choose an action per issue, approve each step
 5. Analysis plan ──────── Claude turns your question into 3-6 steps and picks up to 3
    ▼                      statistical checks for this kind of question
                           ◆ CHECKPOINT 3: you edit the plan and checks, add instructions
 6. Analytics agent ────── THE LOOP: Claude picks a tool → code runs it read-only →
    ▼                      result (t1, t2...) goes back → ... → submit_findings;
    │                      code checks every number against the result it cites, and
    │                      repeats every calculation Claude names
    │                      ↺ "Question this": Claude checks one finding again; you accept
    │                      or reject its correction
 7. Charts and KPIs ────── Claude picks a ChartSpec per finding; code checks and draws it.
    ▼                      KPI cards: code only
 8. Report ─────────────── Claude writes title, summary, recommendations with {n1}
    ▼                      placeholders; code fills the numbers and checks the words
                           ◆ CHECKPOINT 4: keep or drop findings, pick charts, edit words
 9. Outputs ────────────── code only: report_N.html (charts, SQL appendix), report_N.pptx
                           (native charts), dashboard.html (filters), clean data ZIP

 Follow-up questions start again at step 5 and keep every earlier analysis. Several
 analyses can be combined into one report, in your order or in a storyline Claude
 proposes and you approve.
```

## Where things live

| Folder | What is in it | Talks to Claude? |
|---|---|---|
| `core/` | database access, SQL guard, quality checks, cleaning and issue actions, statistics (`stats.py`), provenance, house style (`writing.py`), the one Claude wrapper (`llm.py`), number formatting | only `llm.py` |
| `schemas/` | Pydantic models: the shape of everything passed between stages | no |
| `tools/` | the 19 analysis tools the agent may call: generic ones (compare, breakdown, decompose, trend), the statistical lens (`stats_tools.py`) and product analytics (funnel, retention, active users). They build SQL from the semantic layer | no |
| `agents/` | one module per AI step: build the prompt, call Claude, check the reply | yes |
| `prompts/` | the instructions each agent sends, as Markdown | (read by agents) |
| `dashboard/` | charts (`ChartSpec` → Plotly), KPI cards, readable findings tables (incl. losses/gains and statistics tables), the dashboard export | no |
| `reports/` | the HTML report builder and its template, the PowerPoint deck, and the combined report | no |
| `orchestrator.py` | runs the stages in order, keeps every output in `RunState`, logs checkpoint decisions | no (calls agents) |
| `app.py` | the Streamlit app: one screen per stage | no (calls the orchestrator) |
| `run_demo.py` | the same pipeline from the terminal, auto-approving every checkpoint | no |
| `data/` | generators for the e-commerce and SaaS demo datasets | no |

## How a run flows

1. `start_run()` makes `runs/<run_id>/` with its own `analytics.duckdb` and `log.jsonl`.
2. Each stage reads the previous stage's output from `RunState` and stores its own.
   Streamlit re-runs `app.py` on every click, but `RunState` lives in
   `st.session_state`, so Claude is only called when you press a button that asks for it.
3. At a checkpoint the app shows the proposal, you edit it, and the orchestrator logs
   what was proposed and what you approved (`checkpoint_approved`).
4. Every Claude call, tool call, guard rejection and decision is one line in
   `log.jsonl`, with the cost of each Claude call. The app's run timeline is read from it.

## The safety layers, outside in

1. **Checkpoints**: a human approves definitions, cleaning, the plan and the report.
2. **Schemas**: every AI reply must fit a Pydantic model or it is sent back once.
3. **Code checks**: the semantic layer is checked against the data, cleaning SQL is
   measured, chart picks are checked against real results.
4. **SQL guard**: any SQL is parsed; only one SELECT on real tables and columns runs.
5. **Read-only database**: analysis connections cannot write at all.
6. **Provenance**: every number in the findings, the answer and the data notes is
   matched to the tool result it cites, or to a calculation that code repeats; every
   number in the report is a placeholder filled by code.
7. **Second look**: a questioned finding is checked again on fresh query results. A
   correction with an untraced number can't be accepted, and nothing changes until you accept.
8. **Statistics as a check, not a hunt**: tests and outlier rules change a finding's
   confidence and wording; they become a finding only if they change the answer.
9. **Limits**: a tool-call cap that scales with the plan (6 to 30, Continue adds more)
   and a per-run budget cap ($1 by default).
