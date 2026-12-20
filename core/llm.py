"""
core/llm.py: the ONE place that talks to Claude.

Every AI step in the project (semantic layer, data quality explanations,
cleaning SQL, the analytics agent, charts, the report) calls Claude through ask() below, so
these things are written once instead of in every agent:

  1. Load the API key from the .env file, with a clear message if it's missing.
  2. Send the prompt and ask for a reply in an exact shape (a Pydantic model).
  3. If the reply doesn't fit that shape, ask once more, telling Claude what was wrong.
  4. Log every call: which step, which model, tokens used, estimated cost, time taken.
  5. Keep a running cost meter for the run, per stage, and refuse to
     call Claude once the run's budget cap is used up.
  6. chat(): one turn of a multi-turn conversation with tools, for the
     analytics agent, with prompt caching switched on.

Analogy: a single, well-trained receptionist who places every call to an
outside consultant, keeps the phone log, and sends back any answer that
isn't filled in on the right form.

Words used below:
  prompt          the text instructions we send to Claude
  system prompt   standing instructions ("you are a data analyst...") sent with every prompt
  token           the unit Claude reads and writes in, roughly 3/4 of a word; you pay per token
  structured output  asking the API to reply as JSON that fits a schema we provide,
                     which the SDK then turns into a Pydantic object for us
  prompt caching  the API keeps the start of a prompt it has just seen; re-sending the
                  same start within 5 minutes is billed at a fraction of the price
"""

import os
import time
from typing import TypeVar

import anthropic
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

import config

# "T" stands for "whatever Pydantic model the caller asked for". It lets
# ask(output_schema=DatasetContext) promise to return a DatasetContext.
T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Something went wrong talking to Claude. The message is written for a human."""


def load_prompt(name: str) -> str:
    """Read prompts/<name>.md. Prompts live in their own files so you can read and edit them like documents."""
    return (config.PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def price(model: str) -> dict[str, float]:
    """The price table entry for a model, or an empty dict if it isn't listed."""
    return config.PRICE_PER_MILLION_TOKENS.get(model, {})


def estimate_cost(model: str, input_tokens: int, output_tokens: int,
                  cache_write_tokens: int = 0, cache_read_tokens: int = 0) -> float:
    """
    Dollars spent on one call, from the price table in config.py (0 if the model isn't listed).

    The API reports input in three buckets, each with its own price:
      input_tokens        read normally (full price)
      cache_write_tokens  read and saved into the cache (a little more than full price)
      cache_read_tokens   read back from the cache (a small fraction of full price)
    """
    p = price(model)
    if not p:
        return 0.0
    return (
        input_tokens * p["input"]
        + output_tokens * p["output"]
        + cache_write_tokens * p.get("cache_write", p["input"])
        + cache_read_tokens * p.get("cache_read", p["input"])
    ) / 1_000_000


def cache_saving(model: str, cache_read_tokens: int) -> float:
    """Dollars saved because these tokens came from the cache instead of being read at full price."""
    p = price(model)
    if not p:
        return 0.0
    return cache_read_tokens * (p["input"] - p.get("cache_read", p["input"])) / 1_000_000


class BudgetExceeded(LLMError):
    """This run has used up its budget, so no more calls to Claude are made."""


