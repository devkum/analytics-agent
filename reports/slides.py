"""
reports/slides.py: Export to PowerPoint. No AI here.

Turning an analysis into a deck is the last step every analyst does by hand.
This file does it from the same approved pieces as the HTML report:

  slide 1   title: the approved report title, the question, the run
  slide 2   summary: the KPI cards, the executive summary and the recommendations
  slide 3+  one slide per kept finding: headline, chart, the readable table
            (dashboard/tables.py) with its driver line, and the takeaway
  last      caveats and what the data can't tell us (if there are any)

The charts are real PowerPoint charts, not pictures: drawn from the same tool
result rows as the app's charts, so you can restyle them, and right-click >
Edit Data shows the exact numbers behind them. Nothing here calls Claude, and
every number on the slides is written by the same formatter as the report.

Library: python-pptx, which writes .pptx files from Python. Analogy: recording
a macro that builds the deck, except the macro is code we can test.
"""

from datetime import datetime
from io import BytesIO
from pathlib import Path

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

from agents.report_agent import ReportNumber, fill
from core.formatting import format_value
from dashboard.charts import chart_rows, is_number, series_name, unit_for
from dashboard.tables import SummaryTable, finding_tables, formatted_rows, humanize
from schemas.report import ChartSpec, ReportDraft

# The same colours as the app and the report (dashboard/charts.py), as RGB.
BLUE, ORANGE, RED, GREY = RGBColor(0x25, 0x7D, 0xE0), RGBColor(0xF4, 0x72, 0x30), RGBColor(0xEC, 0x46, 0x47), RGBColor(0x8A, 0x8A, 0x8A)
TEXT, MUTED, LINE = RGBColor(0x19, 0x19, 0x19), RGBColor(0x66, 0x66, 0x66), RGBColor(0xE6, 0xE6, 0xE6)
FONT = "Calibri"
CONFIDENCE = {"established": "Established", "likely": "Likely", "not_established": "Not established"}

WIDTH, HEIGHT = Inches(13.333), Inches(7.5)   # 16:9, PowerPoint's default widescreen size
MARGIN = Inches(0.6)


# ---------------------------------------------------------------------------
# Small drawing helpers
# ---------------------------------------------------------------------------

def add_text(slide, text: str, left, top, width, height, size: int = 14, bold: bool = False,
             color: RGBColor = TEXT, align=PP_ALIGN.LEFT, bullets: list[str] | None = None):
    """A text box. With bullets, each item is its own paragraph starting with a bullet sign."""
    box = slide.shapes.add_textbox(left, top, width, height)
    frame = box.text_frame
    frame.word_wrap = True
    frame.vertical_anchor = MSO_ANCHOR.TOP
    lines = [f"•  {b}" for b in bullets] if bullets is not None else [text]
    for i, line in enumerate(lines):
        p = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        p.alignment = align
        p.space_after = Pt(6)
        run = p.add_run()
        run.text = line
        run.font.size, run.font.bold, run.font.name = Pt(size), bold, FONT
        run.font.color.rgb = color
    return box


def excel_format(values: list, unit: str) -> str:
    """A number format PowerPoint understands that writes values like our formatter: 97.4M, 45.3K, 1,234, -6.3%."""
    if unit == "percent":
        return '0.0"%"'
    biggest = max((abs(v) for v in values if is_number(v)), default=0)
    if biggest >= 1e9:
        return '#,##0.00,,,"B"'
    if biggest >= 1e6:
        return '#,##0.0,,"M"'
    if biggest >= 1e4:
        return '#,##0.0,"K"'
    return "#,##0"


def style_chart(chart, number_format: str, legend: bool, title: str = "", values: list | None = None) -> None:
    chart.font.size, chart.font.name = Pt(11), FONT
    chart.has_title = bool(title)
    if title:
        chart.chart_title.text_frame.text = title
        font = chart.chart_title.text_frame.paragraphs[0].runs[0].font
        font.size, font.bold, font.color.rgb = Pt(13), True, TEXT
    chart.font.color.rgb = MUTED
    chart.has_legend = legend
    if legend:
        chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.TOP, False
    axis = chart.value_axis
    axis.tick_labels.number_format, axis.tick_labels.number_format_is_linked = number_format, False
    axis.has_major_gridlines = True
    axis.major_gridlines.format.line.color.rgb = LINE
    axis.format.line.fill.background()
    if values and all((v or 0) >= 0 for v in values):
        axis.minimum_scale = 0          # bars that start at zero, so their heights compare honestly
    chart.category_axis.format.line.color.rgb = LINE
    chart.category_axis.has_major_gridlines = False
    chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW   # labels below, even under negative bars


