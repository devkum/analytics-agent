"""
agents/quality_agent.py: Claude explains the data quality issues in business terms.

Code (core/dq_checks.py) already found and counted every issue. Claude only
adds a plain-English explanation to each one ("null cities mean city-level
revenue will be understated by about 1%..."). It never recounts anything.

Day 6: Claude also recommends an action per issue (leave, exclude, flag, fill).
The app pre-selects it at checkpoint 2 with the reason beside it; you decide.
"""

from core.issue_actions import actions_for
from core.llm import load_prompt
from schemas.context import DatasetContext
from schemas.quality import DQReport, IssueExplanations


def context_summary(context: DatasetContext) -> str:
    """A short text version of the semantic layer, reused by several prompts."""
    lines = [context.domain_summary, ""]
    for t in context.tables:
        lines.append(f"- {t.table}: {t.grain}. {t.description}")
    if context.metrics:
        lines.append("Metrics: " + "; ".join(
            f"{m.name} = {m.expression} FROM {m.table}" + (f" WHERE {m.filter}" if m.filter else "")
            for m in context.metrics
        ))
    return "\n".join(lines)


def issues_as_text(report: DQReport) -> str:
    """Numbered issue list for the prompt. Numbers start at 1 and match report.issues order."""
    lines = []
    for n, i in enumerate(report.issues, start=1):
        where = f"{i.table}.{i.column}" if i.column else f"{i.table} (whole rows)"
        examples = ", ".join(i.example_values[:3])
        lines.append(
            f"{n}. [{i.severity}] {i.check} in {where}: {i.rows_affected:,} rows ({i.pct_affected}%). "
            f"{i.description}" + (f" Examples: {examples}" if examples else "")
        )
    return "\n".join(lines)


def explain_issues(report: DQReport, context: DatasetContext, llm, logger=None) -> DQReport:
    """Fill in issue.explanation for every issue. Returns the same report, updated."""
    if not report.issues:
        return report
    prompt = (
        f"Business context:\n{context_summary(context)}\n\n"
        f"Data quality issues found by code:\n{issues_as_text(report)}"
    )
    reply = llm.ask(stage="dq_explanations", system=load_prompt("data_quality"), prompt=prompt,
                    output_schema=IssueExplanations)

    # Code decides where each explanation goes; numbers that don't exist are ignored.
    # Day 6: a recommended action is kept only if it makes sense for that issue
    # (fill is only for empty cells), so the app never pre-selects an impossible action.
    for item in reply.items:
        if 1 <= item.issue_number <= len(report.issues):
            issue = report.issues[item.issue_number - 1]
            issue.explanation = item.explanation
            if item.recommended_action in actions_for(issue) and not (
                    item.recommended_action == "fill" and not item.fill_value.strip()):
                issue.recommended_action = item.recommended_action
                issue.recommended_value = item.fill_value.strip() if item.recommended_action == "fill" else ""
                issue.recommendation_reason = item.action_reason.strip()
    if logger:
        missing = [n for n, i in enumerate(report.issues, start=1) if not i.explanation]
        logger.log("dq_explained", issues=len(report.issues), missing_explanations=missing)
    return report
