"""
tests/fakes.py: a stand-in for Claude, used by the tests.

Tests must be free, fast and give the same result every time, so they never
call the real API. FakeLLM has the same ask() and chat() methods as
core.llm.LLM, but instead of calling Claude it hands back answers we wrote in
advance, and it remembers every prompt it was sent so a test can check what the
agent asked. (Testers call this a "fake" or a "stub": like a practice dummy in boxing.)

For the agent loop (chat), each scripted turn is a list of blocks made with
text("...") and tool("name", {...}), or a function that looks at the
conversation so far and returns such a list.
"""

import itertools
from types import SimpleNamespace

from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock
from pydantic import BaseModel

from core.llm import BudgetExceeded

_ids = itertools.count(1)


def text(words: str) -> BetaTextBlock:
    return BetaTextBlock(type="text", text=words)


def tool(name: str, args: dict) -> BetaToolUseBlock:
    return BetaToolUseBlock(type="tool_use", id=f"toolu_{next(_ids)}", name=name, input=args)


class FakeLLM:
    def __init__(self, answers: list[dict] | None = None, turns: list | None = None,
                 cost_per_call: float = 0.0, budget_usd: float = 1.0):
        self.answers = list(answers or [])  # one canned reply (as a dict) per expected ask() call
        self.turns = list(turns or [])      # one scripted reply per expected chat() call
        self.prompts: list[str] = []
        self.stages: list[str] = []
        self.chat_requests: list[dict] = []
        self.cost_per_call = cost_per_call
        self.budget_usd = budget_usd
        self.total_cost_usd = 0.0
        self.cost_by_stage: dict[str, float] = {}
        self.saved_by_cache_usd = 0.0
        self.calls = 0

    # The same cost meter as the real LLM, with a fixed cost per call.
    @property
    def budget_share_used(self) -> float:
        return self.total_cost_usd / self.budget_usd

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.budget_usd - self.total_cost_usd)

    def _spend(self, stage: str) -> None:
        if self.total_cost_usd >= self.budget_usd:
            raise BudgetExceeded(f"This run has spent ${self.total_cost_usd:.2f} of its ${self.budget_usd:.2f} budget.")
        self.calls += 1
        self.total_cost_usd += self.cost_per_call
        self.cost_by_stage[stage] = self.cost_by_stage.get(stage, 0.0) + self.cost_per_call

    def ask(self, *, stage: str, system: str, prompt: str, output_schema: type[BaseModel], **_) -> BaseModel:
        self._spend(stage)
        self.stages.append(stage)
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError(f"FakeLLM got an unexpected extra call for stage '{stage}'")
        return output_schema.model_validate(self.answers.pop(0))

    def chat(self, *, stage: str, system: str, messages: list, tools: list, model: str = "fake", **_):
        self._spend(stage)
        self.stages.append(stage)
        self.chat_requests.append({"system": system, "messages": list(messages), "tools": tools, "model": model})
        if not self.turns:
            raise AssertionError("FakeLLM got an unexpected extra chat turn")
        turn = self.turns.pop(0)
        blocks = turn(messages) if callable(turn) else turn
        stop = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
        return SimpleNamespace(content=blocks, stop_reason=stop, model=model)
