"""
app.py: the web app (Streamlit). Start it with:

    streamlit run app.py

Streamlit turns this script into a web page. The one thing to know: every time
you click a button, Streamlit runs this WHOLE file again from the top. So
anything we want to keep between clicks (the run, Claude's proposals, your
decisions) is stored in st.session_state, a dictionary that survives reruns.
Claude is only called when you click a button that asks for it, never on a
plain rerun, so clicking around costs nothing.

The page moves through stages, stored in st.session_state.stage:

  load      pick the demo data or upload CSVs
  profile   see what's in the tables, then ask Claude for the semantic layer
  semantic  CHECKPOINT 1: review and edit the semantic layer, then approve
  cleaning  CHECKPOINT 2: review each cleaning step, edit its SQL, approve or reject
  done      clean tables built: before/after quality, revert steps, try the tools
"""

import json

import pandas as pd
import streamlit as st
from pydantic import ValidationError

import config
import orchestrator
from core import cleaning
from core.llm import LLM, LLMError
from data.generate_ecommerce import generate
from schemas.context import DatasetContext
from tools.registry import TOOLS, run_tool

st.set_page_config(page_title="Analytics Agent", layout="wide")
ss = st.session_state
ss.setdefault("stage", "load")
ss.setdefault("version", 0)  # bumped whenever Claude makes a new proposal, so the edit tables reset


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def get_llm():
    """The Claude connection for this run. (Tests put a fake Claude in ss.test_llm.)"""
    if "test_llm" in ss:
        return ss.test_llm
    if ss.get("llm") is None:
        try:
            ss.llm = LLM(logger=ss.state.logger)
        except LLMError as e:
            st.error(str(e))
            st.stop()
    return ss.llm


def records(df: pd.DataFrame) -> list[dict]:
    """Rows of an edited table as dicts, with blank cells as None."""
    df = df.astype(object).where(pd.notna(df), None)
    return [r for r in df.to_dict("records") if any(v not in (None, "") for v in r.values())]


def show_check(check) -> None:
    for e in check.errors:
        st.error(e)
    if check.warnings:
        with st.expander(f"{len(check.warnings)} warnings (allowed, but worth a look)"):
            for w in check.warnings:
                st.warning(w)
    if check.ok:
        st.success("Code checked every table, column, join, metric and date rule: no errors.")


def sidebar() -> None:
    with st.sidebar:
        st.header("Analytics Agent")
        st.caption("The AI explains and chooses. Code calculates and checks.")
        stages = ["load", "profile", "semantic", "cleaning", "done"]
        labels = ["1. Load data", "2. Profile", "3. Semantic layer (checkpoint 1)",
                  "4. Cleaning (checkpoint 2)", "5. Clean data and tools"]
        for key, label in zip(stages, labels):
            st.markdown(f"**→ {label}**" if key == ss.stage else label)
        if "state" in ss:
            st.divider()
            st.caption(f"Run: {ss.state.run_id}")
            llm = ss.get("test_llm") or ss.get("llm")
            if llm is not None:
                st.caption(f"Claude cost so far: ${llm.total_cost_usd:.4f}")
            st.caption(f"Log: runs/{ss.state.run_id}/log.jsonl")
        if st.button("Start over"):
            for key in list(ss.keys()):
                if key != "test_llm":
                    del ss[key]
            st.rerun()


# ---------------------------------------------------------------------------
# Stage 1: load
# ---------------------------------------------------------------------------

def stage_load() -> None:
    st.title("1. Load your data")
    st.write("Each CSV file becomes one table. Nothing is sent to Claude at this stage.")
    left, right = st.columns(2)
    with left:
        st.subheader("Demo data")
        st.write("A fake online shop: orders, customers, products and deliveries, June to November 2026.")
        if st.button("Use the demo e-commerce data", type="primary"):
            if not list(config.RAW_DATA_DIR.glob("*.csv")):
                generate(config.RAW_DATA_DIR)
            start(config.RAW_DATA_DIR)
    with right:
        st.subheader("Your own CSVs")
        files = st.file_uploader("Upload one or more CSV files", type="csv", accept_multiple_files=True)
        if files and st.button("Load these files"):
            start(orchestrator.save_uploads([(f.name, f.getvalue()) for f in files]))


