"""
orchestrator.py: runs the pipeline stages in order. Plain Python, no AI.
The diagram of the whole pipeline is in docs/ARCHITECTURE.md.

The orchestrator is the "project manager": it doesn't do any analysis itself,
it calls each stage in turn, keeps every stage's output in one RunState
object, and stops at the human checkpoints. Both the web app (app.py) and the
command-line script (run_demo.py) use these same functions, so they always
behave the same way.

Preparing the data:
  1. start_run          load CSVs into a fresh database for this run, profile them
  2. propose_semantics  Claude proposes the semantic layer, code checks it
     -- checkpoint 1: you review and edit, then approve_semantics()
  3. propose_quality    code runs the quality checks, Claude explains them
                        and proposes cleaning steps, code measures each step
     -- checkpoint 2: you approve, edit or reject each step, then apply_cleaning()
  4. apply_cleaning     builds the clean_* tables and the after-cleaning score

The analysis:
  5. propose_plan       Claude turns your question into 3-6 steps
     -- checkpoint 3: you edit the plan, then approve_plan()
  6. run_analysis       the agent loop: Claude picks tools, code runs them,
                        findings come back with every number checked
     -- any time: question a finding. Claude checks it again and may propose a
        correction; you accept_correction() or reject_correction()

Charts and the report:
  7. propose_charts     Claude picks a chart per finding, code checks and draws it;
                        code also works out the KPI cards
  8. draft_report       Claude writes the title, summary and recommendations with
                        {n1} placeholders; code fills and checks the numbers
     -- checkpoint 4: you drop findings, pick charts, edit the words, then
        approve_report() builds the HTML report and a PowerPoint deck
"""

import shutil
from dataclasses import dataclass, field
from pathlib import Path

import config
from agents import analytics_agent, report_agent, review_agent, viz_agent
from agents.report_agent import ReportNumber
from agents.quality_agent import explain_issues
from agents.semantic_agent import propose_context
from agents.transform_agent import propose_cleaning
from core import cleaning, database, dq_checks, ingestion
from core.logger import RunLogger
from core.provenance import check_findings
from core.semantic_checks import check_context
from dashboard.kpis import KPI, kpi_cards
from schemas.analysis import AnalysisPlan
from schemas.context import ContextCheck, DatasetContext, TableProfile
from schemas.quality import CleaningStep, DQReport, SkippedIssue
from reports.builder import build_report
from reports.slides import build_slides
from dashboard.export import build_dashboard
from schemas.report import ChartSpec, ReportDraft


@dataclass
class SavedAnalysis:
    """
    One finished analysis, kept when you start another (a follow-up, a new question, or after
    changing the plan or the cleaning). Its findings, charts, report and deck stay downloadable,
    and its findings can go into a combined report. Like keeping each memo's working papers.
    """

    number: int                                   # Analysis 1, 2, ...
    question: str
    analysis: analytics_agent.AgentRun
    charts: dict[int, ChartSpec]
    kpis: list[KPI]
    report_keep: list[int]
    report_numbers: list[ReportNumber]
    report_draft: ReportDraft | None
    report_path: Path | None
    slides_path: Path | None
    cleaning_version: int                         # which version of the clean data it was built on
    note: str = ""                                # e.g. "built on an earlier semantic layer"


