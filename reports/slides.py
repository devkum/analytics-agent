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

Design rules (the same as the app's charts, dashboard/charts.py):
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

from datetime import datetime
from io import BytesIO
from pathlib import Path

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

from agents.report_agent import ReportNumber, fill
from core.formatting import format_change, format_period, format_value
from core.naming import learn, words
from dashboard.charts import bridge, bridge_range, chart_rows, is_change, is_number, series_name, unit_for
from dashboard.tables import SummaryTable, finding_tables, formatted_rows, humanize
from schemas.report import ChartSpec, ReportDraft


def rgb(hex_colour: str) -> RGBColor:
    return RGBColor.from_string(hex_colour.lstrip("#").upper())


# The same palette as dashboard/charts.py
NAVY, SLATE, LIGHT, ACCENT = rgb("1F3A5F"), rgb("8C9BAB"), rgb("C5CED8"), rgb("C8502D")
TEXT, MUTED, LINE, PANEL, WHITE = rgb("191919"), rgb("5F6B7A"), rgb("E5E8EC"), rgb("F3F5F7"), rgb("FFFFFF")
ICE = rgb("C9D6E6")   # light text on the navy title slide
FONT = "Calibri"
CONFIDENCE = {"established": "Established", "likely": "Likely", "not_established": "Not established"}

WIDTH, HEIGHT = Inches(13.333), Inches(7.5)   # 16:9, PowerPoint's default widescreen size
MARGIN = Inches(0.6)
TITLE_TOP, TITLE_H = Inches(0.45), Inches(1.0)
BODY_TOP = Inches(1.95)
FOOTER_TOP = HEIGHT - Inches(0.5)
CONTENT_W = WIDTH - 2 * MARGIN
LEFT_W = Inches(7.6)                           # the chart column on a finding slide
RIGHT_X = MARGIN + LEFT_W + Inches(0.4)
RIGHT_W = WIDTH - MARGIN - RIGHT_X


# ---------------------------------------------------------------------------
# Small drawing helpers
# ---------------------------------------------------------------------------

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
             anchor=MSO_ANCHOR.TOP, space_after: int = 6, margin: bool = False):
    """A text box. With bullets, each item is its own bulleted paragraph."""
    box = slide.shapes.add_textbox(left, top, width, height)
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
        run.font.size, run.font.bold, run.font.name = Pt(size), bold, FONT
        run.font.color.rgb = color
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
    """A plain tinted box with no outline: how cards are set apart (no edge stripes)."""
    box = flat(slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, left, top, width, height))
    fill_colour(box, colour)
    box.line.fill.background()
    box.shadow.inherit = False
    return box


def chip(slide, text: str, left, top, colour: RGBColor = NAVY):
    """A small rounded label, e.g. the confidence of a finding."""
    width = Inches(0.25 + 0.085 * len(text))
    box = flat(slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, Inches(0.3)))
    fill_colour(box, None)
    box.line.color.rgb, box.line.width = colour, Pt(1)
    box.shadow.inherit = False
    frame = box.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    p = frame.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = text
    run.font.size, run.font.bold, run.font.name, run.font.color.rgb = Pt(10), True, FONT, colour
    return box


def number_badge(slide, n: int, left, top, size=Inches(0.42)):
    """A navy circle with a white number, for numbered takeaways and next steps."""
    dot = flat(slide.shapes.add_shape(MSO_SHAPE.OVAL, left, top, size, size))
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
    run.font.size, run.font.bold, run.font.name, run.font.color.rgb = Pt(14), True, FONT, WHITE


def no_period(text: str) -> str:
    """Slide titles never end with a full stop."""
    return text.strip().rstrip(".")


class Deck:
    """The presentation plus a page counter, so every content slide gets the same title, footer and number."""

    def __init__(self, run_id: str):
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = WIDTH, HEIGHT
        self.run_id = run_id
        self.page = 0

    def blank(self):
        self.page += 1
        return self.prs.slides.add_slide(self.prs.slide_layouts[6])

    def content(self, title: str, source: str = ""):
        """A content slide: the action title at the same place on every slide, the footer and page number."""
        slide = self.blank()
        add_text(slide, no_period(title), MARGIN, TITLE_TOP, CONTENT_W, TITLE_H, size=26, bold=True, color=NAVY,
                 anchor=MSO_ANCHOR.BOTTOM, space_after=0)
        footer = source or f"Source: Analytics Agent, run {self.run_id}"
        add_text(slide, footer, MARGIN, FOOTER_TOP, CONTENT_W - Inches(0.8), Inches(0.3), size=10, color=MUTED)
        add_text(slide, str(self.page), WIDTH - MARGIN - Inches(0.6), FOOTER_TOP, Inches(0.6), Inches(0.3),
                 size=10, color=MUTED, align=PP_ALIGN.RIGHT)
        return slide

    def divider(self, title: str, subtitle: str = ""):
        """A navy section slide (used for the title and the appendix)."""
        slide = self.blank()
        background = slide.background.fill
        background.solid()
        background.fore_color.rgb = NAVY
        add_text(slide, no_period(title), MARGIN, Inches(2.2), CONTENT_W, Inches(1.9), size=38, bold=True,
                 color=WHITE, anchor=MSO_ANCHOR.BOTTOM, space_after=0)
        if subtitle:
            add_text(slide, subtitle, MARGIN, Inches(4.3), CONTENT_W, Inches(1.2), size=18, color=ICE)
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
    return " ".join(format_period(text, "day").split()[:2])


