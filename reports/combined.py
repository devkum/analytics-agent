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
from schemas.analysis import CALCULATED, AnalysisResult, ProvenanceIssue
from schemas.report import ReportDraft


def _rekey(finding, prefix: str):
    """A copy of a finding whose evidence ids carry the analysis prefix (t3 -> a2.t3)."""
    f = finding.model_copy(deep=True)
    for ref in f.numbers:
        for source in [ref, *(ref.calculation.inputs if ref.calculation else [])]:
            if source.evidence != CALCULATED:
                source.evidence = prefix + source.evidence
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


# ---------------------------------------------------------------------------
# Story mode: the combined report follows the storyline Claude proposed and you approved
# ---------------------------------------------------------------------------

def story_items(plan) -> list:
    return [i for g in plan.groups for i in g.items]


def also_checked(analyses: list, plan) -> list[str]:
    """The findings left out of the story, one line each, so a reader can see they were checked."""
    by_number = {a.number: a for a in analyses}
    lines = []
    for d in plan.dropped:
        f = by_number[d.analysis].analysis.result.findings[d.finding - 1]
        lines.append(f"Also checked: {f.headline.rstrip('.')} (Analysis {d.analysis}). Left out of the story: "
                     f"{d.reason.rstrip('.')}.")
    return lines


def combine_story(analyses: list, plan, items: list | None = None, title: str = "", summary: str = ""):
    """
    Like combine(), in the plan's order, plus: each finding's role and link sentence (run.story), the
    plan's title and summary, the "Also checked" lines in the data notes, and the main question first.
    Returns (run, charts, kpis, draft, keep, sections).
    """
    from schemas.story import ROLES
    whole = items is None
    items = story_items(plan) if whole else items
    run, charts, kpis, draft, keep = combine(analyses, [(i.analysis, i.finding) for i in items])
    by_number = {a.number: a for a in analyses}
    run.story = {k: (ROLES[i.role], i.link if k > 1 else "") for k, i in enumerate(items, start=1)}
    run.result.caveats = [*also_checked(analyses, plan), *run.result.caveats]
    main = by_number.get(plan.main_analysis)
    if main is not None:
        others = list(dict.fromkeys(by_number[i.analysis].question for i in items if i.analysis != main.number))
        run.question = " Then: ".join([main.question, *others])
        kpis = main.kpis or kpis
    groups = [g for g in plan.groups if g.items]
    takeaways = [g.items[0] for g in groups][:3] if whole and len(groups) > 1 else items[:3]
    findings = {(i.analysis, i.finding): by_number[i.analysis].analysis.result.findings[i.finding - 1]
                for i in items}
    draft = draft.model_copy(update={
        "title": title or plan.title, "executive_summary": summary or plan.summary,
        "key_takeaways": [findings[(i.analysis, i.finding)].headline.rstrip(".") for i in takeaways
                          if (i.analysis, i.finding) in findings]})
    sections, k = [], 1
    for g in (groups if whole else []):
        sections.append((g.topic, g.question, list(range(k, k + len(g.items)))))
        k += len(g.items)
    return run, charts, kpis, draft, keep, sections or [("", "", keep)]


def tabs_by_analysis(plan, analyses: list):
    """
    Separate topics with only one group (Claude saw one story, you chose tabs): one tab per analysis instead,
    so choosing tabs always gives tabs.
    """
    groups = [g for g in plan.groups if g.items]
    if plan.relationship != "separate_topics" or len(groups) != 1:
        return plan
    from schemas.story import StoryGroup
    by_number = {a.number: a for a in analyses}
    order = list(dict.fromkeys(i.analysis for i in groups[0].items))
    regrouped = [StoryGroup(topic=f"Analysis {n}", question=by_number[n].question,
                            items=[i for i in groups[0].items if i.analysis == n]) for n in order]
    return plan.model_copy(update={"groups": regrouped})