@dataclass
class RunState:
    """Everything one run has produced so far. Like a workbook with one tab per stage."""

    logger: RunLogger
    db_path: Path
    profiles: list[TableProfile] = field(default_factory=list)
    context: DatasetContext | None = None
    context_check: ContextCheck | None = None
    context_approved: bool = False
    dq_report: DQReport | None = None
    steps: list[CleaningStep] = field(default_factory=list)
    not_fixed: list[SkippedIssue] = field(default_factory=list)
    issue_actions: dict[int, dict] = field(default_factory=dict)  # Your action per issue number
    clean_summary: dict = field(default_factory=dict)
    after_report: DQReport | None = None
    question: str = ""
    plan: AnalysisPlan | None = None
    plan_approved: bool = False
    analysis: analytics_agent.AgentRun | None = None
    charts: dict[int, ChartSpec] = field(default_factory=dict)   # finding number -> its chart
    kpis: list[KPI] = field(default_factory=list)
    report_keep: list[int] = field(default_factory=list)          # finding numbers going into the report
    report_numbers: list[ReportNumber] = field(default_factory=list)
    report_draft: ReportDraft | None = None
    report_problems: list[str] = field(default_factory=list)
    report_path: Path | None = None
    dashboard_path: Path | None = None                            # The interactive dashboard file
    slides_path: Path | None = None                               # The PowerPoint version
    analyses: list[SavedAnalysis] = field(default_factory=list)   # Earlier analyses, kept
    analysis_number: int = 1                                      # the number the current analysis gets
    cleaning_version: int = 0                                     # goes up each time the clean tables change
    combined_paths: tuple[Path, Path] | None = None               # The latest combined report + deck

    @property
    def run_id(self) -> str:
        return self.logger.run_id


def start_run(csv_dir: Path) -> RunState:
    """Stage 1: a new run folder with its own database, the CSVs loaded and profiled."""
    logger = RunLogger()
    db_path = logger.path.parent / "analytics.duckdb"  # each run gets its own database file
    logger.log("run_started", step="pipeline", csv_dir=str(csv_dir))
    ingestion.load_csvs(csv_dir, db_path=db_path, logger=logger)
    state = RunState(logger=logger, db_path=db_path, profiles=ingestion.profile_all(db_path))
    logger.log("profiled", tables=[p.table_name for p in state.profiles])
    return state


def archive_current(state: RunState, note: str = "") -> SavedAnalysis | None:
    """
    Keep the current analysis (with its report and deck, if built) before anything replaces it,
    then clear the way for the next one. Returns what was kept, or None if there was nothing to keep.
    """
    run = state.analysis
    if run is None or run.result is None:
        return None
    saved = SavedAnalysis(
        number=state.analysis_number, question=run.question, analysis=run, charts=dict(state.charts),
        kpis=list(state.kpis), report_keep=list(state.report_keep), report_numbers=list(state.report_numbers),
        report_draft=state.report_draft, report_path=state.report_path, slides_path=state.slides_path,
        cleaning_version=state.cleaning_version, note=note)
    state.analyses.append(saved)
    state.analyses.sort(key=lambda a: a.number)
    state.analysis_number = max(a.number for a in state.analyses) + 1   # never reuses a number, even after a switch
    state.analysis, state.charts, state.kpis = None, {}, []
    state.report_draft, state.report_path, state.slides_path = None, None, None
    state.report_numbers, state.report_problems, state.report_keep = [], [], []
    state.logger.log("analysis_saved", number=saved.number, question=saved.question, note=note,
                     report=str(saved.report_path) if saved.report_path else None)
    return saved


def current_as_saved(state: RunState) -> SavedAnalysis | None:
    """The current analysis seen the same way as the saved ones (nothing is moved)."""
    run = state.analysis
    if run is None or run.result is None:
        return None
    return SavedAnalysis(
        number=state.analysis_number, question=run.question, analysis=run, charts=dict(state.charts),
        kpis=list(state.kpis), report_keep=list(state.report_keep), report_numbers=list(state.report_numbers),
        report_draft=state.report_draft, report_path=state.report_path, slides_path=state.slides_path,
        cleaning_version=state.cleaning_version)


def all_analyses(state: RunState) -> list[SavedAnalysis]:
    """Every analysis in this run, oldest first, the current one last."""
    current = current_as_saved(state)
    return state.analyses + ([current] if current else [])


