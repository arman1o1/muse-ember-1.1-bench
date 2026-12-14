"""
Zero-dependency Meta Model API native protocol adapter & offline VCR cassette replay helper.
Supports /v1/responses, /v1/chat/completions, and /v1/messages (including SSE streaming,
encrypted reasoning replay, redacted_thinking preservation, tool calling, and error mapping).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

BASE_URL = "https://api.meta.ai"


@dataclass
class MetaAPIError(Exception):
    status_code: int
    error_type: str
    code: str | None
    message: str
    param: str | None = None

    def __str__(self) -> str:
        return f"MetaAPIError({self.status_code}, type={self.error_type}, code={self.code}): {self.message}"


@dataclass
class UnifiedResponse:
    protocol: str
    model: str
    text: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    reasoning_items: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


def parse_sse_events(raw_sse: str) -> list[dict[str, Any]]:
    """
    Parse Meta Model API SSE streams cleanly.
    Handles Meta's wire framing where `event:` and `data:` may be separated by blank lines.
    """
    events: list[dict[str, Any]] = []
    pending_event: str | None = None
    for line in raw_sse.replace("\r\n", "\n").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("event:"):
            pending_event = line[6:].strip()
        elif line.startswith("data:"):
            payload = line[5:].strip()
            parsed: Any = payload
            if payload and payload != "[DONE]":
                try:
                    parsed = json.loads(payload)
                except json.JSONDecodeError:
                    pass
            ev_name = pending_event
            if ev_name is None and isinstance(parsed, dict) and "type" in parsed:
                ev_name = parsed["type"]
            events.append({"event": ev_name, "data": parsed})
            pending_event = None
    return events


def parse_error_envelope(status_code: int, body: Any) -> MetaAPIError:
    err = body.get("error", {}) if isinstance(body, dict) else {}
    return MetaAPIError(
        status_code=status_code,
        error_type=str(err.get("type", "unknown_error")),
        code=err.get("code"),
        message=str(err.get("message", str(body))),
        param=err.get("param"),
    )


def normalize_responses_body(body: dict[str, Any]) -> UnifiedResponse:
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    reasoning_items: list[dict[str, Any]] = []

    for item in body.get("output", []):
        itype = item.get("type")
        if itype == "message":
            for blk in item.get("content", []):
                if blk.get("type") == "output_text" and blk.get("text"):
                    text_parts.append(blk["text"])
        elif itype == "function_call":
            tool_calls.append(
                {
                    "id": item.get("call_id"),
                    "name": item.get("name"),
                    "arguments": item.get("arguments"),
                }
            )
        elif itype == "reasoning":
            reasoning_items.append(item)

    usage = body.get("usage", {})
    return UnifiedResponse(
        protocol="responses",
        model=str(body.get("model", "")),
        text="\n".join(text_parts).strip(),
        tool_calls=tool_calls,
        reasoning_items=reasoning_items,
        input_tokens=usage.get("input_tokens", 0),
        cached_tokens=usage.get("input_tokens_details", {}).get("cached_tokens", 0),
        output_tokens=usage.get("output_tokens", 0),
        reasoning_tokens=usage.get("output_tokens_details", {}).get("reasoning_tokens", 0),
        raw=body,
    )


def normalize_chat_body(body: dict[str, Any]) -> UnifiedResponse:
    choices = body.get("choices") or []
    msg = choices[0].get("message", {}) if choices else {}
    tool_calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function", {})
        tool_calls.append({"id": tc.get("id"), "name": fn.get("name"), "arguments": fn.get("arguments")})
    usage = body.get("usage", {})
    return UnifiedResponse(
        protocol="chat_completions",
        model=str(body.get("model", "")),
        text=(msg.get("content") or "").strip(),
        tool_calls=tool_calls,
        input_tokens=usage.get("prompt_tokens", 0),
        cached_tokens=usage.get("prompt_tokens_details", {}).get("cached_tokens", 0),
        output_tokens=usage.get("completion_tokens", 0),
        reasoning_tokens=usage.get("completion_tokens_details", {}).get("reasoning_tokens", 0),
        raw=body,
    )


def normalize_messages_body(body: dict[str, Any]) -> UnifiedResponse:
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    reasoning_items: list[dict[str, Any]] = []

    for blk in body.get("content", []):
        btype = blk.get("type")
        if btype == "text" and blk.get("text"):
            text_parts.append(blk["text"])
        elif btype == "tool_use":
            tool_calls.append({"id": blk.get("id"), "name": blk.get("name"), "arguments": blk.get("input")})
        elif btype in {"thinking", "redacted_thinking"}:
            reasoning_items.append(blk)

    usage = body.get("usage", {})
    return UnifiedResponse(
        protocol="messages",
        model=str(body.get("model", "")),
        text="\n".join(text_parts).strip(),
        tool_calls=tool_calls,
        reasoning_items=reasoning_items,
        input_tokens=usage.get("input_tokens", 0),
        cached_tokens=usage.get("cache_read_input_tokens", 0),
        output_tokens=usage.get("output_tokens", 0),
        reasoning_tokens=usage.get("output_tokens_details", {}).get("reasoning_tokens", 0),
        raw=body,
    )


def replay_cassette(cassette_path: str | Path) -> list[UnifiedResponse | list[dict[str, Any]]]:
    """Replay a recorded cassette completely offline without touching the network."""
    data = json.loads(Path(cassette_path).read_text(encoding="utf-8"))
    exchanges = data.get("exchanges", [data])
    outputs: list[UnifiedResponse | list[dict[str, Any]]] = []
    for ex in exchanges:
        path = ex["request"]["path"]
        resp = ex["response"]
        status = resp["status_code"]
        if status >= 400:
            raise parse_error_envelope(status, resp.get("body"))
        if "raw_sse" in resp:
            outputs.append(parse_sse_events(resp["raw_sse"]))
        elif "sse_events" in resp:
            outputs.append(resp["sse_events"])
        elif path == "/v1/responses":
            outputs.append(normalize_responses_body(resp["body"]))
        elif path == "/v1/chat/completions":
            outputs.append(normalize_chat_body(resp["body"]))
        elif path == "/v1/messages":
            outputs.append(normalize_messages_body(resp["body"]))
        else:
            outputs.append(UnifiedResponse(protocol="raw", model="", text="", raw=resp["body"]))
    return outputs


def iter_text_deltas(protocol: str, sse_events: list[dict[str, Any]]) -> Iterator[str]:
    """Yield incremental text deltas from parsed SSE events across all 3 Meta protocols."""
    for ev in sse_events:
        d = ev.get("data")
        if not isinstance(d, dict):
            continue
        if protocol == "responses" and ev.get("event") == "response.output_text.delta":
            if d.get("delta"):
                yield str(d["delta"])
        elif protocol == "chat_completions":
            choices = d.get("choices") or []
            if choices:
                delta = choices[0].get("delta", {})
                if delta.get("content"):
                    yield str(delta["content"])
        elif protocol == "messages" and ev.get("event") == "content_block_delta":
            delta = d.get("delta", {})
            if delta.get("type") == "text_delta" and delta.get("text"):
                yield str(delta["text"])


class MetaModelClient:
    """Minimal live stdlib-only client for https://api.meta.ai."""

    def __init__(self, api_key: str, base_url: str = BASE_URL, timeout: float = 90.0) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def post_json(self, path: str, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": "meta-model-api-client/1.0",
        }
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
            except Exception:
                body = raw
            raise parse_error_envelope(e.code, body) from e