def tabbed_html(plan, pages: list[tuple[str, str]], also: list[str], headlines: dict[str, list[str]]) -> str:
    """
    Separate topics: one page with an Overview tab and a tab per topic, like a BI report. Each topic tab
    holds that topic's full self-contained report.
    """
    from html import escape
    from reports.style import font_css
    cards = "".join(
        f"<div class='card'><div class='role'>{escape(g.topic)}</div><h3>{escape(g.question)}</h3><ul>"
        + "".join(f"<li>{escape(h)}</li>" for h in heads) + "</ul></div>"
        for g, heads in ((g, headlines.get(g.topic, [])) for g in plan.groups if g.items))
    notes = ("<h2>Also checked</h2><ul>" + "".join(f"<li>{escape(x)}</li>" for x in also) + "</ul>") if also else ""
    tabs = "".join(f"<button data-tab='t{i}'>{escape(name)}</button>" for i, (name, _) in enumerate(pages, start=1))
    frames = "".join(f"<iframe class='pane' id='t{i}' srcdoc=\"{escape(doc, quote=True)}\"></iframe>"
                     for i, (_, doc) in enumerate(pages, start=1))
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{escape(plan.title)}</title>
<style>{font_css()}</style>
<style>
body{{margin:0;font-family:Inter,Segoe UI,Arial,sans-serif;background:#F6F5F0;color:#3A4558}}
header{{padding:24px 40px 0}} h1{{font-family:'Space Grotesk',Inter,sans-serif;color:#14213D;margin:.2rem 0 1rem}}
.eyebrow,.role{{font-size:.72rem;letter-spacing:.14em;text-transform:uppercase;color:#A8500A;font-weight:700}}
nav{{display:flex;gap:22px;padding:0 40px;border-bottom:1px solid #E2E0D8}}
nav button{{border:0;background:none;padding:10px 2px;font:inherit;color:#6A7179;cursor:pointer;border-bottom:3px solid transparent;margin-bottom:-1px}}
nav button.on{{color:#14213D;font-weight:700;border-color:#F08A24}}
.pane{{display:none;width:100%;height:calc(100vh - 150px);border:0;background:#fff}} .pane.on{{display:block}}
#overview{{padding:24px 40px;max-width:1100px}} #overview.pane{{height:auto;background:none}}
.summary{{font-size:1.05rem;line-height:1.6;color:#14213D}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px;margin:20px 0}}
.card{{background:#fff;border:1px solid #E2E0D8;border-radius:10px;padding:16px 20px}}
.card h3{{margin:.3rem 0 .5rem;color:#14213D;font-size:1rem}} .card li{{margin:.25rem 0}}
</style></head><body>
<header><div class="eyebrow">Combined report · separate topics</div><h1>{escape(plan.title)}</h1></header>
<nav><button data-tab="overview" class="on">Overview</button>{tabs}</nav>
<div class="pane on" id="overview"><p class="summary">{escape(plan.summary)}</p><div class="cards">{cards}</div>{notes}</div>
{frames}
<script>
document.querySelectorAll('nav button').forEach(b => b.onclick = () => {{
  document.querySelectorAll('nav button').forEach(x => x.classList.toggle('on', x === b));
  document.querySelectorAll('.pane').forEach(p => p.classList.toggle('on', p.id === b.dataset.tab));
}});
</script></body></html>"""


def build_story(state, analyses: list, plan) -> tuple[Path, Path]:
    """Write combined_report.html and .pptx in the approved storyline (tabs for separate topics)."""
    from reports.builder import build_report
    from reports.slides import build_slides

    folder = state.logger.path.parent
    by = "the reviewer (storyline proposed by Claude, approved by the reviewer)"
    plan = tabs_by_analysis(plan, analyses)
    run, charts, kpis, draft, keep, sections = combine_story(analyses, plan)
    view = copy.copy(state)
    view.analysis, view.charts, view.kpis = run, charts, kpis
    pptx = build_slides(view, draft, [], keep, charts, path=folder / "combined_report.pptx", approved_by=by,
                        sections=sections if plan.relationship == "separate_topics" else None)
    html = folder / "combined_report.html"
    if plan.relationship == "separate_topics" and len([g for g in plan.groups if g.items]) > 1:
        pages, headlines = [], {}
        by_number = {a.number: a for a in analyses}
        for g in plan.groups:
            if not g.items:
                continue
            headlines[g.topic] = [by_number[i.analysis].analysis.result.findings[i.finding - 1].headline
                                  for i in g.items]
            r, c, k, d, kp, _ = combine_story(analyses, plan, items=g.items, title=g.topic, summary=" ")
            d = d.model_copy(update={"executive_summary": r.result.answer})   # that topic's own approved answer
            r.result.caveats = [x for x in r.result.caveats if not x.startswith("Also checked:")]   # on Overview
            v = copy.copy(state)
            v.analysis, v.charts, v.kpis = r, c, k
            part = build_report(v, d, [], kp, c, path=folder / f"combined_{len(pages) + 1}.html", approved_by=by)
            pages.append((g.topic, part.read_text(encoding="utf-8")))
        html.write_text(tabbed_html(plan, pages, also_checked(analyses, plan), headlines), encoding="utf-8")
    else:
        html = build_report(view, draft, [], keep, charts, path=html, approved_by=by)
    state.logger.log("combined_story_built", plan=plan.model_dump(), path=str(html), slides=str(pptx))
    return html, pptx