def switch_to(state: RunState, number: int) -> SavedAnalysis | None:
    """
    'Work on this analysis'. Brings a saved analysis back as the current one (to build its report,
    say), after saving the current one. Nothing is lost: both keep their findings, report and deck.
    Returns the analysis now current, or None if there was no such saved analysis.
    """
    target = next((a for a in state.analyses if a.number == number), None)
    if target is None:
        return None
    current = current_as_saved(state)
    state.analyses = [a for a in state.analyses if a is not target]
    if current is not None:
        state.analyses.append(current)
        state.analyses.sort(key=lambda a: a.number)
    state.analysis, state.charts, state.kpis = target.analysis, dict(target.charts), list(target.kpis)
    state.report_keep, state.report_numbers, state.report_problems = list(target.report_keep), list(target.report_numbers), []
    state.report_draft, state.report_path, state.slides_path = target.report_draft, target.report_path, target.slides_path
    state.analysis_number, state.question = target.number, target.question
    state.plan, state.plan_approved = target.analysis.plan, True
    state.logger.log("analysis_switched", to=number, saved=current.number if current else None)
    return target


def start_follow_up(state: RunState, question: str) -> None:
    """'Investigate further'. The current analysis is kept; the next one starts from this question."""
    archive_current(state)
    state.question = question
    state.plan, state.plan_approved = None, False
    state.logger.log("follow_up_started", question=question)


def save_uploads(files: list[tuple[str, bytes]]) -> Path:
    """Write uploaded CSVs (name, content) into a fresh folder and return it."""
    folder = config.RUNS_DIR / "_uploads"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for name, content in files:
        (folder / Path(name).name).write_bytes(content)
    return folder


def propose_semantics(state: RunState, llm, feedback: str = "") -> None:
    """Stage 2: Claude proposes the semantic layer; code checks it."""
    state.context, state.context_check = propose_context(state.profiles, llm, state.db_path, feedback, state.logger)
    state.context_approved = False


def recheck_semantics(state: RunState, edited: DatasetContext) -> ContextCheck:
    """Run the same code checks on your edited version."""
    with database.get_reader(state.db_path) as con:
        check = check_context(edited, con)
    state.context, state.context_check = edited, check
    return check


def approve_semantics(state: RunState, proposed: DatasetContext, approved: DatasetContext, auto: bool = False) -> None:
    """Checkpoint 1: record what Claude proposed vs what you approved."""
    check = recheck_semantics(state, approved)
    if not check.ok:
        raise ValueError("Fix these errors before approving: " + " | ".join(check.errors))
    state.context_approved = True
    state.logger.log(
        "checkpoint_approved", checkpoint="semantic_layer", auto_approved=auto,
        edited=proposed.model_dump() != approved.model_dump(),
        proposed=proposed.model_dump(), approved=approved.model_dump(),
    )


def propose_quality(state: RunState, llm) -> None:
    """Stage 3: deterministic checks, then Claude explains and proposes fixes."""
    with database.get_reader(state.db_path) as con:
        state.dq_report = dq_checks.run_all_checks(con, state.profiles, state.context.date_rules, logger=state.logger)
    explain_issues(state.dq_report, state.context, llm, state.logger)
    state.steps, proposal = propose_cleaning(state.dq_report, state.context, state.profiles, llm,
                                             state.db_path, state.logger)
    state.not_fixed = proposal.not_fixed


def apply_cleaning(state: RunState, auto: bool = False, user_steps: list[CleaningStep] | None = None,
                   issue_actions: dict[int, dict] | None = None) -> None:
    """
    Checkpoint 2 decided: build clean tables from the accepted steps and re-score quality.
    user_steps are your own actions per issue (u1, u2, ...). They run after
    Claude's steps, so a "keep and flag" column is always added last.
    """
    if user_steps is not None:
        state.steps = [s for s in state.steps if not s.step_id.startswith("u")] + user_steps
    if issue_actions is not None:
        state.issue_actions = issue_actions
    state.logger.log(
        "checkpoint_approved", checkpoint="cleaning", auto_approved=auto, issue_actions=state.issue_actions,
        decisions=[{"step": s.step_id, "status": s.status, "sql": s.sql, "original_sql": s.original_sql}
                   for s in state.steps],
    )
    state.clean_summary = cleaning.rebuild(state.steps, state.db_path, state.logger)
    state.after_report = cleaning.after_cleaning_report(state.db_path, state.context.date_rules)
    state.dashboard_path = None
    state.cleaning_version += 1
    state.logger.log("quality_after_cleaning", before=state.dq_report.quality_score,
                     after=state.after_report.quality_score)


