"""
agents/transform_agent.py: Claude proposes cleaning SQL, one step per fix.

Claude writes the SQL; code checks every step (SQL guard, same columns in
and out, rows affected) before you see it. Nothing runs against the data
until you approve it at checkpoint 2. A step whose SQL fails the checks is
still shown to you, with the error, so you can fix it by hand or reject it.
"""

from pathlib import Path

from agents.quality_agent import context_summary, issues_as_text
from core import cleaning
from core.llm import load_prompt
from schemas.context import DatasetContext, TableProfile
from schemas.quality import CleaningProposal, CleaningStep, DQReport


def tables_as_text(profiles: list[TableProfile]) -> str:
    return "\n".join(
        f"- {p.table_name}: " + ", ".join(f"{c.name} ({c.data_type})" for c in p.columns)
        for p in profiles
    )


def propose_cleaning(
    report: DQReport,
    context: DatasetContext,
    profiles: list[TableProfile],
    llm,
    db_path: Path | None = None,
    logger=None,
) -> tuple[list[CleaningStep], CleaningProposal]:
    """Ask Claude for cleaning steps, then measure each one with code (read-only)."""
    if not report.issues:
        return [], CleaningProposal(steps=[], not_fixed=[])

    prompt = (
        f"Business context:\n{context_summary(context)}\n\n"
        f"Tables and columns (in order):\n{tables_as_text(profiles)}\n\n"
        f"Data quality issues found by code:\n{issues_as_text(report)}"
    )
    proposal = llm.ask(stage="cleaning_sql", system=load_prompt("cleaning"), prompt=prompt,
                       output_schema=CleaningProposal)

    steps = cleaning.preview_all(cleaning.steps_from_proposal(proposal), db_path)
    if logger:
        logger.log(
            "cleaning_proposed",
            steps=[{"id": s.step_id, "table": s.table, "title": s.title, "sql": s.sql,
                    "rows_changed": s.rows_changed, "error": s.error} for s in steps],
            not_fixed=[n.model_dump() for n in proposal.not_fixed],
        )
    return steps, proposal
