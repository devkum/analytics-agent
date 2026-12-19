"""
reports/slides.py: Export to PowerPoint, as a clean business deck. No AI here.

Turning an analysis into a deck is the last step every analyst does by hand.
This file does it from the same approved pieces as the HTML report. Day 6
rebuilt it to follow how consulting and finance teams lay out a deck:

  1  title           the approved report title (the main conclusion) on navy
  2  executive summary  the title again as the message, the three key takeaways,
                     the KPI cards, and the summary paragraph
  3+ one slide per kept finding, ONE message each:
                     the finding's headline as an "action title" (a full sentence
                     saying what the slide proves), the code-written takeaway line
                     under it, the chart on the left, "what it means" on the right
  .  next steps      the recommendations, and the open checks that would settle
                     what is not yet proven
  .  appendix        the supporting tables, then data notes and how the numbers
                     were produced

Design rules (styled after Devansh's case-study deck: warm paper background, deep navy, one orange):
  - a muted palette: navy for totals and titles, slate grey for context, and one
    highlight colour (ACCENT) for the thing that matters, e.g. the biggest driver
  - bridges (waterfalls) for "how did we get from A to B", sorted bars for
    rankings, lines for trends; never pies
  - charts sized to their content: two bars make a narrow chart with slim bars
  - the same fonts, sizes and positions on every slide; the source and the
    confidence in small text at the bottom; a page number

The charts are real PowerPoint charts, not pictures: drawn from the same tool
result rows as the app's charts, so you can restyle them, and right-click >
Edit Data shows the exact numbers behind them. Every number on the slides is
written by the same formatter as the report.

Library: python-pptx, which writes .pptx files from Python. Analogy: recording
a macro that builds the deck, except the macro is code we can test.
"""

import copy
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_LABEL_POSITION, \
    XL_TICK_MARK
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

from agents.report_agent import ReportNumber, fill
from core.formatting import format_change, format_period, format_value, tidy_numbers
from core.naming import learn, words
from dashboard.charts import bridge, bridge_range, chart_rows, is_change, is_number, series_name, unit_for
from dashboard.tables import SummaryTable, finding_tables, formatted_rows, humanize
from schemas.report import ChartSpec, ReportDraft


def rgb(hex_colour: str) -> RGBColor:
    return RGBColor.from_string(hex_colour.lstrip("#").upper())


# Palette taken from Devansh's case-study deck: warm paper background, deep navy ink and panels, one orange.
NAVY = rgb("14213D")      # titles, totals, the main series
DARK = rgb("0E1A2B")      # dark slides and dark call-out cards
ACCENT = rgb("F08A24")    # the one highlight colour for fills: the biggest driver, key numbers on dark
ACCENT_TEXT = rgb("A8500A")  # the same orange, darker, for small text on light backgrounds (readable)
SLATE, LIGHT = rgb("9AA1AC"), rgb("C9CDD3")   # context bars
TEXT, MUTED = rgb("3A4558"), rgb("6A7179")
LINE, PANEL, WHITE, PAPER = rgb("E2E0D8"), rgb("FFFFFF"), rgb("FFFFFF"), rgb("F6F5F0")
HEADER_BAND = rgb("EFEDE6")
ICE = rgb("B6BABD")       # quiet text on dark
# Fonts (Devansh's pick): Space Grotesk for titles and big numbers, Inter for everything else. Both are free
# Google Fonts; they are also written into the deck's theme, so text you add in PowerPoint uses them too.
HEAD_FONT, FONT = "Space Grotesk", "Inter"
# One type scale for the whole deck, so the same kind of text is the same size on every slide.
SIZE_TITLE, SIZE_DIVIDER, SIZE_LEAD, SIZE_BODY, SIZE_SMALL, SIZE_CAPTION = 28, 40, 16, 14, 12, 10
SIZE_KPI, SIZE_LABEL = 26, 11
CONFIDENCE = {"established": "Established", "likely": "Likely", "not_established": "Not established"}

WIDTH, HEIGHT = Inches(13.333), Inches(7.5)   # 16:9, PowerPoint's default widescreen size
MARGIN = Inches(0.6)
TITLE_TOP, TITLE_H = Inches(0.35), Inches(1.35)  # bottom-anchored (ends at 1.7"), so a long title grows upwards
BODY_TOP = Inches(2.15)
FOOTER_TOP = HEIGHT - Inches(0.5)
CONTINUED_ROOM = FOOTER_TOP - Inches(0.6) - Inches(1.9)   # table room on a continuation slide
CONTENT_W = WIDTH - 2 * MARGIN
LEFT_W = Inches(7.6)                           # the chart column on a finding slide
RIGHT_X = MARGIN + LEFT_W + Inches(0.4)
RIGHT_W = WIDTH - MARGIN - RIGHT_X


# ---------------------------------------------------------------------------
# Small drawing helpers
# ---------------------------------------------------------------------------

def E(value) -> Emu:
    """Positions and sizes as whole EMUs (PowerPoint's unit). Fractions make PowerPoint misplace shapes."""
    return Emu(int(value))


def text_height(text: str, size: int, width, line_spacing: float = 1.4, char_w: float = 0.56) -> Emu:
    """
    A good estimate of how tall a wrapped text box will be, so the next block can start below it instead of
    on top of it. Lines are about 1.4 x the size (Inter's line height x our 1.15 spacing). Inter's average
    letter is about 0.53 of the font size wide; 0.56 leaves a safety margin.
    """
    per_line = max(1, int(width / 12700 / (size * char_w)))   # 12,700 EMU per point
    lines = 0
    for paragraph in (text or "").split("\n"):
        words_, line, count = paragraph.split(), 0, 1
        for w in words_:
            if line and line + 1 + len(w) > per_line:
                count, line = count + 1, len(w)
            else:
                line += len(w) + (1 if line else 0)
        lines += count
    return E(lines * size * line_spacing * 12700)


def fit_size(text: str, width, height, sizes=(SIZE_BODY, 13, SIZE_SMALL)) -> int:
    """The largest size from the scale whose wrapped text fits the box."""
    return next((z for z in sizes if text_height(text, z, width) <= height), sizes[-1])


def set_bullet(paragraph, char: str = "•") -> None:
    """A real PowerPoint bullet (not a typed '•'), with a hanging indent."""
    p_pr = paragraph._p.get_or_add_pPr()
    p_pr.set("marL", str(Inches(0.25)))
    p_pr.set("indent", str(-Inches(0.25)))
    for tag in ("a:buNone", "a:buChar", "a:buAutoNum"):
        for old in p_pr.findall(qn(tag)):
            p_pr.remove(old)
    bu = etree.SubElement(p_pr, qn("a:buChar"))
    bu.set("char", char)


