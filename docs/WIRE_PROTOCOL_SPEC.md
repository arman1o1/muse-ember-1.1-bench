# Meta Model API Wire-Protocol Reference & VCR Cassette Suite

*Captured live from `https://api.meta.ai` on December 14, 2026 against `muse-ember-1.1` across all three supported wire protocols, sanitized of credentials, and verified offline with `pytest`.*

## Endpoints & Protocols Covered (15 Cassettes)

| # | Cassette File | Endpoint | Coverage |
|---|---|---|---|
| 01 | `01_responses_basic.json` | `POST /v1/responses` | Non-streaming completion + `reasoning` output item + token usage |
| 02 | `02_responses_streaming_sse.json` | `POST /v1/responses` | Live SSE lifecycle (`response.created` → `response.output_text.delta` → `response.completed`) |
| 03 | `03_responses_encrypted_reasoning_multiturn.json` | `POST /v1/responses` | 2-turn stateless `include: ["reasoning.encrypted_content"]` replay |
| 04 | `04_responses_tool_calling_roundtrip.json` | `POST /v1/responses` | 2-turn `function_call` → `function_call_output` roundtrip |
| 05 | `05_responses_vision_image_input.json` | `POST /v1/responses` | Multimodal `input_image` (`data:image/png;base64,...`) |
| 06 | `06_chat_completions_basic.json` | `POST /v1/chat/completions` | OpenAI-compatible response + `completion_tokens_details.reasoning_tokens` |
| 07 | `07_chat_completions_streaming_sse.json` | `POST /v1/chat/completions` | OpenAI SSE delta chunks + `stream_options.include_usage` + `[DONE]` |
| 08 | `08_chat_completions_tool_calling.json` | `POST /v1/chat/completions` | OpenAI `tools` → `tool_calls` → `role: "tool"` roundtrip |
| 09 | `09_messages_basic.json` | `POST /v1/messages` | Anthropic Messages format + `redacted_thinking` block preservation |
| 10 | `10_messages_streaming_sse.json` | `POST /v1/messages` | Anthropic SSE (`message_start` → `content_block_delta` → `message_stop`) |
| 11 | `11_messages_tool_calling.json` | `POST /v1/messages` | Anthropic `tool_use` → `tool_result` roundtrip |
| 12 | `12_models_list.json` | `GET /v1/models` | Live model catalog (11 models including `muse-ember-1.1`, `muse-spark-1.3`, `muse-wonder-1.0`) |
| 13 | `13_error_400_invalid_effort.json` | `POST /v1/responses` | Real `400` envelope (`reasoning.effort = "none"` rejected) |
| 14 | `14_error_404_unknown_model.json` | `POST /v1/responses` | Real `404` envelope (`code: "model_not_found"`) |
| 15 | `15_error_401_invalid_key.json` | `POST /v1/responses` | Real `401` envelope (`code: "invalid_api_key"`) |

## Key Observed Wire Quirks (Important for SDK / Client Authors)

1. **SSE Blank-Line Framing:** Meta's SSE endpoints emit `\n\n` between `event: <name>` and `data: <json>` lines (and `\n\n\n\n` between events). Naive SSE parsers that flush on every single blank line will emit orphaned `event`-only frames and lose the `event` label on the following `data` line. Track `pending_event` across empty lines until `data:` arrives (implemented in `meta_provider.parse_sse_events`).
2. **Anthropic `/v1/messages` Returns `redacted_thinking` Blocks:** Even without explicit extended-thinking parameters, `/v1/messages` returns `{"type": "redacted_thinking", "data": "..."}` ahead of `{"type": "text", "text": "..."}`. Clients must preserve these blocks verbatim in multi-turn assistant history.
3. **Reasoning Tokens Count Against Output Budgets:** Setting `max_tokens: 256` on `/v1/messages` can exhaust the budget inside internal thinking and terminate with `stop_reason: "max_tokens"` before emitting text. Use `>= 1024` for reasoning models.
4. **Supported `reasoning.effort` Enum:** `[minimal, low, medium, high, xhigh, max]`. Passing `"none"` returns HTTP `400 invalid_request_error` with `param: "reasoning.effort"`.
5. **Stateless Encrypted Reasoning Continuity:** Passing `"include": ["reasoning.encrypted_content"]` on `/v1/responses` returns a `reasoning` item with populated `encrypted_content`, which replays cleanly in subsequent turns without server-side state.
6. **Trailing `[DONE]` on `/v1/responses` SSE:** Meta appends a final `data: [DONE]` frame after `response.completed` (mirroring `/v1/chat/completions`).
7. **Rate-Limit Headers:** Meta returns `x-ratelimit-limit-requests`, `x-ratelimit-remaining-requests`, `x-ratelimit-limit-tokens`, and `x-ratelimit-remaining-tokens` on standard responses.

## Run Offline Integration Tests

```bash
pytest -v test_meta_cassettes.py
```
