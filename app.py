"""
app.py: the web app (Streamlit), one page per stage. Start it with:

    streamlit run app.py

Streamlit turns this script into a web page. The one thing to know: every time
you click a button, Streamlit runs this WHOLE file again from the top. So
anything we want to keep between clicks (the run, Claude's proposals, your
decisions) is stored in st.session_state, a dictionary that survives reruns.
Claude is only called when you click a button that asks for it, never on a
plain rerun, so clicking around costs nothing.

The page moves through stages, stored in st.session_state.stage:

  load      pick the demo data or upload CSVs
  profile   see what's in the tables (and preview the raw rows), then ask Claude for the semantic layer
  semantic  CHECKPOINT 1: review and edit the semantic layer, then approve
  cleaning  CHECKPOINT 2: review each cleaning step, edit its SQL, approve or reject
  done      clean tables built: before/after quality, revert steps, try the tools
  ask       type a business question
  plan      CHECKPOINT 3: review and edit the analysis plan, then run the agent
  findings  the answer, findings with traced numbers, and every tool call;
            the KPI row and a chart under each finding
  report    CHECKPOINT 4: keep or drop findings, pick charts, edit the report's words,
            then build and download the HTML report

On the findings and report pages, "Question this" asks Claude to check one finding again.

The sidebar has the cost controls: which model runs the analysis, the
budget cap for the run, and a live cost meter.
"""

import json

import pandas as pd
import streamlit as st
from pydantic import ValidationError

import config
import orchestrator
from core.export_clean import clean_data_zip
from core import cleaning, preview
from core.issue_actions import action_sql, actions_for, build_step, label_for
from core.formatting import format_value, tidy_numbers, unit_from_label
from core.ingestion import is_date_type
from core.naming import label
from core.provenance import trace_all
from agents.report_agent import check_draft, fill
from agents.analytics_agent import analyst_items, estimate_continue_cost
from agents.helper_agent import ask_about_page
from agents.metric_agent import VERDICTS, propose_metric
from agents.quality_agent import context_summary
from core.glossary import term
from agents.viz_agent import candidate_specs
from core.llm import LLM, LLMError
from dashboard.charts import build_figure, chart_rows, plotly_config, unit_for
from dashboard.tables import finding_tables, formatted_rows, table_html, tables_html
from schemas.analysis import CHECKS, QUESTION_TYPES, AnalysisPlan
from data.generate_ecommerce import generate
from data.generate_saas import generate as generate_saas
from schemas.context import DatasetContext
from schemas.report import ReportDraft
from tools.registry import TOOLS, run_tool

st.set_page_config(page_title="Reconclave", page_icon="📊", layout="wide")
# A light touch of styling on top of the theme in .streamlit/config.toml. Only stable hooks
# (data-testid attributes), so a Streamlit update can't break the page, at worst a style goes missing.
#  - hide the "Press Ctrl+Enter to apply" hint (typed text is kept as soon as you click elsewhere)
#  - KPI numbers as cards, a quieter page title, the step list in the sidebar as a stepper
st.markdown("""<style>
[data-testid='InputInstructions'] {display: none;}
[data-testid='stDecoration'] {display: none;}
.block-container {padding-top: 2.2rem; max-width: 1280px;}
h1 {font-size: 1.9rem !important; letter-spacing: -0.01em;}
[data-testid='stMetric'] {border: 1px solid rgba(128,128,128,0.22); border-radius: 10px; padding: 12px 16px;}
.brand {display: flex; justify-content: space-between; align-items: center; font-size: 0.82rem; opacity: 0.75;
        margin: -0.6rem 0 0.4rem;}
.brand b {letter-spacing: 0.02em;}
.progress-line {height: 3px; border-radius: 2px; background: rgba(128,128,128,0.18); margin-bottom: 1.2rem;}
.progress-line > div {height: 3px; border-radius: 2px; background: #F08A24;}
section[data-testid='stSidebar'] button[kind='tertiary'] {justify-content: flex-start; width: 100%; padding: 0.15rem 0.5rem;
        min-height: 0;}
.step {padding: 0.3rem 0.5rem; margin: 0.1rem 0; border-radius: 8px; font-size: 0.95rem;}
.step.now {background: rgba(240,138,36,0.16); font-weight: 600;}
.step.locked {opacity: 0.45;}
/* Step headers inside cards: no link icon on hover. */
h5 [data-testid="stHeaderActionElements"] { display: none; }
/* Buttons: the main action on a page is filled orange with dark text; every other
   button has an orange outline and orange text, so all buttons share one colour. */
[data-testid="stBaseButton-primary"] {background: #F08A24 !important; border-color: #F08A24 !important;
        color: #14213D !important; font-weight: 600;}
[data-testid="stBaseButton-primary"]:hover {filter: brightness(1.06);}
[data-testid="stBaseButton-secondary"] {border-color: #E0802A !important; color: #C96F1C !important;
        background: transparent !important;}
[data-testid="stBaseButton-secondary"]:hover {background: rgba(240,138,36,0.10) !important;}
[data-testid="stBaseButton-secondary"]:disabled, [data-testid="stBaseButton-primary"]:disabled {opacity: 0.45;}
</style>""", unsafe_allow_html=True)
ss = st.session_state
ss.setdefault("stage", "load")
ss.setdefault("version", 0)  # bumped whenever Claude makes a new proposal, so the edit tables reset
ss.setdefault("model_label", next(iter(config.MODEL_CHOICES)))  # Haiku by default (first in the list)
ss.setdefault("budget", config.RUN_BUDGET_USD)
DEMO_QUESTION = ("Why did revenue decline in November compared with October, "
                 "and which cities and product categories drove it?")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def get_llm():
    """The Claude connection for this run, with the budget from the settings. (Tests put a fake in ss.test_llm.)"""
    if "test_llm" in ss:
        llm = ss.test_llm
    else:
        if ss.get("llm") is None:
            try:
                ss.llm = LLM(logger=ss.state.logger)
            except LLMError as e:
                st.error(str(e))
                st.stop()
        llm = ss.llm
    llm.budget_usd = ss.budget
    return llm


def analysis_model() -> str:
    """The model picked in the sidebar for the plan and the agent loop."""
    return config.MODEL_CHOICES[ss.model_label]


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


def ask_claude_box(checkpoint: str, page_text: str) -> None:
    """
    A read-only "Ask Claude" box. Haiku answers from what is on this page and the
    glossary; it can't change anything. Questions and answers stay on the page for this run.
    """
    history = ss.setdefault(f"qa_{checkpoint}", [])
    with st.expander("Ask Claude about this page (read-only)", expanded=bool(history)):
        st.caption("For clarifying questions, e.g. \"Is my metric additive?\". Claude answers on Haiku (well under a "
                   "cent) from what is on this page. It never edits anything: you make every change yourself.")
        for q, a in history:
            st.markdown(f"**You:** {q}  \n**Claude:** {a}")
        box = f"ask_{checkpoint}"

        def ask() -> None:
            question = ss.get(box, "").strip()
            if not question:
                return
            try:
                history.append((question, ask_about_page(question, checkpoint, page_text, get_llm(),
                                                         ss.state.logger)))
            except LLMError as e:
                history.append((question, f"(No answer: {e})"))
            ss[box] = ""

        st.text_input("Your question", key=box)
        st.button("Ask", key=f"askbtn_{checkpoint}", on_click=ask)


def semantic_page_text() -> str:
    ctx, check = ss.state.context, ss.state.context_check
    return (context_summary(ctx) + "\n\nMetrics in full:\n"
            + "\n".join(f"- {m.model_dump_json()}" for m in ctx.metrics)
            + "\nJoins: " + "; ".join(f"{r.from_table}.{r.from_column} -> {r.to_table}.{r.to_column} "
                                        f"(match rate {r.match_rate})" for r in ctx.relationships)
            + "\nCode check errors: " + ("; ".join(check.errors) or "none")
            + "\nCode check warnings: " + ("; ".join(check.warnings) or "none"))


def cleaning_page_text() -> str:
    state = ss.state
    lines = [f"Quality score before cleaning: {state.dq_report.quality_score} / 100", "Issues found by code:"]
    lines += [f"{n}. [{i.severity}] {i.description} Claude: {i.explanation}"
              for n, i in enumerate(state.dq_report.issues, start=1)]
    lines += ["Claude's proposed steps:"]
    lines += [f"{s.step_id}. {s.title} on {s.table}: {s.sql} (fixes issues {s.fixes_issues}; changes "
              f"{s.rows_changed} of {s.rows_before} rows){' ERROR: ' + s.error if s.error else ''}. Why: {s.why}"
              for s in claude_steps()]
    lines += [f"Left alone: issue {x.issue_number}: {x.reason}" for x in state.not_fixed]
    return "\n".join(lines)


def plan_page_text() -> str:
    plan = ss.state.plan
    return (f"Question: {plan.question}\nKind of question: {plan.question_type}\nPlan steps:\n" + "\n".join(f"{n}. {s.step} (tool: {s.tool or 'Claude decides'})"
            for n, s in enumerate(plan.steps, start=1))
            + f"\nTools available: {', '.join(TOOLS)}\nAnalyst additions so far: "
            + ("; ".join(ss.get(f"additions_{ss.version}", [])) or "none"))


def report_page_text() -> str:
    run, draft = ss.state.analysis, ss.state.report_draft
    findings = "\n".join(f"{n}. {f.headline} ({f.confidence}). {f.detail}"
                          for n, f in enumerate(run.result.findings, start=1))
    return (f"Question: {run.question}\nAnswer: {run.result.answer}\nFindings:\n{findings}\n"
            f"Report title: {fill(draft.title, ss.state.report_numbers)}\n"
            f"Summary: {fill(draft.executive_summary, ss.state.report_numbers)}\n"
            f"Data notes: {'; '.join(run.result.caveats) or 'none'}")