def add_text(slide, text: str, left, top, width, height, size: int = 14, bold: bool = False,
             color: RGBColor = TEXT, align=PP_ALIGN.LEFT, bullets: list[str] | None = None,
             anchor=MSO_ANCHOR.TOP, space_after: int = 6, margin: bool = False, head: bool = False):
    """A text box. With bullets, each item is its own bulleted paragraph. head=True uses the title font."""
    box = slide.shapes.add_textbox(E(left), E(top), E(width), E(height))
    frame = box.text_frame
    frame.word_wrap = True
    frame.vertical_anchor = anchor
    if not margin:
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    lines = bullets if bullets is not None else [text]
    for i, line in enumerate(lines):
        p = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        p.alignment = align
        p.space_after = Pt(space_after)
        if bullets is not None:
            set_bullet(p)
        run = p.add_run()
        run.text = line
        run.font.size, run.font.bold, run.font.name = Pt(size), bold, HEAD_FONT if head else FONT
        run.font.color.rgb = color
        p.line_spacing = 1.1 if head else 1.15
    return box


def fill_colour(shape_format, colour: RGBColor | None) -> None:
    if colour is None:
        shape_format.fill.background()   # invisible
    else:
        shape_format.fill.solid()
        shape_format.fill.fore_color.rgb = colour


def flat(shape):
    """Drop the theme's built-in shape style (it adds a drop shadow); our fills and lines are set explicitly."""
    style = shape._element.find(qn("p:style"))
    if style is not None:
        shape._element.remove(style)
    return shape


def panel(slide, left, top, width, height, colour: RGBColor = PANEL):
    """A card: white with a thin warm border on the paper background, or a solid dark card (no edge stripes)."""
    box = flat(slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, E(left), E(top), E(width), E(height)))
    box.adjustments[0] = min(0.5, Inches(0.08) / max(1, min(int(width), int(height))))
    fill_colour(box, colour)
    if colour == PANEL:
        box.line.color.rgb, box.line.width = LINE, Pt(0.75)
    else:
        box.line.fill.background()
    box.shadow.inherit = False
    return box


def chip_width(text: str) -> Emu:
    return E(Inches(0.3 + 0.09 * len(text)))


def chip(slide, text: str, left, top, colour: RGBColor = NAVY):
    """A small rounded label, e.g. the confidence of a finding."""
    width = chip_width(text)
    box = flat(slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, E(left), E(top), width, Inches(0.3)))
    fill_colour(box, None)
    box.line.color.rgb, box.line.width = colour, Pt(1)
    box.shadow.inherit = False
    frame = box.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    p = frame.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = text
    run.font.size, run.font.bold, run.font.name, run.font.color.rgb = Pt(SIZE_CAPTION), True, FONT, colour
    return box


def number_badge(slide, n: int, left, top, size=Inches(0.42)):
    """A navy circle with a white number, for numbered takeaways and next steps."""
    dot = flat(slide.shapes.add_shape(MSO_SHAPE.OVAL, E(left), E(top), size, size))
    fill_colour(dot, NAVY)
    dot.line.fill.background()
    dot.shadow.inherit = False
    frame = dot.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = frame.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = str(n)
    run.font.size, run.font.bold, run.font.name, run.font.color.rgb = Pt(SIZE_BODY), True, HEAD_FONT, WHITE


def eyebrow_text(slide, text: str, left, top, colour: RGBColor = ACCENT_TEXT):
    """The small spaced-out capitals above a title ("EXECUTIVE SUMMARY", "FINDING 2 · LIKELY")."""
    box = add_text(slide, text.upper(), left, top, CONTENT_W, Inches(0.3), size=SIZE_CAPTION, bold=True,
                   color=colour, space_after=0)
    for run in box.text_frame.paragraphs[0].runs:
        run.font._element.set("spc", "150")   # letter spacing, in 1/100 pt
    return box


def pill(slide, text: str, left, top, line: RGBColor = ICE, colour: RGBColor = ICE, fill: RGBColor | None = None):
    """A rounded tag, like the 'Analysis period' tags on a cover slide. Returns its width."""
    width = E(Inches(0.35 + 0.075 * len(text)))
    box = flat(slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, E(left), E(top), width, Inches(0.32)))
    box.adjustments[0] = 0.5
    fill_colour(box, fill)
    box.line.color.rgb, box.line.width = line, Pt(0.75)
    frame = box.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = frame.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = text
    run.font.size, run.font.name, run.font.color.rgb = Pt(SIZE_CAPTION), FONT, colour
    return width


def no_period(text: str) -> str:
    """Slide titles never end with a full stop."""
    return text.strip().rstrip(".")


