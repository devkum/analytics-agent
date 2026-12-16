"""
core/llm.py: the ONE place that talks to Claude.

Every AI step in the project (semantic layer, data quality explanations,
cleaning SQL, later the analytics agent) calls Claude through ask() below, so
these things are written once instead of in every agent:

  1. Load the API key from the .env file, with a clear message if it's missing.
  2. Send the prompt and ask for a reply in an exact shape (a Pydantic model).
  3. If the reply doesn't fit that shape, ask once more, telling Claude what was wrong.
  4. Log every call: which step, which model, tokens used, estimated cost, time taken.

Analogy: a single, well-trained receptionist who places every call to an
outside consultant, keeps the phone log, and sends back any answer that
isn't filled in on the right form.

Words used below:
  prompt          the text instructions we send to Claude
  system prompt   standing instructions ("you are a data analyst...") sent with every prompt
  token           the unit Claude reads and writes in, roughly 3/4 of a word; you pay per token
  structured output  asking the API to reply as JSON that fits a schema we provide,
                     which the SDK then turns into a Pydantic object for us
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


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Dollars spent on one call, from the price table in config.py (0 if the model isn't listed)."""
    price = config.PRICE_PER_MILLION_TOKENS.get(model)
    if not price:
        return 0.0
    return (input_tokens * price["input"] + output_tokens * price["output"]) / 1_000_000


class LLM:
    """
    A connection to Claude plus a running total of what this run has spent.

        llm = LLM(logger=logger)
        context = llm.ask(stage="semantic_layer", system=..., prompt=..., output_schema=DatasetContext)

    For tests, pass client=<a fake> so no real API call (and no cost) happens.
    """

    def __init__(self, logger=None, client=None):
        self.logger = logger
        self.total_cost_usd = 0.0
        self.calls = 0

        if client is None:
            # Read ANTHROPIC_API_KEY from the .env file in the project folder into
            # the environment. The key itself never appears in our code or in GitHub.
            load_dotenv(config.PROJECT_ROOT / ".env")
            key = os.environ.get("ANTHROPIC_API_KEY", "")
            if not key or key == "your-key-here":
                raise LLMError(
                    "No Anthropic API key found. Create a file named .env in the project folder "
                    "containing one line: ANTHROPIC_API_KEY=<your key>. See the Day 2 guide, Part 1."
                )
            client = anthropic.Anthropic()  # picks the key up from the environment
        self.client = client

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
            except anthropic.AuthenticationError:
                self._log("llm_error", stage=stage, model=model, error="authentication")
                raise LLMError("Claude rejected the API key. Check the key in your .env file.")
            except anthropic.PermissionDeniedError:
                self._log("llm_error", stage=stage, model=model, error="permission_denied")
                raise LLMError("This API key isn't allowed to use that model. Check your Console account.")
            except anthropic.RateLimitError:
                self._log("llm_error", stage=stage, model=model, error="rate_limit")
                raise LLMError("Too many requests, or your credit balance is used up. Wait a minute or add credits.")
            except anthropic.BadRequestError as e:
                self._log("llm_error", stage=stage, model=model, error=str(e))
                if "credit balance" in str(e).lower():
                    raise LLMError("Your Anthropic credit balance is too low. Add credits at console.anthropic.com.")
                raise LLMError(f"Claude rejected the request: {e.message}")
            except anthropic.APIConnectionError:
                self._log("llm_error", stage=stage, model=model, error="connection")
                raise LLMError("Couldn't reach the Claude API. Check your internet connection.")
            except anthropic.APIStatusError as e:
                self._log("llm_error", stage=stage, model=model, error=f"{e.status_code}: {e.message}")
                raise LLMError(f"The Claude API returned an error ({e.status_code}). Try again in a minute.")
            else:
                seconds = round(time.perf_counter() - started, 2)
                usage = response.usage
                cost = estimate_cost(model, usage.input_tokens, usage.output_tokens)
                self.total_cost_usd += cost
                self.calls += 1
                parsed = response.parsed_output
                self._log(
                    "llm_call",
                    stage=stage,
                    model=model,
                    attempt=attempt,
                    prompt_chars=len(system) + len(user_text),
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    est_cost_usd=round(cost, 5),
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

    def _log(self, event: str, **details) -> None:
        if self.logger:
            self.logger.log(event, **details)