def fill_colour(shape_format, colour: RGBColor | None) -> None:
    if colour is None:
        shape_format.fill.background()   # invisible
    else:
        shape_format.fill.solid()
        shape_format.fill.fore_color.rgb = colour


# ---------------------------------------------------------------------------
# Charts: the same ChartSpec and rows as the app, drawn as native PowerPoint charts
# ---------------------------------------------------------------------------

def waterfall_parts(spec: ChartSpec, result, rows: list[dict]) -> tuple[list[str], list[float], list[str]] | None:
    """The bars of a waterfall as (labels, values, kinds), the same steps the app draws."""
    labels = [str(r.get(spec.x)) for r in rows]
    values = [r.get(spec.y[0]) or 0 for r in rows]
    start, end = result.summary.get("total_a"), result.summary.get("total_b")
    if is_number(start) and is_number(end):
        return ([series_name("value_a", result), *labels, series_name("value_b", result)],
                [start, *values, end], ["total", *["step"] * len(values), "total"])
    return [*labels, "Net change"], [*values, sum(values)], [*["step"] * len(values), "total"]


def add_waterfall(slide, spec, result, rows, unit, left, top, width, height):
    """
    PowerPoint's own waterfall chart can't be written from Python, so we use the
    classic Excel trick: a stacked column chart whose bottom series is invisible.
    Each visible bar floats on top of the running total so far.
    """
    labels, values, kinds = waterfall_parts(spec, result, rows)
    running, base, visible = 0.0, [], []
    for v, kind in zip(values, kinds):
        if kind == "total":
            base.append(0.0)
            visible.append(v)
            running = v
        else:
            base.append(min(running, running + v))
            visible.append(abs(v))
            running += v
    if any(b < 0 for b in base) or any(v < 0 for v, k in zip(visible, kinds) if k == "total"):
        return None   # bars that cross zero can't be floated this way; the caller draws plain columns
    data = CategoryChartData()
    data.categories = labels
    data.add_series("base", base)
    data.add_series(spec.y[0], visible)
    chart = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_STACKED, left, top, width, height, data).chart
    style_chart(chart, excel_format(values, unit), legend=False, title=spec.title)
    chart.plots[0].gap_width = 60
    base_series, bars = chart.plots[0].series
    fill_colour(base_series.format, None)
    for i, (v, kind) in enumerate(zip(values, kinds)):
        fill_colour(bars.points[i].format, GREY if kind == "total" else (RED if v < 0 else BLUE))
        label = bars.points[i].data_label
        label.has_text_frame = True
        label.text_frame.text = format_value(v, unit) if kind == "total" else ("+" if v > 0 else "") + format_value(v, unit)
        label.position = XL_LABEL_POSITION.INSIDE_END
        label.font.size, label.font.color.rgb = Pt(10), RGBColor(0xFF, 0xFF, 0xFF)
    return chart


def add_chart(slide, spec: ChartSpec, result, context, left, top, width, height):
    """Draw one checked ChartSpec as a native chart. Returns the chart, or None for a table spec."""
    if spec.chart_type == "table":
        return None
    rows = chart_rows(spec, result)
    unit = unit_for(spec, result, context)
    if spec.chart_type == "waterfall":
        chart = add_waterfall(slide, spec, result, rows, unit, left, top, width, height)
        if chart is not None:
            return chart
        spec = spec.model_copy(update={"chart_type": "bar"})   # fallback: plain columns of the changes

    data = CategoryChartData()
    data.categories = [str(r.get(spec.x)) for r in rows]
    values_all = []
    for col in spec.y:
        values = [r.get(col) if is_number(r.get(col)) else None for r in rows]
        values_all += values
        data.add_series(series_name(col, result), values)
    kind = XL_CHART_TYPE.LINE_MARKERS if spec.chart_type == "line" else XL_CHART_TYPE.COLUMN_CLUSTERED
    chart = slide.shapes.add_chart(kind, left, top, width, height, data).chart
    number_format = excel_format(values_all, unit)
    style_chart(chart, number_format, legend=len(spec.y) > 1, title=spec.title, values=values_all)
    plot = chart.plots[0]
    if spec.chart_type == "line":
        line = plot.series[0].format.line
        line.color.rgb, line.width = BLUE, Pt(2.25)
        return chart
    plot.gap_width = 60
    for series, colour in zip(plot.series, (BLUE, ORANGE)):
        fill_colour(series.format, colour)
        series.invert_if_negative = False
    if len(spec.y) == 1:
        series = plot.series[0]
        if "change" in spec.y[0]:   # a change: falls in red, rises in blue, like the app
            for i, v in enumerate(series.values):
                fill_colour(series.points[i].format, RED if (v or 0) < 0 else BLUE)
        plot.has_data_labels = True
        labels = plot.data_labels
        labels.number_format, labels.number_format_is_linked = number_format, False
        labels.position = XL_LABEL_POSITION.OUTSIDE_END
        labels.font.size = Pt(10)
    return chart


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