STAGES = {
    "load": "1. Load data", "profile": "2. Profile", "semantic": "3. Semantic layer (checkpoint 1)",
    "cleaning": "4. Cleaning (checkpoint 2)", "done": "5. Clean data and tools", "ask": "6. Ask a question",
    "plan": "7. Plan (checkpoint 3)", "findings": "8. Findings",
    "report": "9. Report (checkpoint 4)",
}


def can_view(key: str) -> bool:
    """A step can be opened once it has something to show."""
    state = ss.get("state")
    if key == "load":
        return True
    if state is None:
        return False
    return {"profile": True, "semantic": state.context is not None, "cleaning": state.dq_report is not None,
            "done": state.after_report is not None, "ask": state.after_report is not None,
            "plan": state.plan is not None and "proposed_plan" in ss,
            "findings": state.analysis is not None,
            "report": state.report_draft is not None and "proposed_report" in ss}[key]


def prefill_cleaning() -> None:
    """Set checkpoint 2's switches to what you decided last time (Streamlit forgets widgets you can't see)."""
    for step in ss.state.steps:
        ss[f"ok_{step.step_id}_{ss.version}"] = step.accepted


def go_to(key: str) -> None:
    """Open an earlier (or later, already reached) step from the sidebar. Viewing changes nothing."""
    ss.pending = None
    if key == "cleaning" and ss.state.after_report is not None:
        prefill_cleaning()
    ss.state.logger.log("step_viewed", stage=key) if "state" in ss else None
    ss.stage = key


def gate(stage: str, clicked: bool, changed: bool) -> str:
    """
    The warning before a change that makes later steps stale.
    Returns "go" (do it), "skip" (nothing changed: just move on), or "" (waiting for your answer).
    Only warns when something was really built after this step AND you really changed this step.
    """
    if clicked:
        ss.pending = stage
    if ss.get("pending") != stage:
        return ""
    later = orchestrator.later_steps(ss.state, stage)
    if not later:
        ss.pending = None
        return "go"
    if not changed:
        ss.pending = None
        return "skip"
    st.warning(f"This change clears {', '.join(later[:-1]) + ' and ' if len(later) > 1 else ''}{later[-1]}, "
               "because they were built on what you are changing. Your earlier choices are pre-filled where they "
               "still apply. Continue?")
    yes, no, _ = st.columns([2, 1, 3])
    if yes.button("Yes, redo the later steps", type="primary", key=f"yes_{stage}"):
        ss.pending = None
        orchestrator.invalidate(ss.state, stage)
        return "go"
    if no.button("Cancel", key=f"no_{stage}"):
        ss.pending = None
        st.rerun()
    return ""


def sidebar() -> None:
    with st.sidebar:
        st.header("📊 Reconclave")
        st.caption("The AI explains and chooses. Code calculates and checks.")
        # Finished steps are clickable. Looking is free; changes warn only where they matter.
        # Drawn as a stepper: done (✓, click to open), the current step highlighted, later ones locked.
        order = list(STAGES)
        for key, label in STAGES.items():
            if key == ss.stage:
                st.markdown(f"<div class='step now'>● {label}</div>", unsafe_allow_html=True)
            elif order.index(key) <= ss.get("reached", 0) and can_view(key):
                st.button(f"✓ {label}", key=f"nav_{key}", type="tertiary", on_click=go_to, args=(key,))
            else:
                st.markdown(f"<div class='step locked'>○ {label}</div>", unsafe_allow_html=True)

        st.divider()
        st.subheader("Settings")
        st.selectbox("Model for the analysis", list(config.MODEL_CHOICES), key="model_label",
                     help="Used for the analysis plan and the agent loop. The one-shot steps always use Haiku.")
        st.number_input("Budget for this run (US$)", min_value=0.05, max_value=10.0, step=0.25, key="budget",
                        help="At 80% the agent is told to wrap up; at 100% no more calls are made.")

        if "state" in ss:
            st.divider()
            st.subheader("Cost meter")
            llm = ss.get("test_llm") or ss.get("llm")
            spent = llm.total_cost_usd if llm is not None else 0.0
            st.progress(min(spent / ss.budget, 1.0), text=f"${spent:.4f} of ${ss.budget:.2f} spent")
            if llm is not None and llm.cost_by_stage:
                st.caption("  \n".join(f"{stage}: ${cost:.4f}" for stage, cost in llm.cost_by_stage.items()))
                if llm.saved_by_cache_usd:
                    st.caption(f"Prompt caching saved ${llm.saved_by_cache_usd:.4f}")
            st.caption(f"Run: {ss.state.run_id}  \nLog: runs/{ss.state.run_id}/log.jsonl")
        if st.button("Start over"):
            for key in list(ss.keys()):
                if key not in ("test_llm", "model_label", "budget"):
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
        st.write("Two fake businesses, June to November 2026, to show the tool works for any industry.")
        st.caption("**Online shop:** orders, customers, products and deliveries. Try: *Why did revenue fall in "
                   "November compared with October?*")
        if st.button("Use the demo e-commerce data", type="primary"):
            if not list(config.RAW_DATA_DIR.glob("*.csv")):
                generate(config.RAW_DATA_DIR)
            start(config.RAW_DATA_DIR)
        st.caption("**Software company (SaaS):** accounts, monthly subscription invoices (MRR), weekly product "
                   "usage and support tickets. Try: *Why did MRR fall in November?*")
        if st.button("Use the demo SaaS data", type="primary"):
            if not list(config.SAAS_DATA_DIR.glob("*.csv")):
                generate_saas(config.SAAS_DATA_DIR)
            start(config.SAAS_DATA_DIR)
    with right:
        st.subheader("Your own CSVs")
        files = st.file_uploader("Upload one or more CSV files", type="csv", accept_multiple_files=True)
        if files and st.button("Load these files", type="primary"):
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
        row, side = st.columns([6, 1])
        if side.button("Preview data", key=f"preview_{p.table_name}", width="stretch"):
            preview_dialog(p)
        with row.expander(f"{p.table_name}: {p.row_count:,} rows, {len(p.columns)} columns"):
            st.dataframe(pd.DataFrame([{
                "column": c.name, "type": c.data_type, "empty %": c.null_pct, "distinct": c.distinct_count,
                "min": str(c.min_value or ""), "max": str(c.max_value or ""),
                "examples": ", ".join(str(v) for v in c.sample_values[:3]),
            } for c in p.columns]), hide_index=True, width="stretch")
    if ss.state.context is not None:
        st.info("You already have a semantic layer. Open checkpoint 1 from the sidebar to view or change it.")
    label = "Ask Claude for a brand-new semantic layer" if ss.state.context is not None else \
        "Ask Claude to propose the semantic layer"
    decision = gate("profile", st.button(label, type="primary"), changed=True)
    if decision == "go":
        ask_for_semantics()


@st.dialog("Preview data", width="large")
def preview_dialog(profile) -> None:
    """The raw rows of one file in a pop-up, with filters that search the whole file. No AI."""
    table = profile.table_name
    st.markdown(f"**{table}** · {profile.row_count:,} rows")
    st.caption("Your file as it was loaded, before any cleaning. Nothing here is sent to Claude.")
    by_name = {c.name: c for c in profile.columns}
    chosen = st.multiselect("Filter by column", list(by_name), key=f"pv_cols_{table}",
                            placeholder="Pick one or more columns to filter")
    filters = [preview_filter(table, by_name[name]) for name in chosen]
    rows, matching = preview.preview_rows(table, filters, ss.state.db_path)
    if filters:
        st.caption(f"{matching:,} of {profile.row_count:,} rows match. Showing "
                   + ("all of them." if matching <= len(rows) else f"the first {len(rows)}."))
    else:
        st.caption(f"Showing the first {len(rows):,} rows. Filters search the whole file.")
    if rows.empty:
        st.info("No rows match these filters.")
    else:
        st.dataframe(rows, hide_index=True, width="stretch", height=430)


