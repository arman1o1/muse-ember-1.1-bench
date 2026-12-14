# Muse Ember 1.1 Empirical Benchmark & Wire-Protocol VCR Suite

Reproducible 4-track empirical stress test (132 live API calls up to **883.7K actual tokens**), interactive HTML report (GitHub Pages ready in `docs/index.html`), zero-dependency Python adapter (`src/meta_provider.py`), and **15 sanitized live VCR cassettes** covering all three Meta Model API wire protocols (`/v1/responses`, `/v1/chat/completions`, `/v1/messages`).

## Key Verified Findings (Dec 14, 2026)

| Track | Result |
|---|---|
| **Long-Context Multi-Needle Multi-Hop** | **4/4 exact** from 27.7K up to **883,749 actual tokens** (19.38 s at 884K) |
| **221K Prefix Caching** | **99.97% cache hit** (220,788 / 220,862 tokens), cutting input cost ~97% |
| **Reasoning-Effort Pareto (`minimal` → `xhigh`)** | **15/15 (100%)** on all 5 tiers; `minimal` is **2.87× cheaper** with **2.8× lower p95 latency** |
| **Structured Output & Parallel Tools** | **100%** strict JSON (15/15) & **100%** parallel 3-tool calls (45/45) |
| **Grounded Extraction vs. Abstention** | **100%** grounded accuracy, **0%** false-confidence hallucination |
| **Offline VCR Cassette Suite** | **16/16 passing** across `/v1/responses`, `/v1/chat/completions`, `/v1/messages` |

## Repository Layout

- `docs/index.html` — Self-contained interactive HTML article (enable GitHub Pages on `main` → `/docs` to publish live).
- `docs/WIRE_PROTOCOL_SPEC.md` — Observed Meta Model API wire quirks (SSE blank-line framing, trailing `[DONE]`, `redacted_thinking`, `reasoning.encrypted_content`).
- `bench/` — Reproducible benchmark harness (`run_ember_bench.py`), raw JSON telemetry, Markdown report, and 3 PNG charts.
- `src/meta_provider.py` — Zero-dependency Python adapter + tolerant SSE parser + offline VCR replay.
- `tests/` — Offline `pytest` integration suite + 15 scrubbed JSON cassettes.

## Quickstart (Offline CI)

```bash
pytest -v
```

## Re-Run Live Benchmark

```bash
export MODEL_API_KEY="your_meta_api_key"
python3 bench/run_ember_bench.py --out-dir ./bench_out
```