def add_table(slide, t: SummaryTable, left, top, width, max_height=None):
    """A readable findings table as a native PowerPoint table, numbers right-aligned, falls in red."""
    rows, cols = len(t.rows) + 1, len(t.header)
    row_height = Inches(0.34)
    shape = slide.shapes.add_table(rows, cols, left, top, width, row_height * rows)
    table = shape.table
    first = Emu(int(width * (0.5 if cols <= 3 else 0.28 if cols <= 5 else 0.22)))
    table.columns[0].width = first
    for c in range(1, cols):
        table.columns[c].width = Emu(int((width - first) / (cols - 1)))
    for r in range(rows):
        values = t.header if r == 0 else t.rows[r - 1]
        for c in range(cols):
            cell = table.cell(r, c)
            fill_colour(cell, RGBColor(0xF5, 0xF5, 0xF5) if r == 0 else RGBColor(0xFF, 0xFF, 0xFF))
            cell.margin_left = cell.margin_right = Inches(0.08)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.RIGHT if t.numeric[c] and c > 0 else PP_ALIGN.LEFT
            run = p.add_run()
            run.text = str(values[c])
            run.font.size, run.font.name, run.font.bold = Pt(11), FONT, r == 0
            negative = r > 0 and t.numeric[c] and str(values[c]).startswith("-")
            run.font.color.rgb = MUTED if r == 0 else (RED if negative else TEXT)
    return shape


def spec_table(spec: ChartSpec, result, context) -> SummaryTable:
    """A 'table' chart spec as a SummaryTable, so it is drawn the same way as the findings tables."""
    rows = formatted_rows(result, context, chart_rows(spec, result)[:10])
    columns = [c for c in result.columns if c != "small_sample"][:6]
    numeric = [any(is_number(r.get(c)) for r in result.rows) for c in columns]
    return SummaryTable(title=spec.title, header=columns, rows=[[str(r.get(c, "")) for c in columns] for r in rows],
                        numeric=numeric, sources=[spec.source])


# ---------------------------------------------------------------------------
# The deck
# ---------------------------------------------------------------------------

def title_slide(prs, title: str, question: str, run_id: str, approved_by: str) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_text(slide, title, MARGIN, Inches(2.3), WIDTH - 2 * MARGIN, Inches(1.6), size=36, bold=True)
    add_text(slide, question, MARGIN, Inches(3.9), WIDTH - 2 * MARGIN, Inches(1.0), size=18, color=MUTED)
    add_text(slide, f"Analytics Agent · run {run_id} · {datetime.now():%d %b %Y} · approved by {approved_by}",
             MARGIN, Inches(6.5), WIDTH - 2 * MARGIN, Inches(0.5), size=11, color=MUTED)


def summary_slide(prs, state, summary: str, recommendations: list[str]) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_text(slide, "Summary", MARGIN, Inches(0.4), WIDTH - 2 * MARGIN, Inches(0.8), size=28, bold=True)
    top = Inches(1.3)
    if state.kpis:
        card_w = (WIDTH - 2 * MARGIN - Inches(0.3) * (len(state.kpis) - 1)) / len(state.kpis)
        for i, k in enumerate(state.kpis):
            left = MARGIN + i * (card_w + Inches(0.3))
            box = slide.shapes.add_shape(1, left, top, card_w, Inches(1.25))   # 1 = rectangle
            fill_colour(box, RGBColor(0xF7, 0xF7, 0xF7))
            box.line.color.rgb = LINE
            box.text_frame.text = ""
            add_text(slide, humanize(k.metric), left + Inches(0.15), top + Inches(0.08), card_w - Inches(0.3), Inches(0.35),
                     size=12, color=MUTED)
            add_text(slide, format_value(k.value_b, k.unit), left + Inches(0.15), top + Inches(0.38),
                     card_w - Inches(0.3), Inches(0.5), size=24, bold=True)
            change = "" if k.pct_change is None else f" · {k.pct_change:+.1f}%"
            add_text(slide, f"{k.period_b}, was {format_value(k.value_a, k.unit)}{change}", left + Inches(0.15),
                     top + Inches(0.85), card_w - Inches(0.3), Inches(0.35), size=11,
                     color=RED if (k.pct_change or 0) < 0 else MUTED)
        top += Inches(1.6)
    half = (WIDTH - 2 * MARGIN - Inches(0.4)) / 2
    add_text(slide, summary, MARGIN, top, half, HEIGHT - top - Inches(0.5), size=15)
    if recommendations:
        add_text(slide, "Recommendations", MARGIN + half + Inches(0.4), top, half, Inches(0.4), size=15, bold=True)
        add_text(slide, "", MARGIN + half + Inches(0.4), top + Inches(0.45), half, HEIGHT - top - Inches(1),
                 size=14, bullets=recommendations)