def revert_step(state: RunState, step_id: str) -> None:
    state.clean_summary = cleaning.revert(state.steps, step_id, state.db_path, state.logger)
    state.after_report = cleaning.after_cleaning_report(state.db_path, state.context.date_rules)
    state.dashboard_path = None   # built from the old clean tables: rebuilt when next opened
    state.cleaning_version += 1


def reapply_step(state: RunState, step_id: str) -> None:
    state.clean_summary = cleaning.reapply(state.steps, step_id, state.db_path, state.logger)
    state.after_report = cleaning.after_cleaning_report(state.db_path, state.context.date_rules)
    state.dashboard_path = None
    state.cleaning_version += 1


# ---------------------------------------------------------------------------
# The analysis
# ---------------------------------------------------------------------------

def propose_plan(state: RunState, llm, question: str, model: str, feedback: str = "") -> None:
    """Stage 5: Claude proposes an analysis plan for your question."""
    archive_current(state)   # A new question never throws away the last analysis
    state.question = question
    state.plan = analytics_agent.propose_plan(question, state.context, llm, model, state.db_path, feedback, state.logger)
    state.plan_approved = False


def approve_plan(state: RunState, proposed: AnalysisPlan, approved: AnalysisPlan, auto: bool = False) -> None:
    """Checkpoint 3: record what Claude proposed vs what you approved."""
    if not approved.steps:
        raise ValueError("The plan needs at least one step.")
    state.plan, state.plan_approved = approved, True
    state.logger.log(
        "checkpoint_approved", checkpoint="analysis_plan", auto_approved=auto,
        edited=proposed.model_dump() != approved.model_dump(),
        proposed=proposed.model_dump(), approved=approved.model_dump(),
    )


def run_analysis(state: RunState, llm, model: str, on_event=None) -> analytics_agent.AgentRun:
    """Stage 6: the agent loop on the approved plan."""
    if not state.plan_approved:
        raise ValueError("Approve the analysis plan first.")
    state.analysis = analytics_agent.run_analysis(
        state.question, state.plan, state.context, llm, model, state.db_path, state.logger, on_event,
    )
    return state.analysis


def continue_analysis(state: RunState, llm, extra: int | None = None, on_event=None) -> analytics_agent.AgentRun:
    """The reviewer clicked Continue. Same conversation, more tool calls; charts and report are redone."""
    run = state.analysis
    if run is None:
        raise ValueError("There is no analysis to continue.")
    analytics_agent.continue_analysis(run, extra or config.CONTINUE_TOOL_CALLS, state.context, llm, state.db_path,
                                      state.logger, on_event)
    state.charts, state.report_draft, state.report_path, state.slides_path = {}, None, None, None
    return run


def question_finding(state: RunState, llm, finding: int, question: str, model: str, on_event=None) -> review_agent.Review:
    """'Question this': Claude checks one finding again. Nothing changes until you accept a correction."""
    return review_agent.question_finding(state.analysis, finding, question, state.context, llm, model, state.db_path,
                                         state.logger, on_event)