def gap_width(n: int) -> int:
    """Space between bars, as % of a bar's width: wider gaps (slimmer bars) when there are few bars."""
    return 220 if n <= 2 else 150 if n <= 4 else 80


def quiet_chart(chart, legend: bool = False, value_axis: bool = False) -> None:
    """The house chart style: small grey axis text, no chart title (the slide title says it), no clutter."""
    chart.font.size, chart.font.name = Pt(11), FONT
    chart.font.color.rgb = MUTED
    chart.has_title = False
    chart.has_legend = legend
    if legend:
        chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.TOP, False
        chart.legend.font.size = Pt(11)
    axis = chart.value_axis
    axis.visible = value_axis
    axis.has_major_gridlines = value_axis
    if value_axis:
        axis.major_gridlines.format.line.color.rgb = LINE
    axis.format.line.fill.background()
    chart.category_axis.format.line.color.rgb = LINE
    chart.category_axis.has_major_gridlines = False
    chart.category_axis.tick_labels.font.size = Pt(11)
    chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW   # labels below, even under negative bars


def label_font(label, colour: RGBColor = TEXT, size: int = 11, bold: bool = False) -> None:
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
    chart = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_STACKED, left, top, width, height, data).chart
    quiet_chart(chart)
    chart.value_axis.minimum_scale, chart.value_axis.maximum_scale = lo, hi + cap
    plot = chart.plots[0]
    plot.gap_width, plot.overlap = 50, 100
    base_series, visible, labels = plot.series
    fill_colour(base_series.format, None)
    fill_colour(labels.format, None)
    for i, b in enumerate(bars):
        colour = NAVY if b["kind"] == "total" else ACCENT if b["key"] else SLATE
        fill_colour(visible.points[i].format, colour)
        dl = labels.points[i].data_label
        dl.has_text_frame = True
        dl.text_frame.text = format_value(b["value"], unit) if b["kind"] == "total" else format_change(b["value"], unit)
        dl.position = XL_LABEL_POSITION.INSIDE_BASE
        label_font(dl, ACCENT if b["key"] else TEXT, bold=b["kind"] == "total" or b["key"])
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
    chart = slide.shapes.add_chart(kind, left, top, width, height, data).chart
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
            label_font(dl, ACCENT, bold=True)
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
            fill_colour(series.points[k].format, colour)
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.number_format, labels.number_format_is_linked = number_format, False
    labels.position = XL_LABEL_POSITION.OUTSIDE_END
    label_font(labels, TEXT, size=10 if two else 11)
    if not two and values_all and all((v or 0) >= 0 for v in values_all):
        chart.value_axis.minimum_scale = 0   # bars start at zero, so their heights compare honestly
    return chart, ""


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

def add_table(slide, t: SummaryTable, left, top, width, size: int = 12):
    """A readable findings table as a native PowerPoint table: thin rules, numbers right-aligned, falls in red."""
    rows, cols = len(t.rows) + 1, len(t.header)
    row_height = Inches(0.34)
    shape = slide.shapes.add_table(rows, cols, left, top, width, row_height * rows)
    table = shape.table
    tbl_pr = shape._element.graphic.graphicData.tbl.tblPr
    style = tbl_pr.find(qn("a:tableStyleId"))
    if style is not None:
        style.text = "{5940675A-B579-460E-94D1-54222C63F5DA}"   # "No Style, Table Grid": no banding or colours
    first = Emu(int(width * (0.34 if cols <= 4 else 0.24)))
    table.columns[0].width = first
    for c in range(1, cols):
        table.columns[c].width = Emu(int((width - first) / (cols - 1)))
    total_row = rows - 1 if t.rows and t.rows[-1][0] == "Total" else None
    for r in range(rows):
        table.rows[r].height = row_height
        values = t.header if r == 0 else t.rows[r - 1]
        for c in range(cols):
            cell = table.cell(r, c)
            fill_colour(cell, PANEL if r == 0 else WHITE)
            cell.margin_left = cell.margin_right = Inches(0.08)
            cell.margin_top = cell.margin_bottom = Inches(0.03)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.RIGHT if t.numeric[c] and c > 0 else PP_ALIGN.LEFT
            run = p.add_run()
            run.text = str(values[c])
            run.font.size, run.font.name = Pt(size), FONT
            run.font.bold = r == 0 or r == total_row
            negative = r > 0 and t.numeric[c] and str(values[c]).startswith("-")
            run.font.color.rgb = MUTED if r == 0 else (ACCENT if negative else TEXT)
    return shape