def start(folder) -> None:
    with st.spinner("Loading and profiling..."):
        ss.state = orchestrator.start_run(folder)
    ss.llm = None
    ss.stage = "profile"
    st.rerun()


# ---------------------------------------------------------------------------
# Stage 2: profile
# ---------------------------------------------------------------------------

def stage_profile() -> None:
    st.title("2. What's in the data")
    st.write("Code profiled every column. This profile, not your raw rows, is what Claude will read.")
    for p in ss.state.profiles:
        with st.expander(f"{p.table_name}: {p.row_count:,} rows, {len(p.columns)} columns"):
            st.dataframe(pd.DataFrame([{
                "column": c.name, "type": c.data_type, "empty %": c.null_pct, "distinct": c.distinct_count,
                "min": str(c.min_value or ""), "max": str(c.max_value or ""),
                "examples": ", ".join(str(v) for v in c.sample_values[:3]),
            } for c in p.columns]), hide_index=True, width="stretch")
    if st.button("Ask Claude to propose the semantic layer", type="primary"):
        ask_for_semantics()


def ask_for_semantics(feedback: str = "") -> None:
    llm = get_llm()
    with st.spinner("Claude is reading the profiles..."):
        try:
            orchestrator.propose_semantics(ss.state, llm, feedback)
        except LLMError as e:
            st.error(str(e))
            st.stop()
    ss.proposed = ss.state.context.model_copy(deep=True)  # kept to compare with your edits
    ss.version += 1
    ss.stage = "semantic"
    st.rerun()


# ---------------------------------------------------------------------------
# Stage 3: checkpoint 1, the semantic layer
# ---------------------------------------------------------------------------

def stage_semantic() -> None:
    st.title("3. Checkpoint 1: review the semantic layer")
    st.write(
        "Claude proposed what each table, column and metric means. Code already checked it against the "
        "data. Edit anything that's wrong (click a cell), then approve. Every later number uses these "
        "definitions, so this is the cheapest place to catch a mistake."
    )
    ctx, v = ss.state.context, ss.version
    show_check(ss.state.context_check)

    summary = st.text_area("What the data is about", ctx.domain_summary, key=f"summary_{v}")
    grain = st.selectbox("Default time grain", ["day", "week", "month"],
                         index=["day", "week", "month"].index(ctx.default_grain), key=f"grain_{v}")

    st.subheader("Tables")
    tables = st.data_editor(pd.DataFrame([t.model_dump() for t in ctx.tables]), key=f"tables_{v}",
                            disabled=["table"], hide_index=True, width="stretch")

    st.subheader("Metrics")
    st.caption("expression and filter are SQL. Example: expression SUM(amount), filter status = 'delivered'.")
    metrics = st.data_editor(
        pd.DataFrame([m.model_dump() for m in ctx.metrics]), key=f"metrics_{v}", num_rows="dynamic",
        hide_index=True, width="stretch",
        column_config={"additive": st.column_config.CheckboxColumn(help="Do segment values add up to the total?")},
    )

    st.subheader("Joins")
    st.caption("match_rate is measured by code: the share of rows whose key finds a partner.")
    joins = st.data_editor(pd.DataFrame([r.model_dump() for r in ctx.relationships]), key=f"joins_{v}",
                           num_rows="dynamic", disabled=["match_rate"], hide_index=True, width="stretch")

    st.subheader("Columns")
    columns = st.data_editor(
        pd.DataFrame([c.model_dump() for c in ctx.columns]), key=f"columns_{v}", disabled=["table", "column"],
        hide_index=True, width="stretch",
        column_config={"role": st.column_config.SelectboxColumn(
            options=["id", "timestamp", "measure", "dimension", "status", "text"], required=True)},
    )

    st.subheader("Date rules")
    st.caption("later_column must never be before earlier_column. The quality checks test these.")
    rules_df = pd.DataFrame([r.model_dump() for r in ctx.date_rules]) if ctx.date_rules else pd.DataFrame(
        columns=["earlier_table", "earlier_column", "later_table", "later_column", "join_column"])
    rules = st.data_editor(rules_df, key=f"rules_{v}", num_rows="dynamic", hide_index=True, width="stretch")

    def edited_context() -> DatasetContext | None:
        try:
            return DatasetContext(
                domain_summary=summary, default_grain=grain, tables=records(tables), columns=records(columns),
                relationships=records(joins), metrics=records(metrics), date_rules=records(rules),
            )
        except ValidationError as e:
            st.error(f"Some edited cells are missing or the wrong type: {e.error_count()} problem(s). "
                     f"First: {e.errors()[0]['loc']} {e.errors()[0]['msg']}")
            return None

    c1, c2 = st.columns(2)
    if c1.button("Check my edits"):
        edited = edited_context()
        if edited:
            orchestrator.recheck_semantics(ss.state, edited)
            st.rerun()
    if c2.button("Approve and continue", type="primary"):
        edited = edited_context()
        if edited:
            check = orchestrator.recheck_semantics(ss.state, edited)
            if not check.ok:
                st.error("Fix the errors above first.")
                st.rerun()
            orchestrator.approve_semantics(ss.state, ss.proposed, edited)
            with st.spinner("Running quality checks; Claude is explaining them and proposing fixes..."):
                try:
                    orchestrator.propose_quality(ss.state, get_llm())
                except LLMError as e:
                    st.error(str(e))
                    st.stop()
            ss.version += 1
            ss.stage = "cleaning"
            st.rerun()

    with st.expander("Not happy? Ask Claude for a new proposal with your feedback"):
        feedback = st.text_area("Feedback", placeholder="e.g. revenue should exclude returned orders",
                                key=f"feedback_{v}")
        if st.button("Ask again") and feedback.strip():
            ask_for_semantics(feedback)


