"""
agents/story_agent.py: Claude proposes the storyline of a combined report (Day 6, story mode).

One call (the sidebar model) reads every analysis in the run and returns a StoryPlan:
the main question, one story or separate topics, the findings in reading order with a
role each, the findings to leave out and why, and the joining text (title, summary,
one link sentence before each finding).

Code then checks the plan, because a plan that names a finding twice, or forgets one,
would quietly change what the report says:
  - every (analysis, finding) it names exists
  - each finding is used once: in the story or in "dropped", never both, never missed
  - no digits in Claude's own words (numbers stay on the checked finding slides)
If the plan has problems, Claude gets one retry with the list. If it still fails,
the caller falls back to the manual order, so nothing breaks.

Analogy: a senior analyst laying printed findings on a table and arranging them into
a storyline, before a reviewer signs it off.
"""

from core.llm import load_prompt
from core.provenance import text_numbers
from schemas.story import StoryPlan


def brief(analyses: list) -> str:
    """What Claude sees: each analysis's question, answer and findings. No raw data."""
    parts = []
    for a in analyses:
        result = a.analysis.result
        lines = [f"## Analysis {a.number}: {a.question}", f"Answer: {result.answer}", "Findings:"]
        for n, f in enumerate(result.findings, start=1):
            lines.append(f"  {n}. [{f.confidence}] {f.headline}. {f.detail}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def plan_problems(plan: StoryPlan, analyses: list, check_digits: bool = True) -> list[str]:
    """Everything wrong with a plan, in words Claude (and you) can act on. Empty means it is usable."""
    exists = {(a.number, n) for a in analyses for n in range(1, len(a.analysis.result.findings) + 1)}
    problems, seen = [], {}
    used = [(i.analysis, i.finding, "story") for g in plan.groups for i in g.items]
    used += [(d.analysis, d.finding, "dropped") for d in plan.dropped]
    for a, f, where in used:
        if (a, f) not in exists:
            problems.append(f"Analysis {a}, finding {f} does not exist.")
        elif (a, f) in seen:
            problems.append(f"Analysis {a}, finding {f} is used twice ({seen[(a, f)]} and {where}).")
        else:
            seen[(a, f)] = where
    for a, f in sorted(exists - set(seen)):
        problems.append(f"Analysis {a}, finding {f} is missing: put it in a group or in dropped.")
    if not any(g.items for g in plan.groups):
        problems.append("The story has no findings.")
    if plan.main_analysis not in {a.number for a in analyses}:
        problems.append(f"Main analysis {plan.main_analysis} does not exist.")
    texts = [plan.title, plan.summary, *[i.link for g in plan.groups for i in g.items]] if check_digits else []
    for t in texts:
        for written, _, _ in text_numbers(t):
            problems.append(f"'{written}' is a typed number in '{t[:60]}'. Write it without digits.")
    return problems


def propose_story(analyses: list, llm, logger=None, model: str | None = None) -> tuple[StoryPlan | None, list[str]]:
    """Returns (plan, problems). plan is None when even the retry failed; then use the manual order."""
    prompt = brief(analyses)
    extra = {"model": model} if model else {}   # the sidebar model: judging a storyline benefits from Sonnet
    plan = llm.ask(stage="story", system=load_prompt("story"), prompt=prompt, output_schema=StoryPlan, **extra)
    problems = plan_problems(plan, analyses)
    if problems:
        retry = prompt + "\n\nYour previous plan had these problems. Fix all of them:\n- " + "\n- ".join(problems)
        plan = llm.ask(stage="story", system=load_prompt("story"), prompt=retry, output_schema=StoryPlan, **extra)
        problems = plan_problems(plan, analyses)
    if logger is not None:
        logger.log("story_proposed", plan=plan.model_dump(), problems=problems)
    return (None if problems else plan), problems


def revise_story(analyses: list, plan: StoryPlan, picks: list[tuple[int, int]], llm, logger=None,
                 model: str | None = None) -> tuple[StoryPlan | None, list[str]]:
    """
    'Update the story': the reviewer changed which findings are in. Claude keeps exactly those findings and
    rewrites the order, roles, title, summary and links around them. Checked like a new plan, plus: the
    story must use exactly the reviewer's picks.
    """
    chosen = "\n".join(f"- Analysis {a}, finding {f}" for a, f in picks)
    prompt = (brief(analyses) + f"\n\nThe reviewer fixed the selection. Use exactly these findings:\n{chosen}\n\n"
              f"Your previous plan, for reference:\n{plan.model_dump_json()}")
    extra = {"model": model} if model else {}
    problems: list[str] = []
    for attempt in range(2):
        ask = prompt if not problems else prompt + "\n\nFix these problems:\n- " + "\n- ".join(problems)
        new = llm.ask(stage="story", system=load_prompt("story"), prompt=ask, output_schema=StoryPlan, **extra)
        problems = plan_problems(new, analyses)
        used = {(i.analysis, i.finding) for g in new.groups for i in g.items}
        if used != set(picks):
            problems.append("The story must use exactly the reviewer's findings: "
                            + ", ".join(f"Analysis {a} finding {f}" for a, f in sorted(set(picks) ^ used)) + " differ.")
        if not problems:
            break
    if logger is not None:
        logger.log("story_revised", picks=[list(p) for p in picks], problems=problems)
    return (None if problems else new), problems
