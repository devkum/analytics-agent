"""
core/writing.py: a style check on the words Claude writes (Day 6). No AI here.

Code already checks every number (core/provenance.py). This file checks the
writing against the house style that makes a report read like an analyst
wrote it, not a chatbot:

  - no first person ("I could not run...", "we found", "my analysis")
  - no "% of the change" for a segment's part of a change (it goes past 100%
    when segments move in opposite directions). Say "of the revenue lost, 95%
    came from Pune" (share of losses) or "Pune cut revenue by 9.9%" (effect on
    the total) instead
  - no "pts" shorthand, and no double negatives ("fell -6.4%")
  - abbreviations in capitals: MRR, never "Mrr" or "mrr" (core/naming.py)
  - none of the filler phrases that make text sound machine-written

style_problems() returns one plain sentence per problem. The analytics agent
gets them back with its findings and one chance to rewrite (the same fix round
as for untraced numbers); the report agent gets them in its retry. Anything
left is shown to the reviewer, who decides.

Analogy: the style guide an editor checks a board paper against before it goes out.
"""

import re

from core.naming import wrong_case

FIRST_PERSON = re.compile(r"\b(I|I'm|I've|I'd|I'll|me|my|mine|myself|we|we're|we've|our|us)\b")
SHARE_OF_CHANGE = re.compile(r"\d[\d.,]*\s?%\s+of\s+the\s+(?:net\s+|total\s+|overall\s+)?(?:change|drop|decline|fall|"
                             r"increase|rise|growth|movement)", re.IGNORECASE)
SHARE_PLACEHOLDER = re.compile(r"\{n\d+\}\s+of\s+the\s+(?:net\s+|total\s+|overall\s+)?(?:change|drop|decline|fall|"
                               r"increase|rise|growth|movement)", re.IGNORECASE)
JARGON = re.compile(r"(\{n\d+\}|\d)\s*pts\b", re.IGNORECASE)
DOUBLE_NEGATIVE = re.compile(r"\b(fell|dropped|declined|decreased|lost|down)\s+(by\s+)?-", re.IGNORECASE)
FILLER = ["it is worth noting", "it's worth noting", "it is important to note", "it's important to note",
          "notably", "interestingly", "in conclusion", "delve", "overall,", "as an ai", "tool call", "tool result"]


def style_problems(text: str) -> list[str]:
    """Problems with one piece of text, each as a sentence the writer can act on."""
    problems = []
    found = sorted({m.group(0) for m in FIRST_PERSON.finditer(text)
                    if not (m.group(0) == "us" and "U.S" in text) and m.group(0) != "US"})
    if found:
        problems.append(f"Uses the first person ({', '.join(repr(f) for f in found)}). Write in the third person, "
                        f"like a report, and put anything that could not be checked in a short data note.")
    for pattern in (SHARE_OF_CHANGE, SHARE_PLACEHOLDER):
        for m in pattern.finditer(text):
            problems.append(f"'{m.group(0)}' gives a part of the change as a % of the net change, which can pass "
                            f"100%. Say 'Of the revenue lost, 95% came from Pune' (share_of_losses_pct) or "
                            f"'Pune cut revenue by 9.9%' (contribution_pts, the effect on the total).")
    for m in JARGON.finditer(text):
        problems.append(f"'{m.group(0)}' is jargon. Write a segment's effect on the total as a plain %, e.g. "
                        f"'Pune cut revenue by 9.9%' (for a change in a rate, write 'percentage points' in full).")
    for m in DOUBLE_NEGATIVE.finditer(text):
        problems.append(f"'{m.group(0)}' is a double negative. Drop the minus sign after a word like 'fell'.")
    for word in wrong_case(text):
        problems.append(f"'{word}' is an abbreviation: write it in capitals ({word.upper()}).")
    lowered = text.lower()
    for phrase in FILLER:
        if phrase in lowered:
            problems.append(f"Filler phrase '{phrase.strip(',')}': cut it and state the point directly.")
    return problems


def finding_problems(result) -> list[tuple[int, str]]:
    """(finding number, problem) for every finding of an AnalysisResult, plus the answer (finding 0)."""
    out = [(0, p) for p in style_problems(result.answer)]
    for n, f in enumerate(result.findings, start=1):
        for part in (f.headline, f.detail, f.next_check):
            out += [(n, p) for p in style_problems(part)]
    for note in [*result.caveats, *result.not_established]:
        out += [(0, p) for p in style_problems(note)]
    return out
