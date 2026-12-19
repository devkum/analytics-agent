"""
schemas/analysis.py: the agreed shapes for the analytics agent (Day 3).

  AnalysisPlan    the 3-6 steps Claude intends to take for your question.
                  You review and edit it at checkpoint 3 before any tool runs,
                  and can add your own instructions in analyst_notes (things
                  you know from the business that Claude doesn't).
  AnalysisResult  what Claude hands in at the end through the submit_findings
                  tool: a direct answer, findings, caveats, and what the data
                  can't tell us.
  Finding         one finding. Every number in it is listed in `numbers` with
                  the id of the tool call (t1, t2, ...) that produced it, so code
                  can check the number really is in that result.

The Field descriptions are sent to Claude as part of the schema, so they are
also instructions.
"""

from typing import Literal

from pydantic import BaseModel, Field

Confidence = Literal["established", "likely", "not_established"]

# Day 6: what kind of question it is decides how the answer is explained and charted.
#   driver      why did X change?        -> a bridge (waterfall) from old to new, the main driver, its cause
#   comparison  how do A, B, C compare?  -> a ranking (sorted bars)
#   trend       how has X moved?         -> a line with its turning point called out
#   snapshot    what does X look like?   -> the biggest parts and their shares
QuestionType = Literal["driver", "comparison", "trend", "snapshot"]
QUESTION_TYPES = {
    "driver": "Why did something change? (bridge chart, main driver, cause)",
    "comparison": "How do groups compare? (ranking)",
    "trend": "How has something moved over time? (line, turning points)",
    "snapshot": "What does something look like now? (biggest parts)",
}


# Day 7: the statistical lens. Which checks the analysis runs, chosen at the plan step by question type,
# so statistics answer the question instead of fishing for something "significant".
Check = Literal["is_it_real", "calendar", "mix_vs_rate", "outliers", "expected_range", "unusual_points",
                "distribution", "concentration", "correlation", "cohorts", "active_users", "funnel"]
CHECKS = {
    "is_it_real": "Is the change bigger than normal random variation? (check_change)",
    "calendar": "How much is just the calendar: 31 vs 30 days, weekdays? (calendar_check)",
    "mix_vs_rate": "Did an average move because the mix of groups shifted? (mix_vs_rate)",
    "outliers": "Does the answer hold without a few extreme values? (outlier_effect)",
    "expected_range": "Is the value outside its normal range? (expected_range)",
    "unusual_points": "Which days or weeks stand out? (unusual_points)",
    "distribution": "What does the spread look like; is the median fairer than the average? (distribution)",
    "concentration": "How few segments make most of the total? (pareto)",
    "correlation": "Do two metrics move together? Never proof of cause. (correlation)",
    "cohorts": "Do customers who started at different times stay at different rates? (retention_cohort)",
    "active_users": "How many active users or accounts, new vs returning? (active_users)",
    "funnel": "Where do people drop out between steps? (funnel)",
}


class PlanStep(BaseModel):
    step: str = Field(description="One sentence: what this step finds out, e.g. 'Size the revenue change, November vs October'.")
    tool: str = Field(default="", description="The tool you expect to use for it, from the tool list.")


class AnalysisPlan(BaseModel):
    question: str = Field(description="The question restated precisely: which metric, which periods, what is compared.")
    question_type: QuestionType = Field(default="driver", description=(
        "driver: why did something change. comparison: how do groups compare. "
        "trend: how has something moved over time. snapshot: what does something look like now."))
    steps: list[PlanStep] = Field(description="3 to 6 steps in the order you will take them.")
    checks: list[Check] = Field(default_factory=list, description=(
        "The statistical checks this question needs, at most 3, chosen by question type (see the instructions). "
        "Each one is run on the main change or the main driver only, never on everything."))
    analyst_notes: str = Field(default="", description="Leave this empty: the human reviewer fills it in.")


class NumberRef(BaseModel):
    value: float = Field(description="The number as it appears in the tool result (you may round it slightly).")
    label: str = Field(description="What the number is, e.g. 'Pune revenue change, Nov vs Oct (currency)'.")
    evidence: str = Field(description="The id of the tool call whose result contains this number, e.g. 't3'.")


class Finding(BaseModel):
    headline: str = Field(description=(
        "The conclusion in one sentence a manager can repeat: the 'so what', not a description of a table. "
        "Third person, never 'I' or 'we'."))
    detail: str = Field(description=(
        "Two or three sentences: the mechanism or cause, and the evidence that supports it. Do not restate "
        "the table; add what it cannot show."))
    numbers: list[NumberRef] = Field(description="Every number used in the headline and detail, with its evidence.")
    confidence: Confidence = Field(description=(
        "established: the tool results show it directly. "
        "likely: consistent with the results, but another explanation is possible. "
        "not_established: the data cannot show it either way."
    ))
    next_check: str = Field(default="", description=(
        "For likely or not_established findings: the one specific check that would settle it, e.g. 'Ask the "
        "delivery team whether DP03 changed its service in late October'. Empty if established."))


class AnalysisResult(BaseModel):
    answer: str = Field(description="Two or three sentences that answer the question directly.")
    findings: list[Finding] = Field(description="The findings, most important first.")
    caveats: list[str] = Field(description=(
        "Data notes: short neutral statements of what limits the conclusions (data gaps, small samples, cleaning "
        "choices, a check that could not be run). Third person, e.g. 'Order counts by partner are not in the data.'"))
    not_established: list[str] = Field(description=(
        "Parts of the question the data cannot answer, why, and what data would answer them. Say plainly that the "
        "data cannot show it rather than guess."
    ))
    next_questions: list[str] = Field(description="Up to three follow-up questions worth investigating.")
    unanswered: list[str] = Field(default_factory=list, description=(
        "Plan steps or analyst instructions you did not get to, for example because you ran out of tool calls. "
        "Copy their wording. Leave empty if you covered everything."
    ))


class ProvenanceIssue(BaseModel):
    """A number in a finding that code could not trace back to a tool result (or, Day 6, a writing problem)."""

    finding: int          # 1-based finding number
    value: float | str
    evidence: str
    problem: str
    severity: Literal["error", "warning"] = "error"