def accept_correction(state: RunState, review: review_agent.Review) -> bool:
    """
    You accepted a proposed correction: put it in the findings, check every number again, and redo
    what was built on the old version. The finding's chart becomes code's default for its (new)
    source, because the old chart's title may state the old conclusion. The report's words are
    cleared. Returns True if there was a report draft, so the app can write it again.
    """
    run = state.analysis
    if review.status != "proposed" or not any(r is review for r in run.reviews):
        raise ValueError("There is no open correction to accept.")
    if run.result.findings[review.finding - 1] != review.before:
        review.status = "superseded"
        raise ValueError("This finding has changed since you questioned it. Question it again.")

    answer_before = run.result.answer
    run.result = review_agent.apply_correction(run.result, review.finding, review.result)
    run.tool_calls += review.tool_calls      # the new queries become part of the analysis's evidence
    run.cap += len(review.tool_calls)        # and don't use up its own allowance
    run.provenance = check_findings(run.result, run.results_by_id) + analytics_agent.writing_issues(run.result)
    run.message = analytics_agent.check_message(run.provenance)
    review.status = "accepted"
    for other in run.reviews:                # written against the findings as they were: ask again
        if other.status == "proposed":
            other.status = "superseded"

    had_chart = state.charts.pop(review.finding, None) is not None
    if had_chart:
        spec = viz_agent.fallback_spec(run.result, review.finding, run.results_by_id, run.plan.question_type)
        if spec is not None:
            state.charts = dict(sorted({**state.charts, review.finding: spec}.items()))
    had_draft = state.report_draft is not None
    state.report_draft, state.report_path, state.slides_path = None, None, None
    state.report_numbers, state.report_problems = [], []
    state.combined_paths = None
    state.logger.log("correction_accepted", review=review.number, finding=review.finding, question=review.question,
                     reason=review.result.explanation, before=review.before.model_dump(), after=review.after.model_dump(),
                     answer_before=answer_before, answer_after=run.result.answer,
                     provenance_issues=[i.model_dump() for i in run.provenance])
    return had_draft


def reject_correction(state: RunState, review: review_agent.Review) -> None:
    """You kept the original finding. The proposal stays in the log."""
    review.status = "rejected"
    state.logger.log("correction_rejected", review=review.number, finding=review.finding, question=review.question,
                     proposed=review.after.model_dump() if review.after else None)


# ---------------------------------------------------------------------------
# Charts and the report
# ---------------------------------------------------------------------------

def analysed_periods(run) -> tuple[str, str] | None:
    """
    The two months the analysis compared most often (e.g. Oct vs Nov), so the KPI cards match the story.
    None (use the latest complete months) when the analysis compared no whole months.
    """
    from collections import Counter
    pairs = Counter()
    for r in (run.results_by_id.values() if run is not None else []):
        a, b = r.args.get("period_a"), r.args.get("period_b")
        if isinstance(a, str) and isinstance(b, str) and len(a) == len(b) == 7:
            pairs[(a, b)] += 1
    return pairs.most_common(1)[0][0] if pairs else None


def propose_charts(state: RunState, llm) -> None:
    """Stage 7: a checked chart per finding (one Haiku call) and the KPI cards (code only)."""
    run = state.analysis
    state.kpis = kpi_cards(state.context, state.db_path, state.logger, periods=analysed_periods(run))
    state.charts = {}
    if run is not None and run.result is not None:
        state.charts = viz_agent.propose_charts(run.result, run.results_by_id, llm, state.logger,
                                                question_type=run.plan.question_type)


def draft_report(state: RunState, llm, keep: list[int] | None = None, feedback: str = "") -> None:
    """Stage 8: Claude drafts the report's words for the kept findings (all of them by default)."""
    run = state.analysis
    if run is None or run.result is None:
        raise ValueError("There are no findings to report on.")
    state.report_keep = keep if keep is not None else list(range(1, len(run.result.findings) + 1))
    state.report_numbers = report_agent.number_catalogue(run.result, run.provenance, state.report_keep, state.kpis)
    state.report_draft, state.report_problems = report_agent.draft_report(
        run.question, run.result, state.report_keep, state.report_numbers, llm, feedback, state.logger)
    state.report_path = None


