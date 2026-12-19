"""
reports/combined.py: one report and deck from findings picked across several analyses. No AI here.

After a first analysis and a follow-up or two, you may want one document with the
best of each: the city breakdown from Analysis 1 and the delivery-partner finding
from Analysis 2. This file builds it from what was already approved:

  - the picked findings, with their charts and tables, exactly as approved
  - each analysis's approved summary text, with its numbers already filled in
  - the data notes and next steps of the analyses used

Nothing new is written by Claude, so nothing new has to be checked. Tool call ids
are renamed per analysis (t3 in Analysis 2 becomes a2.t3), so two analyses' t3
never get mixed up and every number still traces to its own result.

Analogy: stapling chosen pages from several approved memos into one pack, with a
contents page on top.
"""

import copy
from pathlib import Path

from agents.analytics_agent import AgentRun, ToolCall
from agents.report_agent import fill
from schemas.analysis import AnalysisResult, ProvenanceIssue
from schemas.report import ReportDraft


def _rekey(finding, prefix: str):
    """A copy of a finding whose evidence ids carry the analysis prefix (t3 -> a2.t3)."""
    f = finding.model_copy(deep=True)
    for ref in f.numbers:
        ref.evidence = prefix + ref.evidence
    return f


def combine(analyses: list, picks: list[tuple[int, int]]):
    """
    picks: (analysis number, finding number) pairs, in the order they should appear.
    Returns (run, charts, kpis, draft, keep) ready for the normal report and deck builders.
    """
    by_number = {a.number: a for a in analyses}
    picks = [(a, f) for a, f in picks if a in by_number
             and 1 <= f <= len(by_number[a].analysis.result.findings)]
    if not picks:
        raise ValueError("Pick at least one finding.")
    used = list(dict.fromkeys(a for a, _ in picks))

    findings, calls, charts, provenance = [], [], {}, []
    for new_n, (a_no, f_no) in enumerate(picks, start=1):
        saved = by_number[a_no]
        prefix = f"a{a_no}."
        findings.append(_rekey(saved.analysis.result.findings[f_no - 1], prefix))
        spec = saved.charts.get(f_no)
        if spec is not None:
            charts[new_n] = spec.model_copy(update={"finding": new_n, "source": prefix + spec.source})
        provenance += [p.model_copy(update={"finding": new_n}) for p in saved.analysis.provenance
                       if p.finding == f_no and p.severity == "error"]
    for a_no in used:
        prefix = f"a{a_no}."
        for c in by_number[a_no].analysis.tool_calls:
            calls.append(ToolCall(call_id=prefix + c.call_id, name=c.name, args=c.args, result=c.result,
                                  reason=c.reason))

    parts = [by_number[a] for a in used]
    questions = [p.question for p in parts]
    result = AnalysisResult(
        answer=" ".join(p.analysis.result.answer for p in parts),
        findings=findings,
        caveats=list(dict.fromkeys(c for p in parts for c in p.analysis.result.caveats)),
        not_established=list(dict.fromkeys(c for p in parts for c in p.analysis.result.not_established)),
        next_questions=list(dict.fromkeys(c for p in parts for c in p.analysis.result.next_questions))[:5],
    )
    first = parts[0].analysis
    run = AgentRun(question=" Then: ".join(questions), plan=first.plan, model=first.model, tool_calls=calls,
                   result=result, provenance=[ProvenanceIssue(**p.model_dump()) for p in provenance],
                   stopped="submitted", cost_usd=sum(p.analysis.cost_usd for p in parts))

    def summary(p) -> str:
        if p.report_draft is not None:
            return fill(p.report_draft.executive_summary, p.report_numbers)
        return p.analysis.result.answer

    recommendations = []
    for p in parts:
        if p.report_draft is not None:
            recommendations += [fill(r, p.report_numbers) for r in p.report_draft.recommendations]
    draft = ReportDraft(
        title=parts[0].report_draft.title if len(parts) == 1 and parts[0].report_draft else
        f"Combined findings from {len(parts)} analyses",
        key_takeaways=[f.headline for f in findings][:5],
        executive_summary=" ".join(summary(p) for p in parts) if len(parts) == 1 else
        " ".join(f"Analysis {p.number} ({p.question.rstrip('?')}): {summary(p)}" for p in parts),
        recommendations=list(dict.fromkeys(recommendations))[:4],
    )
    kpis = next((p.kpis for p in reversed(parts) if p.kpis), [])
    return run, charts, kpis, draft, list(range(1, len(findings) + 1))


def build_combined(state, analyses: list, picks: list[tuple[int, int]]) -> tuple[Path, Path]:
    """Write combined_report.html and combined_report.pptx next to the other reports."""
    from reports.builder import build_report   # imported here: builder and slides import the agents
    from reports.slides import build_slides

    run, charts, kpis, draft, keep = combine(analyses, picks)
    view = copy.copy(state)          # the same run, seen with the combined analysis in place
    view.analysis, view.charts, view.kpis = run, charts, kpis
    folder = state.logger.path.parent
    html = build_report(view, draft, [], keep, charts, path=folder / "combined_report.html",
                        approved_by="the reviewer (combined from approved analyses)")
    pptx = build_slides(view, draft, [], keep, charts, path=folder / "combined_report.pptx",
                        approved_by="the reviewer (combined from approved analyses)")
    state.logger.log("combined_report_built", picks=[list(p) for p in picks], path=str(html), slides=str(pptx))
    return html, pptx
