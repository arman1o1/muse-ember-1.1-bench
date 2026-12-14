#!/usr/bin/env python3
"""
Record sanitized live HTTP & SSE VCR cassettes across Meta Model API's 3 wire protocols:
  1. OpenAI Responses API (/v1/responses)
  2. OpenAI Chat Completions API (/v1/chat/completions)
  3. Anthropic Messages API (/v1/messages)
  4. Models list & real 400/401/404 error envelopes

All Authorization headers and sensitive headers are scrubbed automatically.
"""

from __future__ import annotations

import base64
import json
import os
import re
import struct
import zlib
from pathlib import Path
from typing import Any

import httpx

BASE_URL = "https://api.meta.ai"
MODEL_ID = "muse-ember-1.1"
USER_AGENT = (
    "Mozilla/5.0 (compatible; Google-Agent; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
)
SECRET_RE = re.compile(r"LLM_\d{10,}_[A-Za-z0-9_-]{10,}")

SAFE_RESP_HEADERS = {
    "content-type",
    "x-ratelimit-limit-requests",
    "x-ratelimit-remaining-requests",
    "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-tokens",
    "x-request-id",
    "request-id",
}


def make_test_png_b64() -> str:
    """Generate a tiny valid 32x32 solid red PNG using pure Python stdlib."""
    w, h = 32, 32
    raw = b"".join(b"\x00" + (b"\xff\x00\x00" * w) for _ in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode("ascii")


def sanitize_headers(headers: dict[str, str]) -> dict[str, str]:
    out = {}
    for k, v in headers.items():
        lk = k.lower()
        if lk in {"authorization", "x-api-key"}:
            out[k] = "Bearer REDACTED_MODEL_API_KEY" if lk == "authorization" else "REDACTED_MODEL_API_KEY"
        elif lk in {"cookie", "set-cookie"}:
            continue
        else:
            out[k] = v
    return out


def filter_resp_headers(headers: httpx.Headers) -> dict[str, str]:
    return {k.lower(): v for k, v in headers.items() if k.lower() in SAFE_RESP_HEADERS}


def record_json_exchange(
    client: httpx.Client,
    method: str,
    path: str,
    req_headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"{BASE_URL}{path}"
    if method == "GET":
        resp = client.get(url, headers=req_headers)
    else:
        resp = client.post(url, headers=req_headers, json=body)
    try:
        resp_body: Any = resp.json()
    except Exception:
        resp_body = resp.text
    return {
        "request": {
            "method": method,
            "path": path,
            "headers": sanitize_headers(req_headers),
            "body": body,
        },
        "response": {
            "status_code": resp.status_code,
            "headers": filter_resp_headers(resp.headers),
            "body": resp_body,
        },
    }


def record_sse_exchange(
    client: httpx.Client,
    path: str,
    req_headers: dict[str, str],
    body: dict[str, Any],
) -> dict[str, Any]:
    url = f"{BASE_URL}{path}"
    events: list[dict[str, Any]] = []
    raw_lines: list[str] = []
    with client.stream("POST", url, headers=req_headers, json=body) as resp:
        status = resp.status_code
        rheaders = filter_resp_headers(resp.headers)
        cur_event: str | None = None
        cur_data: list[str] = []
        for line in resp.iter_lines():
            raw_lines.append(line)
            if line.startswith("event:"):
                cur_event = line[6:].strip()
            elif line.startswith("data:"):
                cur_data.append(line[5:].strip())
            elif line == "":
                if cur_data or cur_event:
                    joined = "\n".join(cur_data)
                    parsed: Any = joined
                    if joined and joined != "[DONE]":
                        try:
                            parsed = json.loads(joined)
                        except Exception:
                            pass
                    events.append({"event": cur_event, "data": parsed})
                    cur_event = None
                    cur_data = []
        if cur_data or cur_event:
            joined = "\n".join(cur_data)
            parsed = joined
            if joined and joined != "[DONE]":
                try:
                    parsed = json.loads(joined)
                except Exception:
                    pass
            events.append({"event": cur_event, "data": parsed})

    return {
        "request": {
            "method": "POST",
            "path": path,
            "headers": sanitize_headers(req_headers),
            "body": body,
        },
        "response": {
            "status_code": status,
            "headers": rheaders,
            "sse_event_count": len(events),
            "sse_events": events,
            "raw_sse_sample": "\n".join(raw_lines[:30]),
        },
    }


def save_cassette(out_dir: Path, name: str, data: dict[str, Any]) -> None:
    txt = json.dumps(data, indent=2, ensure_ascii=False)
    assert not SECRET_RE.search(txt), f"SECRET LEAK DETECTED in {name}!"
    p = out_dir / f"{name}.json"
    p.write_text(txt, encoding="utf-8")
    exchanges = data.get("exchanges", [data])
    statuses = [ex["response"]["status_code"] for ex in exchanges]
    print(f"  Recorded {p.name:48s} status={statuses}", flush=True)


def main() -> None:
    api_key = os.environ.get("MODEL_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("Set MODEL_API_KEY")

    out_dir = Path("artifacts/file_generation/ttl=63d/output/cassettes/fixtures")
    out_dir.mkdir(parents=True, exist_ok=True)

    bearer_headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    anthropic_headers = {
        "x-api-key": api_key,
        "Authorization": f"Bearer {api_key}",
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }

    with httpx.Client(timeout=httpx.Timeout(90.0, connect=20.0)) as client:
        # 1. Responses API: basic non-streaming
        save_cassette(
            out_dir,
            "01_responses_basic",
            record_json_exchange(
                client,
                "POST",
                "/v1/responses",
                bearer_headers,
                {
                    "model": MODEL_ID,
                    "input": "Reply with the exact string: META_RESPONSES_OK",
                    "reasoning": {"effort": "minimal"},
                    "max_output_tokens": 256,
                },
            ),
        )

        # 2. Responses API: streaming SSE
        save_cassette(
            out_dir,
            "02_responses_streaming_sse",
            record_sse_exchange(
                client,
                "/v1/responses",
                bearer_headers,
                {
                    "model": MODEL_ID,
                    "input": "Count from 1 to 5 separated by commas.",
                    "reasoning": {"effort": "minimal"},
                    "max_output_tokens": 256,
                    "stream": True,
                },
            ),
        )

        # 3. Responses API: encrypted reasoning replay (2-turn stateless)
        t1 = record_json_exchange(
            client,
            "POST",
            "/v1/responses",
            bearer_headers,
            {
                "model": MODEL_ID,
                "input": "Compute 19 * 23 and remember the result as X. Reply with just X.",
                "reasoning": {"effort": "low"},
                "include": ["reasoning.encrypted_content"],
                "max_output_tokens": 512,
            },
        )
        t1_output = t1["response"]["body"].get("output", []) if isinstance(t1["response"]["body"], dict) else []
        t2_input = [
            {"role": "user", "content": "Compute 19 * 23 and remember the result as X. Reply with just X."},
            *t1_output,
            {"role": "user", "content": "Now add 13 to X and reply with ONLY the final integer."},
        ]
        t2 = record_json_exchange(
            client,
            "POST",
            "/v1/responses",
            bearer_headers,
            {
                "model": MODEL_ID,
                "input": t2_input,
                "reasoning": {"effort": "minimal"},
                "include": ["reasoning.encrypted_content"],
                "max_output_tokens": 512,
            },
        )
        save_cassette(out_dir, "03_responses_encrypted_reasoning_multiturn", {"exchanges": [t1, t2]})

        # 4. Responses API: 2-turn tool calling roundtrip
        tools_resp = [
            {
                "type": "function",
                "name": "get_weather",
                "description": "Get current weather for a city.",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                    "additionalProperties": False,
                },
            }
        ]
        tc1 = record_json_exchange(
            client,
            "POST",
            "/v1/responses",
            bearer_headers,
            {
                "model": MODEL_ID,
                "input": "What is the weather in Indore right now? Call get_weather.",
                "tools": tools_resp,
                "reasoning": {"effort": "minimal"},
                "max_output_tokens": 512,
            },
        )
        tc1_out = tc1["response"]["body"].get("output", []) if isinstance(tc1["response"]["body"], dict) else []
        call_item = next((x for x in tc1_out if x.get("type") == "function_call"), None)
        tc_exchanges = [tc1]
        if call_item:
            tc2 = record_json_exchange(
                client,
                "POST",
                "/v1/responses",
                bearer_headers,
                {
                    "model": MODEL_ID,
                    "input": [
                        {"role": "user", "content": "What is the weather in Indore right now? Call get_weather."},
                        *tc1_out,
                        {
                            "type": "function_call_output",
                            "call_id": call_item["call_id"],
                            "output": json.dumps({"city": "Indore", "temp_c": 26, "condition": "Clear"}),
                        },
                    ],
                    "tools": tools_resp,
                    "reasoning": {"effort": "minimal"},
                    "max_output_tokens": 512,
                },
            )
            tc_exchanges.append(tc2)
        save_cassette(out_dir, "04_responses_tool_calling_roundtrip", {"exchanges": tc_exchanges})

        # 5. Responses API: Multimodal image input (solid red 32x32 PNG)
        png_b64 = make_test_png_b64()
        save_cassette(
            out_dir,
            "05_responses_vision_image_input",
            record_json_exchange(
                client,
                "POST",
                "/v1/responses",
                bearer_headers,
                {
                    "model": MODEL_ID,
                    "input": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "input_text", "text": "What single primary color fills this image? Reply with one word."},
                                {"type": "input_image", "image_url": f"data:image/png;base64,{png_b64}"},
                            ],
                        }
                    ],
                    "reasoning": {"effort": "minimal"},
                    "max_output_tokens": 256,
                },
            ),
        )

        # 6. Chat Completions API: basic non-streaming
        save_cassette(
            out_dir,
            "06_chat_completions_basic",
            record_json_exchange(
                client,
                "POST",
                "/v1/chat/completions",
                bearer_headers,
                {
                    "model": MODEL_ID,
                    "messages": [{"role": "user", "content": "Reply with the exact string: META_CHAT_OK"}],
                    "max_tokens": 256,
                },
            ),
        )

        # 7. Chat Completions API: streaming SSE
        save_cassette(
            out_dir,
            "07_chat_completions_streaming_sse",
            record_sse_exchange(
                client,
                "/v1/chat/completions",
                bearer_headers,
                {
                    "model": MODEL_ID,
                    "messages": [{"role": "user", "content": "List 3 planets separated by commas."}],
                    "max_tokens": 256,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                },
            ),
        )

        # 8. Chat Completions API: tool calling
        chat_tools = [
            {
                "type": "function",
                "function": {
                    "name": "lookup_price",
                    "description": "Look up item price by SKU.",
                    "parameters": {
                        "type": "object",
                        "properties": {"sku": {"type": "string"}},
                        "required": ["sku"],
                    },
                },
            }
        ]
        cc1 = record_json_exchange(
            client,
            "POST",
            "/v1/chat/completions",
            bearer_headers,
            {
                "model": MODEL_ID,
                "messages": [{"role": "user", "content": "Look up the price for SKU-404 using lookup_price."}],
                "tools": chat_tools,
                "max_tokens": 512,
            },
        )
        cc_exchanges = [cc1]
        cc_msg = (cc1["response"]["body"].get("choices") or [{}])[0].get("message", {}) if isinstance(cc1["response"]["body"], dict) else {}
        if cc_msg.get("tool_calls"):
            first_tc = cc_msg["tool_calls"][0]
            cc2 = record_json_exchange(
                client,
                "POST",
                "/v1/chat/completions",
                bearer_headers,
                {
                    "model": MODEL_ID,
                    "messages": [
                        {"role": "user", "content": "Look up the price for SKU-404 using lookup_price."},
                        cc_msg,
                        {"role": "tool", "tool_call_id": first_tc["id"], "content": json.dumps({"sku": "SKU-404", "usd": 19.99})},
                    ],
                    "tools": chat_tools,
                    "max_tokens": 512,
                },
            )
            cc_exchanges.append(cc2)
        save_cassette(out_dir, "08_chat_completions_tool_calling", {"exchanges": cc_exchanges})

        # 9. Anthropic Messages API: basic non-streaming
        save_cassette(
            out_dir,
            "09_messages_basic",
            record_json_exchange(
                client,
                "POST",
                "/v1/messages",
                anthropic_headers,
                {
                    "model": MODEL_ID,
                    "max_tokens": 256,
                    "messages": [{"role": "user", "content": "Reply with the exact string: META_MESSAGES_OK"}],
                },
            ),
        )

        # 10. Anthropic Messages API: streaming SSE
        save_cassette(
            out_dir,
            "10_messages_streaming_sse",
            record_sse_exchange(
                client,
                "/v1/messages",
                anthropic_headers,
                {
                    "model": MODEL_ID,
                    "max_tokens": 256,
                    "stream": True,
                    "messages": [{"role": "user", "content": "List 3 colors separated by commas."}],
                },
            ),
        )

        # 11. Anthropic Messages API: tool_use -> tool_result roundtrip
        msg_tools = [
            {
                "name": "get_stock",
                "description": "Get inventory count for an item.",
                "input_schema": {
                    "type": "object",
                    "properties": {"item": {"type": "string"}},
                    "required": ["item"],
                },
            }
        ]
        m1 = record_json_exchange(
            client,
            "POST",
            "/v1/messages",
            anthropic_headers,
            {
                "model": MODEL_ID,
                "max_tokens": 512,
                "tools": msg_tools,
                "messages": [{"role": "user", "content": "Check stock for 'widget-7' using get_stock."}],
            },
        )
        m_exchanges = [m1]
        m_content = m1["response"]["body"].get("content", []) if isinstance(m1["response"]["body"], dict) else []
        tu = next((b for b in m_content if isinstance(b, dict) and b.get("type") == "tool_use"), None)
        if tu:
            m2 = record_json_exchange(
                client,
                "POST",
                "/v1/messages",
                anthropic_headers,
                {
                    "model": MODEL_ID,
                    "max_tokens": 512,
                    "tools": msg_tools,
                    "messages": [
                        {"role": "user", "content": "Check stock for 'widget-7' using get_stock."},
                        {"role": "assistant", "content": m_content},
                        {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": tu["id"], "content": json.dumps({"item": "widget-7", "qty": 42})}
                            ],
                        },
                    ],
                },
            )
            m_exchanges.append(m2)
        save_cassette(out_dir, "11_messages_tool_calling", {"exchanges": m_exchanges})

        # 12. Models list
        save_cassette(
            out_dir,
            "12_models_list",
            record_json_exchange(client, "GET", "/v1/models", bearer_headers),
        )

        # 13. Error 400: unsupported reasoning effort
        save_cassette(
            out_dir,
            "13_error_400_invalid_effort",
            record_json_exchange(
                client,
                "POST",
                "/v1/responses",
                bearer_headers,
                {"model": MODEL_ID, "input": "hi", "reasoning": {"effort": "none"}},
            ),
        )

        # 14. Error 404: unknown model
        save_cassette(
            out_dir,
            "14_error_404_unknown_model",
            record_json_exchange(
                client,
                "POST",
                "/v1/responses",
                bearer_headers,
                {"model": "muse-does-not-exist-9.9", "input": "hi"},
            ),
        )

        # 15. Error 401: invalid API key
        bad_headers = {
            "Authorization": "Bearer LLM_invalid_test_key",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        save_cassette(
            out_dir,
            "15_error_401_invalid_key",
            record_json_exchange(
                client,
                "POST",
                "/v1/responses",
                bad_headers,
                {"model": MODEL_ID, "input": "hi"},
            ),
        )

    print("\nAll 15 cassettes recorded and verified secret-free!")


if __name__ == "__main__":
    main()
