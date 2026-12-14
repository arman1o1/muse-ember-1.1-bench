# Empirical Stress Test: Meta Muse Ember 1.1 (`muse-ember-1.1`)

*Live benchmark executed on December 14, 2026 against Meta Model API (`https://api.meta.ai/v1/responses`) across 4 reproducible tracks (total runtime: 117.6s; post-Dec-15 list pricing modeled at \$0.07/1M input, $0.002/1M cached input, and $0.35/1M output).*

## Executive Summary

Meta positions **Muse Ember 1.1** as a lightweight, high-throughput execution worker meant to handle the repetitive tool calls, code edits, and long-document extraction steps that dominate agent costs. Across **132 live API calls** spanning up to **883,749 actual input tokens**, four findings stand out:

1. **Near-1M Long-Context Recall Holds Without Degradation:** Ember 1.1 achieved **100% (4/4 needles + exact multi-hop arithmetic sum)** at every tested context length from **27.7K** up to **883.7K actual tokens**, completing an 884K-token multi-hop extraction in **19.38 seconds** (and 442K tokens in **9.38 seconds**).

2. **99.97% Prompt-Cache Hit Rate Slashes Long-Prefix Cost by \~97%:** On a back-to-back 221K-token shared prefix test, Meta's server-side cache matched **220,788 / 220,862 tokens (99.97%)**, cutting input spend per 1,000 calls from **\$15.46** (cold) to **\$0.45** (warm) at list pricing.

3. **`minimal` Reasoning Effort Is the Production Sweet Spot:** Across 15 verifiable math, combinatorics, and Python-trace problems, every effort tier (`minimal`, `low`, `medium`, `high`, `xhigh`) scored **15/15 (100%)**, while `high`/`xhigh` increased reasoning-token spend by **3.0×** (215 → 654 tokens), p95 tail latency by **2.8×** (4.66s → 13.07s), and cost per 1,000 tasks by **2.87×** (\$0.082 → $0.236).

4. **Zero-Error Structured Output, Parallel Tool Calling & Grounded Abstention:** Ember 1.1 hit **100%** strict JSON schema compliance (15/15), **100%** parallel 3-tool-call argument validity (45/45 tool calls), and **100%** grounded accuracy with **0% false-confidence hallucinations** when explicitly instructed to abstain (`UNKNOWN`) on out-of-context questions.

## Track 1: Long-Context Multi-Needle Multi-Hop (28K → 884K Tokens)

Four `VAULT_FACT` audit records (`ALPHA_NODE`, `BETA_NODE`, `GAMMA_NODE`, `DELTA_NODE`) were embedded at 10%, 35%, 65%, and 90% depth inside synthetic production telemetry logs. The model had to extract all 4 `token_id` and `quota_weight` pairs AND compute their exact integer sum in valid JSON (`effort="low"`).

| Actual Input Tokens | Needles Found | Multi-Hop Sum | End-to-End Latency | Output Tokens (Reasoning) | Implied Cost / Call | 
| ----- | ----- | ----- | ----- | ----- | ----- | 
| **27,683** | 4 / 4 | Exact | **4.25 s** | 591 (490) | \$0.00214 | 
| **110,529** | 4 / 4 | Exact | **5.32 s** | 396 (295) | \$0.00788 | 
| **220,967** | 4 / 4 | Exact | **7.96 s** | 599 (498) | \$0.01568 | 
| **441,910** | 4 / 4 | Exact | **9.38 s** | 462 (361) | \$0.03110 | 
| **883,749** | 4 / 4 | Exact | **19.38 s** | 709 (608) | \$0.06211 | 

### Prompt-Cache Verification (220,862-Token Shared Prefix)

| Run | Input Tokens | Cached Tokens | Cache Hit Rate | Latency | Exact Match | Implied Input Cost / 1K Calls | 
| ----- | ----- | ----- | ----- | ----- | ----- | ----- | 
| Cold Prefix | 220,862 | 0 | 0.00% | 5.62 s | Exact | \$15.46 | 
| Warm Prefix (+1s) | 220,862 | **220,788** | **99.97%** | 5.35 s | Exact | **\$0.45** | 

