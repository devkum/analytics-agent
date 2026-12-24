"""
core/provenance.py: check that every number Claude writes came from a tool. No AI here.

Claude writes the findings, but it is not allowed to invent numbers. Each
number must be listed with the id of the tool call that produced it ("t3").
This file checks three things:

  1. ERRORS: each listed number really appears in that tool call's result
     (allowing rounding, e.g. -6.27 written as -6.3).
  2. ERRORS: a number that is a calculation on results (193 - 107 = 86) names its
     inputs. Code finds each input in its tool result and does the arithmetic again.
  3. WARNINGS: every number written in a headline, a detail, the answer or a data
     note is among the listed numbers, so a figure can't slip into the prose untraced.

trace() also says, in words, where a number came from. "Show sources" prints it, so a
reviewer sees "107 - 193 = -86" and doesn't have to work it out.

Analogy: ticking every figure in a board pack back to the source spreadsheet.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from schemas.analysis import CALCULATED, AnalysisResult, NumberRef, ProvenanceIssue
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


def rounds_to(claimed: float, actual: float) -> bool:
    """
    Is `claimed` a fair rounding of `actual`? 34 for 34.24 is; 443 for 441 is not.
    Allowed gap: half a unit of the last digit written. A number that ends in zeros
    (1,500) could be exact or rounded, so there the gap is also capped at 0.5%.
    The sign is ignored, because "fell by 1,200" and a change of -1,200 are the same fact.
    """
    a, b = abs(claimed), abs(actual)
    exponent = Decimal(repr(a)).normalize().as_tuple().exponent if a else 0
    half_unit = 0.5 * 10.0 ** exponent
    allowed = half_unit if exponent <= 0 else max(0.5, min(half_unit, 0.005 * b))
    return abs(a - b) <= allowed + 1e-9 * max(1.0, b)


def close_enough(claimed: float, actual: float) -> bool:
    """
    Same number, allowing rounding. A whole number in the result (441 invoices) is a count, so only
    a true rounding of it passes. Anything else may be within 0.5% or 0.01, whichever is bigger.
    """
    if float(actual).is_integer():
        return rounds_to(claimed, actual)
    a, b = abs(claimed), abs(actual)
    return abs(a - b) <= max(0.01, 0.005 * b)


# A number in text: optional minus, digits with optional thousands commas (1,234 or 1,00,000; a
# comma that ends a clause is not part of the number) and decimals, then an optional K/M/B suffix.
NUMBER_IN_TEXT = re.compile(r"(?<![\w.])-?(?:\d{1,3}(?:,\d{2,3})*,\d{3}(?!\d)|\d+)(?:\.\d+)?\s?(?:[KMB]\b|mn\b|million\b|billion\b)?", re.IGNORECASE)
SCALE = {"k": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9}
PERIOD = re.compile(r"\d{4}-\d{2}(?:-\d{2})?")
# A day of a month is a date, not a measurement: "1 Nov 2026", "since 24 November", "November 24, 2026".
_DAY = r"(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?"
_MONTH = (r"(?:January|February|March|April|May|June|July|August|September|October|November|December"
          r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\b\.?")
CALENDAR_DAY = re.compile(
    rf"\b{_DAY}\s+{_MONTH}\s+\d{{4}}\b|\b{_MONTH}\s+{_DAY},?\s+\d{{4}}\b"
    rf"|\b(?:on|from|until|since|before|after)\s+(?:the\s+)?{_DAY}\s+{_MONTH}", re.IGNORECASE)


def text_numbers(text: str) -> list[tuple[str, float, float]]:
    """
    Numbers written in a sentence, as (as_written, value, rounding_allowance).
    Dates (1 Nov 2026), periods (2026-11) and years (2026) are skipped: they are not measurements.
    """
    text = CALENDAR_DAY.sub(" ", PERIOD.sub(" ", text))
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


# ---------------------------------------------------------------------------
# Where one listed number came from
# ---------------------------------------------------------------------------

@dataclass
class Trace:
    """The result of ticking one number back: how it was obtained, or why it could not be."""

    ok: bool
    how: str = ""       # "107 - 193 = -86", or "read from t5"
    problem: str = ""
    value: float | None = None   # the exact value code found or calculated


def show(value: float) -> str:
    """A number inside a calculation, exact enough to check by hand: 193, 4,718,932, 34.24."""
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def calculate(operation: str, values: list[float]) -> tuple[float | None, str]:
    """Do the arithmetic. Returns (result, the calculation as text); the result is None when it can't be done."""
    a, b = values[0], values[1]
    shown = [show(v) if v >= 0 else f"({show(v)})" for v in values]
    if operation == "sum":
        return sum(values), " + ".join(shown)
    if operation == "difference":
        return a - b, f"{shown[0]} - {shown[1]}"
    if operation == "percent_change":
        return (100 * (b - a) / abs(a) if a else None), f"({shown[1]} - {shown[0]}) / {show(abs(a))} x 100"
    if operation == "share":
        return (100 * a / b if b else None), f"{shown[0]} / {shown[1]} x 100"
    return (a / b if b else None), f"{shown[0]} / {shown[1]}"


