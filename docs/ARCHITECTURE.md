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
 4. Cleaning ───────────── Claude proposes SQL per issue; code checks and measures it
    ▼                      ◆ CHECKPOINT 2: you approve, edit or reject each step
 5. Analysis plan ──────── Claude turns your question into 3-6 steps
    ▼                      ◆ CHECKPOINT 3: you edit the plan, add your own instructions
 6. Analytics agent ────── THE LOOP: Claude picks a tool → code runs it read-only →
    ▼                      result (t1, t2...) goes back → ... → submit_findings;
    │                      code checks every number against the result it cites
 7. Charts and KPIs ────── Claude picks a ChartSpec per finding; code checks and draws it.
    ▼                      KPI cards: code only
 8. Report ─────────────── Claude writes title, summary, recommendations with {n1}
    ▼                      placeholders; code fills the numbers and checks the words
                           ◆ CHECKPOINT 4: keep or drop findings, pick charts, edit words
 9. report_N.html───────── code: Jinja2 template, charts inside, SQL appendix
```

## Where things live

| Folder | What is in it | Talks to Claude? |
|---|---|---|
| `core/` | database access, SQL guard, quality checks, cleaning, provenance, the one Claude wrapper (`llm.py`), number formatting | only `llm.py` |
| `schemas/` | Pydantic models: the shape of everything passed between stages | no |
| `tools/` | analysis tools the agent may call; they build SQL from the semantic layer | no |
| `agents/` | one module per AI step: build the prompt, call Claude, check the reply | yes |
| `prompts/` | the instructions each agent sends, as Markdown | (read by agents) |
| `dashboard/` | charts (`ChartSpec` → Plotly), KPI cards, readable findings tables, the dashboard export | no |
| `reports/` | the HTML report builder and its template, and the PowerPoint export | no |
| `orchestrator.py` | runs the stages in order, keeps every output in `RunState`, logs checkpoint decisions | no (calls agents) |
| `app.py` | the Streamlit app: one screen per stage | no (calls the orchestrator) |
| `run_day*.py` | the same pipeline from the terminal, auto-approving every checkpoint | no |

## How a run flows

1. `start_run()` makes `runs/<run_id>/` with its own `analytics.duckdb` and `log.jsonl`.
2. Each stage reads the previous stage's output from `RunState` and stores its own.
   Streamlit re-runs `app.py` on every click, but `RunState` lives in
   `st.session_state`, so Claude is only called when you press a button that asks for it.
3. At a checkpoint the app shows the proposal, you edit it, and the orchestrator logs
   what was proposed and what you approved (`checkpoint_approved`).
4. Every Claude call, tool call, guard rejection and decision is one line in
   `log.jsonl`. The app's run timeline and the report's appendix are read from it.

## The safety layers, outside in

1. **Checkpoints**: a human approves definitions, cleaning, the plan and the report.
2. **Schemas**: every AI reply must fit a Pydantic model or it is sent back once.
3. **Code checks**: the semantic layer is checked against the data, cleaning SQL is
   measured, chart picks are checked against real results.
4. **SQL guard**: any SQL is parsed; only one SELECT on real tables and columns runs.
5. **Read-only database**: analysis connections cannot write at all.
6. **Provenance**: every number in findings is matched to the tool result it cites;
   every number in the report is a placeholder filled by code.
7. **Limits**: 10 tool calls per question and a per-run budget cap.
