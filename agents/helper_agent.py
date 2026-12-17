"""
agents/helper_agent.py: the "Ask Claude" box at each checkpoint (Day 5).

A read-only helper for clarifying questions while you review: "Is my metric
additive?", "Why would excluding these rows change revenue?". It answers on
Haiku (well under a cent per question, and it shows in the cost meter) with the
checkpoint's current content and the glossary as context.

It never edits anything: it returns text and nothing else, and the app shows
that text. You still make every change yourself. Analogy: asking a colleague
over your shoulder, who can point at the screen but can't touch the keyboard.
"""

from pydantic import BaseModel, Field

from core import glossary
from core.llm import load_prompt


class HelpAnswer(BaseModel):
    answer: str = Field(description="The answer, plain English, at most 120 words.")


def ask_about_page(question: str, checkpoint: str, page_text: str, llm, logger=None) -> str:
    """One Haiku call: the question, answered from the page content and the glossary only."""
    prompt = (f"Page: {checkpoint}\n\nWhat the analyst sees on the page:\n{page_text}\n\n"
              f"Glossary:\n{glossary.as_text()}\n\nThe analyst's question: {question}")
    reply = llm.ask(stage="ask_claude", system=load_prompt("ask_claude"), prompt=prompt, output_schema=HelpAnswer,
                    max_tokens=1000)
    if logger:
        logger.log("ask_claude", checkpoint=checkpoint, question=question, answer=reply.answer)
    return reply.answer