# ---------------------------------------------------------------------------
# Stage 4: checkpoint 2, cleaning
# ---------------------------------------------------------------------------

def issues_frame(report) -> pd.DataFrame:
    return pd.DataFrame([{
        "#": n, "severity": i.severity, "check": i.check, "where": f"{i.table}.{i.column or '*'}",
        "rows": i.rows_affected, "%": i.pct_affected, "found by code": i.description, "Claude's explanation": i.explanation,
    } for n, i in enumerate(report.issues, start=1)])


def stage_cleaning() -> None:
    st.title("4. Checkpoint 2: approve the cleaning")
    report, v = ss.state.dq_report, ss.version
    st.metric("Quality score before cleaning", f"{report.quality_score} / 100")
    st.subheader(f"Issues found ({len(report.issues)})")
    st.dataframe(issues_frame(report), hide_index=True, width="stretch")

    st.subheader("Proposed cleaning steps")
    st.write(
        "Each step is one SELECT that reads from {input}, the table as it was before the step. Raw tables "
        "are never changed: approved steps build new clean_ tables. Edit the SQL if you like; your version "
        "goes through the same SQL guard. Rows changed is measured by code, as if the step ran alone on the raw table."
    )
    for step in ss.state.steps:
        with st.container(border=True):
            st.markdown(f"**{step.step_id}. {step.title}**  ·  table `{step.table}`  ·  fixes issues "
                        f"{', '.join(map(str, step.fixes_issues)) or '-'}")
            st.caption(step.why)
            sql = st.text_area("SQL", step.sql, key=f"sql_{step.step_id}_{v}", height=80)
            if sql.strip() != step.sql:
                cleaning.edit_step(step, sql, ss.state.db_path)  # re-checked on every edit
            if step.error:
                st.error(f"Code rejected this SQL: {step.error}")
            else:
                st.caption(f"Changes {step.rows_changed:,} of {step.rows_before:,} rows "
                           f"({step.rows_before - step.rows_after:,} removed)."
                           + ("  ·  You edited this step." if step.status == "edited" else ""))
            st.checkbox("Approve this step", key=f"ok_{step.step_id}_{v}", disabled=bool(step.error))

    if ss.state.not_fixed:
        st.subheader("Left alone on purpose")
        for n in ss.state.not_fixed:
            st.write(f"Issue {n.issue_number}: {n.reason}")

    if st.button("Apply the approved steps", type="primary"):
        for step in ss.state.steps:
            if ss.get(f"ok_{step.step_id}_{v}") and not step.error:
                step.status = "edited" if step.sql != step.original_sql else "approved"
            else:
                step.status = "rejected"
        with st.spinner("Building clean tables and re-running the quality checks..."):
            orchestrator.apply_cleaning(ss.state)
        ss.stage = "done"
        st.rerun()


# ---------------------------------------------------------------------------
# Stage 5: clean data, revert, try the tools
# ---------------------------------------------------------------------------