def spec_table(spec: ChartSpec, result, context) -> SummaryTable:
    """A 'table' chart spec as a SummaryTable, so it is drawn the same way as the findings tables."""
    rows = formatted_rows(result, context, chart_rows(spec, result)[:10])
    columns = [c for c in result.columns if c != "small_sample"][:6]
    numeric = [any(is_number(r.get(c)) for r in result.rows) for c in columns]
    return SummaryTable(title=spec.title, header=[humanize(c) for c in columns],
                        rows=[[str(r.get(c, "")) for c in columns] for r in rows], numeric=numeric, sources=[spec.source])


# ---------------------------------------------------------------------------
# The slides
# ---------------------------------------------------------------------------

def title_slide(deck: Deck, title: str, question: str, approved_by: str) -> None:
    slide = deck.divider(title, question)
    add_text(slide, f"{datetime.now():%d %B %Y}  ·  Analytics Agent  ·  reviewed and approved by {approved_by}",
             MARGIN, HEIGHT - Inches(0.9), CONTENT_W, Inches(0.4), size=12, color=ICE)


def summary_slide(deck: Deck, state, title: str, takeaways: list[str], summary: str) -> None:
    slide = deck.content(title)
    left_w = Inches(7.7) if state.kpis else CONTENT_W
    top = BODY_TOP
    add_text(slide, "Executive summary", MARGIN, top, left_w, Inches(0.35), size=13, bold=True, color=MUTED)
    top += Inches(0.5)
    for i, t in enumerate(takeaways[:3], start=1):
        number_badge(slide, i, MARGIN, top)
        add_text(slide, t, MARGIN + Inches(0.6), top + Inches(0.02), left_w - Inches(0.6), Inches(0.85),
                 size=16, bold=True, color=TEXT)
        top += Inches(0.95)
    if summary:
        add_text(slide, summary, MARGIN, top + Inches(0.1), left_w, FOOTER_TOP - top - Inches(0.2),
                 size=13 if takeaways else 16, color=MUTED if takeaways else TEXT)
    if state.kpis:
        x = MARGIN + left_w + Inches(0.5)
        w = WIDTH - MARGIN - x
        k0 = state.kpis[0]
        add_text(slide, f"{format_period(k0.period_b)} vs {format_period(k0.period_a)}", x, BODY_TOP, w,
                 Inches(0.35), size=13, bold=True, color=MUTED)
        card_h, y = Inches(1.0), BODY_TOP + Inches(0.5)
        for k in state.kpis[:4]:
            panel(slide, x, y, w, card_h)
            add_text(slide, humanize(k.metric), x + Inches(0.2), y + Inches(0.1), w - Inches(0.4), Inches(0.3),
                     size=11, color=MUTED)
            add_text(slide, format_value(k.value_b, k.unit), x + Inches(0.2), y + Inches(0.36), w * 0.5,
                     Inches(0.5), size=24, bold=True, color=NAVY)
            change = "" if k.pct_change is None else format_change(k.pct_change, "percent")
            add_text(slide, change, x + w * 0.5, y + Inches(0.38), w * 0.5 - Inches(0.2), Inches(0.3), size=14,
                     bold=True, align=PP_ALIGN.RIGHT, color=ACCENT if (k.pct_change or 0) < 0 else NAVY, space_after=0)
            add_text(slide, f"was {format_value(k.value_a, k.unit)}", x + w * 0.5, y + Inches(0.66),
                     w * 0.5 - Inches(0.2), Inches(0.25), size=11, align=PP_ALIGN.RIGHT, color=MUTED, space_after=0)
            y += card_h + Inches(0.15)