def preview_filter(table: str, col) -> preview.ColumnFilter:
    """The filter inputs for one column. The kind depends on the column (core/preview.py)."""
    kind, key = preview.filter_kind(col), f"pv_{table}_{col.name}"
    f = preview.ColumnFilter(column=col.name, kind=kind)
    if kind == "values":
        f.values = st.multiselect(col.name, preview.tick_list(table, col.name, ss.state.db_path), key=key,
                                  placeholder="All values")
    elif kind == "contains":
        f.text = st.text_input(f"{col.name} contains", key=key)
    else:
        a, b = st.columns(2)
        if is_date_type(col.data_type):
            as_date = lambda v: pd.Timestamp(v).date() if v else None
            limits = dict(min_value=as_date(col.min_value), max_value=as_date(col.max_value))
            f.low = a.date_input(f"{col.name} from", value=None, key=f"{key}_low", **limits)
            f.high = b.date_input(f"{col.name} to", value=None, key=f"{key}_high", **limits)
        else:
            f.low = a.number_input(f"{col.name} from", value=None, key=f"{key}_low", placeholder=f"lowest: {col.min_value}")
            f.high = b.number_input(f"{col.name} to", value=None, key=f"{key}_high", placeholder=f"highest: {col.max_value}")
    return f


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
                            disabled=["table"], hide_index=True, width="stretch",
                            column_config={"grain": st.column_config.TextColumn(help=term("grain")),
                                           "time_column": st.column_config.TextColumn(help=term("time_column"))})

    st.subheader("Metrics")
    st.caption("expression and filter are SQL. Example: expression SUM(amount), filter status = 'delivered'.")
    metrics = st.data_editor(
        pd.DataFrame([m.model_dump() for m in ctx.metrics]), key=f"metrics_{v}", num_rows="dynamic",
        hide_index=True, width="stretch",
        column_config={"additive": st.column_config.CheckboxColumn(help=term("additive")),
                       "expression": st.column_config.TextColumn(help=term("expression")),
                       "filter": st.column_config.TextColumn(help=term("filter")),
                       "unit": st.column_config.TextColumn(help=term("unit"))},
    )

    metric_box = st.container()   # "add or edit a metric in plain English" goes here (filled below)

    st.subheader("Joins")
    st.caption("match_rate is measured by code: the share of rows whose key finds a partner.")
    joins = st.data_editor(pd.DataFrame([r.model_dump() for r in ctx.relationships]), key=f"joins_{v}",
                           num_rows="dynamic", disabled=["match_rate"], hide_index=True, width="stretch",
                           column_config={"match_rate": st.column_config.NumberColumn(help=term("match_rate"))})

    st.subheader("Columns")
    columns = st.data_editor(
        pd.DataFrame([c.model_dump() for c in ctx.columns]), key=f"columns_{v}", disabled=["table", "column"],
        hide_index=True, width="stretch",
        column_config={"role": st.column_config.SelectboxColumn(
            options=["id", "timestamp", "measure", "dimension", "status", "text"], required=True, help=term("role"))},
    )

    st.subheader("Date rules", help=term("date_rule"))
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

    with metric_box:
        metric_helper(edited_context, v)

    c1, c2 = st.columns(2)
    if c1.button("Check my edits"):
        edited = edited_context()
        if edited:
            orchestrator.recheck_semantics(ss.state, edited)
            st.rerun()
    clicked = c2.button("Approve and continue", type="primary")
    edited_now = edited_context() if (clicked or ss.get("pending") == "semantic") else None
    approved_before = ss.get("approved_context")
    changed = edited_now is None or approved_before is None or edited_now.model_dump() != approved_before
    decision = gate("semantic", clicked, changed)
    if decision == "skip":     # nothing changed: carry on to checkpoint 2 as it was
        go_to("cleaning")
        st.rerun()
    if decision == "go":
        edited = edited_now
        if edited:
            check = orchestrator.recheck_semantics(ss.state, edited)
            if not check.ok:
                st.error("Fix the errors above first.")
                st.rerun()
            orchestrator.approve_semantics(ss.state, ss.proposed, edited)
            ss.approved_context = edited.model_dump()
            with st.spinner("Running quality checks; Claude is explaining them and proposing fixes..."):
                try:
                    orchestrator.propose_quality(ss.state, get_llm())
                except LLMError as e:
                    st.error(str(e))
                    st.stop()
            ss.version += 1
            ss.stage = "cleaning"
            st.rerun()

    ask_claude_box("Checkpoint 1: the semantic layer", semantic_page_text())

    with st.expander("Not happy? Ask Claude for a new proposal with your feedback"):
        feedback = st.text_area("Feedback", placeholder="e.g. revenue should exclude returned orders",
                                key=f"feedback_{v}")
        if st.button("Ask again") and feedback.strip():
            ask_for_semantics(feedback)


NEW_METRIC = "A new metric"


def metric_helper(edited_context, v: int) -> None:
    """
    Describe a metric in plain English; Claude (Haiku) proposes the definition,
    code checks it and computes a sample value, and you decide whether to add it.
    """
    with st.expander("Add or edit a metric in plain English", expanded="metric_check" in ss):
        names = [m.name for m in ss.state.context.metrics]
        target = st.selectbox("Which metric", [NEW_METRIC, *names], key=f"mt_target_{v}")
        request = st.text_area(
            "Describe it", key=f"mt_req_{v}", height=80,
            placeholder="e.g. repeat purchase rate: share of customers with 2 or more orders in the month"
            if target == NEW_METRIC else "e.g. count cancelled orders too")
        if st.button("Ask Claude to define it") and request.strip():
            existing = None if target == NEW_METRIC else ss.state.context.metric(target)
            base = edited_context() or ss.state.context
            with st.spinner("Claude is reading the columns; code will check the definition..."):
                try:
                    ss.metric_check = (target, propose_metric(request.strip(), base, ss.state.profiles, get_llm(),
                                                              ss.state.db_path, existing, ss.state.logger))
                except LLMError as e:
                    st.error(str(e))
        if "metric_check" not in ss:
            return
        target, check = ss.metric_check
        p = check.proposal
        (st.error if p.verdict == "not_possible" else st.warning if p.verdict != "feasible" else st.success)(
            f"**{VERDICTS[p.verdict]}.** {p.explanation}")
        if p.metric is not None:
            m = p.metric
            st.dataframe(pd.DataFrame([m.model_dump()]), hide_index=True, width="stretch")
            for e in check.errors:
                st.error(e)
            for w in check.warnings:
                st.warning(w)
            if check.sample:
                st.caption("Sample value, computed by code: " + "  ·  ".join(
                    f"{period}: {format_value(value, m.unit)}" for period, value in check.sample)
                    + ". Does that look sane?")
        a, b = st.columns(2)
        label = "Add to metrics" if target == NEW_METRIC else f"Replace {target} with this"
        if p.metric is not None and a.button(label, type="primary", disabled=not check.usable,
                                             help=None if check.usable else "Fix the errors first (or discard)."):
            edited = edited_context()
            if edited:
                edited.metrics = [x for x in edited.metrics if x.name != (None if target == NEW_METRIC else target)]
                edited.metrics.append(p.metric)
                orchestrator.recheck_semantics(ss.state, edited)
                ss.state.logger.log("metric_added", metric=p.metric.model_dump(),
                                    replaced=None if target == NEW_METRIC else target)
                del ss["metric_check"]
                ss.version += 1   # the tables above reload with the new metric in them
                st.rerun()
        if b.button("Discard"):
            del ss["metric_check"]
            st.rerun()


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
    st.metric("Quality score before cleaning", f"{report.quality_score} / 100", help=term("quality_score"))
    st.subheader(f"Issues found ({len(report.issues)})")
    st.dataframe(issues_frame(report), hide_index=True, width="stretch")

    user_steps, actions = issue_actions_section(report, v)

    st.subheader("Proposed cleaning steps")
    st.write(
        "Each step is one SELECT that reads from {input}, the table as it was before the step. Raw tables "
        "are never changed: approved steps build new clean_ tables. Edit the SQL if you like; your version "
        "goes through the same SQL guard. Rows changed is measured by code, as if the step ran alone on the raw table."
    )
    ok_key = lambda step: f"ok_{step.step_id}_{v}"
    usable = [s for s in claude_steps() if not s.error]

    def set_all(value: bool) -> None:
        for s in usable:
            ss[ok_key(s)] = value

    b1, b2, _ = st.columns([1, 1, 3])
    b1.button("Approve all steps", on_click=set_all, args=(True,), disabled=not usable)
    b2.button("Clear all", on_click=set_all, args=(False,), disabled=not usable)

    for step in claude_steps():
        with st.container(border=True):
            head, switch = st.columns([4, 1])
            head.markdown(f"##### {step_label(step)}: {step.title}")
            head.caption(step_details(step))
            switch.toggle("Approve this step", key=ok_key(step), disabled=bool(step.error))
            st.caption(f"Why: {step.why}")
            sql = st.text_area("SQL", step.sql, key=f"sql_{step.step_id}_{v}", height=80)
            if sql.strip() != step.sql:
                cleaning.edit_step(step, sql, ss.state.db_path)  # re-checked on every edit
            if step.error:
                st.error(f"Code rejected this SQL: {step.error}")
            else:
                st.caption(f"Changes {step.rows_changed:,} of {step.rows_before:,} rows "
                           f"({step.rows_before - step.rows_after:,} removed)."
                           + ("  ·  You edited this step." if step.status == "edited" else ""))

    if ss.state.not_fixed:
        st.subheader("Left alone on purpose")
        for n in ss.state.not_fixed:
            st.write(f"Issue {n.issue_number}: {n.reason}")

    approved = {s.step_id for s in usable if ss.get(ok_key(s))}
    skipped = [s for s in claude_steps() if s.step_id not in approved]
    st.write(f"**{len(approved)} of {len(claude_steps())} of Claude's steps approved"
             + (f", plus {len(user_steps)} action(s) of your own.**" if user_steps else ".**"))
    if skipped:
        st.info(f"{join_labels(skipped)} will be skipped. You can still apply them on the next screen, "
                "or come back here.")
    ask_claude_box("Checkpoint 2: the cleaning", cleaning_page_text())

    broken = [u for u in user_steps if u.error]
    if broken:
        st.warning(f"{join_labels(broken)} {'has' if len(broken) == 1 else 'have'} an error and will be skipped until you fix them.")
    signature = (sorted(approved), [(c.step_id, c.sql) for c in claude_steps()],
                 [(u.step_id, u.sql) for u in user_steps if not u.error])
    clicked = st.button("Apply the approved steps", type="primary")
    decision = gate("cleaning", clicked, changed=signature != ss.get("applied_signature"))
    if decision == "skip":
        go_to("done")
        st.rerun()
    if decision == "go":
        ss.applied_signature = signature
        for step in claude_steps():
            if step.step_id in approved:
                step.status = "edited" if step.sql != step.original_sql else "approved"
            else:
                step.status = "rejected"
        with st.spinner("Building clean tables and re-running the quality checks..."):
            orchestrator.apply_cleaning(ss.state, user_steps=[u for u in user_steps if not u.error],
                                        issue_actions=actions)
        if ss.state.plan is not None and not ss.state.plan_approved:
            # The plan was kept: back to checkpoint 3 with your steps and instructions filled in.
            ss.proposed_plan = ss.state.plan.model_copy(deep=True)
            ss.version += 1
            ss[f"additions_{ss.version}"] = analyst_items(ss.state.plan)
            ss.stage = "plan"
        else:
            ss.stage = "done"
        st.rerun()