def set_theme_fonts(prs) -> None:
    """Write the two fonts into the theme (Design > Fonts in PowerPoint), so new text boxes use them too."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    theme = prs.slide_master.part.part_related_by(RT.THEME)
    root = etree.fromstring(theme.blob)
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    for tag, face in (("major", HEAD_FONT), ("minor", FONT)):
        latin = root.find(f".//a:fontScheme/a:{tag}Font/a:latin", ns)
        if latin is not None:
            latin.set("typeface", face)
    scheme = root.find(".//a:fontScheme", ns)
    if scheme is not None:
        scheme.set("name", "Analytics Agent")
    theme._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


class Deck:
    """The presentation plus a page counter, so every content slide gets the same title, footer and number."""

    def __init__(self, run_id: str):
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = WIDTH, HEIGHT
        set_theme_fonts(self.prs)
        self.run_id = run_id
        self.page = 0
        self.finding = 0   # the finding number shown in the slide label

    def blank(self):
        self.page += 1
        return self.prs.slides.add_slide(self.prs.slide_layouts[6])

    def content(self, title: str, source: str = "", eyebrow: str = ""):
        """
        A content slide on warm paper: a small orange label (what kind of slide this is), the action title at
        the same place on every slide, the footer and page number.
        """
        slide = self.blank()
        background = slide.background.fill
        background.solid()
        background.fore_color.rgb = PAPER
        box = add_text(slide, no_period(title), MARGIN, TITLE_TOP, CONTENT_W, TITLE_H, size=SIZE_TITLE, bold=True,
                       color=NAVY, anchor=MSO_ANCHOR.BOTTOM, space_after=0, head=True)
        if eyebrow:
            # The small orange label is the first paragraph of the title's own box, so it sits just above the
            # title's first line however many lines the title wraps to, in PowerPoint, Keynote or Google Slides.
            title_p = box.text_frame.paragraphs[0]
            label_p = copy.deepcopy(title_p._p)
            title_p._p.addprevious(label_p)
            first = box.text_frame.paragraphs[0]
            first.space_after = Pt(6)
            first.line_spacing = 1.0
            run = first.runs[0]
            run.text = eyebrow.upper()
            run.font.size, run.font.color.rgb, run.font.name = Pt(SIZE_CAPTION), ACCENT_TEXT, FONT
            run.font._element.set("spc", "150")
        footer = source or f"Source: Analytics Agent, run {self.run_id}"
        add_text(slide, footer, MARGIN, FOOTER_TOP, CONTENT_W - Inches(0.8), Inches(0.3), size=SIZE_CAPTION,
                 color=MUTED)
        add_text(slide, f"{self.page:02d}", WIDTH - MARGIN - Inches(0.6), FOOTER_TOP, Inches(0.6), Inches(0.3),
                 size=SIZE_CAPTION, color=MUTED, align=PP_ALIGN.RIGHT)
        return slide

    def divider(self, title: str, subtitle: str = "", eyebrow: str = ""):
        """A dark section slide (used for the title and the appendix)."""
        slide = self.blank()
        background = slide.background.fill
        background.solid()
        background.fore_color.rgb = DARK
        if eyebrow:
            eyebrow_text(slide, eyebrow, MARGIN, Inches(0.6), colour=ACCENT)
        add_text(slide, no_period(title), MARGIN, Inches(1.9), Inches(10.5), Inches(2.2), size=SIZE_DIVIDER,
                 bold=True, color=WHITE, anchor=MSO_ANCHOR.BOTTOM, space_after=0, head=True)
        if subtitle:
            add_text(slide, subtitle, MARGIN, Inches(4.35), Inches(10.5), Inches(1.2), size=SIZE_LEAD + 2, color=ICE)
        return slide


# ---------------------------------------------------------------------------
# Charts: the same ChartSpec, rows and colours as the app, drawn as native PowerPoint charts
# ---------------------------------------------------------------------------

def excel_format(values: list, unit: str) -> str:
    """A number format PowerPoint understands that writes values like our formatter: 97.4M, 45.3K, 1,234, -6.3%."""
    if unit == "percent":
        return '0.0"%"'
    if unit == "pts":
        return '0.0" pts"'
    biggest = max((abs(v) for v in values if is_number(v)), default=0)
    if biggest >= 1e9:
        return '#,##0.00,,,"B"'
    if biggest >= 1e6:
        return '#,##0.0,,"M"'
    if biggest >= 1e4:
        return '#,##0.0,"K"'
    return "#,##0"


def chart_width(spec: ChartSpec, n: int):
    """Like figure_size() in the app: the chart grows with its number of bars, so two bars stay slim."""
    if spec.chart_type == "line":
        return LEFT_W
    return Emu(int(min(LEFT_W, max(Inches(4.4 if spec.chart_type == "waterfall" else 3.6), Inches(1.5 + 0.65 * n)))))


def short_date(text) -> str:
    """'2026-07-06' -> '6 Jul', for long daily or weekly lines where the full label would not fit."""
    parts = format_period(text, "day").split()   # e.g. "Mon 6 Jul 2026"
    return " ".join(parts[1:3] if len(parts) == 4 else parts[:2])


def gap_width(n: int) -> int:
    """Space between bars, as % of a bar's width: wider gaps (slimmer bars) when there are few bars."""
    return 220 if n <= 2 else 150 if n <= 4 else 80


def quiet_chart(chart, legend: bool = False, value_axis: bool = False) -> None:
    """The house chart style: small grey axis text, no chart title (the slide title says it), no clutter."""
    chart.font.size, chart.font.name = Pt(SIZE_LABEL), FONT
    chart.font.color.rgb = MUTED
    chart.has_title = False
    chart.has_legend = legend
    if legend:
        chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.TOP, False
        chart.legend.font.size = Pt(11)
    axis = chart.value_axis
    axis.visible = value_axis
    axis.has_major_gridlines = value_axis
    if not value_axis:   # Google Slides draws a 'deleted' axis anyway, with raw numbers: hide its labels too
        axis.tick_label_position = XL_TICK_LABEL_POSITION.NONE
        axis.major_tick_mark = axis.minor_tick_mark = XL_TICK_MARK.NONE
    if value_axis:
        axis.major_gridlines.format.line.color.rgb = LINE
    axis.format.line.fill.background()
    chart.category_axis.format.line.color.rgb = LINE
    chart.category_axis.has_major_gridlines = False
    chart.category_axis.tick_labels.font.size = Pt(11)
    chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW   # labels below, even under negative bars


def point_colour(point, colour: RGBColor) -> None:
    """
    Colour one bar. Also writes invertIfNegative=0 on the bar itself: without it PowerPoint draws negative
    bars white with a black outline (it 'inverts' them), even when the series says not to.
    """
    fill_colour(point.format, colour)
    d_pt = point.format._element   # the <c:dPt> element itself
    if d_pt.tag == qn("c:dPt") and d_pt.find(qn("c:invertIfNegative")) is None:
        flag = etree.Element(qn("c:invertIfNegative"))
        flag.set("val", "0")
        d_pt.find(qn("c:idx")).addnext(flag)


def label_font(label, colour: RGBColor = TEXT, size: int = SIZE_LABEL, bold: bool = False) -> None:
    label.font.size, label.font.color.rgb, label.font.bold, label.font.name = Pt(size), colour, bold, FONT


def add_bridge(slide, spec, result, unit, left, top, height):
    """
    A bridge (waterfall). PowerPoint's own waterfall chart can't be written from
    Python, so we use the classic Excel trick: a stacked column chart whose bottom
    series is invisible, so each visible bar floats at the running total. A third,
    invisible series sits on top of each bar and carries its label, so the label
    shows just above the bar whatever its size.
    """
    bars = bridge(spec, result)
    if any(b["base"] < 0 for b in bars):
        return None   # bars that cross zero can't be floated this way; the caller draws plain columns
    zoom = bridge_range(bars)
    lo, hi = zoom if zoom else (0, max(b["top"] for b in bars) * 1.12)
    cap = (hi - lo) * 0.09
    data = CategoryChartData()
    data.categories = [b["label"].replace("<br>", "\n") for b in bars]
    data.add_series("base", [b["base"] for b in bars])
    data.add_series(spec.y[0], [b["top"] - b["base"] for b in bars])
    data.add_series("label", [cap] * len(bars))
    width = chart_width(spec, len(bars))
    left = left + (LEFT_W - width) // 2   # a narrow chart sits in the middle of its column
    chart = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_STACKED, E(left), E(top), E(width), E(height), data).chart
    quiet_chart(chart)
    chart.value_axis.minimum_scale, chart.value_axis.maximum_scale = lo, hi + cap
    plot = chart.plots[0]
    plot.gap_width, plot.overlap = 50, 100
    base_series, visible, labels = plot.series
    fill_colour(base_series.format, None)
    fill_colour(labels.format, None)
    for i, b in enumerate(bars):
        colour = NAVY if b["kind"] == "total" else ACCENT if b["key"] else SLATE
        point_colour(visible.points[i], colour)
        dl = labels.points[i].data_label
        dl.has_text_frame = True
        dl.text_frame.text = format_value(b["value"], unit) if b["kind"] == "total" else format_change(b["value"], unit)
        dl.position = XL_LABEL_POSITION.INSIDE_BASE
        label_font(dl, ACCENT_TEXT if b["key"] else TEXT, bold=b["kind"] == "total" or b["key"])
    return chart, bool(zoom)


