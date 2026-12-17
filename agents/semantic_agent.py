"""
agents/semantic_agent.py: Claude proposes the semantic layer (a DatasetContext).

What an "agent" means here: a small Python function that
  1. prepares the context Claude needs (the column profiles, as text),
  2. calls Claude once through core/llm.py,
  3. gets back a validated Pydantic object,
  4. lets CODE check that object against the real data.

Claude only ever sees the profiles (column names, types, counts, a few
example values), never the raw rows. If code finds errors in the proposal
(a misspelled column, metric SQL that doesn't run), Claude gets one chance to
fix them, with the exact error messages. Then you review it in the app
(checkpoint 1) and can edit anything before approving.
"""

from pathlib import Path

from core import database
from core.llm import load_prompt
from core.semantic_checks import check_context
from schemas.context import ContextCheck, DatasetContext, TableProfile


def profiles_as_text(profiles: list[TableProfile]) -> str:
    """Turn profiles into compact text for the prompt (smaller than JSON, easy for Claude to read)."""
    lines = []
    for p in profiles:
        lines.append(f"TABLE {p.table_name} ({p.row_count:,} rows)")
        for c in p.columns:
            parts = [f"  - {c.name} {c.data_type}", f"empty {c.null_pct}%", f"distinct {c.distinct_count:,}"]
            if c.min_value is not None:
                parts.append(f"min {c.min_value}, max {c.max_value}")
            examples = ", ".join(str(v) for v in c.sample_values[:5])
            parts.append(f"e.g. {examples}")
            lines.append(" | ".join(parts))
        lines.append("")
    return "\n".join(lines)


def propose_context(
    profiles: list[TableProfile],
    llm,
    db_path: Path | None = None,
    feedback: str = "",
    logger=None,
) -> tuple[DatasetContext, ContextCheck]:
    """
    Ask Claude for a semantic layer, check it with code, and give Claude one
    chance to fix any errors. Returns the context and the final check result.

    feedback: optional comments from you ("revenue should exclude returns"),
              added to the prompt when you ask for a new proposal.
    """
    system = load_prompt("semantic_layer")
    prompt = "Here is the profile of every table:\n\n" + profiles_as_text(profiles)
    if feedback:
        prompt += f"\n\nThe reviewer gave this feedback on an earlier proposal. Follow it:\n{feedback}"

    context = llm.ask(stage="semantic_layer", system=system, prompt=prompt, output_schema=DatasetContext)
    with database.get_reader(db_path) as con:
        check = check_context(context, con)

    if not check.ok:
        if logger:
            logger.log("semantic_layer_errors", errors=check.errors)
        fix_prompt = (
            prompt
            + "\n\nYour earlier proposal was checked against the real database and had these errors:\n"
            + "\n".join(f"- {e}" for e in check.errors)
            + "\n\nReturn the full semantic layer again with these errors fixed."
        )
        context = llm.ask(stage="semantic_layer_fix", system=system, prompt=fix_prompt, output_schema=DatasetContext)
        with database.get_reader(db_path) as con:
            check = check_context(context, con)

    if logger:
        logger.log(
            "semantic_layer_proposed",
            tables=len(context.tables), metrics=[m.name for m in context.metrics],
            errors=check.errors, warnings=check.warnings,
        )
    return context, check
