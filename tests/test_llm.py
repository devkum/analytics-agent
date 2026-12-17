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

from core.llm import LLM, BudgetExceeded, LLMError, cache_saving, estimate_cost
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


# ---------------------------------------------------------------------------
# Day 3: cost meter, budget cap, prompt caching
# ---------------------------------------------------------------------------

def test_estimate_cost_prices_cache_tokens_separately():
    # Sonnet: input $2, cache write $2.50, cache read $0.10, output $10 (per million tokens).
    cost = estimate_cost("claude-sonnet-5-5", input_tokens=1_000_000, output_tokens=0,
                         cache_write_tokens=1_000_000, cache_read_tokens=1_000_000)
    assert cost == pytest.approx(2.00 + 2.50 + 0.10)
    # Reading a million tokens from the cache instead of at full price saves $1.90.
    assert cache_saving("claude-sonnet-5-5", 1_000_000) == pytest.approx(1.90)


def test_budget_cap_stops_calls_before_they_are_sent():
    sent: list[dict] = []
    llm = LLM(client=fake_api(['{"city": "Pune", "orders": 1}'], sent), budget_usd=0.01)
    llm.total_cost_usd = 0.01  # pretend the run has already spent its budget
    with pytest.raises(BudgetExceeded, match="budget"):
        llm.ask(stage="test", system="s", prompt="hello", output_schema=Answer)
    assert sent == []  # nothing went to the API


def test_cost_meter_adds_up_by_stage():
    sent: list[dict] = []
    llm = LLM(client=fake_api(['{"city": "A", "orders": 1}', '{"city": "B", "orders": 2}'], sent))
    llm.ask(stage="one", system="s", prompt="p", output_schema=Answer)
    llm.ask(stage="two", system="s", prompt="p", output_schema=Answer)
    # Each fake call is 1,000 input + 200 output tokens on Haiku = $0.0002.
    assert llm.cost_by_stage == {"one": pytest.approx(0.0002), "two": pytest.approx(0.0002)}
    assert llm.total_cost_usd == pytest.approx(0.0004)


def fake_chat_api(sent: list[dict], model: str):
    """A pretend API for chat(): replies with a tool request and reports cache use."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append({"url": str(request.url), "headers": dict(request.headers), "body": json.loads(request.content)})
        return httpx2.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": "Let me size the change."},
                        {"type": "tool_use", "id": "toolu_1", "name": "compare_periods",
                         "input": {"metric": "revenue", "period_a": "2026-10", "period_b": "2026-11"}}],
            "stop_reason": "tool_use", "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 50,
                      "cache_creation_input_tokens": 200, "cache_read_input_tokens": 5000},
        })

    return anthropic.Anthropic(
        api_key="test-key",
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
        max_retries=0,
    )


def test_chat_turns_on_caching_and_meters_cache_tokens(tmp_path):
    sent: list[dict] = []
    logger = RunLogger(run_id="t", runs_dir=tmp_path)
    llm = LLM(logger=logger, client=fake_chat_api(sent, "claude-haiku-5-5"))

    response = llm.chat(stage="agent", system="s", messages=[{"role": "user", "content": "q"}],
                        tools=[], model="claude-haiku-5-5")

    assert response.content[1].name == "compare_periods"
    body = sent[0]["body"]
    assert body["cache_control"] == {"type": "ephemeral"}   # prompt caching is on
    assert body["output_config"]["effort"] == "medium"
    assert "fallbacks" not in body                        # Haiku has no refusal fallback
    # Haiku: 100 x $0.10 + 50 x $0.50 + 200 x $0.125 + 5,000 x $0.01, per million tokens.
    expected = (100 * 0.10 + 50 * 0.50 + 200 * 0.125 + 5000 * 0.01) / 1_000_000
    assert llm.total_cost_usd == pytest.approx(expected)
    assert llm.saved_by_cache_usd == pytest.approx(5000 * (0.10 - 0.01) / 1_000_000)
    call = next(json.loads(line) for line in logger.path.read_text().splitlines()
                if json.loads(line)["event"] == "llm_call")
    assert call["cache_read_tokens"] == 5000 and call["tool_requests"] == ["compare_periods"]


def test_chat_on_sonnet_asks_for_refusal_fallback():
    sent: list[dict] = []
    llm = LLM(client=fake_chat_api(sent, "claude-sonnet-5-5"))
    llm.chat(stage="agent", system="s", messages=[{"role": "user", "content": "q"}], tools=[],
             model="claude-sonnet-5-5")
    assert sent[0]["body"]["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in sent[0]["headers"]["anthropic-beta"]