def add_chart(slide, spec: ChartSpec, result, context, left, top, height):
    """Draw one checked ChartSpec as a native chart. Returns (chart, note) or None for a table spec."""
    if spec.chart_type == "table":
        return None
    unit = unit_for(spec, result, context)
    if spec.chart_type == "waterfall":
        drawn = add_bridge(slide, spec, result, unit, left, top, height)
        if drawn is not None:
            chart, zoomed = drawn
            return chart, "Axis does not start at zero." if zoomed else ""
        spec = spec.model_copy(update={"chart_type": "bar"})   # fallback: plain columns of the changes

    rows = chart_rows(spec, result)
    grain = result.args.get("grain", "")
    data = CategoryChartData()
    short = spec.x == "period" and grain in ("day", "week") and len(rows) > 12
    data.categories = [short_date(r.get(spec.x)) if short else
                       format_period(r.get(spec.x), grain) if spec.x == "period" else str(r.get(spec.x)) for r in rows]
    values_all = []
    for col in spec.y:
        values = [r.get(col) if is_number(r.get(col)) else None for r in rows]
        values_all += values
        data.add_series(series_name(col, result), values)
    line = spec.chart_type == "line"
    kind = XL_CHART_TYPE.LINE_MARKERS if line else XL_CHART_TYPE.COLUMN_CLUSTERED
    two = len(spec.y) > 1
    width = chart_width(spec, len(rows) * (2 if two else 1))
    left = left + (LEFT_W - width) // 2
    chart = slide.shapes.add_chart(kind, E(left), E(top), E(width), E(height), data).chart
    number_format = excel_format(values_all, unit)
    quiet_chart(chart, legend=two, value_axis=line)
    plot = chart.plots[0]
    if line:
        chart.value_axis.tick_labels.number_format = number_format
        chart.value_axis.tick_labels.number_format_is_linked = False
        series = plot.series[0]
        series.format.line.color.rgb, series.format.line.width = NAVY, Pt(2.25)
        series.smooth = False
        series.marker.style, series.marker.size = XL_MARKER_STYLE.CIRCLE, 6
        fill_colour(series.marker.format, NAVY)
        series.marker.format.line.color.rgb = NAVY
        turn = result.summary.get("biggest_move_period")
        i = next((k for k, r in enumerate(rows) if r.get("period") == turn), None)
        if i is not None:   # the turning point in the highlight colour, labelled
            point = series.points[i]
            point.marker.size = 10
            fill_colour(point.marker.format, ACCENT)
            point.marker.format.line.color.rgb = ACCENT
            dl = point.data_label
            dl.has_text_frame = True
            dl.text_frame.text = f"Biggest move: {format_change(result.summary.get('biggest_move'), unit)}"
            dl.position = XL_LABEL_POSITION.ABOVE
            label_font(dl, ACCENT_TEXT, bold=True)
        values = [v for v in values_all if is_number(v)]
        if values and min(values) > 0:   # a line needn't start at zero; leave a little room around it
            spread = max(values) - min(values) or max(values) * 0.1
            chart.value_axis.minimum_scale = max(0, min(values) - spread * 0.4)
        return chart, ""

    plot.gap_width = gap_width(len(rows))
    plot.overlap = -10 if two else 0
    for i, series in enumerate(plot.series):
        series.invert_if_negative = False
        if two:   # before vs after: grey then navy
            fill_colour(series.format, SLATE if i == 0 else NAVY)
            continue
        values = list(series.values)
        if is_change(spec.y[0]):
            biggest = max(range(len(values)), key=lambda k: abs(values[k] or 0), default=None)
            colours = [ACCENT if k == biggest else SLATE for k in range(len(values))]
        elif spec.x == "period" and len(values) == 2:
            colours = [SLATE, NAVY]
        else:
            colours = [NAVY if k == 0 else SLATE for k in range(len(values))]
        for k, colour in enumerate(colours):
            point_colour(series.points[k], colour)
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.number_format, labels.number_format_is_linked = number_format, False
    labels.position = XL_LABEL_POSITION.OUTSIDE_END
    label_font(labels, TEXT, size=SIZE_CAPTION if two else SIZE_LABEL)
    if not two and values_all and all((v or 0) >= 0 for v in values_all):
        chart.value_axis.minimum_scale = 0   # bars start at zero, so their heights compare honestly
    return chart, ""


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

def cell_borders(cell, top: RGBColor | None = None, bottom: RGBColor | None = None, width=Pt(0.75)) -> None:
    """Thin horizontal rules only (no vertical lines, no box): the look of a finance or consulting table."""
    tc_pr = cell._tc.get_or_add_tcPr()
    for tag in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
        for old in tc_pr.findall(qn(tag)):
            tc_pr.remove(old)
    lines = []
    for tag, colour in (("a:lnL", None), ("a:lnR", None), ("a:lnT", top), ("a:lnB", bottom)):
        ln = etree.Element(qn(tag))
        if colour is None:
            ln.set("w", "0")
            etree.SubElement(ln, qn("a:noFill"))
        else:
            ln.set("w", str(int(width)))
            solid = etree.SubElement(ln, qn("a:solidFill"))
            etree.SubElement(solid, qn("a:srgbClr")).set("val", str(colour))
        lines.append(ln)
    for i, ln in enumerate(lines):   # borders must come before the cell's fill in the XML
        tc_pr.insert(i, ln)


ROW_H = Inches(0.36)
CELL_PAD = Inches(0.2)   # left + right cell margins


def column_widths(t: SummaryTable, width) -> list[Emu]:
    """
    Number columns get just what they need (their longest value or header word, so "Accounts" never breaks
    mid-word); text columns share the rest in proportion to their longest entry. So "No November invoice
    (inferred cancelled)" wraps less and "1,044" doesn't take a quarter of the table.
    """
    cols = len(t.header)
    per_char = 12700 * SIZE_SMALL * 0.6
    need = {}
    for c in range(cols):
        if t.numeric[c] and c > 0:
            longest = max([len(str(r[c])) for r in t.rows] + [len(w) for w in str(t.header[c]).split()] + [4])
            need[c] = E(longest * per_char + CELL_PAD + Inches(0.05))
    text_cols = [c for c in range(cols) if c not in need]
    left = width - sum(need.values())
    if not text_cols or left < Inches(1.0) * len(text_cols):   # very wide tables: share evenly
        return [E(width / cols)] * (cols - 1) + [E(width - E(width / cols) * (cols - 1))]
    weights = {c: max(6, min(40, max([len(str(t.header[c]))] + [len(str(r[c])) for r in t.rows]))) for c in text_cols}
    total = sum(weights.values())
    widths = [need[c] if c in need else E(left * weights[c] / total) for c in range(cols)]
    widths[-1] = E(width - sum(widths[:-1]))
    return widths


