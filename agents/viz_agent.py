"""
agents/viz_agent.py: Claude picks a chart for each finding (Day 4). One call, on Haiku.

Claude sees each finding and the tool results it cites (columns and a few
rows), and replies with a ChartPlan: chart type, source result and axes per
finding. Code then checks every pick (dashboard/charts.check_spec). A pick
that fails, or a finding Claude skipped, gets the chart code would choose for
that finding's first cited result, so a bad pick never breaks the dashboard.

Why ask Claude at all, if code has a default? Code knows the shape of a result;
Claude knows the point of the finding. "Pune lost the most revenue" is best shown
as each city's change, not as two bars per city. The title is the other half:
a chart title that states the point is what makes a chart readable in a report.
"""

import json

from core.llm import load_prompt
from dashboard.charts import check_spec, default_spec
from schemas.analysis import AnalysisResult
from schemas.report import ChartPlan, ChartSpec
from tools.base import ToolResult


def cited_ids(result: AnalysisResult, finding: int) -> list[str]:
    """The tool calls a finding cites, in the order it first cites them (finding is 1-based)."""
    ids: list[str] = []
    for ref in result.findings[finding - 1].numbers:
        if ref.evidence not in ids:
            ids.append(ref.evidence)
    return ids


def fallback_spec(result: AnalysisResult, finding: int, results: dict[str, ToolResult],
                  question_type: str = "driver") -> ChartSpec | None:
    """The chart code picks: the default chart of the first cited result that has rows."""
    for cid in cited_ids(result, finding):
        if cid in results:
            spec = default_spec(finding, cid, results[cid], question_type)
            if spec is not None:
                return spec
    return None


def candidate_specs(result: AnalysisResult, finding: int, results: dict[str, ToolResult],
                    question_type: str = "driver") -> list[ChartSpec]:
    """Every default chart for a finding, one per cited result: the choices offered at checkpoint 4."""
    specs = [default_spec(finding, cid, results[cid], question_type)
             for cid in cited_ids(result, finding) if cid in results]
    return [s for s in specs if s is not None]


def findings_as_text(result: AnalysisResult, results: dict[str, ToolResult]) -> str:
    blocks = []
    for n, f in enumerate(result.findings, start=1):
        lines = [f"Finding {n} ({f.confidence}): {f.headline}"]
        for cid in cited_ids(result, n):
            r = results.get(cid)
            if r is None or r.error or not r.rows:
                continue
            lines.append(f"  {cid}: tool {r.tool}, args {json.dumps(r.args)}, columns {r.columns}, "
                         f"{r.row_count} rows; first rows: {json.dumps(r.rows[:3], default=str)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def propose_charts(result: AnalysisResult, results: dict[str, ToolResult], llm, logger=None,
                   question_type: str = "driver") -> dict[int, ChartSpec]:
    """
    One checked chart per finding Claude chose to illustrate: {finding number: ChartSpec}.
    Claude's pick when it passes the checks, otherwise code's default.
    """
    if not result.findings:
        return {}
    prompt = f"Kind of question: {question_type}\n\n" + findings_as_text(result, results)
    plan = llm.ask(stage="charts", system=load_prompt("viz"), prompt=prompt, output_schema=ChartPlan)

    charts: dict[int, ChartSpec] = {}
    decisions = []
    for spec in plan.charts:
        if not 1 <= spec.finding <= len(result.findings) or spec.finding in charts:
            continue
        problem = check_spec(spec, results, cited=set(cited_ids(result, spec.finding)))
        if problem:
            fallback = fallback_spec(result, spec.finding, results, question_type)
            if fallback is not None:
                charts[spec.finding] = fallback
            decisions.append({"finding": spec.finding, "used": "code default", "problem": problem})
            continue
        charts[spec.finding] = spec
        decisions.append({"finding": spec.finding, "used": "claude", "spec": spec.model_dump()})
    # A finding Claude skipped gets no chart (it decided none helps); you can add one at checkpoint 4.
    if logger:
        logger.log("charts_chosen", decisions=decisions,
                   charts={n: s.model_dump() for n, s in sorted(charts.items())})
    return dict(sorted(charts.items()))