# How the tools work out the columns people question most: column -> (calculation, its inputs).
# An input is looked up in the same row first, then in the result's summary.
TOOL_FORMULAS = {
    "change": ("difference", "value_b", "value_a"),
    "pct_change": ("percent_change", "value_a", "value_b"),
    "total_change": ("difference", "total_b", "total_a"),
    "total_pct_change": ("percent_change", "total_a", "total_b"),
    "share_of_losses_pct": ("share", "change", "gross_loss"),
    "share_of_gains_pct": ("share", "change", "gross_gain"),
    "contribution_pts": ("share", "change", "total_a"),
    "gains_offset_losses_pct": ("share", "gross_gain", "gross_loss"),
    "losses_offset_gains_pct": ("share", "gross_loss", "gross_gain"),
}


def is_plain_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def places(claimed: float, result: ToolResult) -> list[tuple[str, float, dict]]:
    """Every place in a result that holds this number, as (column, value, the row it is in), closest first."""
    found = [(k, float(v), record) for record in [*result.rows, result.summary] for k, v in record.items()
             if is_plain_number(v) and close_enough(claimed, v)]
    return sorted(found, key=lambda f: abs(abs(claimed) - abs(f[1])))


def best_place(ref: NumberRef, result: ToolResult) -> tuple[str, float, dict] | None:
    """The place that fits the number's label best: '86, Self-serve change' -> the Self-serve row's change."""
    found = places(ref.value, result)
    if not found:
        return None
    label = ref.label.lower()
    closest = abs(abs(ref.value) - abs(found[0][1]))

    def fit(place) -> int:
        column, _, record = place
        names = [str(v).lower() for v in record.values() if isinstance(v, str)] if record is not result.summary else []
        return sum(n in label for n in names if n) + (column in TOOL_FORMULAS)

    return max((f for f in found if abs(abs(ref.value) - abs(f[1])) <= closest + 1e-9), key=fit)


def tool_calculation(column: str, value: float, record: dict, result: ToolResult) -> str:
    """The arithmetic behind a tool's own column, e.g. '107 - 193 = -86'. '' if the column isn't a calculation."""
    if column not in TOOL_FORMULAS:
        return ""
    operation, *names = TOOL_FORMULAS[column]
    inputs = [record.get(n, result.summary.get(n)) for n in names]
    if not all(is_plain_number(v) for v in inputs):
        return ""
    values = [float(v) for v in inputs]
    if column.startswith("share_of_"):
        values = [abs(v) for v in values]   # a share of the losses reads 86 / 181, without minus signs
    answer, text = calculate(operation, values)
    if answer is None or abs(abs(answer) - abs(value)) > 0.01:
        return ""   # not how this tool got it: say nothing rather than something wrong
    return f"{text} = {show(round(answer, 2))}"


def trace(ref: NumberRef, results: dict[str, ToolResult], calculated: list[float] | None = None) -> Trace:
    """
    Tick one listed number back to its source. `calculated` holds the exact values of the
    calculated numbers listed before it, which a later calculation may use as inputs.
    """
    if ref.calculation is None:
        source = results.get(ref.evidence)
        if source is None:
            return Trace(False, problem=f"There is no tool call '{ref.evidence}'. Known: {', '.join(results) or 'none'}.")
        if source.error:
            return Trace(False, problem=f"Tool call {ref.evidence} failed, so it has no numbers.")
        place = best_place(ref, source)
        if place is None:
            # Numbers can also sit deeper in a result (a list inside the summary).
            deep = next((v for v in result_numbers(source) if close_enough(ref.value, v)), None)
            if deep is None:
                return Trace(False, problem=f"{ref.value} ('{ref.label}') does not appear in the result of {ref.evidence}.")
            return Trace(True, how=f"read from {ref.evidence}", value=deep)
        column, value, record = place
        return Trace(True, how=tool_calculation(column, value, record, source) or f"read from {ref.evidence}", value=value)

    calc = ref.calculation
    if calc.operation != "sum" and len(calc.inputs) != 2:
        return Trace(False, problem=f"{ref.value} ('{ref.label}'): a {calc.operation} needs exactly two inputs.")
    values = []
    for i in calc.inputs:
        if i.evidence == CALCULATED:
            pool, where = calculated or [], "the calculated numbers listed before it"
        else:
            source = results.get(i.evidence)
            if source is None or source.error:
                return Trace(False, problem=f"{ref.value} ('{ref.label}') is calculated from {show(i.value)}, but "
                                            f"there is no usable tool call '{i.evidence}'.")
            pool, where = result_numbers(source), f"the result of {i.evidence}"
        matches = [v for v in pool if close_enough(i.value, v)]
        if not matches:
            return Trace(False, problem=f"{ref.value} ('{ref.label}') is calculated from {show(i.value)}, which does "
                                        f"not appear in {where}.")
        nearest = min(matches, key=lambda v: abs(abs(v) - abs(i.value)))
        values.append(abs(nearest) if i.value >= 0 else -abs(nearest))
    answer, text = calculate(calc.operation, values)
    if answer is None:
        return Trace(False, problem=f"{ref.value} ('{ref.label}') divides by zero.")
    if not rounds_to(ref.value, answer):
        return Trace(False, problem=f"{ref.value} ('{ref.label}') is wrong: {text} = {show(round(answer, 2))}.")
    return Trace(True, how=f"{text} = {show(round(answer, 2))}", value=answer)