def finding_slide(deck: Deck, state, n: int, spec: ChartSpec | None) -> None:
    run = state.analysis
    f = run.result.findings[n - 1]
    results = run.results_by_id
    sources = ", ".join(sorted({r.evidence for r in f.numbers}))
    slide = deck.content(f.headline, source=f"Source: Analytics Agent, run {state.run_id}. Every number traced by "
                                            f"code to tool results {sources or 'n/a'}.")
    tables = finding_tables(f, results, state.context)
    if spec is not None and spec.chart_type == "table":
        tables = [spec_table(spec, results[spec.source], state.context)]
        spec = None
    # The code-written takeaway ("Revenue fell 6.4%. Pune alone took 9.9 pts off...") under the title.
    driver = next((t.driver for t in tables if t.driver), "")
    top = BODY_TOP - Inches(0.25)
    if driver:
        add_text(slide, driver, MARGIN, top, CONTENT_W, Inches(0.7), size=15, color=MUTED)
        top += Inches(0.8)
    else:
        top += Inches(0.15)
    bottom = FOOTER_TOP - Inches(0.2)
    note = ""
    if spec is not None:
        drawn = add_chart(slide, spec, results[spec.source], state.context, MARGIN, top, bottom - top)
        note = drawn[1] if drawn else ""
    elif tables:
        add_table(slide, tables[0], MARGIN, top + Inches(0.1), LEFT_W)
        note = tables[0].note
    if note:
        add_text(slide, note, MARGIN, bottom - Inches(0.05), LEFT_W, Inches(0.3), size=10, color=MUTED)

    # Right column: what it means, how sure we are, and what would settle it.
    y = top
    panel(slide, RIGHT_X - Inches(0.2), y, RIGHT_W + Inches(0.2), bottom - y)
    x, w = RIGHT_X + Inches(0.05), RIGHT_W - Inches(0.25)
    y += Inches(0.2)
    add_text(slide, "What it means", x, y, w, Inches(0.3), size=12, bold=True, color=NAVY)
    y += Inches(0.4)
    detail_h = Inches(2.2) if f.next_check else Inches(3.0)
    add_text(slide, f.detail, x, y, w, detail_h, size=14, color=TEXT)
    y += detail_h + Inches(0.1)
    if f.next_check:
        add_text(slide, "To settle it", x, y, w, Inches(0.3), size=12, bold=True, color=NAVY)
        add_text(slide, f.next_check, x, y + Inches(0.35), w, Inches(0.9), size=13, color=TEXT)
    chip(slide, CONFIDENCE[f.confidence], x, bottom - Inches(0.5),
         colour=NAVY if f.confidence == "established" else ACCENT if f.confidence == "likely" else MUTED)


def split_slide(deck: Deck, state, n: int) -> None:
    """
    Day 6 (Devansh's rule): after a finding that splits a change by segment, one slide that answers
    the two questions every reader asks next, side by side:
      "Where the losses came from"  |  "Where the gains came from"
    The action title is written by code from the bigger side, e.g. "95% of the revenue lost came from Pune".
    """
    run = state.analysis
    f = run.result.findings[n - 1]
    tables = [t for t in finding_tables(f, run.results_by_id, state.context) if t.kind]
    if not tables:
        return
    result = run.results_by_id[tables[0].sources[0]]
    fell = (result.summary.get("total_change") or 0) < 0
    lead = next((t for t in tables if t.kind == ("losses" if fell else "gains")), tables[0])
    metric = words(result.args["metric"])
    top_seg, top_share = lead.rows[0][0], lead.rows[0][2]
    word = "lost" if lead.kind == "losses" else "gained"
    title = (f"All of the {metric} {word} came from {top_seg}" if top_share == "100%"
             else f"{top_share} of the {metric} {word} came from {top_seg}")
    slide = deck.content(title, source=f"Source: Analytics Agent, run {state.run_id}. Shares traced by code to "
                                       f"tool result {tables[0].sources[0]}.")
    ordered = sorted(tables, key=lambda t: t.kind != lead.kind)
    half = (CONTENT_W - Inches(0.5)) / 2
    for i, t in enumerate(ordered):
        x = MARGIN + i * (half + Inches(0.5))
        add_text(slide, t.title, x, BODY_TOP - Inches(0.1), half, Inches(0.35), size=14, bold=True,
                 color=NAVY if t is lead else MUTED)
        add_table(slide, t, x, BODY_TOP + Inches(0.4), half, size=12)
        rows = len(t.rows) + 1
        add_text(slide, t.note, x, BODY_TOP + Inches(0.5) + Inches(0.34) * rows, half, Inches(0.6), size=10,
                 color=MUTED)


