"""
schemas/review.py: the agreed shape of Claude's reply when you question a finding.

Claude must commit to one of three verdicts. Only "wrong" may come with a new version
of the finding, and code checks every number in it before you can accept it.

The Field descriptions are sent to Claude as part of the schema, so they are
also instructions.
"""

from typing import Literal

from pydantic import BaseModel, Field

from schemas.analysis import Finding, NumberRef

Verdict = Literal["correct", "wrong", "cannot_tell"]


class ReviewResult(BaseModel):
    verdict: Verdict = Field(description=(
        "correct: the finding holds as written. wrong: a number, a cause, the confidence or the wording is not "
        "supported by the data. cannot_tell: the data cannot settle the reviewer's question."))
    explanation: str = Field(description=(
        "Two to four short sentences that answer the reviewer's question directly. If a number confused them, show "
        "how it is obtained. Third person, plain words, no ids like t3."))
    numbers: list[NumberRef] = Field(default_factory=list, description=(
        "Every number in the explanation, with its evidence, by the same rules as a finding's numbers."))
    corrected_finding: Finding | None = Field(default=None, description=(
        "Only when the verdict is wrong: the complete corrected finding, with every number listed."))
    corrected_answer: str = Field(default="", description=(
        "Only when the correction makes the overall answer wrong: the complete new answer. Otherwise empty."))
    corrected_caveats: list[str] = Field(default_factory=list, description=(
        "Only when the correction makes a data note wrong: the complete new list of data notes. Otherwise empty."))
    other_numbers: list[NumberRef] = Field(default_factory=list, description=(
        "Numbers in corrected_answer or corrected_caveats that no finding lists."))