*See `chart_1_long_context.png` for latency scaling and prefix-cache cost comparison.*

## Track 2: Reasoning-Effort Pareto Frontier (`minimal` → `xhigh`)

All 5 supported reasoning tiers were evaluated on 15 deterministic reasoning problems (modular exponentiation, lattice paths with obstacles, Chinese Remainder Theorem, derangements, XOR prefix ranges, stateful Python execution traces, coin-change DP, Fibonacci mod 1000, and 3×3 matrix determinants).

| Effort Tier | Accuracy | Median Latency | p95 Latency | Mean Reasoning Tokens | Mean Output Tokens | Implied Cost / 1K Tasks | 
| ----- | ----- | ----- | ----- | ----- | ----- | ----- | 
| **`minimal`** | **100.0% (15/15)** | **2.90 s** | **4.66 s** | **215.4** | **225.7** | **\$0.0822** | 
| `low` | 100.0% (15/15) | 3.31 s | 6.87 s | 488.7 | 499.0 | \$0.1778 | 
| `medium` | 100.0% (15/15) | 3.39 s | 6.99 s | 472.3 | 482.6 | \$0.1721 | 
| `high` | 100.0% (15/15) | 4.48 s | 10.76 s | 650.2 | 660.5 | \$0.2344 | 
| `xhigh` | 100.0% (15/15) | 4.14 s | 13.07 s | 654.4 | 664.7 | \$0.2358 | 

**Takeaway:** Notice that `minimal` still performs lightweight internal thinking (\~215 tokens on average) rather than zero-shot guessing (`effort="none"` is rejected with HTTP 400). For production agent loops, starting at `minimal` and escalating to `medium`/`high` only when a verifier or tool check fails cuts cost by **\~2.1–2.9×** and slashes p95 latency nearly in **3×**.

*See `chart_2_effort_pareto.png` for the full Pareto curves.*

## Track 3: Strict JSON Schema & Parallel Multi-Tool-Call Reliability

* **Strict JSON Schema (n=15, `effort="minimal"`):** **100.0%** JSON parse rate, **100.0%** exact schema & type compliance (`str`, `int`, `bool`, `enum`, `list[str]`), median latency **1.98 s**.

* **Parallel 3-Tool Calling (n=15, `effort="low"`):** Each prompt required issuing 3 simultaneous function calls (`2× query_metrics` + `1× create_incident`) with strict enum and non-empty array constraints. Ember 1.1 emitted **45 / 45 (100.0%)** schema-valid tool calls and **15 / 15 (100.0%)** exact 3-call parallel turns, median latency **2.94 s**.

## Track 4: Grounded Extraction vs. Unanswerable Abstention

While external ungrounded trivia benchmarks (AA-Omniscience) have noted a \~24% hallucination rate for Muse Ember 1.1 on parametric recall, agent workflows typically operate over retrieved context. Testing 10 grounded specification questions + 10 explicitly unanswerable questions (with an instruction to answer `UNKNOWN` when absent from context):

| Effort | Grounded Accuracy (n=10) | Unanswerable Abstention (n=10) | False-Confidence Rate | Median Latency | 
| ----- | ----- | ----- | ----- | ----- | 
| `minimal` | **100.0%** | **100.0%** | **0.0%** | 1.91 s | 
| `medium` | **100.0%** | **100.0%** | **0.0%** | 2.18 s | 

**Takeaway:** Pair Muse Ember 1.1 with retrieved documents or deterministic verifiers and explicit abstention prompts—its grounded adherence is rock-solid even at `minimal` effort.

*See `chart_3_reliability_calibration.png` for Tracks 3 & 4 visual summary.*

## Reproducing This Benchmark

```
export MODEL_API_KEY="your_meta_api_key"
python3 run_ember_bench.py --out-dir ./bench_out

```

All raw API responses, token counts, latencies, and chart assets are included in `ember_bench_results.json`.