class LLM:
    """
    A connection to Claude plus a cost meter for this run.

        llm = LLM(logger=logger)
        context = llm.ask(stage="semantic_layer", system=..., prompt=..., output_schema=DatasetContext)

    The cost meter:
        llm.total_cost_usd      dollars spent so far in this run (estimated from the price table)
        llm.cost_by_stage       the same, split by stage, e.g. {"semantic_layer": 0.002, "agent": 0.11}
        llm.saved_by_cache_usd  what prompt caching saved compared with paying full price
        llm.budget_usd          the cap; once total_cost_usd reaches it, every call raises BudgetExceeded

    For tests, pass client=<a fake> so no real API call (and no cost) happens.
    """

    def __init__(self, logger=None, client=None, budget_usd: float = config.RUN_BUDGET_USD):
        self.logger = logger
        self.total_cost_usd = 0.0
        self.calls = 0
        self.cost_by_stage: dict[str, float] = {}
        self.saved_by_cache_usd = 0.0
        self.budget_usd = budget_usd

        if client is None:
            # Read ANTHROPIC_API_KEY from the .env file in the project folder into
            # the environment. The key itself never appears in our code or in GitHub.
            load_dotenv(config.PROJECT_ROOT / ".env")
            key = os.environ.get("ANTHROPIC_API_KEY", "")
            if not key or key == "your-key-here":
                raise LLMError(
                    "No Anthropic API key found. Create a file named .env in the project folder "
                    "containing one line: ANTHROPIC_API_KEY=<your key>. See the Quick start in the README."
                )
            client = anthropic.Anthropic()  # picks the key up from the environment
        self.client = client

    # ------------------------------------------------------------------
    # The cost meter and the budget cap
    # ------------------------------------------------------------------

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.budget_usd - self.total_cost_usd)

    @property
    def budget_share_used(self) -> float:
        """0.0 to 1.0 (or more): how much of the budget is spent."""
        return self.total_cost_usd / self.budget_usd if self.budget_usd > 0 else 1.0

    def check_budget(self, stage: str) -> None:
        """Called before every request: stop here if the budget is used up."""
        if self.total_cost_usd >= self.budget_usd:
            self._log("budget_exceeded", stage=stage, spent_usd=round(self.total_cost_usd, 5),
                      budget_usd=self.budget_usd)
            raise BudgetExceeded(
                f"This run has spent ${self.total_cost_usd:.2f} of its ${self.budget_usd:.2f} budget, so no more "
                "calls to Claude were made. Raise the budget in the sidebar settings to continue."
            )

    def _record_usage(self, stage: str, model: str, usage) -> dict:
        """Add one call's cost to the meter and return the numbers for the log."""
        cache_write = getattr(usage, "cache_creation_input_tokens", None) or 0
        cache_read = getattr(usage, "cache_read_input_tokens", None) or 0
        cost = estimate_cost(model, usage.input_tokens, usage.output_tokens, cache_write, cache_read)
        saved = cache_saving(model, cache_read)
        self.total_cost_usd += cost
        self.saved_by_cache_usd += saved
        self.cost_by_stage[stage] = self.cost_by_stage.get(stage, 0.0) + cost
        self.calls += 1
        return {
            "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "cache_write_tokens": cache_write, "cache_read_tokens": cache_read,
            "est_cost_usd": round(cost, 5), "saved_by_cache_usd": round(saved, 5),
            "run_total_usd": round(self.total_cost_usd, 5),
        }

    def _raise_friendly(self, error: Exception, stage: str, model: str) -> None:
        """Turn the library's error into one plain sentence (LLMError) and log it."""
        if isinstance(error, anthropic.AuthenticationError):
            self._log("llm_error", stage=stage, model=model, error="authentication")
            raise LLMError("Claude rejected the API key. Check the key in your .env file.")
        if isinstance(error, anthropic.PermissionDeniedError):
            self._log("llm_error", stage=stage, model=model, error="permission_denied")
            raise LLMError("This API key isn't allowed to use that model. Check your Console account.")
        if isinstance(error, anthropic.RateLimitError):
            self._log("llm_error", stage=stage, model=model, error="rate_limit")
            raise LLMError("Too many requests, or your credit balance is used up. Wait a minute or add credits.")
        if isinstance(error, anthropic.BadRequestError):
            self._log("llm_error", stage=stage, model=model, error=str(error))
            if "credit balance" in str(error).lower():
                raise LLMError("Your Anthropic credit balance is too low. Add credits at console.anthropic.com.")
            raise LLMError(f"Claude rejected the request: {error.message}")
        if isinstance(error, anthropic.APIConnectionError):
            self._log("llm_error", stage=stage, model=model, error="connection")
            raise LLMError("Couldn't reach the Claude API. Check your internet connection.")
        if isinstance(error, anthropic.APIStatusError):
            self._log("llm_error", stage=stage, model=model, error=f"{error.status_code}: {error.message}")
            raise LLMError(f"The Claude API returned an error ({error.status_code}). Try again in a minute.")
        raise error

    def ask(
        self,
        *,
        stage: str,
        system: str,
        prompt: str,
        output_schema: type[T],
        model: str = config.SIMPLE_MODEL,
        max_tokens: int = config.LLM_MAX_TOKENS,
    ) -> T:
        """
        Send one prompt and get back a validated object of type output_schema.

        stage:          a label for the log, e.g. "semantic_layer"
        system:         standing instructions for this agent
        prompt:         the actual request, including the data it needs
        output_schema:  the Pydantic model the reply must fit
        """
        user_text = prompt
        last_problem = ""

        for attempt in range(1, config.LLM_FORMAT_RETRIES + 2):  # first try + retries
            self.check_budget(stage)
            started = time.perf_counter()
            try:
                # messages.parse() sends our schema to the API ("structured output"),
                # so Claude's reply is constrained to that JSON shape, then the SDK
                # turns the JSON into a Pydantic object (response.parsed_output).
                response = self.client.messages.parse(
                    model=model,
                    max_tokens=max_tokens,
                    system=system,
                    messages=[{"role": "user", "content": user_text}],
                    output_format=output_schema,
                )
            except ValidationError as e:
                # The JSON arrived but didn't pass our Pydantic rules.
                last_problem = f"The reply did not fit the required format: {e}"
                self._log("llm_bad_output", stage=stage, model=model, attempt=attempt, problem=last_problem)
            except anthropic.APIError as e:
                self._raise_friendly(e, stage, model)
            else:
                seconds = round(time.perf_counter() - started, 2)
                numbers = self._record_usage(stage, model, response.usage)
                parsed = response.parsed_output
                self._log(
                    "llm_call",
                    stage=stage,
                    model=model,
                    attempt=attempt,
                    prompt_chars=len(system) + len(user_text),
                    **numbers,
                    seconds=seconds,
                    stop_reason=response.stop_reason,
                    request_id=getattr(response, "_request_id", None),
                    reply=parsed.model_dump() if parsed is not None else None,
                )

                if response.stop_reason == "refusal":
                    raise LLMError("Claude declined this request.")
                if parsed is not None:
                    return parsed
                if response.stop_reason == "max_tokens":
                    last_problem = "The reply was cut off because it was too long. Be more concise."
                else:
                    last_problem = "The reply was empty or not valid JSON."

            # Ask again, adding what went wrong so Claude can fix it.
            user_text = (
                f"{prompt}\n\n---\nYour previous answer could not be used. Problem: {last_problem}\n"
                "Answer again, following the required format exactly."
            )

        raise LLMError(f"Claude's reply for '{stage}' was still unusable after a retry. {last_problem}")

    def chat(
        self,
        *,
        stage: str,
        system: str,
        messages: list,
        tools: list[dict],
        model: str = config.ANALYTICS_MODEL,
        max_tokens: int = config.LLM_MAX_TOKENS,
        effort: str = config.AGENT_EFFORT,
    ):
        """
        One turn of a conversation where Claude may ask to use tools (the agent loop).
        Returns the API's response; the caller looks at response.content for
        text and tool requests. Cost is metered and the budget checked, as in ask().

        Prompt caching: cache_control={"type": "ephemeral"} asks the API to save
        everything up to the end of this request in its cache for 5 minutes. The
        next turn re-sends the same start (instructions, tools, the conversation
        so far) plus a little more, so that start is read from the cache at about
        a twentieth of the price. Only the new part is paid in full.
        """
        self.check_budget(stage)
        request = dict(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            cache_control={"type": "ephemeral"},
            output_config={"effort": effort},
        )
        if model in config.REFUSAL_FALLBACK_MODELS:
            # If the model declines for safety reasons, the API re-runs the
            # request on a suitable fallback model instead of just stopping.
            request.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")

        started = time.perf_counter()
        try:
            response = self.client.beta.messages.create(**request)
        except anthropic.APIError as e:
            self._raise_friendly(e, stage, model)

        billed_model = response.model if response.model in config.PRICE_PER_MILLION_TOKENS else model
        numbers = self._record_usage(stage, billed_model, response.usage)
        self._log(
            "llm_call",
            stage=stage,
            model=response.model,
            **numbers,
            seconds=round(time.perf_counter() - started, 2),
            stop_reason=response.stop_reason,
            request_id=getattr(response, "_request_id", None),
            tool_requests=[b.name for b in response.content if b.type == "tool_use"],
            text=" ".join(b.text for b in response.content if b.type == "text")[:2000],
        )
        if response.stop_reason == "refusal":
            raise LLMError("Claude declined this request.")
        return response

    def _log(self, event: str, **details) -> None:
        if self.logger:
            self.logger.log(event, **details)