def row_heights(t: SummaryTable, widths: list[Emu], size: int) -> list[Emu]:
    """Each row's height from its tallest wrapped cell (the header too), never less than ROW_H."""
    heights = []
    for values in [t.header, *t.rows]:
        tallest = max(text_height(str(v), size, max(1, w - CELL_PAD), line_spacing=1.25, char_w=0.5)
                      for v, w in zip(values, widths))
        heights.append(E(max(ROW_H * size / SIZE_SMALL, tallest + Inches(0.1))))
    return heights


def table_height(t: SummaryTable, width, size: int = SIZE_SMALL) -> Emu:
    return E(sum(row_heights(t, column_widths(t, width), size)))


def fit_table(t: SummaryTable, width, room) -> tuple[int, list[SummaryTable]]:
    """
    The largest font (12, 11, then 10) at which the table fits the room. If even 10 doesn't fit, the rows are
    split into parts that each fit: the header repeats on every part, and a Total row stays on the last part.
    Returns (size, parts); parts[0] is for this slide, the rest for continuation slides (full width).
    """
    for size in (SIZE_SMALL, 11, SIZE_CAPTION):
        if table_height(t, width, size) <= room:
            return size, [t]
    size = SIZE_CAPTION
    parts, rows, w = [], list(t.rows), width
    while rows:
        part = []
        while rows:
            trial = SummaryTable(title=t.title, header=t.header, rows=part + [rows[0]], numeric=t.numeric)
            if part and table_height(trial, w, size) > room:
                break
            part.append(rows.pop(0))
        parts.append(SummaryTable(title=t.title, header=t.header, rows=part, numeric=t.numeric, note=t.note,
                                  sources=t.sources))
        w, room = CONTENT_W, CONTINUED_ROOM   # continuation slides use the full width
    if len(parts) > 1 and len(parts[-1].rows) == 1 and len(parts[-2].rows) > 1:   # never a Total on its own
        parts[-1].rows.insert(0, parts[-2].rows.pop())
    return size, parts


def add_table(slide, t: SummaryTable, left, top, width, size: int = SIZE_SMALL):
    """
    A readable findings table as a native PowerPoint table: a bold header on a light band, thin grey rules
    between rows, a navy rule above the total, numbers right-aligned, falls in the highlight colour.
    """
    rows, cols = len(t.rows) + 1, len(t.header)
    widths = column_widths(t, width)
    heights = row_heights(t, widths, size)
    shape = slide.shapes.add_table(rows, cols, E(left), E(top), E(width), E(sum(heights)))
    table = shape.table
    tbl_pr = shape._element.graphic.graphicData.tbl.tblPr
    style = tbl_pr.find(qn("a:tableStyleId"))
    if style is not None:
        style.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"   # "No Style, No Grid": we draw our own rules
    for flag in ("firstRow", "bandRow"):
        tbl_pr.set(flag, "0")
    for c in range(cols):
        table.columns[c].width = widths[c]
    total_row = rows - 1 if t.rows and t.rows[-1][0] == "Total" else None
    for r in range(rows):
        table.rows[r].height = heights[r]
        values = t.header if r == 0 else t.rows[r - 1]
        for c in range(cols):
            cell = table.cell(r, c)
            fill_colour(cell, HEADER_BAND if r == 0 else WHITE)
            cell_borders(cell, top=NAVY if r == total_row else None,
                         bottom=None if r == rows - 1 and r != total_row else (NAVY if r == 0 else LINE))
            cell.margin_left = cell.margin_right = Inches(0.1)
            cell.margin_top = cell.margin_bottom = Inches(0.03)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.RIGHT if t.numeric[c] and c > 0 else PP_ALIGN.LEFT
            run = p.add_run()
            run.text = str(values[c])
            run.font.size, run.font.name = Pt(size), FONT
            run.font.bold = r == 0 or r == total_row
            negative = r > 0 and t.numeric[c] and str(values[c]).startswith("-")
            run.font.color.rgb = MUTED if r == 0 else (ACCENT_TEXT if negative else NAVY if r == total_row else TEXT)
    return shape


def section_label(slide, text: str, left, top, width, colour: RGBColor = ACCENT_TEXT):
    """The small spaced capitals above a block ("WHAT IT MEANS", "OPEN QUESTIONS"): same look everywhere."""
    box = add_text(slide, text.upper(), left, top, width, Inches(0.3), size=SIZE_CAPTION, bold=True, color=colour,
                   space_after=0)
    for run in box.text_frame.paragraphs[0].runs:
        run.font._element.set("spc", "120")
    return box


def subheading(slide, text: str, left, top, width, colour: RGBColor = NAVY):
    """A heading over a table or a block ("Where the losses came from"), in the title font."""
    return add_text(slide, text, left, top, width, Inches(0.35), size=SIZE_BODY + 1, bold=True, color=colour,
                    space_after=0, head=True)


def title_slide(deck: Deck, title: str, question: str, approved_by: str) -> None:
    slide = deck.divider(title, question, eyebrow="Analytics Agent  ·  Findings report")
    x = MARGIN
    for tag in (f"{datetime.now():%d %B %Y}", f"Reviewed and approved by {approved_by}"):
        x += pill(slide, tag, x, Inches(5.7)) + Inches(0.15)