def finding_slide(prs, state, n: int, spec: ChartSpec | None) -> None:
    run = state.analysis
    f = run.result.findings[n - 1]
    results = run.results_by_id
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_text(slide, f.headline, MARGIN, Inches(0.35), WIDTH - 2 * MARGIN, Inches(1.0), size=24, bold=True)

    tables = finding_tables(f, results, state.context)
    if spec is not None and spec.chart_type == "table":
        tables = [spec_table(spec, results[spec.source], state.context)]
        spec = None
    top, bottom = Inches(1.35), HEIGHT - Inches(1.45)
    # The driver line ("92% of the drop came from fewer orders...") sits under the headline,
    # where it reads as the slide's subtitle and can never collide with a table that grew.
    driver = next((t.driver for t in tables if t.driver), "")
    if driver:
        add_text(slide, driver, MARGIN, top - Inches(0.1), WIDTH - 2 * MARGIN, Inches(0.5), size=15, color=MUTED)
        top += Inches(0.5)
    has_chart = spec is not None
    chart_w = (WIDTH - 2 * MARGIN) * (0.5 if tables else 1.0)
    if has_chart:
        add_chart(slide, spec, results[spec.source], state.context, MARGIN, top, chart_w, bottom - top)
    if tables:
        left = MARGIN + chart_w + Inches(0.3) if has_chart else MARGIN
        add_table(slide, tables[0], left, top + Inches(0.3), WIDTH - MARGIN - left)
    add_text(slide, f.detail, MARGIN, bottom + Inches(0.1), WIDTH - 2 * MARGIN, Inches(0.8), size=13, color=MUTED)
    sources = sorted({r.evidence for r in f.numbers})
    add_text(slide, f"Confidence: {CONFIDENCE[f.confidence]} · numbers traced by code to tool results "
                    f"{', '.join(sources)} · run {state.run_id}",
             MARGIN, HEIGHT - Inches(0.45), WIDTH - 2 * MARGIN, Inches(0.35), size=10, color=MUTED)


def caveats_slide(prs, result) -> None:
    items = [*result.caveats, *[f"Not established: {x}" for x in result.not_established]]
    if not items and not result.next_questions:
        return
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_text(slide, "Caveats and next questions", MARGIN, Inches(0.4), WIDTH - 2 * MARGIN, Inches(0.8), size=28, bold=True)
    half = (WIDTH - 2 * MARGIN - Inches(0.4)) / 2
    if items:
        add_text(slide, "", MARGIN, Inches(1.4), half, Inches(5.5), size=14, bullets=items)
    if result.next_questions:
        add_text(slide, "Worth investigating next", MARGIN + half + Inches(0.4), Inches(1.4), half, Inches(0.4),
                 size=15, bold=True)
        add_text(slide, "", MARGIN + half + Inches(0.4), Inches(1.85), half, Inches(5), size=14,
                 bullets=result.next_questions)


def build_slides(state, draft: ReportDraft, numbers: list[ReportNumber], keep: list[int],
                 charts: dict[int, ChartSpec], path: Path | None = None, approved_by: str = "the reviewer") -> Path:
    """Write runs/<run_id>/report.pptx (or path) from the approved report and return where it is."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = WIDTH, HEIGHT
    run = state.analysis
    title_slide(prs, fill(draft.title, numbers), run.question, state.run_id, approved_by)
    summary_slide(prs, state, fill(draft.executive_summary, numbers), [fill(r, numbers) for r in draft.recommendations])
    for n in keep:
        finding_slide(prs, state, n, charts.get(n))
    caveats_slide(prs, run.result)
    path = path or state.logger.path.parent / "report.pptx"
    buffer = BytesIO()
    prs.save(buffer)
    path.write_bytes(buffer.getvalue())
    return path