def trace_all(numbers: list[NumberRef], results: dict[str, ToolResult]) -> list[Trace]:
    """Trace a list of numbers in order, so a calculation can use the calculated numbers before it."""
    traces, calculated = [], []
    for ref in numbers:
        t = trace(ref, results, calculated)
        traces.append(t)
        if t.ok and ref.calculation is not None:
            calculated.append(t.value)
    return traces


# ---------------------------------------------------------------------------
# Checking a whole set of findings
# ---------------------------------------------------------------------------

def listed_issues(finding: int, numbers: list[NumberRef], results: dict[str, ToolResult]) -> list[ProvenanceIssue]:
    """An error for each listed number that does not trace."""
    return [ProvenanceIssue(finding=finding, value=ref.value, evidence=ref.evidence, problem=t.problem)
            for ref, t in zip(numbers, trace_all(numbers, results)) if not t.ok]


def hint_for(value: float, allowance: float, listed: list[float], results: dict[str, ToolResult]) -> str:
    """
    Where an unlisted number might come from, to help Claude list it properly. Only a hint:
    a match can be a coincidence, so it never makes a number count as traced.
    """
    near = lambda v: abs(abs(v) - abs(value)) <= max(allowance, 0.01)
    for call_id, r in results.items():
        if not r.error and any(near(v) for v in result_numbers(r)):
            return f" It may be in the result of {call_id}."
    for operation in ("difference", "sum", "share"):
        for i, a in enumerate(listed):
            for j, b in enumerate(listed):
                if i == j:
                    continue
                answer, text = calculate(operation, [a, b])
                if answer is not None and near(answer):
                    return f" It may be the {operation} {text}."
    return ""


def text_issues(finding: int, text: str, listed: list[float], results: dict[str, ToolResult],
                where: str = "the finding", allowed: list[float] = ()) -> list[ProvenanceIssue]:
    """A warning for each number written in `text` that is neither listed nor in `allowed`."""
    issues, seen = [], set()
    for written, value, allowance in text_numbers(text):
        if written in seen or any(abs(abs(value) - abs(v)) <= allowance or close_enough(value, v)
                                  for v in [*listed, *allowed]):
            continue
        seen.add(written)
        place = "its numbers" if finding else "other_numbers"
        issues.append(ProvenanceIssue(
            finding=finding, value=written, evidence="", severity="warning",
            problem=f"'{written}' is written in {where} but not listed in {place}."
                    + hint_for(value, allowance, listed, results)))
    return issues


def check_findings(result: AnalysisResult, tool_results: dict[str, ToolResult]) -> list[ProvenanceIssue]:
    """All provenance problems in a set of findings. An empty list means every number traced."""
    issues: list[ProvenanceIssue] = []
    for n, finding in enumerate(result.findings, start=1):
        issues += listed_issues(n, finding.numbers, tool_results)
        issues += text_issues(n, f"{finding.headline} {finding.detail} {finding.next_check}",
                              [ref.value for ref in finding.numbers], tool_results)

    # The answer and the data notes may use any number a finding lists, or their own list.
    issues += listed_issues(0, result.other_numbers, tool_results)
    everywhere = [ref.value for f in result.findings for ref in f.numbers] + [r.value for r in result.other_numbers]
    issues += text_issues(0, result.answer, everywhere, tool_results, "the answer")
    for note in [*result.caveats, *result.not_established]:
        issues += text_issues(0, note, everywhere, tool_results, "a data note")
    return issues
