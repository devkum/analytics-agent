"""
agents/metric_agent.py: define a metric in plain English (Day 5).

Metric definitions are where business knowledge matters most, and typing SQL
into the metrics table is not how analysts think. So at checkpoint 1 you can
write "repeat purchase rate: customers with 2+ orders in the month", and:

  1. Claude (Haiku, well under a cent) reads the real columns and replies
     feasible / feasible with caveats / not possible, with the definition:
     name, description, table, SQL expression and filter, unit, additive.
  2. CODE checks it exactly like Claude's own semantic layer: the SQL guard,
     the semantic checks (including "distinct counts, averages and ratios
     can't be additive"), and one test run that gives a sample value, so you
     can see whether the number looks sane.
  3. You add it, or discard it. Nothing changes until you click.

Editing an existing metric works the same way, with Claude saying in one line
what changed. Claude only proposes; the definition stays yours, and code
proves the SQL runs and is safe before anything uses it.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from agents.quality_agent import context_summary
from agents.transform_agent import tables_as_text
from core import database
from core.llm import load_prompt
from core.semantic_checks import check_context
from dashboard.kpis import latest_complete_months
from schemas.context import DatasetContext, MetricDef, TableProfile
from tools.registry import run_tool

Verdict = Literal["feasible", "feasible_with_caveats", "not_possible"]
VERDICTS = {"feasible": "Feasible", "feasible_with_caveats": "Feasible, with caveats", "not_possible": "Not possible"}


class MetricProposal(BaseModel):
    """Claude's reply: a verdict, a one-line explanation and (unless not possible) the definition."""

    verdict: Verdict
    explanation: str = Field(description="One or two sentences: the caveats, the missing data, or what an edit changed.")
    metric: MetricDef | None = Field(default=None, description="The definition. Leave empty if not possible.")


@dataclass
class MetricCheck:
    """The proposal plus what code found when it checked it."""

    proposal: MetricProposal
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sample: list[tuple[str, float | None]] = field(default_factory=list)   # (period, value)

    @property
    def usable(self) -> bool:
        return self.proposal.metric is not None and not self.errors


def with_metric(context: DatasetContext, metric: MetricDef, replacing: str | None = None) -> DatasetContext:
    """A copy of the semantic layer with this metric added, or swapped in for `replacing`."""
    trial = context.model_copy(deep=True)
    trial.metrics = [m for m in trial.metrics if m.name != replacing] + [metric]
    return trial


def check_metric(context: DatasetContext, metric: MetricDef, db_path: Path | None = None,
                 replacing: str | None = None) -> tuple[list[str], list[str], list[tuple[str, float | None]]]:
    """Run the semantic checks for this one metric, then compute it for the last two complete months."""
    trial = with_metric(context, metric, replacing)
    with database.get_reader(db_path) as con:
        check = check_context(trial, con)
    mine = lambda items: [x for x in items if f"'{metric.name}'" in x]
    errors, warnings = mine(check.errors), mine(check.warnings)
    sample = []
    if not errors:
        periods = latest_complete_months(trial, db_path)
        if periods:
            result = run_tool("compare_periods", {"metric": metric.name, "period_a": periods[0], "period_b": periods[1]},
                              trial, db_path)
            if result.error:
                errors.append(f"The test run failed: {result.error}")
            else:
                sample = [(periods[0], result.summary["value_a"]), (periods[1], result.summary["value_b"])]
    return errors, warnings, sample


def propose_metric(request: str, context: DatasetContext, profiles: list[TableProfile], llm,
                   db_path: Path | None = None, existing: MetricDef | None = None, logger=None) -> MetricCheck:
    """One Haiku call for the definition, then code checks it and computes a sample value."""
    prompt = (
        f"Business context:\n{context_summary(context)}\n\n"
        f"Tables and columns (with types):\n{tables_as_text(profiles)}\n\n"
        f"Existing metrics: {', '.join(m.name for m in context.metrics) or 'none'}\n\n"
    )
    if existing:
        prompt += (f"The analyst is EDITING this metric:\n{existing.model_dump_json()}\n\n"
                   f"The change they want: {request}")
    else:
        prompt += f"The analyst wants this new metric: {request}"
    proposal = llm.ask(stage="metric_definition", system=load_prompt("metric"), prompt=prompt,
                       output_schema=MetricProposal)
    result = MetricCheck(proposal=proposal)
    if proposal.verdict == "not_possible" or proposal.metric is None:
        result.proposal.metric = None
    else:
        result.errors, result.warnings, result.sample = check_metric(
            context, proposal.metric, db_path, replacing=existing.name if existing else None)
    if logger:
        logger.log("metric_proposed", request=request, editing=existing.name if existing else None,
                   proposal=proposal.model_dump(), errors=result.errors, sample=result.sample)
    return result