def example_args(name: str, ctx: DatasetContext) -> dict:
    """Sensible starting arguments for the 'Try a tool' box, built from the semantic layer."""
    metric = next((m.name for m in ctx.metrics if m.additive), ctx.metrics[0].name if ctx.metrics else "")
    count = next((m.name for m in ctx.metrics if m.additive and m.unit == "count"), metric)
    dims = ctx.columns_with_role("dimension")
    dim = f"{dims[0].table}.{dims[0].column}" if dims else ""
    measure = next((f"{c.table}.{c.column}" for c in ctx.columns_with_role("measure")), "")
    table = ctx.tables[0].table if ctx.tables else ""
    a, b = "2026-10", "2026-11"
    return {
        "describe_table": {"table": table},
        "compare_periods": {"metric": metric, "period_a": a, "period_b": b},
        "breakdown_by": {"metric": metric, "dimension": dim, "period_a": a, "period_b": b},
        "decompose_metric": {"total_metric": metric, "count_metric": count, "period_a": a, "period_b": b},
        "trend": {"metric": metric, "start": "2026-06", "end": b, "grain": ctx.default_grain},
        "distribution": {"column": measure},
        "top_n": {"metric": metric, "dimension": dim, "period": b, "n": 10},
        "run_sql": {"sql": f"SELECT * FROM clean_{table} LIMIT 10"},
    }[name]


def stage_done() -> None:
    state = ss.state
    st.title("5. Clean data ready")
    c1, c2 = st.columns(2)
    c1.metric("Quality score before", f"{state.dq_report.quality_score} / 100")
    c2.metric("Quality score after", f"{state.after_report.quality_score} / 100",
              delta=round(state.after_report.quality_score - state.dq_report.quality_score, 2))

    st.subheader("Clean tables")
    st.dataframe(pd.DataFrame([{"table": t, **info} for t, info in state.clean_summary.items()]),
                 hide_index=True, width="stretch")

    st.subheader("Steps")
    for step in state.steps:
        cols = st.columns([5, 1])
        if step.output_table:
            cols[0].markdown(f"**{step.step_id}. {step.title}** ({step.status}): {step.rows_before:,} → "
                             f"{step.rows_after:,} rows, {step.rows_changed:,} changed  \n`{step.sql}`")
            if cols[1].button("Revert", key=f"revert_{step.step_id}"):
                with st.spinner("Rebuilding without this step..."):
                    orchestrator.revert_step(state, step.step_id)
                st.rerun()
        else:
            cols[0].markdown(f"~~{step.step_id}. {step.title}~~ ({step.status})"
                             + (f" · error: {step.error}" if step.error and step.accepted else ""))

    if state.after_report.issues:
        with st.expander(f"Issues still in the clean data ({len(state.after_report.issues)})"):
            st.dataframe(issues_frame(state.after_report), hide_index=True, width="stretch")

    st.subheader("Try a tool")
    st.write("These are the tools the analytics agent will use on Day 3. Each one builds SQL from the "
             "approved semantic layer and runs it read-only on the clean tables.")
    name = st.selectbox("Tool", list(TOOLS), index=list(TOOLS).index("breakdown_by"))
    st.caption(TOOLS[name].description)
    args_text = st.text_area("Arguments (JSON)", json.dumps(example_args(name, state.context), indent=2),
                             key=f"args_{name}", height=150)
    if st.button("Run tool"):
        try:
            args = json.loads(args_text)
        except json.JSONDecodeError as e:
            st.error(f"That isn't valid JSON: {e}")
            st.stop()
        result = run_tool(name, args, state.context, state.db_path, state.logger)
        if result.error:
            st.error(result.error)
        else:
            if result.summary:
                st.json(result.summary)
            if result.note:
                st.info(result.note)
            if result.rows:
                st.dataframe(pd.DataFrame(result.rows), hide_index=True, width="stretch")
            with st.expander("How this was computed (SQL)"):
                for s in result.sql:
                    st.code(s, language="sql")


# ---------------------------------------------------------------------------
# Main: draw the sidebar, then the current stage
# ---------------------------------------------------------------------------

sidebar()
{"load": stage_load, "profile": stage_profile, "semantic": stage_semantic,
 "cleaning": stage_cleaning, "done": stage_done}[ss.stage]()
