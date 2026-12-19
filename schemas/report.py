"""
schemas/report.py: the agreed shapes for charts and the report (Day 4).

  ChartSpec    which chart to draw for one finding: the chart type, which tool
               result (t1, t2, ...) it draws from, and which columns go on which
               axis. Claude fills it in; code checks it and draws it from the
               real result. Claude never writes chart code and never types a
               number into a chart.
  ChartPlan    Claude's reply to the viz agent: one ChartSpec per finding.
  ReportDraft  the words of the report Claude writes: a title, an executive
               summary and recommendations. Numbers are written as placeholders
               such as {n3}; code swaps in the real, traced value.

The Field descriptions are sent to Claude as part of the schema, so they are
also instructions.
"""

from typing import Literal

from pydantic import BaseModel, Field

ChartType = Literal["bar", "line", "waterfall", "table"]


class ChartSpec(BaseModel):
    finding: int = Field(description="The finding number this chart illustrates (1 = the first finding).")
    chart_type: ChartType = Field(description=(
        "bar: compare categories or two periods. line: a value over time. "
        "waterfall: how parts add up to a change (e.g. a count effect and an average effect, or each "
        "segment's change). table: when no chart helps."
    ))
    source: str = Field(description="The id of the tool result to draw, e.g. 't3'. It must be cited by the finding.")
    x: str = Field(description="Column of that result for the x axis (categories or periods).")
    y: list[str] = Field(description="One or two numeric columns of that result for the y axis. Two = side by side bars.")
    title: str = Field(description="A short chart title that states the point, e.g. 'Pune lost the most revenue'.")


class ChartPlan(BaseModel):
    charts: list[ChartSpec] = Field(description="At most one chart per finding. Skip a finding if no chart helps.")


class ReportDraft(BaseModel):
    title: str = Field(description="The report title, under 12 words, stating the main conclusion.")
    key_takeaways: list[str] = Field(default_factory=list, description=(
        "Exactly three short sentences: the three things a manager must remember, most important first. Each "
        "could be a slide title. Placeholders allowed, no digits."))
    executive_summary: str = Field(description=(
        "3 to 5 sentences for a manager: the answer, the main drivers, what is uncertain. Write every number "
        "as a placeholder from the numbers list, e.g. {n2}. Never type a digit."
    ))
    recommendations: list[str] = Field(description=(
        "2 to 4 concrete next actions, each one sentence and tied to a finding. Placeholders allowed, no digits."
    ))
