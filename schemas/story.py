"""
schemas/story.py: the storyline Claude proposes for a combined report (Day 6, story mode).

Claude reads every analysis in the run and proposes how they fit together: which
question is the main problem, which findings tell the story and in what order, and
which findings to leave out. Code checks the plan (every finding exists, none is
used twice, every analysis is considered) and you approve or adjust it before
anything is built.
"""

from typing import Literal

from pydantic import BaseModel, Field

ROLES = {"overall": "Overall picture", "driver": "Main driver", "follow_up": "Follow-up", "context": "Context"}


class StoryItem(BaseModel):
    analysis: int = Field(description="The analysis number the finding comes from.")
    finding: int = Field(description="The finding's number within that analysis.")
    role: Literal["overall", "driver", "follow_up", "context"] = Field(description=(
        "overall = the size and shape of the main problem; driver = what caused it; follow_up = a deeper look "
        "that adds to the why; context = background a reader needs."))
    link: str = Field(default="", description=(
        "One short sentence that leads into this finding from the one before, e.g. 'To see whether new sign-ups "
        "or existing accounts drove the Starter loss, we looked at...'. No digits. Empty for the first finding."))


class StoryGroup(BaseModel):
    topic: str = Field(description="A short name for this story, 2 to 4 words, e.g. 'Revenue decline'. Used as a tab name.")
    question: str = Field(description="The question this story answers, in plain words.")
    items: list[StoryItem] = Field(description="The findings in reading order: the main problem first, then follow-ups.")


class DroppedFinding(BaseModel):
    analysis: int
    finding: int
    reason: str = Field(description="One sentence: why it does not help answer the story's question.")


class StoryPlan(BaseModel):
    relationship: Literal["one_story", "separate_topics"] = Field(description=(
        "one_story when the analyses answer one question together (a main question and its follow-ups); "
        "separate_topics when they answer unrelated questions."))
    main_analysis: int = Field(description=(
        "The analysis that asks the main question. Not always the first: a follow-up can hold the real answer."))
    title: str = Field(description="The combined report's title, under 12 words, stating the main conclusion. No digits.")
    summary: str = Field(description=(
        "3 to 5 sentences that tell the whole story in order: the problem, what drove it, what the follow-ups "
        "showed, what is still uncertain. No digits: the numbers are on the finding slides."))
    groups: list[StoryGroup] = Field(description="One group for one_story; one group per topic for separate_topics.")
    dropped: list[DroppedFinding] = Field(default_factory=list, description=(
        "Findings left out because they don't add to the story's question. A finding that rules something out "
        "(e.g. 'sign-ups did not fall') usually belongs in the story as a follow_up, not here."))