def step_label(step) -> str:
    """How a step is named on screen: s1 -> "Step 1", u2 -> "Your action 2". The ids stay s1/u2 in logs."""
    number = step.step_id.lstrip("su")
    return f"Your action {number}" if step.step_id.startswith("u") else f"Step {number}"


def join_labels(steps: list) -> str:
    """["Step 1", "Step 3"] -> "Step 1 and Step 3"."""
    names = [step_label(s) for s in steps]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def step_details(step) -> str:
    """The line under a step's header: which table it changes and which issues it fixes."""
    issues = step.fixes_issues
    fixes = (f"Fixes issue {issues[0]}" if len(issues) == 1 else
             f"Fixes issues {', '.join(map(str, issues[:-1]))} and {issues[-1]}" if issues else "Fixes no listed issue")
    return f"Table: {label(step.table)}  ·  {fixes}"


def claude_steps() -> list:
    """Claude's proposed steps (s1, s2, ...), without your own actions (u1, u2, ...)."""
    return [s for s in ss.state.steps if not s.step_id.startswith("u")]


def issue_actions_section(report, v: int) -> tuple[list, dict]:
    """
    An action you pick for every issue, including ones Claude left alone.
    Returns your actions as checked cleaning steps, and your choices (to pre-fill later).
    """
    st.subheader("Your action for each issue")
    st.caption("Pick what happens to the rows each issue found. Code writes the SQL from the check that counted "
               "them, so the action hits exactly those rows. Your actions run after Claude's steps below.")
    covered = {n: step_label(s) for s in claude_steps() for n in s.fixes_issues}
    steps, chosen = [], {}
    for n, issue in enumerate(report.issues, start=1):
        options = actions_for(issue)
        saved = ss.state.issue_actions.get(n, {})
        with st.container(border=True):
            left, right = st.columns([3, 2])
            where = f"{issue.table}.{issue.column}" if issue.column else issue.table
            left.markdown(f"**Issue {n}: {issue.check.replace('_', ' ').capitalize()}** in `{where}`: {issue.rows_affected:,} rows "
                          f"({issue.pct_affected}%)  \n{issue.description}")
            if n in covered:
                left.caption(f"Claude's {covered[n]} below already proposes a fix. Leave this as is unless "
                             "you want something different.")
            # Claude's recommendation is pre-selected (unless its own cleaning step already covers
            # the issue, or you chose something earlier). You decide.
            recommended = issue.recommended_action if issue.recommended_action in options else ""
            if recommended:
                verb = label_for(issue, recommended).lower()
                fill_note = f" with '{issue.recommended_value}'" if recommended == "fill" else ""
                left.caption(f"Claude recommends: **{verb}{fill_note}**."
                             + (f" {issue.recommendation_reason}" if issue.recommendation_reason else ""))
            default = saved.get("action") or ("leave" if n in covered or not recommended else recommended)
            action = right.selectbox("Action", options, format_func=lambda a, i=issue: label_for(i, a),
                                     index=options.index(default), key=f"act_{n}_{v}",
                                     help="Exclude drops the rows. " + term("flag")
                                     + (" Cap: " + term("cap") if "cap" in options else ""))
            if action == "leave":
                chosen[n] = {"action": "leave"}   # remembered, so a recommendation you turned down stays turned down
                continue
            value = sql = None
            if action == "fill":
                value = right.text_input("Default value", saved.get("value") or issue.recommended_value or "Unknown",
                                         key=f"fill_{n}_{v}")
            if action == "sql":
                profile = next(p for p in ss.state.profiles if p.table_name == issue.table)
                start_sql = saved.get("sql") or action_sql(issue, "exclude", profile)
                sql = st.text_area("Your SQL (reads from {input})", start_sql, key=f"usql_{n}_{v}", height=80)
            step = build_step(n, issue, action, ss.state.profiles, value or "", sql, ss.state.db_path)
            chosen[n] = {"action": action, "value": value, "sql": sql}
            if step.error:
                st.error(f"Code rejected this: {step.error}")
            else:
                verb = "flags" if action == "flag" else "changes"
                st.caption(f"Impact preview: {verb} {step.rows_changed:,} of {step.rows_before:,} rows "
                           f"({step.rows_before - step.rows_after:,} removed).  `{step.sql}`")
            steps.append(step)
    return steps, chosen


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


