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


class PlanStep(BaseModel):
    step: str = Field(description="One sentence: what this step finds out, e.g. 'Size the revenue change, November vs October'.")
    tool: str = Field(default="", description="The tool you expect to use for it, from the tool list.")


class AnalysisPlan(BaseModel):
    question: str = Field(description="The question restated precisely: which metric, which periods, what is compared.")
    steps: list[PlanStep] = Field(description="3 to 6 steps in the order you will take them.")
    analyst_notes: str = Field(default="", description="Leave this empty: the human reviewer fills it in.")


class NumberRef(BaseModel):
    value: float = Field(description="The number as it appears in the tool result (you may round it slightly).")
    label: str = Field(description="What the number is, e.g. 'Pune revenue change, Nov vs Oct (currency)'.")
    evidence: str = Field(description="The id of the tool call whose result contains this number, e.g. 't3'.")


class Finding(BaseModel):
    headline: str = Field(description="One sentence a manager can read on its own.")
    detail: str = Field(description="Two or three sentences of explanation.")
    numbers: list[NumberRef] = Field(description="Every number used in the headline and detail, with its evidence.")
    confidence: Confidence = Field(description=(
        "established: the tool results show it directly. "
        "likely: consistent with the results, but another explanation is possible. "
        "not_established: the data cannot show it either way."
    ))


class AnalysisResult(BaseModel):
    answer: str = Field(description="Two or three sentences that answer the question directly.")
    findings: list[Finding] = Field(description="The findings, most important first.")
    caveats: list[str] = Field(description="Things that limit the conclusions (data gaps, small samples, cleaning choices).")
    not_established: list[str] = Field(description=(
        "Parts of the question the data cannot answer, and why. Say 'I don't know' here rather than guess."
    ))
    next_questions: list[str] = Field(description="Up to three follow-up questions worth investigating.")
    unanswered: list[str] = Field(default_factory=list, description=(
        "Plan steps or analyst instructions you did not get to, for example because you ran out of tool calls. "
        "Copy their wording. Leave empty if you covered everything."
    ))


class ProvenanceIssue(BaseModel):
    """A number in a finding that code could not trace back to a tool result."""

    finding: int          # 1-based finding number
    value: float | str
    evidence: str
    problem: str
    severity: Literal["error", "warning"] = "error"
