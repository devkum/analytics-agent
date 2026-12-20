"""
check_setup.py: is my API key working? Makes ONE tiny call to Claude.

    python check_setup.py

Costs a tiny fraction of a cent (a few hundred tokens on Haiku). If it fails,
the message says why (for example, no .env file yet).
"""

from pydantic import BaseModel

import config
from core.llm import LLM, LLMError


class Hello(BaseModel):
    greeting: str


def main() -> None:
    try:
        llm = LLM()
        reply = llm.ask(
            stage="setup_check",
            system="You are testing a connection. Reply briefly.",
            prompt="Say hello to a data analyst who just connected to the Claude API, in under 12 words.",
            output_schema=Hello,
            max_tokens=4000,
        )
    except LLMError as e:
        print(f"NOT WORKING: {e}")
        return
    print(f"WORKING. Claude ({config.SIMPLE_MODEL}) says: {reply.greeting}")
    print(f"Estimated cost of this check: ${llm.total_cost_usd:.5f}")


if __name__ == "__main__":
    main()