def next_steps_slide(deck: Deck, state, recommendations: list[str], keep: list[int]) -> None:
    result = state.analysis.result
    checks = [result.findings[n - 1].next_check for n in keep if result.findings[n - 1].next_check]
    questions = list(dict.fromkeys([*checks, *result.next_questions]))[:5]
    if not recommendations and not questions:
        return
    slide = deck.content("Recommended next steps")
    left_w = Inches(7.4) if questions else CONTENT_W
    y = BODY_TOP
    for i, r in enumerate(recommendations[:4], start=1):
        panel(slide, MARGIN, y, left_w, Inches(0.95))
        number_badge(slide, i, MARGIN + Inches(0.2), y + Inches(0.26))
        add_text(slide, r, MARGIN + Inches(0.85), y, left_w - Inches(1.05), Inches(0.95), size=15, color=TEXT,
                 anchor=MSO_ANCHOR.MIDDLE, space_after=0)
        y += Inches(1.1)
    if questions:
        x = MARGIN + left_w + Inches(0.5)
        w = WIDTH - MARGIN - x
        add_text(slide, "Open questions to check", x, BODY_TOP, w, Inches(0.35), size=13, bold=True, color=MUTED)
        add_text(slide, "", x, BODY_TOP + Inches(0.5), w, FOOTER_TOP - BODY_TOP - Inches(0.7), size=14,
                 bullets=questions, space_after=10)


def appendix(deck: Deck, state, keep: list[int]) -> None:
    run = state.analysis
    deck.divider("Appendix", "Supporting tables, data notes and how the numbers were produced")
    # Supporting tables: up to two per slide, each under its own small title.
    tables = [(n, t) for n in keep for t in finding_tables(run.result.findings[n - 1], run.results_by_id, state.context)
              if not t.kind]   # the losses and gains tables have their own slide
    for i in range(0, len(tables), 2):
        slide = deck.content("Supporting tables")
        y = BODY_TOP
        for n, t in tables[i:i + 2]:
            add_text(slide, f"Finding {keep.index(n) + 1}: {t.title}", MARGIN, y, CONTENT_W, Inches(0.3), size=13,
                     bold=True, color=NAVY)
            rows = min(len(t.rows), 7)
            shown = SummaryTable(title=t.title, header=t.header, rows=t.rows[:rows], numeric=t.numeric)
            add_table(slide, shown, MARGIN, y + Inches(0.4), CONTENT_W, size=11)
            y += Inches(0.4) + Inches(0.34) * (rows + 1) + Inches(0.35)
            if t.note:
                add_text(slide, t.note, MARGIN, y - Inches(0.3), CONTENT_W, Inches(0.3), size=10, color=MUTED)
    # Data notes and method.
    notes = [*run.result.caveats, *[f"Not established: {x}" for x in run.result.not_established]]
    slide = deck.content("Data notes and method")
    half = (CONTENT_W - Inches(0.5)) / 2
    add_text(slide, "Data notes", MARGIN, BODY_TOP, half, Inches(0.35), size=13, bold=True, color=MUTED)
    add_text(slide, "", MARGIN, BODY_TOP + Inches(0.5), half, Inches(4.2), size=13,
             bullets=notes or ["No limitations were recorded."], space_after=8)
    x = MARGIN + half + Inches(0.5)
    add_text(slide, "How the numbers were produced", x, BODY_TOP, half, Inches(0.35), size=13, bold=True, color=MUTED)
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
    add_text(slide, "", x, BODY_TOP + Inches(0.5), half, Inches(4.2), size=13, bullets=method, space_after=8)


def build_slides(state, draft: ReportDraft, numbers: list[ReportNumber], keep: list[int],
                 charts: dict[int, ChartSpec], path: Path | None = None, approved_by: str = "the reviewer") -> Path:
    """Write runs/<run_id>/report.pptx (or path) from the approved report and return where it is."""
    learn(state.context)
    deck = Deck(state.run_id)
    run = state.analysis
    title = fill(draft.title, numbers)
    title_slide(deck, title, run.question, approved_by)
    takeaways = [fill(t, numbers) for t in draft.key_takeaways]
    summary_slide(deck, state, title, takeaways, fill(draft.executive_summary, numbers))
    for n in keep:
        finding_slide(deck, state, n, charts.get(n))
        split_slide(deck, state, n)
    next_steps_slide(deck, state, [fill(r, numbers) for r in draft.recommendations], keep)
    appendix(deck, state, keep)
    path = path or state.logger.path.parent / "report.pptx"
    buffer = BytesIO()
    deck.prs.save(buffer)
    path.write_bytes(buffer.getvalue())
    return path
