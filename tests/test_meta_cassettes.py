"""Offline integration test suite replaying all 15 live Meta Model API VCR cassettes."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from meta_provider import (
    MetaAPIError,
    UnifiedResponse,
    iter_text_deltas,
    replay_cassette,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SECRET_RE = re.compile(r"LLM_\d{10,}_[A-Za-z0-9_-]{10,}")


def test_all_cassettes_scrubbed_of_secrets() -> None:
    files = sorted(FIXTURES.glob("*.json"))
    assert len(files) == 15
    for p in files:
        txt = p.read_text(encoding="utf-8")
        assert not SECRET_RE.search(txt), f"Unredacted API key found in {p.name}"
        data = json.loads(txt)
        for ex in data.get("exchanges", [data]):
            hdrs = {k.lower(): v for k, v in ex["request"]["headers"].items()}
            if "authorization" in hdrs:
                assert hdrs["authorization"] == "Bearer REDACTED_MODEL_API_KEY"
            if "x-api-key" in hdrs:
                assert hdrs["x-api-key"] == "REDACTED_MODEL_API_KEY"


def test_01_responses_basic() -> None:
    [res] = replay_cassette(FIXTURES / "01_responses_basic.json")
    assert isinstance(res, UnifiedResponse)
    assert res.protocol == "responses"
    assert res.model == "muse-ember-1.1"
    assert "META_RESPONSES_OK" in res.text
    assert res.input_tokens > 0
    assert res.output_tokens > 0


def test_02_responses_streaming_sse() -> None:
    [events] = replay_cassette(FIXTURES / "02_responses_streaming_sse.json")
    assert isinstance(events, list) and len(events) >= 10
    names = [e["event"] for e in events]
    assert "response.created" in names
    assert "response.output_text.delta" in names
    assert "response.completed" in names
    assert events[-1]["data"] == "[DONE]"
    joined = "".join(iter_text_deltas("responses", events))
    assert "1" in joined and "5" in joined


def test_03_responses_encrypted_reasoning_multiturn() -> None:
    turns = replay_cassette(FIXTURES / "03_responses_encrypted_reasoning_multiturn.json")
    assert len(turns) == 2
    t1, t2 = turns
    assert isinstance(t1, UnifiedResponse) and isinstance(t2, UnifiedResponse)
    assert len(t1.reasoning_items) >= 1
    assert t1.reasoning_items[0].get("encrypted_content"), "Missing encrypted_content for stateless replay"
    assert "437" in t1.text
    assert "450" in t2.text


def test_04_responses_tool_calling_roundtrip() -> None:
    turns = replay_cassette(FIXTURES / "04_responses_tool_calling_roundtrip.json")
    assert len(turns) == 2
    t1, t2 = turns
    assert isinstance(t1, UnifiedResponse) and isinstance(t2, UnifiedResponse)
    assert len(t1.tool_calls) == 1
    assert t1.tool_calls[0]["name"] == "get_weather"
    assert "Indore" in str(t1.tool_calls[0]["arguments"])
    assert "26" in t2.text


def test_05_responses_vision_image_input() -> None:
    [res] = replay_cassette(FIXTURES / "05_responses_vision_image_input.json")
    assert isinstance(res, UnifiedResponse)
    assert "red" in res.text.lower()


def test_06_chat_completions_basic() -> None:
    [res] = replay_cassette(FIXTURES / "06_chat_completions_basic.json")
    assert isinstance(res, UnifiedResponse)
    assert res.protocol == "chat_completions"
    assert "META_CHAT_OK" in res.text
    assert res.reasoning_tokens >= 0


def test_07_chat_completions_streaming_sse() -> None:
    [events] = replay_cassette(FIXTURES / "07_chat_completions_streaming_sse.json")
    assert isinstance(events, list) and len(events) >= 3
    assert events[-1]["data"] == "[DONE]"
    joined = "".join(iter_text_deltas("chat_completions", events))
    assert len(joined) > 5


def test_08_chat_completions_tool_calling() -> None:
    turns = replay_cassette(FIXTURES / "08_chat_completions_tool_calling.json")
    assert len(turns) == 2
    t1, t2 = turns
    assert isinstance(t1, UnifiedResponse) and isinstance(t2, UnifiedResponse)
    assert len(t1.tool_calls) == 1
    assert t1.tool_calls[0]["name"] == "lookup_price"
    assert "19.99" in t2.text


def test_09_messages_basic_and_redacted_thinking() -> None:
    [res] = replay_cassette(FIXTURES / "09_messages_basic.json")
    assert isinstance(res, UnifiedResponse)
    assert res.protocol == "messages"
    assert "META_MESSAGES_OK" in res.text
    assert any(b.get("type") == "redacted_thinking" for b in res.reasoning_items)


def test_10_messages_streaming_sse() -> None:
    [events] = replay_cassette(FIXTURES / "10_messages_streaming_sse.json")
    names = [e["event"] for e in events]
    assert names[0] == "message_start"
    assert "content_block_delta" in names
    assert names[-1] == "message_stop"
    joined = "".join(iter_text_deltas("messages", events))
    assert len(joined) > 5


def test_11_messages_tool_calling() -> None:
    turns = replay_cassette(FIXTURES / "11_messages_tool_calling.json")
    assert len(turns) == 2
    t1, t2 = turns
    assert isinstance(t1, UnifiedResponse) and isinstance(t2, UnifiedResponse)
    assert len(t1.tool_calls) == 1
    assert t1.tool_calls[0]["name"] == "get_stock"
    assert "42" in t2.text


def test_12_models_list() -> None:
    [res] = replay_cassette(FIXTURES / "12_models_list.json")
    assert isinstance(res, UnifiedResponse)
    ids = {m["id"] for m in res.raw["data"]}
    assert {"muse-ember-1.1", "muse-ember-1.0", "muse-spark-1.3", "muse-wonder-1.0"}.issubset(ids)


def test_13_error_400_invalid_effort() -> None:
    with pytest.raises(MetaAPIError) as exc:
        replay_cassette(FIXTURES / "13_error_400_invalid_effort.json")
    assert exc.value.status_code == 400
    assert exc.value.error_type == "invalid_request_error"
    assert "minimal" in exc.value.message


def test_14_error_404_unknown_model() -> None:
    with pytest.raises(MetaAPIError) as exc:
        replay_cassette(FIXTURES / "14_error_404_unknown_model.json")
    assert exc.value.status_code == 404
    assert exc.value.code == "model_not_found"


def test_15_error_401_invalid_key() -> None:
    with pytest.raises(MetaAPIError) as exc:
        replay_cassette(FIXTURES / "15_error_401_invalid_key.json")
    assert exc.value.status_code == 401
    assert exc.value.code == "invalid_api_key"