def back_to_cleaning() -> None:
    """Return to checkpoint 2 with each step's switch set the way you left it."""
    go_to("cleaning")   # nothing is cleared yet: you are only warned if you then change something
    st.rerun()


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
    # Take the clean tables anywhere (Excel, Sheets, BI tools), with the log of what was done to them.
    st.download_button("Download the clean data (ZIP of CSVs + cleaning log)", data=clean_data_zip(state),
                       file_name=f"clean_data_{state.run_id}.zip", mime="application/zip",
                       help="Every clean table as a CSV (dq_flag_ columns kept), plus cleaning_log.csv and "
                            "CLEANING_LOG.md: each step, its SQL, and the rows dropped, flagged or filled.")

    st.subheader("Steps")
    for step in state.steps:
        cols = st.columns([5, 1])
        if step.output_table:
            cols[0].markdown(f"**{step_label(step)}: {step.title}** ({step.status})  \n"
                             f"{step_details(step)}  ·  {step.rows_before:,} → {step.rows_after:,} rows, "
                             f"{step.rows_changed:,} changed  \n`{step.sql}`")
            if cols[1].button("Revert", key=f"revert_{step.step_id}"):
                with st.spinner("Rebuilding without this step..."):
                    orchestrator.revert_step(state, step.step_id)
                st.rerun()
        else:
            cols[0].markdown(f"~~{step_label(step)}: {step.title}~~ ({step.status})"
                             + (f" · error: {step.error}" if step.error and step.accepted else ""))
            if not step.error and cols[1].button("Apply", key=f"reapply_{step.step_id}"):
                with st.spinner("Rebuilding with this step..."):
                    orchestrator.reapply_step(state, step.step_id)
                st.rerun()
    if st.button("Back to checkpoint 2", help="Change your approvals or edit the SQL again. Nothing is "
                 "lost: your current choices are filled in."):
        back_to_cleaning()

    if state.after_report.issues:
        with st.expander(f"Issues still in the clean data ({len(state.after_report.issues)})"):
            st.dataframe(issues_frame(state.after_report), hide_index=True, width="stretch")

    st.subheader("Try a tool")
    st.write("These are the tools the analytics agent uses when you ask a question. Each one builds SQL from the "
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

    st.subheader("Dashboard")
    st.write("Explore the clean data before asking anything: KPIs, trends and breakdowns with filters, one tab per "
             "subject area. Built by code from the approved metrics, so it costs nothing. The pop-up has a download "
             "button for the offline HTML file, which can be emailed.")
    if st.button("📊 Open dashboard", key="open_dash_clean"):
        open_dashboard()

    st.divider()
    if st.button("Continue: ask a question", type="primary"):
        ss.stage = "ask"
        st.rerun()


# ---------------------------------------------------------------------------
# Stage 6: ask a question
# ---------------------------------------------------------------------------

def stage_ask() -> None:
    st.title("6. Ask a question")
    st.write("Ask about the clean data in plain English. Claude first proposes a plan, which you can edit "
             "before any analysis runs.")
    question = st.text_area("Your question", ss.get("question", DEMO_QUESTION), height=100)
    st.caption(f"Model: {ss.model_label}. Change it in the sidebar settings.")
    clicked = st.button("Propose an analysis plan", type="primary") and bool(question.strip())
    if clicked:
        ss.question = question.strip()
    if gate("plan", clicked, changed=True) == "go":
        ask_for_plan()


def ask_for_plan(feedback: str = "") -> None:
    with st.spinner("Claude is planning the analysis..."):
        try:
            orchestrator.propose_plan(ss.state, get_llm(), ss.question, analysis_model(), feedback)
        except LLMError as e:
            st.error(str(e))
            st.stop()
    previous = ss.get(f"additions_{ss.version}") or ss.get("last_additions", [])
    ss.proposed_plan = ss.state.plan.model_copy(deep=True)
    ss.version += 1
    ss[f"additions_{ss.version}"] = list(previous)   # your own instructions carry over to the new plan
    ss.stage = "plan"
    st.rerun()


# ---------------------------------------------------------------------------
# Stage 7: checkpoint 3, the analysis plan
# ---------------------------------------------------------------------------

CLAUDE_DECIDES = "Claude decides"


def fit_height(text: str, chars_per_line: int = 90) -> int:
    """Pixel height for a text area so the whole text shows without scrolling (Streamlit's minimum is 68)."""
    lines = max(1, -(-len(text) // chars_per_line))  # round up
    return max(68, 26 * lines + 30)


def stage_plan() -> None:
    st.title("7. Checkpoint 3: review the analysis plan")
    st.write("This is what the agent intends to do. Edit, add or delete steps, then approve. The agent works "
             "through your own instructions first, then the plan. Every number it reports is checked against the "
             "tool result it came from.")
    st.caption(f"Step cap: about {config.TOOL_CALLS_PER_ITEM} tool calls per step and per instruction of yours, plus "
               f"{config.TOOL_CALLS_SPARE} spare, at most {config.MAX_TOOL_CALLS}. If it runs out, you can continue "
               "from the findings page.", help=term("step_cap"))
    plan, v = ss.state.plan, ss.version
    # A text area grows downwards instead of scrolling sideways; size it to fit the text.
    restated = st.text_area("The question, as Claude understood it", plan.question, key=f"pq_{v}",
                            height=fit_height(plan.question))
    qtypes = list(QUESTION_TYPES)
    qtype = st.selectbox("Kind of question", qtypes, index=qtypes.index(plan.question_type), key=f"qtype_{v}",
                         format_func=lambda t: f"{t.title()}: {QUESTION_TYPES[t]}", help=term("question_type"))
    # The statistical lens. Claude picks the checks for this kind of question; you can change them.
    checks = st.multiselect(
        "Statistical checks", list(CHECKS), default=[c for c in plan.checks if c in CHECKS], key=f"checks_{v}",
        format_func=lambda c: CHECKS[c].split(" (")[0], help=term("statistical_checks"),
        placeholder="None: no statistical checks for this question")
    st.caption("Edit, add or delete steps. Leave the tool as \"Claude decides\" if you are not sure which one fits.")
    steps = st.data_editor(
        pd.DataFrame([{"step": s.step, "tool": s.tool or CLAUDE_DECIDES} for s in plan.steps]),
        key=f"steps_{v}", num_rows="dynamic", hide_index=False, width="stretch",
        column_config={"step": st.column_config.TextColumn(width="large", required=True),
                       "tool": st.column_config.SelectboxColumn(options=[CLAUDE_DECIDES, *TOOLS], default=CLAUDE_DECIDES)},
    )
    st.subheader("Your own additions")
    st.caption("Your hypotheses and business knowledge, in plain English, one at a time. The agent treats each "
               "one as an instruction and reports on it.")
    additions, draft_key = ss.setdefault(f"additions_{v}", []), f"add_{v}"

    def add_to_plan() -> None:
        if ss.get(draft_key, "").strip():
            additions.append(ss[draft_key].strip())
        ss[draft_key] = ""  # empty the box for the next one

    for i, item in enumerate(additions):
        row = st.columns([12, 1])
        row[0].markdown(f"{i + 1}. {item}")
        row[1].button("Remove", key=f"rm_{v}_{i}", on_click=additions.pop, args=(i,))
    st.text_area("Add your own instruction", key=draft_key, height=80,
                 placeholder="For example: check whether the drop is linked to delivery partner DP03, which "
                             "changed its service in late October.")
    st.button("Add to plan", on_click=add_to_plan)
    # Text still in the box when you approve counts too, so nothing typed is ever lost.
    notes = "\n".join(f"- {a}" for a in [*additions, ss.get(draft_key, "").strip()] if a)
    st.caption(f"Model: {ss.model_label}  ·  budget left: ${get_llm().remaining_usd:.2f}")

    clicked = st.button("Approve plan and run the analysis", type="primary")
    try:
        candidate = AnalysisPlan(
            question=restated.strip(), question_type=qtype, analyst_notes=notes, checks=checks,
            steps=[{"step": r["step"], "tool": "" if r.get("tool") in (None, CLAUDE_DECIDES) else r["tool"]}
                   for r in records(steps) if r.get("step")])
        changed = not ss.state.plan_approved or candidate.model_dump() != ss.state.plan.model_dump()
    except ValidationError:
        changed = True
    decision = gate("plan", clicked, changed)
    if decision == "skip":
        go_to("findings")
        st.rerun()
    if decision == "go":
        ss.last_additions = list(additions)
        try:
            approved = AnalysisPlan(
                question=restated.strip(), question_type=qtype, analyst_notes=notes, checks=checks,
                steps=[{"step": r["step"], "tool": "" if r.get("tool") in (None, CLAUDE_DECIDES) else r["tool"]}
                       for r in records(steps) if r.get("step")],
            )
            orchestrator.approve_plan(ss.state, ss.proposed_plan, approved)
        except (ValidationError, ValueError) as e:
            st.error(f"The plan isn't complete: {e}")
            st.stop()
        with st.status("The agent is working...", expanded=True) as status:
            def show(kind, info):
                if kind == "tool":
                    line = f"{info['call_id']}: {info['name']}({json.dumps(info['args'])})"
                    st.write(("✗ " + line + f" → {info['error']}") if info["error"] else ("✓ " + line))
            run = orchestrator.run_analysis(ss.state, get_llm(), analysis_model(), on_event=show)
            if run.result is not None:
                st.write("Choosing a chart for each finding...")
            try:
                orchestrator.propose_charts(ss.state, get_llm())
            except LLMError as e:
                st.write(f"No charts: {e}")
            status.update(label=f"Finished: {run.message or run.stopped}", state="complete")
        ss.stage = "findings"
        st.rerun()

    ask_claude_box("Checkpoint 3: the analysis plan", plan_page_text())

    with st.expander("Not happy? Ask Claude for a new plan with your feedback"):
        feedback = st.text_area("Feedback", placeholder="e.g. also look at delivery partners", key=f"pfb_{v}")
        if st.button("Ask for a new plan") and feedback.strip():
            ask_for_plan(feedback)


# ---------------------------------------------------------------------------
# Stage 8: findings
# ---------------------------------------------------------------------------

CONFIDENCE = {"established": "Established", "likely": "Likely", "not_established": "Not established"}


def timeline(log_path) -> pd.DataFrame:
    """The run log as a table: when, what happened, and the details that matter most for each event."""
    rows = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        what = e.get("stage") or e.get("tool") or e.get("checkpoint") or e.get("table") or ""
        detail = ""
        if e["event"] == "llm_call":
            detail = f"{e.get('model')}, ${e.get('est_cost_usd', 0):.4f}, {e.get('seconds')}s"
        elif e["event"] == "tool_call":
            detail = e.get("error") or f"{e.get('row_count')} rows, {e.get('seconds')}s"
        elif e["event"] == "checkpoint_approved":
            detail = "auto-approved" if e.get("auto_approved") else ("approved with edits" if e.get("edited") else "approved")
        rows.append({"time": e["time"][11:19], "event": e["event"], "what": what, "detail": detail})
    return pd.DataFrame(rows)


def show_kpis(kpis) -> None:
    """The KPI row: each metric in the latest complete month, with the change from the month before."""
    if not kpis:
        return
    st.caption(f"Key metrics, {kpis[0].period_b} vs {kpis[0].period_a} (computed by code from the semantic layer)")
    for col, k in zip(st.columns(len(kpis)), kpis):
        col.metric(k.metric, format_value(k.value_b, k.unit), help=k.description,
                   delta=None if k.pct_change is None else f"{k.pct_change:+.1f}%")


def show_chart(spec, results, key: str) -> None:
    """Draw a checked ChartSpec from its tool result (a table if it is a table spec)."""
    result = results[spec.source]
    fig = build_figure(spec, result, unit_for(spec, result, ss.state.context))
    if fig is None:   # a table spec: the finding's own table shows these rows, so nothing is repeated
        st.caption(f"{spec.title}: shown as the table under the finding.")
        return
    else:
        # theme=None: draw the chart exactly as our code styled it. Streamlit's own theme would
        # otherwise override the fonts, colours and spacing (the report never had that problem).
        # Bar charts and bridges have a width that fits their number of bars; lines use the full width.
        fixed = fig.layout.width is not None
        st.plotly_chart(fig, width="content" if fixed else "stretch", key=key, theme=None,
                        config=plotly_config(spec.title, responsive=not fixed))
    st.caption(f"Drawn by code from tool call {spec.source} ({result.tool}). The camera icon above the chart "
               "downloads it as a PNG.")


def sources_table(numbers, issues) -> None:
    """Every listed number, how code obtained it (the arithmetic, where there is any) and its source."""
    problems = {str(i.value) for i in issues}
    traces = trace_all(numbers, ss.state.analysis.results_by_id)
    st.dataframe(pd.DataFrame([{
        "number": format_value(r.value, unit_from_label(r.label)), "what": r.label,
        "how it was obtained": t.how or t.problem, "from tool call": ", ".join(r.sources),
        "traced": "no" if str(r.value) in problems else "yes",
    } for r, t in zip(numbers, traces)]), hide_index=True, width="stretch")


def show_issues(issues) -> None:
    """Problems code found, for the reviewer: errors one by one, untraced numbers together in one line."""
    untraced = [i for i in issues if i.severity == "warning" and i.value != ""]
    for i in issues:
        if i not in untraced:
            (st.error if i.severity == "error" else st.warning)(i.problem)
    if untraced:
        listed = {}
        for i in untraced:   # the same number in two data notes is one thing to check
            hint = i.problem.partition(" It may be ")[2].rstrip(".")
            listed.setdefault(str(i.value), f"**{i.value}**" + (f" (may be {hint})" if hint else ""))
        st.warning("Claude did not say where these numbers come from, so check them before you use them: "
                   + ", ".join(listed.values()) + ".")


VERDICT_TEXT = {"correct": "The finding is correct.", "wrong": "The finding needs a correction.",
                "cannot_tell": "The data can't settle this."}


def finding_card(f) -> str:
    """One version of a finding as text, for the before and after columns."""
    return f"**{f.headline}**  \n_{CONFIDENCE[f.confidence]}_\n\n{tidy_numbers(f.detail)}"


def show_review(review) -> None:
    """One questioned finding: your question, the verdict, and what is left to decide."""
    st.markdown(f"**You asked:** {review.question}")
    if review.result is not None:
        text = f"**{VERDICT_TEXT[review.verdict]}** {tidy_numbers(review.result.explanation)}"
        {"correct": st.success, "wrong": st.warning, "cannot_tell": st.info}[review.verdict](text)
        show_issues(review.issues)
    if review.message:
        st.error(review.message)
    done = ([f"code ran {len(review.reran)} source quer{'y' if len(review.reran) == 1 else 'ies'} again"]
            if review.reran else []) + [f"Claude ran {len(review.tool_calls)} new", f"cost ${review.cost_usd:.4f}"]
    st.caption("Checked: " + ", ".join(done) + ".")
    if review.tool_calls or (review.result and review.result.numbers):
        with st.expander("Show the check"):
            if review.result and review.result.numbers:
                results = {**ss.state.analysis.results_by_id, **{c.call_id: c.result for c in review.tool_calls}}
                st.dataframe(pd.DataFrame([{
                    "number": format_value(r.value, unit_from_label(r.label)), "what": r.label,
                    "how it was obtained": t.how or t.problem, "from tool call": ", ".join(r.sources),
                } for r, t in zip(review.result.numbers, trace_all(review.result.numbers, results))]),
                    hide_index=True, width="stretch")
            for call in review.tool_calls:
                st.markdown(f"{call.call_id}: {call.name}" + ("  (failed)" if call.result.error else ""))
                if call.result.rows:
                    st.dataframe(pd.DataFrame(formatted_rows(call.result, ss.state.context)), hide_index=True,
                                 width="stretch")
                for sql in call.result.sql:
                    st.code(sql, language="sql")
    if review.after is not None:
        left, right = st.columns(2)
        left.caption("Before")
        left.markdown(finding_card(review.before))
        right.caption({"accepted": "After (you accepted this)", "rejected": "Proposed (you rejected this)"}.get(
            review.status, "Proposed"))
        right.markdown(finding_card(review.after))
        if review.result.corrected_answer and review.status == "proposed":
            st.markdown(f"**The answer would change to:** {review.result.corrected_answer}")
        if review.result.corrected_caveats and review.status == "proposed":
            st.markdown("**The data notes would change to:**\n" + "\n".join(f"- {c}" for c in review.result.corrected_caveats))
    if review.status == "superseded":
        st.caption("This proposal was overtaken by a later change to the findings. Question the finding again if you still need it.")


def decide_correction(review) -> None:
    """Accept or reject. Accepting updates the findings and, if there is a report draft, writes its words again."""
    has_draft = ss.state.report_draft is not None
    if has_draft:
        st.caption("If you accept, Claude writes the report's words again from the corrected findings (one short call), "
                   "so edits you made to them are lost. A report you already built has to be built again.")
    yes, no, _ = st.columns([1, 1, 2])
    if yes.button("Accept the correction", type="primary", key=f"rv_yes_{review.number}"):
        # Keep the findings you had ticked for the report, including ticks not saved yet.
        keep = [n for n in range(1, len(ss.state.analysis.result.findings) + 1)
                if ss.get(f"keep_{n}_{ss.version}", n in ss.state.report_keep)] or None
        try:
            had_draft = orchestrator.accept_correction(ss.state, review)
        except ValueError as e:
            st.error(str(e))
            return
        ss.report_ready, ss.story_plan = None, None
        ss.flash = f"Finding {review.finding} was corrected."
        if had_draft:
            try:
                with st.spinner("Writing the report's words again from the corrected findings..."):
                    orchestrator.draft_report(ss.state, get_llm(), keep,
                                              f"Finding {review.finding} was corrected. Use its new version.")
                ss.proposed_report = ss.state.report_draft.model_copy(deep=True)
                ss.flash += " The report's words were written again: review them, then build the report."
            except LLMError as e:
                ss.flash += f" The report's words could not be written again ({e}). Draft the report again from here."
                ss.stage = "findings"
        ss.version += 1
        st.rerun()
    if no.button("Keep the original", key=f"rv_no_{review.number}"):
        orchestrator.reject_correction(ss.state, review)
        st.rerun()


def question_box(n: int, f) -> None:
    """
    "Question this" under a finding: ask Claude to check it again. Code re-runs the sources, Claude
    investigates, code checks the reply, and you decide. Used on the findings and the report page.
    """
    run = ss.state.analysis
    here = (ss.state.analysis_number, n)
    for review in [r for r in run.reviews if r.finding == n and f in (r.before, r.after)]:
        open_now = review.status in ("proposed", "blocked") or review is run.reviews[-1]
        with st.expander(f"Your question: {review.question}", expanded=open_now):
            show_review(review)
            if review.status == "proposed":
                decide_correction(review)
    if ss.get("questioning") != here:
        if st.button("Question this", key=f"question_{n}", help="Something looks off? Claude checks this finding again. "
                     "Nothing changes unless you accept a correction."):
            ss.questioning = here
            st.rerun()
        return
    asked = st.text_area("What looks wrong, or what do you want explained?", key=f"question_text_{here}", height=80,
                         placeholder="e.g. The source shows 193. Why does this say 86?")
    st.caption(f"Code runs this finding's queries again. Then Claude investigates with up to {config.REVIEW_MAX_QUERIES} "
               f"new queries on {ss.model_label.split(' (')[0]}, and code checks its numbers. Nothing changes unless you "
               "accept a correction.")
    ask, close, _ = st.columns([1, 1, 3])
    if close.button("Close", key=f"question_close_{n}"):
        ss.questioning = None
        st.rerun()
    if ask.button("Check this finding", type="primary", key=f"question_ask_{n}"):
        if not asked.strip():
            st.warning("Type your question first.")
            return
        with st.status("Checking the finding...", expanded=True) as status:
            def progress(kind, info):
                if kind == "rerun":
                    st.write(f"Code ran {len(info['calls'])} source quer{'y' if len(info['calls']) == 1 else 'ies'} again: "
                             + ("the numbers have changed" if info["changed"] else "same numbers"))
                if kind == "tool":
                    line = f"{info['call_id']}: {info['name']}({json.dumps(info['args'])})"
                    st.write(("✗ " + line + f" → {info['error']}") if info["error"] else ("✓ " + line))
            orchestrator.question_finding(ss.state, get_llm(), n, asked.strip(), analysis_model(), on_event=progress)
            status.update(label="Finished", state="complete")
        ss.questioning = None
        st.rerun()


def show_flash() -> None:
    """A one-time message carried over a page refresh."""
    if ss.get("flash"):
        st.success(ss.pop("flash"))


def stage_findings() -> None:
    run = ss.state.analysis
    st.title("8. Findings")
    show_flash()
    st.caption(f"Question: {run.question}")
    if run.plan.analyst_notes:
        st.caption("Your instructions to the agent:  \n" + run.plan.analyst_notes.replace("\n", "  \n"))
    if run.plan.checks:
        st.caption("Statistical checks: " + ", ".join(CHECKS[c].split(" (")[0].lower() for c in run.plan.checks))
    c1, c2, c3 = st.columns(3)
    c1.metric("Tool calls", f"{len(run.tool_calls)} / {run.cap}")
    c2.metric("Cost of this analysis", f"${run.cost_usd:.4f}")
    c3.metric("Model", run.model)

    show_kpis(ss.state.kpis)

    show_continue(run)

    if run.result is None:
        st.warning(f"No findings were handed in. {run.message}")
    else:
        errors = [i for i in run.provenance if i.severity == "error"]
        (st.success if not run.provenance else st.warning if not errors else st.error)(run.message)
        st.subheader("Answer")
        st.write(run.result.answer)
        for n, f in enumerate(run.result.findings, start=1):
            with st.container(border=True):
                st.markdown(f"**{n}. {f.headline}**  ·  _{CONFIDENCE[f.confidence]}_", help=term("confidence"))
                st.write(tidy_numbers(f.detail))
                if f.next_check:
                    st.caption(f"To settle it: {tidy_numbers(f.next_check)}")
                # The numbers as a small spreadsheet-style table (real HTML, so it copies
                # cleanly into Docs, Sheets or slides); the audit trail moves into "Show sources".
                tables = finding_tables(f, run.results_by_id, ss.state.context)
                if tables:
                    st.markdown(tables_html(tables), unsafe_allow_html=True)
                if f.numbers:
                    with st.expander("Show sources"):
                        sources_table(f.numbers, [i for i in run.provenance if i.finding == n])
                        if tables:
                            st.caption("The table above was built by code from tool call(s) "
                                       + ", ".join(sorted({c for t in tables for c in t.sources})) + ".")
                show_issues([i for i in run.provenance if i.finding == n])
                if n in ss.state.charts:
                    show_chart(ss.state.charts[n], run.results_by_id, key=f"chart_{n}")
                question_box(n, f)
        general = [i for i in run.provenance if i.finding == 0]   # about the answer or the data notes
        if general:
            st.caption("About the answer and the data notes:")
            show_issues(general)
        if run.result.other_numbers:
            with st.expander("Show sources for the answer and the data notes"):
                sources_table(run.result.other_numbers, general)
        for title, items in [("Data notes", run.result.caveats), ("What the data can't tell us", run.result.not_established),
                             ("Worth investigating next", run.result.next_questions)]:
            if items:
                st.subheader(title)
                st.markdown("\n".join(f"- {x}" for x in items))

    st.subheader("How this was computed")
    st.caption("Every tool call the agent made, with the full result and the SQL that produced it.")
    for call in run.tool_calls:
        with st.expander(f"{call.call_id}: {call.name}" + ("  (failed)" if call.result.error else "")):
            if call.reason:
                st.caption(f"Claude: {call.reason}")
            st.json(call.args)
            if call.result.error:
                st.error(call.result.error)
            if call.result.summary:
                st.json(call.result.summary)
            if call.result.rows:
                st.dataframe(pd.DataFrame(formatted_rows(call.result, ss.state.context)), hide_index=True,
                             width="stretch")
            for sql in call.result.sql:
                st.code(sql, language="sql")

    with st.expander("Run timeline: everything that happened in this run, from the log"):
        st.caption(f"Read from runs/{ss.state.run_id}/log.jsonl. One row per event, oldest first.")
        st.dataframe(timeline(ss.state.logger.path), hide_index=True, width="stretch")

    if run.result is not None and run.result.next_questions:
        st.subheader("Investigate further")
        st.caption("Start a follow-up from one of these. It goes back to step 6 with the question filled in. This "
                   "analysis is kept, with its report and deck, under \"Your analyses\" on the report page.")
        for i, question in enumerate(run.result.next_questions):
            if st.button(f"Investigate: {question}", key=f"follow_{i}"):
                orchestrator.start_follow_up(ss.state, question)   # this analysis is kept, report and all
                ss.question = question
                ss.report_ready = None
                ss.stage = "ask"
                st.rerun()

    st.divider()
    b1, b2, b3 = st.columns(3)
    has_report = ss.state.report_draft is not None and "proposed_report" in ss
    if has_report and b3.button("Back to the report"):
        go_to("report")
        st.rerun()
    label = "Draft a new report" if has_report else "Continue: draft the report"
    clicked = run.result is not None and b1.button(label, type="primary")
    if gate("findings", clicked, changed=True) == "go":
        ask_for_report(ss.state.report_keep or None)
    if b2.button("Ask another question"):
        ss.stage = "ask"
        st.rerun()


def show_continue(run) -> None:
    """When the agent ran out of tool calls, list what is unanswered and offer to continue."""
    if not run.can_continue:
        return
    with st.container(border=True):
        if run.unanswered:
            st.markdown("**Still unanswered**  \n" + "\n".join(f"- {u}" for u in run.unanswered))
        else:
            st.markdown(f"**The analysis stopped early:** {run.message}")
        extra = config.CONTINUE_TOOL_CALLS
        estimate = estimate_continue_cost(run, extra)
        if run.stopped == "budget":
            st.info("The run's budget is used up. Raise the budget in the sidebar, then continue.")
        if st.button(f"Continue with {extra} more tool calls (about ${estimate:.3f})", type="primary",
                     help="Resumes the same conversation: earlier results are reused, not re-run. The budget cap "
                          "still applies."):
            with st.status("The agent is continuing...", expanded=True) as status:
                def show(kind, info):
                    if kind == "tool":
                        line = f"{info['call_id']}: {info['name']}({json.dumps(info['args'])})"
                        st.write(("✗ " + line + f" → {info['error']}") if info["error"] else ("✓ " + line))
                orchestrator.continue_analysis(ss.state, get_llm(), extra, on_event=show)
                try:
                    orchestrator.propose_charts(ss.state, get_llm())
                except LLMError as e:
                    st.write(f"No charts: {e}")
                status.update(label=f"Finished: {run.message or run.stopped}", state="complete")
            st.rerun()


def ask_for_report(keep: list[int] | None = None, feedback: str = "") -> None:
    with st.spinner("Claude is drafting the report; code is filling in the numbers..."):
        try:
            orchestrator.draft_report(ss.state, get_llm(), keep, feedback)
        except LLMError as e:
            st.error(str(e))
            st.stop()
    ss.proposed_report = ss.state.report_draft.model_copy(deep=True)
    ss.version += 1
    ss.stage = "report"
    st.rerun()


# ---------------------------------------------------------------------------
# Stage 9: checkpoint 4, the report
# ---------------------------------------------------------------------------

NO_CHART = "No chart"


def chart_options(n: int) -> dict:
    """The charts you can pick for finding n: Claude's pick first, then code's default for each cited result."""
    run = ss.state.analysis
    options = {}
    if n in ss.state.charts:
        options[f"Claude's pick: {ss.state.charts[n].title}"] = ss.state.charts[n]
    for spec in candidate_specs(run.result, n, run.results_by_id, run.plan.question_type):
        label = f"{spec.chart_type.title()} of {spec.source} ({run.results_by_id[spec.source].tool})"
        if spec != ss.state.charts.get(n):
            options[label] = spec
    options[NO_CHART] = None
    return options


@st.dialog("Dashboard: explore the numbers", width="large")
def dashboard_dialog() -> None:
    """
    The interactive dashboard opened next to the report, so you can check a
    number while you read. It is the same offline file as the Download button:
    built by code from the clean tables, no AI, nothing new calculated.
    """
    state = ss.state
    st.iframe(state.dashboard_path, height=820)   # the dashboard HTML is written by our own template, not by AI
    st.download_button("Download the dashboard (HTML)", data=state.dashboard_path.read_bytes(),
                       file_name=f"dashboard_{state.run_id}.html", mime="text/html", key="dash_dl_dialog")


def open_dashboard() -> None:
    """Build the dashboard if it isn't built yet, then open it in a pop-up window over the page."""
    state = ss.state
    if state.dashboard_path is None or not state.dashboard_path.exists():
        with st.spinner("Adding up the clean tables..."):
            try:
                orchestrator.export_dashboard(state)
            except ValueError as e:
                st.error(str(e))
                return
    dashboard_dialog()


PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def analyses_panel() -> None:
    """
    Every analysis in this run (the first one and each follow-up), each with its own
    report and deck, plus a combined report built from findings you pick across them.
    """
    state = ss.state
    analyses = orchestrator.all_analyses(state)
    if len(analyses) < 2 and not state.analyses:
        return
    st.subheader("Your analyses")
    st.caption("Each analysis keeps its own findings, report and deck. Start another from \"Investigate further\" "
               "on the findings page; nothing here is replaced.")
    for a in analyses:
        current = a.number == state.analysis_number and a.analysis is state.analysis
        stale = a.note or ("built on earlier cleaning" if a.cleaning_version != state.cleaning_version else "")
        with st.container(border=True):
            st.markdown(f"**Analysis {a.number}{' (current)' if current else ''}:** {a.question}  \n"
                        f"{len(a.analysis.result.findings)} findings"
                        + (f" · _{stale}_" if stale else ""))
            c1, c2, c3, _ = st.columns([1, 1, 1.2, 0.8])
            if a.report_path is not None and a.report_path.exists():
                c1.download_button("Report (HTML)", data=a.report_path.read_bytes(), key=f"ra_{a.number}",
                                   file_name=f"report_{state.run_id}_analysis_{a.number}.html", mime="text/html")
            else:
                c1.caption("No report built for this one.")
            if not current and c3.button("Work on this analysis", key=f"switch_{a.number}",
                                         help="Make this the current analysis, e.g. to build its report. The "
                                              "current one is saved here first; nothing is lost."):
                orchestrator.switch_to(state, a.number)
                go_to("findings")
                st.rerun()
            if a.slides_path is not None and a.slides_path.exists():
                c2.download_button("Deck (.pptx)", data=a.slides_path.read_bytes(), key=f"sa_{a.number}",
                                   file_name=f"report_{state.run_id}_analysis_{a.number}.pptx", mime=PPTX_MIME)

    with st.expander("Build a combined report from several analyses", expanded=bool(ss.get("story_plan"))):
        story_tab, manual_tab = st.tabs(["Let Claude build the story", "I'll pick the order"])
        with story_tab:
            story_builder(analyses)
        with manual_tab:
            st.caption("Pick findings from any analysis. The combined report and deck use them exactly as approved, "
                       "with their charts, tables and summaries. No new AI text, so no cost and nothing new to check.")
            options = {f"Analysis {a.number}, finding {n}: {f.headline}": (a.number, n)
                       for a in analyses for n, f in enumerate(a.analysis.result.findings, start=1)}
            picked = st.multiselect("Findings, in the order they should appear", list(options), key="combined_picks")
            if st.button("Build the combined report", type="primary", disabled=not picked):
                from reports.combined import build_combined
                state.combined_paths = build_combined(state, analyses, [options[p] for p in picked])
        if state.combined_paths and all(p.exists() for p in state.combined_paths):
            html, pptx = state.combined_paths
            k1, k2, _ = st.columns([1, 1, 2])
            k1.download_button("Combined report (HTML)", data=html.read_bytes(), mime="text/html",
                               file_name=f"combined_report_{state.run_id}.html")
            k2.download_button("Combined deck (.pptx)", data=pptx.read_bytes(), mime=PPTX_MIME,
                               file_name=f"combined_report_{state.run_id}.pptx")


def story_builder(analyses: list) -> None:
    """
    Story mode. Claude proposes the storyline (main question, order, roles, what to leave out);
    you review and adjust it here; only then is the combined report built. Like the other checkpoints:
    the AI proposes, you decide.
    """
    from agents.story_agent import plan_problems, propose_story, revise_story
    from schemas.story import ROLES, DroppedFinding, StoryItem, StoryPlan

    state = ss.state
    st.caption("Claude reads every analysis and proposes one storyline: the main problem first, then the "
               "follow-ups that explain it. Findings that add nothing are left out (listed under \"Also checked\" "
               "in the data notes). Unrelated analyses become separate tabs. You review it before anything is built. "
               "One AI call, about a cent with Haiku. Numbers stay exactly as approved.")
    if st.button("Propose a storyline", type="primary" if not ss.get("story_plan") else "secondary"):
        with st.spinner("Claude is arranging the findings into a story..."):
            try:
                plan, problems = propose_story(analyses, get_llm(), state.logger, model=analysis_model())
            except LLMError as e:
                plan, problems = None, [str(e)]
        ss.story_plan, ss.story_problems = plan, problems
        ss.story_version = ss.get("story_version", 0) + 1
    plan: StoryPlan | None = ss.get("story_plan")
    if plan is None:
        if ss.get("story_problems"):
            st.warning("Claude's storyline didn't pass the checks, so nothing was built. Use \"I'll pick the order\" "
                       "instead, or try again. Problems: " + " ".join(ss.story_problems))
        return

    sv = ss.get("story_version", 0)
    by_number = {a.number: a for a in analyses}
    headline = lambda a, f: by_number[a].analysis.result.findings[f - 1].headline
    verdict = ("one story: a main question and its follow-ups" if plan.relationship == "one_story" else
               "separate topics: an Overview tab plus one tab per topic")
    st.markdown(f"**Claude's verdict:** {verdict}. Main question: Analysis {plan.main_analysis}.")
    relationship = st.radio("Layout", ["one_story", "separate_topics"], horizontal=True, key=f"st_rel_{sv}",
                            index=0 if plan.relationship == "one_story" else 1,
                            format_func=lambda r: "One story" if r == "one_story" else "Separate topics (tabs)")
    title = st.text_input("Title", plan.title, key=f"st_title_{sv}")
    summary = st.text_area("Summary", plan.summary, key=f"st_sum_{sv}", height=fit_height(plan.summary))

    st.markdown("**The storyline.** Ticked findings are in the story, in this order (change the numbers to "
                "reorder). Claude left the unticked ones out, with its reason under each; tick one to bring it in.")
    groups, dropped, picks = [], [], []
    left_out = {(d.analysis, d.finding): d for d in plan.dropped}
    last = len(plan.groups) - 1
    for g_i, g in enumerate(plan.groups):
        if relationship == "separate_topics" or len(plan.groups) > 1:
            st.markdown(f"_{g.topic}_: {g.question}")
        entries = [(item, True) for item in g.items]
        if g_i == last:   # the left-out findings sit in the same list, unticked, at the end
            entries += [(StoryItem(analysis=d.analysis, finding=d.finding, role="follow_up"), False) for d in plan.dropped]
        rows = []
        for i_i, (item, start) in enumerate(entries):
            c0, c1, c2 = st.columns([1, 6, 2])
            pos = c0.number_input("Order", 1, 99, i_i + 1, key=f"st_pos_{sv}_{g_i}_{i_i}", label_visibility="collapsed")
            keep = c1.checkbox(f"Analysis {item.analysis}, finding {item.finding}: {headline(item.analysis, item.finding)}",
                               value=start, key=f"st_keep_{sv}_{g_i}_{i_i}")
            c2.caption(ROLES[item.role] if start else "Left out")
            if not start:
                c1.caption(f"Why left out: {left_out[(item.analysis, item.finding)].reason}")
            elif item.link:
                c1.caption(f"Lead-in: {item.link}")
            if keep:
                rows.append((pos, i_i, item))
            else:
                dropped.append(left_out.get((item.analysis, item.finding)) or
                               DroppedFinding(analysis=item.analysis, finding=item.finding, reason="the reviewer left it out"))
        ordered = [it for _, _, it in sorted(rows, key=lambda r: (r[0], r[1]))]
        picks += [(it.analysis, it.finding) for it in ordered]
        groups.append(g.model_copy(update={"items": ordered}))
    edited = plan.model_copy(update={"relationship": relationship, "title": title.strip() or plan.title,
                                     "summary": summary.strip() or plan.summary,
                                     "groups": [g for g in groups if g.items] or groups, "dropped": dropped})
    if relationship == "one_story" and len(edited.groups) > 1:   # one story: one group, in the order shown
        edited.groups = [edited.groups[0].model_copy(update={"items": [i for g in edited.groups for i in g.items]})]
    problems = plan_problems(edited, analyses, check_digits=False)
    # Ticking or unticking changes what the story is about, so the words must be rewritten around it.
    changed = set(picks) != {(i.analysis, i.finding) for g in plan.groups for i in g.items}
    if changed:
        st.info("You changed which findings are in the story. Update the story so the title, summary and "
                "lead-ins fit your selection (one short AI call); then approve.")
        if st.button("Update the story", type="primary", disabled=not picks):
            with st.spinner("Claude is rewriting the story around your selection..."):
                try:
                    new, issues = revise_story(analyses, edited, picks, get_llm(), state.logger, model=analysis_model())
                except LLMError as e:
                    new, issues = None, [str(e)]
            if new is None:
                st.error("The rewritten story didn't pass the checks: " + " ".join(issues))
            else:
                ss.story_plan = new
                ss.story_version = sv + 1
                st.rerun()
    if problems:
        st.error(" ".join(problems))
    if st.button("Approve the storyline and build", type="primary" if not changed else "secondary",
                 disabled=bool(problems) or changed):
        from reports.combined import build_story
        with st.spinner("Building the combined report and deck..."):
            state.combined_paths = build_story(state, analyses, edited)
        st.success("Built. Download it below.")


def stage_report() -> None:
    state, v = ss.state, ss.version
    run = state.analysis
    st.title("9. Checkpoint 4: review the report")
    show_flash()
    st.write("You are accountable for what goes to management. Drop any finding you don't stand behind, pick "
             "the chart for each one, and edit the words. Numbers are written as placeholders like {n3}: code "
             "fills them in from the traced numbers list, so the report can't contain a number nobody computed.")

    st.subheader("Findings")
    keep, charts = [], {}
    for n, f in enumerate(run.result.findings, start=1):
        with st.container(border=True):
            head, switch = st.columns([4, 1])
            head.markdown(f"**{n}. {f.headline}**  ·  _{CONFIDENCE[f.confidence]}_", help=term("confidence"))
            if switch.toggle("Include", value=n in state.report_keep, key=f"keep_{n}_{v}"):
                keep.append(n)
            options = chart_options(n)
            choice = st.selectbox("Chart", list(options), key=f"chartpick_{n}_{v}")
            charts[n] = options[choice]
            if charts[n] is not None:
                show_chart(charts[n], run.results_by_id, key=f"rchart_{n}_{v}")
            question_box(n, f)

    st.subheader("The words", help=term("placeholder"))
    draft = state.report_draft
    title = st.text_input("Title", draft.title, key=f"rtitle_{v}")
    summary = st.text_area("Executive summary", draft.executive_summary, key=f"rsum_{v}",
                           height=fit_height(draft.executive_summary))
    recs_text = st.text_area("Recommendations (one per line)", "\n".join(draft.recommendations), key=f"rrecs_{v}",
                             height=fit_height(" ".join(draft.recommendations)) + 26 * len(draft.recommendations))
    edited = ReportDraft(title=title.strip(), executive_summary=summary.strip(),
                         recommendations=[r.strip() for r in recs_text.splitlines() if r.strip()])

    numbers = state.report_numbers
    st.markdown("**Preview with the numbers filled in**")
    with st.container(border=True):
        st.markdown(f"**{fill(edited.title, numbers)}**")
        st.write(fill(edited.executive_summary, numbers))
        st.markdown("\n".join(f"- {fill(r, numbers)}" for r in edited.recommendations))
    problems = check_draft(edited, numbers)
    for p in problems:
        st.warning(p)
    if not problems:
        st.success("Code checked the words: every number is a placeholder from the traced numbers list.")
    with st.expander(f"Numbers list ({len(numbers)}): what each placeholder stands for"):
        st.dataframe(pd.DataFrame([{"placeholder": f"{{{x.key}}}", "shows as": x.display, "what": x.label,
                                    "from": x.source} for x in numbers]), hide_index=True, width="stretch")
    if set(keep) != set(state.report_keep):
        st.info("You changed which findings are included. The words were written for the earlier selection; "
                "ask for a new draft below if they no longer fit.")

    if st.button("Approve and build the report", type="primary"):
        try:
            llm = get_llm()
            path = orchestrator.approve_report(state, ss.proposed_report, edited, keep, charts,
                                               cost_usd=llm.total_cost_usd)
        except ValueError as e:
            st.error(str(e))
            st.stop()
        ss.report_ready = str(path)
        st.rerun()

    if ss.get("report_ready") and state.report_path is not None:
        st.success(f"Report built: {state.report_path.name} in runs/{state.run_id}/. Open it in a browser; "
                   "Ctrl+P (Cmd+P on a Mac) saves it as a PDF.")
        d1, d2, d3 = st.columns(3)
        d1.download_button("Download the report (HTML)", data=state.report_path.read_bytes(),
                           file_name=f"report_{state.run_id}.html", mime="text/html")
        if state.slides_path is not None:
            d2.download_button("Export to PowerPoint (.pptx)", data=state.slides_path.read_bytes(),
                               file_name=f"report_{state.run_id}.pptx",
                               mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                               help="A business deck: title, executive summary, one slide per finding with its "
                                    "chart and what it means, next steps, and an appendix with the tables. The "
                                    "charts are real PowerPoint charts you can restyle.")
        if d3.button("📊 Open dashboard", help="Explore the clean data (KPIs, trends, breakdowns, filters) while you "
                                              "read the report. Built by code, no AI cost."):
            open_dashboard()

    analyses_panel()

    ask_claude_box("Checkpoint 4: the report", report_page_text())

    with st.expander("Not happy? Ask Claude for a new draft with your feedback"):
        feedback = st.text_area("Feedback", placeholder="e.g. lead with the delivery problem; shorter summary",
                                key=f"rfb_{v}")
        if st.button("Ask for a new draft"):
            ss.report_ready = None
            ask_for_report(keep or None, feedback.strip())

    if st.button("Back to the findings"):
        ss.stage = "findings"
        st.rerun()


# ---------------------------------------------------------------------------
# Main: draw the sidebar, then the current stage
# ---------------------------------------------------------------------------

ss.reached = max(ss.get("reached", 0), list(STAGES).index(ss.stage))
sidebar()
_n = list(STAGES).index(ss.stage) + 1
st.markdown(f"<div class='brand'><b>RECONCLAVE</b><span>Step {_n} of {len(STAGES)}"
            + (f" · run {ss.state.run_id}" if "state" in ss else "") + "</span></div>"
            f"<div class='progress-line'><div style='width:{100 * _n / len(STAGES):.0f}%'></div></div>",
            unsafe_allow_html=True)
{"load": stage_load, "profile": stage_profile, "semantic": stage_semantic, "cleaning": stage_cleaning,
 "done": stage_done, "ask": stage_ask, "plan": stage_plan, "findings": stage_findings, "report": stage_report}[ss.stage]()