def summary_slide(deck: Deck, state, title: str, takeaways: list[str], summary: str) -> None:
    slide = deck.content(title, eyebrow="Executive summary")
    cards = state.kpis[:4]
    card_w = Inches(3.6)
    left_w = CONTENT_W - card_w - Inches(0.4) if cards else CONTENT_W
    top = BODY_TOP
    bottom = FOOTER_TOP - Inches(0.3)
    if takeaways:
        section_label(slide, "KEY TAKEAWAYS", MARGIN, top, left_w, ACCENT_TEXT)
        top += Inches(0.45)
        for i, t in enumerate(takeaways[:3], start=1):
            number_badge(slide, i, MARGIN, top)
            h = max(Inches(0.42), text_height(t, SIZE_LEAD - 1, left_w - Inches(0.6), char_w=0.5))
            add_text(slide, t, MARGIN + Inches(0.6), top + Inches(0.06), left_w - Inches(0.6), h,
                     size=SIZE_LEAD - 1, bold=True, color=NAVY, space_after=0)
            top += h + Inches(0.15)
    if summary:
        # The summary paragraph in a white card, so it reads as one block next to the KPI card.
        pad = Inches(0.25)
        panel(slide, MARGIN, top, left_w, bottom - top)
        section_label(slide, "IN BRIEF", MARGIN + pad, top + pad, left_w - 2 * pad, ACCENT_TEXT)
        room = bottom - top - 2 * pad - Inches(0.45)
        size = fit_size(summary, left_w - 2 * pad, room, (SIZE_LEAD, 15, SIZE_BODY, 13, SIZE_SMALL, SIZE_LABEL))
        add_text(slide, summary, MARGIN + pad, top + pad + Inches(0.45), left_w - 2 * pad, room, size=size,
                 color=TEXT, space_after=0)
    if cards:
        # The KPIs in one dark card, like a "Results" column: label, the value, and the change.
        x, w = WIDTH - MARGIN - card_w, card_w
        panel(slide, x, BODY_TOP, w, bottom - BODY_TOP, colour=DARK)
        pad = Inches(0.3)
        k0 = cards[0]
        add_text(slide, f"{format_period(k0.period_b)} vs {format_period(k0.period_a)}".upper(), x + pad,
                 BODY_TOP + Inches(0.25), w - 2 * pad, Inches(0.3), size=SIZE_CAPTION, bold=True, color=ACCENT,
                 space_after=0)
        y = BODY_TOP + Inches(0.7)
        step = E((bottom - y - Inches(0.1)) / len(cards))
        for i, k in enumerate(cards):
            add_text(slide, humanize(k.metric), x + pad, y, w - 2 * pad, Inches(0.28), size=SIZE_LABEL, color=ICE,
                     space_after=0)
            add_text(slide, format_value(k.value_b, k.unit), x + pad, y + Inches(0.27), w * 0.55, Inches(0.5),
                     size=SIZE_KPI, bold=True, color=WHITE, space_after=0, head=True)
            change = "" if k.pct_change is None else format_change(k.pct_change, "percent")
            add_text(slide, change, x + w * 0.5, y + Inches(0.3), w * 0.5 - pad, Inches(0.3), size=SIZE_BODY,
                     bold=True, align=PP_ALIGN.RIGHT, color=ACCENT if change.startswith("-") else WHITE,
                     space_after=0)
            add_text(slide, f"was {format_value(k.value_a, k.unit)}", x + w * 0.5, y + Inches(0.58),
                     w * 0.5 - pad, Inches(0.25), size=SIZE_LABEL, align=PP_ALIGN.RIGHT, color=ICE, space_after=0)
            if i < len(cards) - 1:
                rule = flat(slide.shapes.add_connector(1, E(x + pad), E(y + step - Inches(0.12)),
                                                       E(x + w - pad), E(y + step - Inches(0.12))))
                rule.line.color.rgb, rule.line.width = rgb("2A3850"), Pt(0.75)
            y += step


def lead_line(slide, text: str) -> Emu:
    """The code-written takeaway under the title, sized to its text. Returns where the body starts."""
    top = BODY_TOP - Inches(0.3)
    if not text:
        return top + Inches(0.15)
    h = E(text_height(text, SIZE_LEAD, CONTENT_W) * RIGHT_SLACK)
    add_text(slide, text, MARGIN, top, CONTENT_W, h, size=SIZE_LEAD, color=MUTED, space_after=0)
    return E(top + h + Inches(0.3))


def short(text: str, sentences: int = 2, max_words: int = 35) -> str:
    """
    Slide text is short (Devansh's review): the first sentences, up to about 35 words. The report keeps
    the full text, and the full text also goes in the slide's speaker notes.
    """
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    kept = []
    for part in parts[:sentences]:
        if kept and len(" ".join(kept + [part]).split()) > max_words:
            break
        kept.append(part)
    out = " ".join(kept)
    if len(out.split()) > max_words + 15:   # one very long sentence: cut at a clause
        out = re.split(r";\s+|,\s+(?:and|but|while|which)\s+", out)[0].rstrip(",;") + "."
    return out


RIGHT_SLACK = 1.05   # a little room to spare: Google Slides and Keynote set text slightly differently


def right_column(slide, f, top, bottom) -> None:
    """
    A finding's right column: a white card with what it means and how sure we are, then a dark card with
    what would settle it. Both texts are measured, and the sizes step down together (14 -> 11 pt) until
    the two cards fit the space. If even 11 pt is too long, the card keeps the sentences that fit and the
    full text goes in the speaker notes, so nothing ever spills out of a card or flips upside down.
    """
    pad = Inches(0.25)
    x0, w0 = RIGHT_X - Inches(0.1), RIGHT_W + Inches(0.1)
    x, w = x0 + pad, w0 - 2 * pad
    space = bottom - top
    head = Inches(0.45)
    full = tidy_numbers(f.detail)
    detail, settle = short(full), short(tidy_numbers(f.next_check or ""), sentences=1, max_words=30)
    if detail != full:
        slide.notes_slide.notes_text_frame.text = "What it means: " + full
    gap = Inches(0.2) if settle else 0

    def need(text, size):
        return E(text_height(text, size, w, char_w=0.5) * RIGHT_SLACK)   # Inter averages about 0.48 em

    def settle_h(size):
        return need(settle, size) + Inches(0.4) + 2 * pad if settle else 0

    size = SIZE_LABEL
    for z in (SIZE_BODY, 13, SIZE_SMALL, SIZE_LABEL):
        if 2 * pad + head + need(detail, z) + gap + settle_h(min(z, SIZE_SMALL + 1)) <= space:
            size = z
            break
    settle_size = min(size, SIZE_SMALL + 1)
    card_h = max(Inches(1.2), space - settle_h(settle_size) - gap)
    room = card_h - 2 * pad - head
    if need(detail, size) > room:   # still too long at the smallest size: keep whole sentences that fit
        more = " (Full text in the speaker notes.)"
        pieces = re.split(r"(?<=[.!?;])\s+", detail)   # whole sentences first, then clauses
        kept = ""
        for piece in pieces:
            trial = (kept + " " + piece).strip()
            if need(trial + more, size) > room:
                break
            kept = trial
        if not kept:   # even the first sentence is too long: whole words that fit
            for word in detail.split():
                if need((kept + " " + word).strip() + "…" + more, size) > room:
                    break
                kept = (kept + " " + word).strip()
            kept += "…"
        slide.notes_slide.notes_text_frame.text = "What it means: " + full
        detail = (kept[:-1] + "…" if kept.endswith(";") else kept) + more
    panel(slide, x0, top, w0, card_h)
    y = top + pad
    section_label(slide, "WHAT IT MEANS", x, y, w, ACCENT_TEXT)
    label = CONFIDENCE[f.confidence]
    chip(slide, label, x + w - chip_width(label), y - Inches(0.03),
         colour=NAVY if f.confidence == "established" else ACCENT_TEXT if f.confidence == "likely" else MUTED)
    add_text(slide, detail, x, y + head, w, room, size=size, color=TEXT, space_after=0)
    if settle:
        y = top + card_h + gap
        h = max(Inches(0.9), bottom - y)
        panel(slide, x0, y, w0, h, colour=DARK)
        add_text(slide, "TO SETTLE IT", x, y + pad, w, Inches(0.3), size=SIZE_SMALL, bold=True, color=ACCENT,
                 space_after=0)
        add_text(slide, settle, x, y + pad + Inches(0.4), w, h - 2 * pad - Inches(0.4), size=settle_size,
                 color=WHITE, space_after=0)


