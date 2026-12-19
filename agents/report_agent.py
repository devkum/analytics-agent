"""
agents/report_agent.py: Claude writes the report's words, code fills in the numbers (Day 4).

The findings already exist and every number in them was checked against a
tool result (core/provenance.py). The report adds a front page: a title, an
executive summary and recommendations. Those are new sentences, so how do we
stop Claude inventing a number in them? Placeholders:

  1. Code builds a numbers list from the traced numbers in the kept findings
     and the KPI cards, each with a key:  n1 = 97.4M (revenue, 2026-10) ...
  2. Claude writes "Revenue fell by {n2} ({n3})" and is told never to type a digit.
  3. Code swaps each placeholder for the formatted value (fill()), and flags
     any unknown placeholder or any digit Claude typed anyway (check_text()).
  4. If there are problems, Claude gets one retry with the problems listed.
     Anything still wrong is shown to you at checkpoint 4.

Analogy: a mail merge. Claude writes the letter with merge fields; the
numbers come from the spreadsheet, never from the writer's memory.
"""

import re
from dataclasses import dataclass

from core.formatting import format_value, unit_from_label
from core.llm import load_prompt
from core.provenance import text_numbers
from core.writing import style_problems
from dashboard.kpis import KPI
from schemas.analysis import AnalysisResult, ProvenanceIssue
from schemas.report import ReportDraft

PLACEHOLDER = re.compile(r"\{(n\d+)\}")


@dataclass
class ReportNumber:
    key: str          # n1, n2, ... what Claude writes as {n1}
    value: float
    label: str
    display: str      # how it is printed, e.g. "97.4M" or "-6.27%"
    source: str       # "finding 2, t3" or "KPI card"


def number_catalogue(result: AnalysisResult, provenance: list[ProvenanceIssue], keep: list[int],
                     kpis: list[KPI] | None = None) -> list[ReportNumber]:
    """
    The numbers Claude may use: every traced number in the kept findings (numbers
    that failed the provenance check are left out), then the KPI values.
    keep holds finding numbers (1-based).
    """
    failed = {(i.finding, str(i.value)) for i in provenance if i.severity == "error"}
    numbers: list[ReportNumber] = []

    def add(value, label, unit, source):
        numbers.append(ReportNumber(f"n{len(numbers) + 1}", value, label, format_value(value, unit), source))

    for n in keep:
        for ref in result.findings[n - 1].numbers:
            if (n, str(ref.value)) not in failed:
                add(ref.value, ref.label, unit_from_label(ref.label), f"finding {n}, {ref.evidence}")
    for k in kpis or []:
        add(k.value_a, f"{k.metric}, {k.period_a}", k.unit, "KPI card")
        add(k.value_b, f"{k.metric}, {k.period_b}", k.unit, "KPI card")
        if k.pct_change is not None:
            add(k.pct_change, f"{k.metric} % change, {k.period_b} vs {k.period_a}", "percent", "KPI card")
    return numbers


# Day 6: after a word that already says the direction, the sign goes: "fell 6.4%", never "fell -6.4%".
DIRECTION_WORD = re.compile(r"\b(fell|fall|falls|fallen|dropped|drop|drops|declined|decline|declines|decreased|shrank|"
                            r"lost|cut|cuts|cutting|reduced|reducing|lowered|lowering|rose|rise|rises|risen|grew|grow|"
                            r"grows|grown|increased|gained|climbed|slipped|added|adding|down|up)"
                            r"(\s+[\w'-]+){0,3}?(\s+(by|only|just))+\s*$|\b(fell|fall|falls|fallen|dropped|drop|"
                            r"declined|decreased|shrank|lost|rose|rise|risen|grew|grown|increased|gained|climbed|slipped|"
                            r"down|up)\s*$", re.IGNORECASE)


def fill(text: str, numbers: list[ReportNumber]) -> str:
    """Swap each {n3} for its formatted value. Unknown placeholders are left visible so you can spot them."""
    by_key = {n.key: n.display for n in numbers}

    def swap(m):
        display = by_key.get(m.group(1))
        if display is None:
            return m.group(0)
        if display[:1] in "+-" and DIRECTION_WORD.search(text[:m.start()]):
            return display[1:]
        return display

    return PLACEHOLDER.sub(swap, text)


def check_text(text: str, numbers: list[ReportNumber]) -> list[str]:
    """Problems in one piece of Claude's text: unknown placeholders, and digits typed instead of placeholders."""
    known = {n.key for n in numbers}
    problems = [f"{{{key}}} is not in the numbers list." for key in PLACEHOLDER.findall(text) if key not in known]
    for written, _, _ in text_numbers(PLACEHOLDER.sub(" ", text)):
        problems.append(f"'{written}' was typed as digits instead of a placeholder, so it isn't traced to a result.")
    return problems + style_problems(text)   # Day 6: the house style too


def check_draft(draft: ReportDraft, numbers: list[ReportNumber]) -> list[str]:
    """Every problem in a draft, labelled with where it is."""
    parts = [("Title", draft.title), ("Executive summary", draft.executive_summary)]
    parts += [(f"Takeaway {i}", t) for i, t in enumerate(draft.key_takeaways, start=1)]
    parts += [(f"Recommendation {i}", r) for i, r in enumerate(draft.recommendations, start=1)]
    return [f"{where}: {p}" for where, text in parts for p in check_text(text, numbers)]


def findings_as_text(result: AnalysisResult, keep: list[int]) -> str:
    lines = [f"Answer from the analysis: {result.answer}", ""]
    for n in keep:
        f = result.findings[n - 1]
        lines.append(f"Finding ({f.confidence}): {f.headline} {f.detail}"
                     + (f" Check that would settle it: {f.next_check}" if f.next_check else ""))
    for title, items in [("Data notes", result.caveats), ("Not established", result.not_established),
                         ("Open questions", result.next_questions)]:
        if items:
            lines += ["", f"{title}:"] + [f"- {x}" for x in items]
    return "\n".join(lines)


def draft_report(question: str, result: AnalysisResult, keep: list[int], numbers: list[ReportNumber], llm,
                 feedback: str = "", logger=None) -> tuple[ReportDraft, list[str]]:
    """Claude's draft and any problems code still found in it after one retry."""
    catalogue = "\n".join(f"{{{n.key}}} = {n.display}  ({n.label})" for n in numbers) or "(no numbers)"
    prompt = f"Question: {question}\n\n{findings_as_text(result, keep)}\n\n## Numbers list\n{catalogue}"
    if feedback:
        prompt += f"\n\nThe reviewer gave this feedback on an earlier draft. Follow it:\n{feedback}"

    draft = llm.ask(stage="report", system=load_prompt("report"), prompt=prompt, output_schema=ReportDraft)
    problems = check_draft(draft, numbers)
    if problems:
        if logger:
            logger.log("report_draft_rejected", problems=problems)
        retry = (prompt + "\n\n---\nCode checked your previous draft and found these problems:\n"
                 + "\n".join(f"- {p}" for p in problems) + "\nWrite the draft again without them.")
        draft = llm.ask(stage="report", system=load_prompt("report"), prompt=retry, output_schema=ReportDraft)
        problems = check_draft(draft, numbers)
    if logger:
        logger.log("report_drafted", draft=draft.model_dump(), problems=problems)
    return draft, problems
