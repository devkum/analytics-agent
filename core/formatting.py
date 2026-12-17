"""
core/formatting.py: how numbers are written for people. No AI here.

The KPI cards, the charts and the report all show numbers the same way, so
they are formatted in one place:

    format_value(97412345.5, "currency")  -> "97.4M"
    format_value(-6.27, "percent")        -> "-6.3%"   (one decimal, Day 5)
    format_value(1234, "count")           -> "1,234"

Formatting only rounds for display. The exact number is kept in the tool
result and the log; the report shows which tool call each number came from.
"""


def compact(value: float) -> str:
    """Big numbers as 3 significant digits with K / M / B, small ones with thousands commas."""
    sign = "-" if value < 0 else ""
    v = abs(value)
    for size, letter in ((1e9, "B"), (1e6, "M"), (1e4, "K")):
        if v >= size:
            scaled = v / (size if letter != "K" else 1e3)
            text = f"{scaled:.3g}" if scaled < 1000 else f"{scaled:,.0f}"
            return f"{sign}{text}{letter}"
    text = f"{v:,.2f}".rstrip("0").rstrip(".")
    return f"{sign}{text}"


def format_value(value, unit: str = "") -> str:
    """A number as a person would write it. Text and missing values pass through unchanged."""
    if value is None:
        return "n/a"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if unit in ("percent", "%", "pct"):
        return f"{value:,.1f}%"
    return compact(float(value))


def format_change(value, unit: str = "") -> str:
    """A change with its sign, e.g. +1.2M, -568 or -6.7%. Zero shows as 0."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return format_value(value, unit)
    text = format_value(value, unit)
    return text if value <= 0 else "+" + text


def unit_from_label(label: str) -> str:
    """Guess the unit of a finding's number from its label: '... change %' -> percent, otherwise a plain number."""
    lowered = label.lower()
    return "percent" if "%" in lowered or "percent" in lowered or "pct" in lowered or "share" in lowered else ""
