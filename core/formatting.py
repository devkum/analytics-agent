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

from datetime import date, timedelta


def compact(value: float) -> str:
    """Big numbers as 3 significant digits with K / M / B, small ones with thousands commas."""
    sign = "-" if value < 0 else ""
    v = abs(value)
    for size, letter in ((1e9, "B"), (1e6, "M"), (1e4, "K")):
        if v >= size:
            scaled = v / (size if letter != "K" else 1e3)
            text = f"{scaled:.3g}" if scaled < 1000 else f"{scaled:,.0f}"
            return f"{sign}{text}{letter}"
    text = f"{v:,.0f}" if v >= 1000 else f"{v:,.2f}".rstrip("0").rstrip(".")   # 4,768, not 4,767.5
    return f"{sign}{text}"


def format_value(value, unit: str = "") -> str:
    """A number as a person would write it. Text and missing values pass through unchanged."""
    if value is None:
        return "n/a"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if unit in ("percent", "%", "pct"):
        return f"{value:,.1f}%"
    if unit == "share":   # a share of the losses or gains: whole percents, like the tables (95%)
        return "under 1%" if 0 < value < 1 else f"{value:,.0f}%"
    if unit in ("pts", "points"):   # Day 6: an effect on the total, in % of the starting total
        return f"{value:.1f}%"
    return compact(float(value))


def format_change(value, unit: str = "") -> str:
    """A change with its sign, e.g. +1.2M, -568 or -6.7%. Zero shows as 0."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return format_value(value, unit)
    text = format_value(value, unit)
    if text.lstrip("-").strip("0.,%") in ("", "K", "M", "B"):   # rounds to zero: no sign, e.g. 0.0% not +0.0%
        return text.lstrip("-")
    return text if value <= 0 else "+" + text


def unit_from_label(label: str) -> str:
    """Guess the unit of a finding's number from its label: '... change %' -> percent, otherwise a plain number."""
    lowered = label.lower()
    if "pts" in lowered or "point" in lowered:   # Day 6: before %, since "percentage points" contains "percent"
        return "pts"
    if "share" in lowered:
        return "share"
    return "percent" if "%" in lowered or "percent" in lowered or "pct" in lowered else ""


# ---------------------------------------------------------------------------
# Day 6: periods and contributions written for people
# ---------------------------------------------------------------------------

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def format_period(text, grain: str = "") -> str:
    """
    '2026-10' -> 'Oct 2026';  '2026-10-01' -> 'Oct 2026' for a monthly grain,
    'Mon 26 Oct 2026' for a daily one, and for a weekly one the dates the week covers:
    '5–11 Oct 2026', '26 Oct – 1 Nov 2026', '28 Dec 2026 – 3 Jan 2027'.
    Anything else (a date range, a city) comes back unchanged.
    """
    s = str(text).strip()
    if ".." in s:   # a date range: '2026-10-01..2026-10-15' -> '1 Oct 2026 to 15 Oct 2026'
        a, b = s.split("..", 1)
        return f"{format_period(a, 'date')} to {format_period(b, 'date')}"
    parts = s[:10].split("-")
    try:
        if len(s) == 7 and len(parts) == 2:
            return f"{MONTHS[int(parts[1]) - 1]} {int(parts[0])}"
        if len(s) >= 10 and len(parts) == 3 and s[4] == "-" and s[7] == "-":
            year, month, day = (int(x) for x in parts)
            if grain == "month" or (not grain and day == 1):
                return f"{MONTHS[month - 1]} {year}"
            start = date(year, month, day)
            if grain == "week":
                return week_range(start)
            if grain == "day":
                return f"{start:%a} {day} {MONTHS[month - 1]} {year}"
            return f"{day} {MONTHS[month - 1]} {year}"
    except (ValueError, IndexError):
        pass
    return s


def week_range(start: date) -> str:
    """The seven days a week covers, written the way people say them: '5–11 Oct 2026'."""
    end = start + timedelta(days=6)
    if start.year != end.year:
        return f"{start.day} {MONTHS[start.month - 1]} {start.year} – {end.day} {MONTHS[end.month - 1]} {end.year}"
    if start.month != end.month:
        return f"{start.day} {MONTHS[start.month - 1]} – {end.day} {MONTHS[end.month - 1]} {end.year}"
    return f"{start.day}–{end.day} {MONTHS[start.month - 1]} {start.year}"


def format_pts(value) -> str:
    """
    An effect on the total, in % of the starting total, with its sign: -10.0 -> '-10.0%'.
    (Inside the code this is "contribution_pts", percentage points; people read it as
    "Pune's effect on total revenue: -9.9%", which is the same number without the jargon.)
    """
    return format_change(value, "pts")


def tidy_numbers(text: str) -> str:
    """
    Numbers in Claude's own sentences, written the way the rest of the report writes them:
    '3389' -> '3,389', '11575' -> '11,575', '95.36%' -> '95.4%'. Years (2026), dates (2026-10-05),
    codes (DP03) and numbers that already have commas are left alone.
    """
    import re

    def commas(m):
        digits = m.group(0)
        if len(digits) == 4 and 1900 <= int(digits) <= 2100:
            return digits   # a year
        return f"{int(digits):,}"

    text = re.sub(r"(?<![\w.,\-/:])\d{4,}(?![\w,\-/:]|\.\d)", commas, text or "")
    return re.sub(r"(?<![\w.])(\d+\.\d{2,})(?=\s?%)", lambda m: f"{float(m.group(1)):.1f}", text)