def finding_slide(deck: Deck, state, n: int, spec: ChartSpec | None) -> None:
    run = state.analysis
    f = run.result.findings[n - 1]
    results = run.results_by_id
    sources = ", ".join(sorted({r.evidence for r in f.numbers}))
    role, link = (getattr(run, "story", None) or {}).get(n, ("", ""))   # combined story mode only
    slide = deck.content(f.headline, source=f"Source: Analytics Agent, run {state.run_id}. Every number traced by "
                                            f"code to tool results {sources or 'n/a'}.",
                         eyebrow=f"Finding {deck.finding}" + (f"  ·  {role}" if role else ""))
    tables = finding_tables(f, results, state.context)
    if spec is not None and spec.chart_type == "table":
        spec = None   # the finding's own table shows these rows; never show them twice
    # The code-written takeaway ("Revenue fell 6.4%. Of the revenue lost, 95% came from Pune...") under the title.
    # Kept to two short sentences: the story's link (combined report) and the driver line's first sentence.
    driver = next((t.driver for t in tables if t.driver), "")
    top = lead_line(slide, " ".join(x for x in (short(link, 1, 25), short(driver, 1 if link else 2, 30)) if x))
    bottom = FOOTER_TOP - Inches(0.25)
    note, continuations = "", []
    if spec is not None:
        drawn = add_chart(slide, spec, results[spec.source], state.context, MARGIN, top, bottom - top - Inches(0.35))
        note = drawn[1] if drawn else ""
    elif tables:
        room = bottom - top - Inches(0.35)
        size, parts = fit_table(tables[0], LEFT_W, room)
        add_table(slide, parts[0], MARGIN, top, LEFT_W, size=size)
        note = tables[0].note if len(parts) == 1 else f"Continued on the next slide ({len(parts)} parts)."
        continuations = parts[1:]
    if note:
        add_text(slide, note, MARGIN, bottom - Inches(0.25), LEFT_W, Inches(0.25), size=SIZE_CAPTION, color=MUTED)

    # Right column: a white card with what it means and how sure we are, then a dark card with what would
    # settle it. Each block's height is measured from its text, so nothing overlaps.
    right_column(slide, f, top, bottom)
    # A table too long for one slide even at the smallest size continues on the next slides (full width),
    # headers repeated, the Total row on the last part.
    for k, part in enumerate(continuations, start=2):
        more = deck.content(f"{no_period(f.headline)} (continued, {k} of {len(continuations) + 1})",
                            source=f"Source: Analytics Agent, run {state.run_id}. Every number traced by code to "
                                   f"tool results {sources or 'n/a'}.", eyebrow=f"Finding {deck.finding}")
        add_table(more, part, MARGIN, BODY_TOP - Inches(0.1), CONTENT_W, size=SIZE_CAPTION)
        if k == len(continuations) + 1 and part.note:
            add_text(more, part.note, MARGIN, BODY_TOP + table_height(part, CONTENT_W, SIZE_CAPTION),
                     CONTENT_W, Inches(0.3), size=SIZE_CAPTION, color=MUTED)


def split_slide(deck: Deck, state, n: int) -> None:
    """
    Day 6 (Devansh's rule): after a finding that splits a change by segment, one slide that answers
    the two questions every reader asks next, side by side:
      "Where the losses came from"  |  "Where the gains came from"
    The action title is written by code from the bigger side, e.g. "95% of the revenue lost came from Pune".
    When only one side exists (every segment fell), the table sits on the left and the headline share is
    called out on the right.
    """
    run = state.analysis
    f = run.result.findings[n - 1]
    tables = [t for t in finding_tables(f, run.results_by_id, state.context) if t.kind]
    if not tables or (len(tables) == 1 and len(tables[0].rows) <= 2):
        return   # one segment and its total: the finding slide already says it all
    result = run.results_by_id[tables[0].sources[0]]
    fell = (result.summary.get("total_change") or 0) < 0
    lead = next((t for t in tables if t.kind == ("losses" if fell else "gains")), tables[0])
    metric = words(result.args["metric"])
    top_seg, top_share = lead.rows[0][0], lead.rows[0][2]
    word = "lost" if lead.kind == "losses" else "gained"
    title = (f"All of the {metric} {word} came from {top_seg}" if top_share == "100%"
             else f"{top_share} of the {metric} {word} came from {top_seg}")
    slide = deck.content(title, source=f"Source: Analytics Agent, run {state.run_id}. Shares traced by code to "
                                       f"tool result {tables[0].sources[0]}.",
                         eyebrow=f"Finding {deck.finding}  ·  Where the change came from")
    ordered = sorted(tables, key=lambda t: t.kind != lead.kind)
    top = BODY_TOP

    def one_table(t, x, w):
        subheading(slide, t.title, x, top, w, NAVY if t is lead else MUTED)
        add_table(slide, t, x, top + Inches(0.45), w)
        if t.note:
            add_text(slide, t.note, x, top + Inches(0.6) + table_height(t, w), w, Inches(0.5),
                     size=SIZE_CAPTION, color=MUTED)

    if len(ordered) == 2:
        half = E((CONTENT_W - Inches(0.6)) / 2)
        for i, t in enumerate(ordered):
            one_table(t, MARGIN + i * (half + Inches(0.6)), half)
        return
    one_table(lead, MARGIN, LEFT_W)
    # The call-out: the one number the slide is about, big, with what it means in words.
    h = Inches(3.2)
    panel(slide, RIGHT_X - Inches(0.1), top, RIGHT_W + Inches(0.1), h, colour=DARK)
    x, w = RIGHT_X + Inches(0.2), RIGHT_W - Inches(0.4)
    add_text(slide, "All" if top_share == "100%" else top_share, x, top + Inches(0.3), w, Inches(1.0), size=54,
             bold=True, color=ACCENT, space_after=0, head=True)
    add_text(slide, f"of the {metric} {word} came from {top_seg}", x, top + Inches(1.35), w, Inches(0.8),
             size=SIZE_LEAD, color=WHITE, space_after=0)
    dimension = words(str(result.args.get("dimension", "")).split(".")[-1]) or "segment"
    other = ("grew" if lead.kind == "losses" else "fell")
    add_text(slide, f"No {dimension} {other}, so there is nothing offsetting this.", x, top + Inches(2.3), w,
             Inches(0.7), size=SIZE_SMALL, color=ICE, space_after=0)


