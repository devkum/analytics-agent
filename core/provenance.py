"""
core/provenance.py: check that every number in the findings came from a tool. No AI here.

Claude writes the findings, but it is not allowed to invent numbers. Each
number in a finding must be listed with the id of the tool call that produced
it ("t3"). This file checks two things:

  1. ERRORS: each listed number really appears in that tool call's result
     (allowing small rounding, e.g. -6.27 written as -6.3).
  2. WARNINGS: numbers written in the headline or detail text are among the
     listed numbers, so a figure can't slip into the prose untraced.

Analogy: ticking every figure in a board pack back to the source spreadsheet.
"""

import re
from typing import Any

from schemas.analysis import AnalysisResult, ProvenanceIssue
from tools.base import ToolResult


def numbers_in(value: Any) -> list[float]:
    """Every number inside a value: nested dicts and lists are searched too."""
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, dict):
        return [n for v in value.values() for n in numbers_in(v)]
    if isinstance(value, (list, tuple)):
        return [n for v in value for n in numbers_in(v)]
    return []


def result_numbers(result: ToolResult) -> list[float]:
    return numbers_in(result.summary) + numbers_in(result.rows)


def close_enough(claimed: float, actual: float) -> bool:
    """
    Same number, allowing rounding: within 0.5% or 0.01, whichever is bigger.
    The sign is ignored, because "fell by 1,200" and a change of -1,200 are the same fact.
    """
    a, b = abs(claimed), abs(actual)
    return abs(a - b) <= max(0.01, 0.005 * b)


# A number in text: optional minus, digits with optional thousands commas and
# decimals, then an optional K/M/B (thousand, million, billion) suffix.
NUMBER_IN_TEXT = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?\s?(?:[KMB]\b|mn\b|million\b|billion\b)?", re.IGNORECASE)
SCALE = {"k": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9}
PERIOD = re.compile(r"\d{4}-\d{2}(?:-\d{2})?")


def text_numbers(text: str) -> list[tuple[str, float, float]]:
    """
    Numbers written in a sentence, as (as_written, value, rounding_allowance).
    Dates and periods (2026-11) and years (2026) are skipped: they are not measurements.
    """
    text = PERIOD.sub(" ", text)
    found = []
    for match in NUMBER_IN_TEXT.finditer(text):
        written = match.group(0).strip()
        parts = written.replace(",", "").split()
        number_part = re.match(r"-?[\d.]+", parts[0]).group(0)
        suffix = (parts[0][len(number_part):] or (parts[1] if len(parts) > 1 else "")).lower()
        try:
            value = float(number_part)
        except ValueError:
            continue
        if not suffix and value.is_integer() and 1900 <= value <= 2100:
            continue  # a year
        decimals = len(number_part.split(".")[1]) if "." in number_part else 0
        scale = SCALE.get(suffix, 1)
        # "97.4M" could be anything from 97.35M to 97.45M: half a unit of the last digit shown.
        allowance = 0.5 * 10 ** -decimals * scale
        found.append((written, value * scale, allowance))
    return found


def check_findings(result: AnalysisResult, tool_results: dict[str, ToolResult]) -> list[ProvenanceIssue]:
    """All provenance problems in a set of findings. An empty list means every number traced."""
    issues: list[ProvenanceIssue] = []
    for n, finding in enumerate(result.findings, start=1):
        listed: list[float] = []
        for ref in finding.numbers:
            listed.append(ref.value)
            source = tool_results.get(ref.evidence)
            if source is None:
                issues.append(ProvenanceIssue(finding=n, value=ref.value, evidence=ref.evidence,
                                              problem=f"There is no tool call '{ref.evidence}'. Known: {', '.join(tool_results) or 'none'}."))
            elif source.error:
                issues.append(ProvenanceIssue(finding=n, value=ref.value, evidence=ref.evidence,
                                              problem=f"Tool call {ref.evidence} failed, so it has no numbers."))
            elif not any(close_enough(ref.value, v) for v in result_numbers(source)):
                issues.append(ProvenanceIssue(finding=n, value=ref.value, evidence=ref.evidence,
                                              problem=f"{ref.value} ('{ref.label}') does not appear in the result of {ref.evidence}."))

        for written, value, allowance in text_numbers(f"{finding.headline} {finding.detail}"):
            if not any(abs(abs(value) - abs(v)) <= max(allowance, 0.005 * abs(v), 0.01) for v in listed):
                issues.append(ProvenanceIssue(finding=n, value=written, evidence="",
                                              problem=f"'{written}' is written in the finding but not listed in its numbers.",
                                              severity="warning"))
    return issues