def approve_report(state: RunState, proposed: ReportDraft, approved: ReportDraft, keep: list[int],
                   charts: dict[int, ChartSpec | None], auto: bool = False, cost_usd: float | None = None) -> Path:
    """
    Checkpoint 4: record what was proposed vs approved, then build the HTML report.
    Your edited words are checked the same way as Claude's (check_draft); anything
    still wrong is logged and shown, but you decide. The numbers list stays the one
    the draft was written with, so every placeholder still points at the same number.
    """
    if not keep:
        raise ValueError("Keep at least one finding in the report.")
    run = state.analysis
    problems = report_agent.check_draft(approved, state.report_numbers)
    chosen = {n: c for n, c in charts.items() if c is not None and n in keep}
    state.logger.log(
        "checkpoint_approved", checkpoint="report", auto_approved=auto,
        edited=proposed.model_dump() != approved.model_dump(),
        proposed=proposed.model_dump(), approved=approved.model_dump(),
        kept_findings=keep, dropped_findings=[n for n in range(1, len(run.result.findings) + 1) if n not in keep],
        charts={n: c.model_dump() for n, c in chosen.items()}, open_problems=problems,
    )
    state.report_draft, state.report_problems = approved, problems
    folder, n = state.logger.path.parent, state.analysis_number   # One file per analysis, never overwritten
    state.report_path = build_report(state, approved, state.report_numbers, keep, chosen,
                                     path=folder / f"report_{n}.html",
                                     approved_by="auto-approval" if auto else "the reviewer", cost_usd=cost_usd)
    state.slides_path = build_slides(state, approved, state.report_numbers, keep, chosen,
                                     path=folder / f"report_{n}.pptx",
                                     approved_by="auto-approval" if auto else "the reviewer")
    state.logger.log("report_built", path=str(state.report_path), slides=str(state.slides_path), findings=len(keep))
    return state.report_path


# ---------------------------------------------------------------------------
# The dashboard export (code only, no AI)
# ---------------------------------------------------------------------------

def export_dashboard(state: RunState) -> Path:
    """Build runs/<run_id>/dashboard.html from the clean tables and the approved semantic layer."""
    if not state.context_approved:
        raise ValueError("Approve the semantic layer first: the dashboard is built from its metrics.")
    state.dashboard_path = build_dashboard(state)
    return state.dashboard_path


# ---------------------------------------------------------------------------
# Going back to an earlier step
#
# The same rule as a data pipeline: a change upstream makes everything
# downstream stale. So when you change a step that later steps were built on,
# those later steps are cleared (after the app has warned you and you said yes),
# and the app never shows findings built on definitions that no longer exist.
#
#   semantic layer -> everything after it
#   cleaning       -> findings and report (the plan is kept: it is about the question, not the rows)
#   plan           -> findings and report
#   findings       -> report
# ---------------------------------------------------------------------------

def later_steps(state: RunState, stage: str) -> list[str]:
    """The later steps that already exist and that a change at `stage` would make stale."""
    built = {"cleaning": state.dq_report is not None, "the plan": state.plan is not None,
             "the findings": state.analysis is not None, "the report": state.report_draft is not None}
    affects = {"profile": ["the semantic layer", "cleaning", "the plan", "the findings", "the report"],
               "semantic": ["cleaning", "the plan", "the findings", "the report"],
               "cleaning": ["the findings", "the report"],
               "plan": ["the findings", "the report"],
               "findings": ["the report"]}[stage]
    built["the semantic layer"] = state.context is not None
    return [name for name in affects if built.get(name)]


def invalidate(state: RunState, stage: str) -> list[str]:
    """Clear what a confirmed change at `stage` makes stale, log it, and return what was cleared."""
    cleared = later_steps(state, stage)
    if stage in ("profile", "semantic", "cleaning", "plan"):   # Keep the old analysis, readable
        archive_current(state, note={"profile": "built on an earlier semantic layer",
                                     "semantic": "built on an earlier semantic layer",
                                     "cleaning": "built on earlier cleaning",
                                     "plan": "built on an earlier plan"}[stage])
    if stage == "profile":
        state.context, state.context_check, state.context_approved = None, None, False
    if stage in ("profile", "semantic"):
        state.dq_report, state.steps, state.not_fixed, state.issue_actions = None, [], [], {}
        state.clean_summary, state.after_report, state.dashboard_path = {}, None, None
        state.plan, state.plan_approved = None, False
    if stage == "cleaning":
        state.plan_approved = False        # the plan itself is kept and pre-filled; you run it again
    if stage in ("profile", "semantic", "cleaning", "plan"):
        state.analysis, state.charts, state.kpis = None, {}, []
    state.report_draft, state.report_path, state.slides_path = None, None, None
    state.report_numbers, state.report_problems, state.report_keep = [], [], state.report_keep
    state.logger.log("step_reopened", stage=stage, cleared=cleared)
    return cleared