def next_steps_slide(deck: Deck, state, recommendations: list[str], keep: list[int]) -> None:
    result = state.analysis.result
    checks = [result.findings[n - 1].next_check for n in keep if result.findings[n - 1].next_check]
    questions = list(dict.fromkeys([*checks, *result.next_questions]))[:4]
    if not recommendations and not questions:
        return
    slide = deck.content("Recommended next steps", eyebrow="Next steps")
    left_w = E(CONTENT_W * 0.56) if questions else CONTENT_W
    section_label(slide, "What to do", MARGIN, BODY_TOP, left_w)
    y = BODY_TOP + Inches(0.5)
    recs = recommendations[:4]
    room = FOOTER_TOP - Inches(0.3) - y
    gap = Inches(0.15)
    box_h = E(min(Inches(1.15), (room - gap * (len(recs) - 1)) / max(1, len(recs))))
    text_w = left_w - Inches(1.05)
    size = min((fit_size(r, text_w, box_h - Inches(0.2), (SIZE_BODY, 13, SIZE_SMALL)) for r in recs), default=SIZE_BODY)
    for i, r in enumerate(recs, start=1):
        panel(slide, MARGIN, y, left_w, box_h)
        number_badge(slide, i, MARGIN + Inches(0.22), y + (box_h - Inches(0.42)) / 2)
        add_text(slide, r, MARGIN + Inches(0.85), y, text_w, box_h, size=size, color=TEXT,
                 anchor=MSO_ANCHOR.MIDDLE, space_after=0)
        y += box_h + gap
    if questions:
        x = MARGIN + left_w + Inches(0.6)
        w = WIDTH - MARGIN - x
        section_label(slide, "Open questions to check", x, BODY_TOP, w)
        room = FOOTER_TOP - Inches(0.3) - BODY_TOP - Inches(0.5)
        size = fit_size("\n".join(questions), w - Inches(0.25), room - Inches(0.15) * len(questions),
                        (SIZE_BODY, 13, SIZE_SMALL))
        add_text(slide, "", x, BODY_TOP + Inches(0.5), w, room, size=size, bullets=questions, space_after=10)


def appendix(deck: Deck, state, keep: list[int]) -> None:
    run = state.analysis
    deck.divider("Appendix", "Supporting tables, data notes and how the numbers were produced", eyebrow="Appendix")
    # Supporting tables: as many as fit on a slide, each under its own small title.
    tables = [(n, t) for n in keep for t in finding_tables(run.result.findings[n - 1], run.results_by_id, state.context)
              if not t.kind]   # the losses and gains tables have their own slide
    limit = FOOTER_TOP - Inches(0.3)
    slide, y = None, limit
    for n, t in tables:
        rows = min(len(t.rows), 7)
        shown = SummaryTable(title=t.title, header=t.header, rows=t.rows[:rows], numeric=t.numeric)
        need = Inches(0.45) + table_height(shown, CONTENT_W) + (Inches(0.35) if t.note else 0)
        if slide is None or y + need > limit:
            slide, y = deck.content("Supporting tables", eyebrow="Appendix"), BODY_TOP
        subheading(slide, f"Finding {keep.index(n) + 1}: {t.title}", MARGIN, y, CONTENT_W)
        add_table(slide, shown, MARGIN, y + Inches(0.42), CONTENT_W)
        y += Inches(0.45) + table_height(shown, CONTENT_W)
        if t.note:
            add_text(slide, t.note, MARGIN, y + Inches(0.06), CONTENT_W, Inches(0.25), size=SIZE_CAPTION, color=MUTED)
            y += Inches(0.35)
        y += Inches(0.3)
    # Data notes and method.
    notes = [*run.result.caveats, *[f"Not established: {x}" for x in run.result.not_established]]
    slide = deck.content("Data notes and method", eyebrow="Appendix")
    half = E((CONTENT_W - Inches(0.6)) / 2)
    room = FOOTER_TOP - Inches(0.3) - BODY_TOP - Inches(0.5)
    notes = notes or ["No limitations were recorded."]
    section_label(slide, "Data notes", MARGIN, BODY_TOP, half)
    size = fit_size("\n".join(notes), half - Inches(0.25), room - Inches(0.12) * len(notes), (SIZE_BODY, 13, SIZE_SMALL))
    add_text(slide, "", MARGIN, BODY_TOP + Inches(0.5), half, room, size=size, bullets=notes, space_after=8)
    x = MARGIN + half + Inches(0.6)
    section_label(slide, "How the numbers were produced", x, BODY_TOP, half)
    method = [f"An AI agent ({run.model}) followed an analysis plan approved by the reviewer and made "
              f"{len(run.tool_calls)} tool calls.",
              "Every tool builds its SQL from the approved metric definitions and runs it read-only.",
              "Every number in the findings was checked by code against the result it cites; numbers on these "
              "slides were filled in by code."]
    if state.dq_report is not None and state.after_report is not None:
        applied = sum(1 for s in state.steps if s.output_table)
        method.append(f"Data quality score {state.dq_report.quality_score} before cleaning and "
                      f"{state.after_report.quality_score} after {applied} approved cleaning step(s). The raw data "
                      f"was never changed.")
    add_text(slide, "", x, BODY_TOP + Inches(0.5), half, room, size=size, bullets=method, space_after=8)


def build_slides(state, draft: ReportDraft, numbers: list[ReportNumber], keep: list[int],
                 charts: dict[int, ChartSpec], path: Path | None = None, approved_by: str = "the reviewer",
                 sections: list[tuple[str, str, list[int]]] | None = None) -> Path:
    """Write runs/<run_id>/report.pptx (or path) from the approved report and return where it is."""
    learn(state.context)
    deck = Deck(state.run_id)
    run = state.analysis
    title = fill(draft.title, numbers)
    title_slide(deck, title, run.question, approved_by)
    takeaways = [fill(t, numbers) for t in draft.key_takeaways]
    summary_slide(deck, state, title, takeaways, fill(draft.executive_summary, numbers))
    # sections (combined report, separate topics): a divider slide before each topic's findings
    for topic, question, in_section in sections or [("", "", keep)]:
        if topic:
            deck.divider(topic, question, eyebrow="Topic")
        for n in in_section:
            deck.finding += 1
            finding_slide(deck, state, n, charts.get(n))
            split_slide(deck, state, n)
    next_steps_slide(deck, state, [fill(r, numbers) for r in draft.recommendations], keep)
    appendix(deck, state, keep)
    path = path or state.logger.path.parent / "report.pptx"
    buffer = BytesIO()
    deck.prs.save(buffer)
    path.write_bytes(buffer.getvalue())
    return path
