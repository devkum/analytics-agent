"""
reports/style.py: the shared look of the HTML report, the combined report and the dashboard. No AI here.

The same design as the PowerPoint deck (styled after the reviewer's case-study deck): warm paper
background, deep navy, one orange, Space Grotesk headings and Inter text. The two fonts are embedded
in each file (about 115 KB), so the pages look right offline, by email, or printed to PDF.
Both fonts are free under the SIL Open Font License (reports/fonts/OFL.txt).
"""

import base64
from functools import lru_cache
from pathlib import Path

FONTS = Path(__file__).parent / "fonts"
FACES = [("Inter", 400, "inter-400"), ("Inter", 600, "inter-600"), ("Inter", 700, "inter-700"),
         ("Space Grotesk", 700, "spacegrotesk-700")]

# The palette, shared with reports/slides.py and dashboard/charts.py
PAPER, NAVY, DARK, ORANGE, ORANGE_TEXT = "#F6F5F0", "#14213D", "#0E1A2B", "#F08A24", "#A8500A"
BODY, MUTED, BORDER, BAND, QUIET = "#3A4558", "#6A7179", "#E2E0D8", "#EFEDE6", "#B6BABD"


@lru_cache(maxsize=1)
def font_css() -> str:
    """@font-face rules with the fonts inside (base64), so no internet is needed to show them."""
    rules = []
    for family, weight, name in FACES:
        path = FONTS / f"{name}.woff2"
        if path.exists():
            data = base64.b64encode(path.read_bytes()).decode()
            rules.append(f"@font-face{{font-family:'{family}';font-weight:{weight};font-style:normal;"
                         f"font-display:swap;src:url(data:font/woff2;base64,{data}) format('woff2');}}")
    return "\n".join(rules)


BASE_CSS = f"""
:root {{ --paper:{PAPER}; --navy:{NAVY}; --dark:{DARK}; --orange:{ORANGE}; --orange-text:{ORANGE_TEXT};
        --body:{BODY}; --muted:{MUTED}; --border:{BORDER}; --band:{BAND}; --quiet:{QUIET}; }}
body {{ background: var(--paper); color: var(--body); font-family: Inter, "Segoe UI", Helvetica, Arial, sans-serif; }}
h1, h2, h3, .head {{ font-family: "Space Grotesk", Inter, sans-serif; color: var(--navy); }}
.eyebrow {{ font-size: 11px; letter-spacing: .16em; text-transform: uppercase; color: var(--orange-text); font-weight: 700; }}
.card {{ background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 18px 22px; }}
.card-dark {{ background: var(--dark); color: #fff; border-radius: 10px; padding: 18px 22px; }}
"""
