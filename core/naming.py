"""
core/naming.py: turning column and metric names into words people read. No AI here.

  label("mrr")              -> "MRR"
  label("avg_order_value")  -> "Avg order value"
  label("partner_id")       -> "Partner ID"
  words("net_mrr")          -> "net MRR"      (for the middle of a sentence)

Abbreviations stay in capitals wherever a name appears: tables, chart titles,
KPI cards, the report and the deck. Two sources say what counts as one:

  1. A built-in list of common business abbreviations (MRR, AOV, GMV, CAC ...).
  2. The approved semantic layer: if a description writes a word of the name in
     capitals ("Monthly recurring revenue (MRR)"), that word is an abbreviation
     for this dataset too. learn(context) reads them. This keeps the tool
     domain-agnostic: a hospital dataset's "ALOS" is picked up the same way.

Analogy: a house style sheet that says "always write MRR, never Mrr".
"""

import re

COMMON = {
    # money and growth
    "MRR", "ARR", "ACV", "TCV", "ARPU", "ARPA", "AOV", "GMV", "CAC", "LTV", "CLV", "ROI", "ROAS", "EBITDA",
    "COGS", "P&L", "YOY", "MOM", "QOQ", "YTD", "MTD", "KPI", "OKR", "NRR", "GRR",
    # product and marketing
    "DAU", "WAU", "MAU", "NPS", "CSAT", "CTR", "CPC", "CPM", "CPA", "SEO", "SEM", "UTM", "SKU", "SLA", "API",
    "UI", "UX", "B2B", "B2C", "SAAS", "SMB",
    # places and ids
    "EMEA", "APAC", "LATAM", "NA", "UK", "UAE", "EU", "ID", "URL", "GST", "VAT", "USD", "EUR", "INR", "GBP",
}
SPECIAL = {"SAAS": "SaaS", "YOY": "YoY", "MOM": "MoM", "QOQ": "QoQ"}
_learned: set[str] = set()


def learn(context) -> None:
    """Pick up the abbreviations the approved semantic layer writes in capitals."""
    if context is None:
        return
    texts = [getattr(context, "domain_summary", "") or ""]
    for group in ("tables", "columns", "metrics", "dimensions"):
        for item in getattr(context, group, []) or []:
            texts.append(getattr(item, "description", "") or "")
    names = set()
    for m in getattr(context, "metrics", []) or []:
        names.update(m.name.lower().split("_"))
    for c in getattr(context, "columns", []) or []:
        names.update(c.column.lower().split("_"))
    for text in texts:
        for word in re.findall(r"\b[A-Z][A-Z0-9&]{1,6}\b", text):
            if word.lower() in names:
                _learned.add(word)


def is_abbreviation(word: str) -> bool:
    return word.upper() in COMMON or word.upper() in _learned


def _word(word: str, first: bool) -> str:
    if is_abbreviation(word):
        return SPECIAL.get(word.upper(), word.upper())
    if word[:1].isupper() and word[1:] and not word[1:].islower():
        return word   # mixed case written by a person (iPhone, McKinsey): leave it
    return word.capitalize() if first else word.lower()


def label(name) -> str:
    """A name as a heading or table label: first word capitalised, abbreviations in capitals."""
    parts = str(name).replace("_", " ").split()
    return " ".join(_word(p, i == 0) for i, p in enumerate(parts))


def words(name) -> str:
    """A name inside a sentence: lower case, abbreviations still in capitals ('net MRR', 'avg order value')."""
    parts = str(name).replace("_", " ").split()
    return " ".join(_word(p, False) for p in parts)


def wrong_case(text: str) -> list[str]:
    """Abbreviations written in the wrong case in a piece of text ('Mrr', 'mrr'); English words are skipped."""
    skip = {"NA", "ID", "UI", "EU", "UK", "MOM"}   # also everyday words, or too short to judge in prose
    found = []
    for word in re.findall(r"\b[A-Za-z][A-Za-z0-9]{2,6}\b", text):
        up = word.upper()
        if up in skip or not is_abbreviation(word):
            continue
        right = SPECIAL.get(up, up)
        if word != right and word not in found:
            found.append(word)
    return found


def value_text(value) -> str:
    """A text value as people read it: 'cancelled' -> 'Cancelled'. Codes (DP03), mixed case and '(blank)' stay."""
    text = "" if value is None else str(value)
    if text and text[0].isalpha() and text == text.lower() and not text.startswith("("):
        return text[0].upper() + text[1:]
    return text
