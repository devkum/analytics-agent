"""
Tests for core/llm.py.

These use the real Anthropic library, but swap the internet connection for a
"mock transport": a pretend server inside the test that records what we send
and replies with a canned answer. So we test the real code path, for free,
without an API key.
"""

import json

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from core.llm import LLM, LLMError, estimate_cost
from core.logger import RunLogger


class Answer(BaseModel):
    city: str
    orders: int


def fake_api(replies: list[str], sent: list[dict]):
    """A pretend Claude API that returns each text in replies, in order."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        text = replies.pop(0)
        return httpx2.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 200},
        })

    return anthropic.Anthropic(
        api_key="test-key",
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )


def test_ask_returns_validated_object_and_logs(tmp_path):
    sent: list[dict] = []
    logger = RunLogger(run_id="t", runs_dir=tmp_path)
    llm = LLM(logger=logger, client=fake_api(['{"city": "Pune", "orders": 42}'], sent))

    result = llm.ask(stage="test", system="be brief", prompt="hello", output_schema=Answer)

    assert result == Answer(city="Pune", orders=42)
    # The request carried our schema, so the API constrains the reply's shape.
    assert sent[0]["output_config"]["format"]["type"] == "json_schema"
    assert sent[0]["model"] == "claude-haiku-5-5"
    # One log line with tokens and cost.
    events = [json.loads(line) for line in logger.path.read_text().splitlines()]
    call = next(e for e in events if e["event"] == "llm_call")
    assert call["input_tokens"] == 1000 and call["output_tokens"] == 200
    assert call["est_cost_usd"] > 0
    assert llm.calls == 1


def test_ask_retries_once_when_reply_has_wrong_shape(tmp_path):
    sent: list[dict] = []
    replies = ['{"city": "Pune", "orders": "lots"}', '{"city": "Pune", "orders": 7}']
    llm = LLM(client=fake_api(replies, sent))

    result = llm.ask(stage="test", system="s", prompt="hello", output_schema=Answer)

    assert result.orders == 7
    assert len(sent) == 2
    # The second request tells Claude what was wrong with the first answer.
    assert "could not be used" in sent[1]["messages"][0]["content"]


def test_ask_gives_up_after_retry():
    sent: list[dict] = []
    replies = ['{"city": 1}', '{"city": 2}']
    llm = LLM(client=fake_api(replies, sent))
    with pytest.raises(LLMError, match="still unusable"):
        llm.ask(stage="test", system="s", prompt="hello", output_schema=Answer)


def test_missing_key_gives_plain_message(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("core.llm.load_dotenv", lambda *a, **k: None)  # ignore any real .env
    with pytest.raises(LLMError, match="No Anthropic API key"):
        LLM()


def test_estimate_cost():
    # Haiku: $0.10 per million input tokens, $0.50 per million output tokens.
    assert estimate_cost("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.60)
    assert estimate_cost("unknown-model", 100, 100) == 0.0
