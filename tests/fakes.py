"""
tests/fakes.py: a stand-in for Claude, used by the tests.

Tests must be free, fast and give the same result every time, so they never
call the real API. FakeLLM has the same ask() method as core.llm.LLM, but
instead of calling Claude it hands back answers we wrote in advance, and it
remembers every prompt it was sent so a test can check what the agent asked.
(Testers call this a "fake" or a "stub": like a practice dummy in boxing.)
"""

from pydantic import BaseModel


class FakeLLM:
    def __init__(self, answers: list[dict]):
        self.answers = list(answers)  # one canned reply (as a dict) per expected call
        self.prompts: list[str] = []
        self.stages: list[str] = []
        self.total_cost_usd = 0.0

    def ask(self, *, stage: str, system: str, prompt: str, output_schema: type[BaseModel], **_) -> BaseModel:
        self.stages.append(stage)
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError(f"FakeLLM got an unexpected extra call for stage '{stage}'")
        return output_schema.model_validate(self.answers.pop(0))
