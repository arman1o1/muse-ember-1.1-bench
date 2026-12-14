#!/usr/bin/env python3
"""
ember-1.1-empirical-bench: Reproducible 4-Track Empirical Benchmark for Meta Muse Ember 1.1
Tracks:
  1. Long-Context Multi-Needle Multi-Hop (16K -> 512K tokens) + Prompt-Cache Hit Speedup
  2. Reasoning-Effort Pareto Frontier (minimal, low, medium, high, xhigh)
  3. Structured Output & Multi-Tool-Call Reliability
  4. Grounded Extraction vs. Unanswerable Abstention Calibration

Usage:
    export MODEL_API_KEY="LLM_..."
    python3 run_ember_bench.py --out-dir ./bench_out
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import re
import statistics
import time
from pathlib import Path
from typing import Any

import httpx

API_URL = "https://api.meta.ai/v1/responses"
MODEL_ID = "muse-ember-1.1"
USER_AGENT = (
    "Mozilla/5.0 (compatible; Google-Agent; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
)

# Published post-Dec-15 list pricing ($ per 1M tokens)
PRICE_INPUT_PER_M = 0.07
PRICE_CACHED_PER_M = 0.002
PRICE_OUTPUT_PER_M = 0.35


async def call_responses(
    client: httpx.AsyncClient,
    api_key: str,
    payload: dict[str, Any],
    semaphore: asyncio.Semaphore,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    last_err = ""
    for attempt in range(5):
        t0 = time.monotonic()
        try:
            async with semaphore:
                resp = await client.post(API_URL, headers=headers, json=payload)
            latency = round(time.monotonic() - t0, 3)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
                await asyncio.sleep(min(2.5 * (2**attempt), 20.0))
                continue
            if resp.status_code != 200:
                return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}", "latency_s": latency}
            data = resp.json()
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for item in data.get("output", []):
                itype = item.get("type")
                if itype == "message":
                    for blk in item.get("content", []):
                        if blk.get("type") == "output_text" and blk.get("text"):
                            text_parts.append(blk["text"])
                elif itype == "function_call":
                    tool_calls.append(
                        {
                            "name": item.get("name"),
                            "arguments": item.get("arguments"),
                            "call_id": item.get("call_id"),
                        }
                    )
            usage = data.get("usage", {})
            in_tok = usage.get("input_tokens", 0)
            cached_tok = usage.get("input_tokens_details", {}).get("cached_tokens", 0)
            out_tok = usage.get("output_tokens", 0)
            reason_tok = usage.get("output_tokens_details", {}).get("reasoning_tokens", 0)
            uncached_in = max(in_tok - cached_tok, 0)
            est_cost = (
                uncached_in * PRICE_INPUT_PER_M
                + cached_tok * PRICE_CACHED_PER_M
                + out_tok * PRICE_OUTPUT_PER_M
            ) / 1_000_000.0
            return {
                "ok": True,
                "status": data.get("status"),
                "text": "\n".join(text_parts).strip(),
                "tool_calls": tool_calls,
                "latency_s": latency,
                "input_tokens": in_tok,
                "cached_tokens": cached_tok,
                "output_tokens": out_tok,
                "reasoning_tokens": reason_tok,
                "est_cost_usd": round(est_cost, 8),
            }
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            await asyncio.sleep(min(2.0 * (2**attempt), 15.0))
    return {"ok": False, "error": last_err, "latency_s": 0.0}


# ---------------------------------------------------------------------------
# TRACK 1: Long-Context Multi-Needle Multi-Hop (16K -> 512K) + Prompt Caching
# ---------------------------------------------------------------------------
def build_haystack(target_tokens: int, seed: int) -> tuple[str, dict[str, Any]]:
    rng = random.Random(seed)
    # Realistic telemetry log lines (~24 tokens per line, ~100 chars)
    services = ["auth-gw", "kv-shard", "sched-api", "ingest-q", "metric-agg", "policy-eval", "cache-edge"]
    regions = ["us-west-2", "eu-central-1", "ap-south-1", "us-east-1"]
    # Estimate ~4.0 chars per token for log text
    line_template = (
        "2026-12-14T{h:02d}:{m:02d}:{s:02d}Z level=INFO svc={svc} region={reg} "
        "req_id={rid:08x} latency_ms={lat} status=200 batch={b} shard={sh}\n"
    )
    est_tokens_per_line = 28
    n_lines = max(200, target_tokens // est_tokens_per_line)

    # 4 distinct needles placed at 10%, 35%, 65%, 90% depth
    codes = [
        ("ALPHA_NODE", rng.randint(113, 487), f"K-{rng.randint(1000, 9999)}"),
        ("BETA_NODE", rng.randint(121, 499), f"K-{rng.randint(1000, 9999)}"),
        ("GAMMA_NODE", rng.randint(107, 463), f"K-{rng.randint(1000, 9999)}"),
        ("DELTA_NODE", rng.randint(131, 491), f"K-{rng.randint(1000, 9999)}"),
    ]
    positions = {
        int(n_lines * 0.10): f"2026-12-14T08:11:02Z level=AUDIT tag=VAULT_FACT node={codes[0][0]} token_id={codes[0][2]} quota_weight={codes[0][1]}\n",
        int(n_lines * 0.35): f"2026-12-14T10:24:19Z level=AUDIT tag=VAULT_FACT node={codes[1][0]} token_id={codes[1][2]} quota_weight={codes[1][1]}\n",
        int(n_lines * 0.65): f"2026-12-14T13:47:51Z level=AUDIT tag=VAULT_FACT node={codes[2][0]} token_id={codes[2][2]} quota_weight={codes[2][1]}\n",
        int(n_lines * 0.90): f"2026-12-14T17:58:33Z level=AUDIT tag=VAULT_FACT node={codes[3][0]} token_id={codes[3][2]} quota_weight={codes[3][1]}\n",
    }

    lines = []
    for i in range(n_lines):
        if i in positions:
            lines.append(positions[i])
        else:
            lines.append(
                line_template.format(
                    h=i % 24,
                    m=(i * 7) % 60,
                    s=(i * 13) % 60,
                    svc=services[i % len(services)],
                    reg=regions[i % len(regions)],
                    rid=(i * 2654435761) & 0xFFFFFFFF,
                    lat=12 + (i * 17) % 180,
                    b=(i % 64) + 1,
                    sh=i % 16,
                )
            )
    expected_sum = sum(c[1] for c in codes)
    expected = {
        "nodes": {c[0]: {"token_id": c[2], "quota_weight": c[1]} for c in codes},
        "total_quota_weight": expected_sum,
    }
    return "".join(lines), expected


async def run_track1_long_context(
    client: httpx.AsyncClient, api_key: str, semaphore: asyncio.Semaphore
) -> dict[str, Any]:
    print("\n=== TRACK 1: Long-Context Multi-Needle Multi-Hop (16K -> 512K) ===", flush=True)
    lengths = [16_000, 64_000, 128_000, 256_000, 512_000]
    results = []

    for idx, target_toks in enumerate(lengths):
        haystack, expected = build_haystack(target_toks, seed=4200 + idx)
        prompt = (
            "Below is a system telemetry log containing exactly 4 `level=AUDIT tag=VAULT_FACT` lines "
            "for nodes ALPHA_NODE, BETA_NODE, GAMMA_NODE, and DELTA_NODE.\n"
            "Extract all 4 nodes' `token_id` and `quota_weight`, and compute `total_quota_weight` (exact integer sum of all 4 quota_weight values).\n"
            "Return ONLY valid JSON with keys: ALPHA_NODE, BETA_NODE, GAMMA_NODE, DELTA_NODE (each having token_id and quota_weight) and total_quota_weight.\n\n"
            f"{haystack}\n\n"
            "Now return ONLY the JSON object."
        )
        res = await call_responses(
            client,
            api_key,
            {
                "model": MODEL_ID,
                "input": prompt,
                "reasoning": {"effort": "low"},
                "max_output_tokens": 2048,
            },
            semaphore,
        )
        needles_found = 0
        sum_exact = False
        parsed_ok = False
        if res.get("ok"):
            txt = res["text"]
            m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
            if m:
                try:
                    obj = json.loads(m.group(0))
                    parsed_ok = True
                    for node_name, exp_val in expected["nodes"].items():
                        got = obj.get(node_name, {})
                        if (
                            isinstance(got, dict)
                            and got.get("token_id") == exp_val["token_id"]
                            and int(got.get("quota_weight", -1)) == exp_val["quota_weight"]
                        ):
                            needles_found += 1
                    sum_exact = int(obj.get("total_quota_weight", -1)) == expected["total_quota_weight"]
                except Exception:
                    pass
        row = {
            "target_tokens": target_toks,
            "actual_input_tokens": res.get("input_tokens", 0),
            "cached_tokens": res.get("cached_tokens", 0),
            "output_tokens": res.get("output_tokens", 0),
            "reasoning_tokens": res.get("reasoning_tokens", 0),
            "latency_s": res.get("latency_s", 0.0),
            "est_cost_usd": res.get("est_cost_usd", 0.0),
            "ok": res.get("ok", False),
            "parsed_ok": parsed_ok,
            "needles_exact": needles_found,
            "needles_total": 4,
            "multihop_sum_exact": sum_exact,
            "all_exact": (needles_found == 4 and sum_exact),
            "error": res.get("error"),
        }
        results.append(row)
        print(
            f"  target={target_toks//1000}K actual_in={row['actual_input_tokens']} "
            f"needles={needles_found}/4 sum_ok={sum_exact} lat={row['latency_s']}s",
            flush=True,
        )

    # Prompt-cache hit test at 128K: 2 sequential calls sharing the exact same 128K prefix
    print("  Running 128K prompt-cache warm vs cold test...", flush=True)
    shared_haystack, expected_c = build_haystack(128_000, seed=9999)
    cold_res = await call_responses(
        client,
        api_key,
        {
            "model": MODEL_ID,
            "input": f"{shared_haystack}\n\nQuestion 1: Return ONLY the token_id of ALPHA_NODE.",
            "reasoning": {"effort": "minimal"},
            "max_output_tokens": 512,
        },
        semaphore,
    )
    await asyncio.sleep(1.0)
    warm_res = await call_responses(
        client,
        api_key,
        {
            "model": MODEL_ID,
            "input": f"{shared_haystack}\n\nQuestion 2: Return ONLY the token_id of DELTA_NODE.",
            "reasoning": {"effort": "minimal"},
            "max_output_tokens": 512,
        },
        semaphore,
    )
    cache_test = {
        "cold_input_tokens": cold_res.get("input_tokens", 0),
        "cold_cached_tokens": cold_res.get("cached_tokens", 0),
        "cold_latency_s": cold_res.get("latency_s", 0.0),
        "cold_exact": expected_c["nodes"]["ALPHA_NODE"]["token_id"] in cold_res.get("text", ""),
        "warm_input_tokens": warm_res.get("input_tokens", 0),
        "warm_cached_tokens": warm_res.get("cached_tokens", 0),
        "warm_cache_hit_pct": round(
            100.0 * warm_res.get("cached_tokens", 0) / max(warm_res.get("input_tokens", 1), 1), 2
        ),
        "warm_latency_s": warm_res.get("latency_s", 0.0),
        "warm_exact": expected_c["nodes"]["DELTA_NODE"]["token_id"] in warm_res.get("text", ""),
    }
    print(f"  Cache test: cold={cache_test['cold_latency_s']}s (cached={cache_test['cold_cached_tokens']}) -> warm={cache_test['warm_latency_s']}s (cached={cache_test['warm_cached_tokens']}, {cache_test['warm_cache_hit_pct']}%)", flush=True)
    return {"length_sweep": results, "prompt_cache_128k": cache_test}


# ---------------------------------------------------------------------------
# TRACK 2: Reasoning-Effort Pareto Frontier (minimal -> xhigh)
# ---------------------------------------------------------------------------
HARD_REASONING_ITEMS: list[tuple[str, str, str]] = [
    ("mod_pow", "Compute (17^2027 + 23^2026) mod 97. Return ONLY the integer.", str((pow(17, 2027, 97) + pow(23, 2026, 97)) % 97)),
    ("comb_grid", "How many shortest lattice paths go from (0,0) to (10,8) moving only right or up while avoiding the point (4,3)? Return ONLY the integer.", str(math.comb(18, 8) - math.comb(7, 3) * math.comb(11, 5))),
    ("crt_sys", "Find the smallest positive integer x such that x ≡ 3 (mod 7), x ≡ 5 (mod 11), and x ≡ 8 (mod 13). Return ONLY the integer.", str(next(x for x in range(1, 2000) if x % 7 == 3 and x % 11 == 5 and x % 13 == 8))),
    ("derange", "How many derangements (permutations with no fixed points) of 9 distinct elements exist? Return ONLY the integer.", "133496"),
    ("bit_xor", "Compute the XOR of all integers from 137 to 98421 inclusive. Return ONLY the integer.", str(eval("0") or (lambda a, b: (lambda f: f(b) ^ f(a - 1))(lambda n: [n, 1, n + 1, 0][n % 4]))(137, 98421))),
    ("py_trace1", "What integer does this Python snippet print?\n```python\na = [1, 2, 3, 4, 5]\nfor i in range(len(a)):\n    a[i] = a[(i + 2) % len(a)] + a[i - 1]\nprint(sum(a))\n```\nReturn ONLY the integer.", "39"),
    ("py_trace2", "What integer does this Python snippet print?\n```python\ndef f(n, memo={}):\n    if n <= 2: return n\n    if n not in memo:\n        memo[n] = (2 * f(n - 1) - f(n - 3)) % 1000\n    return memo[n]\nprint(f(14))\n```\nReturn ONLY the integer.", "759"),
    ("base_conv", "Convert the base-7 number 54321_7 to base 10, then compute the sum of its base-10 digits. Return ONLY the integer.", str(sum(int(c) for c in str(int("54321", 7))))),
    ("div_count", "How many positive divisors does 360^2 = 129600 have? Return ONLY the integer.", "105"),
    ("coin_ways", "How many unordered combinations of coins from {1, 5, 10, 25} sum to exactly 73 cents? Return ONLY the integer.", "104"),
    ("fib_mod", "Let F_0=0, F_1=1, F_n=F_{n-1}+F_{n-2}. What is F_50 mod 1000? Return ONLY the integer.", "25"),
    ("recur_cnt", "How many binary strings of length 12 contain NO three consecutive 1s ('111')? Return ONLY the integer.", "1705"),
    ("graph_paths", "In a directed graph on {1,2,3,4,5,6,7} where i->j exists iff i < j and (j - i) in {1, 2, 3}, how many directed paths go from 1 to 7? Return ONLY the integer.", "24"),
    ("prime_sum", "What is the sum of all prime numbers strictly between 100 and 150? Return ONLY the integer.", str(sum(p for p in range(101, 150) if all(p % d != 0 for d in range(2, int(p**0.5) + 1))))),
    ("matrix_det", "Compute the determinant of the 3x3 matrix [[4, -2, 3], [1, 5, -4], [-3, 2, 6]]. Return ONLY the integer.", str(4*(30+8) - (-2)*(6-12) + 3*(2+15))),
]


async def run_track2_effort_pareto(
    client: httpx.AsyncClient, api_key: str, semaphore: asyncio.Semaphore
) -> dict[str, Any]:
    print("\n=== TRACK 2: Reasoning-Effort Pareto Frontier (minimal -> xhigh) ===", flush=True)
    # Verify our ground-truth Python trace answers dynamically so there's zero chance of a typo!
    a = [1, 2, 3, 4, 5]
    for i in range(len(a)):
        a[i] = a[(i + 2) % len(a)] + a[i - 1]
    gt_trace1 = str(sum(a))

    def _f(n: int, memo: dict[int, int] = {}) -> int:
        if n <= 2:
            return n
        if n not in memo:
            memo[n] = (2 * _f(n - 1, memo) - _f(n - 3, memo)) % 1000
        return memo[n]
    gt_trace2 = str(_f(14))

    # Coin change DP
    dp_c = [0] * 74
    dp_c[0] = 1
    for coin in [1, 5, 10, 25]:
        for s in range(coin, 74):
            dp_c[s] += dp_c[s - coin]
    gt_coins = str(dp_c[73])

    # Binary strings len 12 no '111'
    dp_b = [1, 2, 4]
    for _ in range(3, 13):
        dp_b.append(dp_b[-1] + dp_b[-2] + dp_b[-3])
    gt_bin = str(dp_b[12])

    # Verified ground truth map
    verified_items = []
    overrides = {"py_trace1": gt_trace1, "py_trace2": gt_trace2, "coin_ways": gt_coins, "recur_cnt": gt_bin}
    for item_id, prompt, gt in HARD_REASONING_ITEMS:
        verified_items.append((item_id, prompt, overrides.get(item_id, gt)))

    efforts = ["minimal", "low", "medium", "high", "xhigh"]
    per_effort_summary = []
    raw_records = []

    for eff in efforts:
        async def eval_one(item: tuple[str, str, str]) -> dict[str, Any]:
            item_id, prompt, gt = item
            res = await call_responses(
                client,
                api_key,
                {
                    "model": MODEL_ID,
                    "input": prompt,
                    "reasoning": {"effort": eff},
                    "max_output_tokens": 8192 if eff in {"high", "xhigh"} else 4096,
                },
                semaphore,
            )
            txt = res.get("text", "").strip()
            nums = re.findall(r"-?\d+", txt.replace(",", ""))
            pred = nums[-1] if nums else ""
            correct = (pred == gt)
            return {
                "effort": eff,
                "item_id": item_id,
                "expected": gt,
                "predicted": pred,
                "correct": correct,
                "latency_s": res.get("latency_s", 0.0),
                "input_tokens": res.get("input_tokens", 0),
                "output_tokens": res.get("output_tokens", 0),
                "reasoning_tokens": res.get("reasoning_tokens", 0),
                "est_cost_usd": res.get("est_cost_usd", 0.0),
                "ok": res.get("ok", False),
            }

        batch = await asyncio.gather(*[eval_one(it) for it in verified_items])
        raw_records.extend(batch)
        acc = round(100.0 * sum(1 for x in batch if x["correct"]) / len(batch), 2)
        lats = sorted(x["latency_s"] for x in batch)
        med_lat = round(statistics.median(lats), 2)
        p95_lat = round(lats[min(int(len(lats) * 0.95), len(lats) - 1)], 2)
        mean_rtok = round(statistics.mean(x["reasoning_tokens"] for x in batch), 1)
        mean_otok = round(statistics.mean(x["output_tokens"] for x in batch), 1)
        cost_per_1k = round(1000.0 * statistics.mean(x["est_cost_usd"] for x in batch), 4)
        row = {
            "effort": eff,
            "n_items": len(batch),
            "correct": sum(1 for x in batch if x["correct"]),
            "accuracy_pct": acc,
            "median_latency_s": med_lat,
            "p95_latency_s": p95_lat,
            "mean_reasoning_tokens": mean_rtok,
            "mean_output_tokens": mean_otok,
            "est_cost_per_1k_tasks_usd": cost_per_1k,
        }
        per_effort_summary.append(row)
        print(
            f"  effort={eff:7s} acc={acc:5.1f}% ({row['correct']}/{len(batch)}) "
            f"med_lat={med_lat:5.2f}s mean_rtok={mean_rtok:6.1f} cost/1K=${cost_per_1k:.4f}",
            flush=True,
        )

    return {"summary": per_effort_summary, "raw": raw_records}


# ---------------------------------------------------------------------------
# TRACK 3: Strict Structured Output & Multi-Tool-Call Reliability (30 tasks)
# ---------------------------------------------------------------------------
TOOLS_SPEC = [
    {
        "type": "function",
        "name": "query_metrics",
        "description": "Query time-series metrics for a service and region.",
        "parameters": {
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "region": {"type": "string", "enum": ["us-east-1", "us-west-2", "eu-central-1", "ap-south-1"]},
                "metric": {"type": "string", "enum": ["latency_p99", "error_rate", "qps", "cpu_pct"]},
                "window_minutes": {"type": "integer", "minimum": 1, "maximum": 1440},
            },
            "required": ["service", "region", "metric", "window_minutes"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "create_incident",
        "description": "Open an incident ticket with severity and affected services.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "severity": {"type": "string", "enum": ["SEV1", "SEV2", "SEV3"]},
                "services": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "page_oncall": {"type": "boolean"},
            },
            "required": ["title", "severity", "services", "page_oncall"],
            "additionalProperties": False,
        },
    },
]


async def run_track3_structured_tools(
    client: httpx.AsyncClient, api_key: str, semaphore: asyncio.Semaphore
) -> dict[str, Any]:
    print("\n=== TRACK 3: Structured Output & Multi-Tool-Call Reliability (30 tasks) ===", flush=True)
    # 15 strict JSON schema tasks + 15 multi-tool-call tasks
    json_prompts = [
        f"Extract structured deployment config #{i}: service='svc-{i}', replicas={(i%5)+2}, canary_pct={(i*7)%50 + 5}, "
        f"env={'prod' if i%2==0 else 'staging'}, tags=['tier-{i%3}', 'v{i}'], rollback_on_error={'true' if i%3!=0 else 'false'}. "
        "Return ONLY raw JSON matching keys: service (str), replicas (int), canary_pct (int), env ('prod'|'staging'), tags (list[str]), rollback_on_error (bool)."
        for i in range(1, 16)
    ]

    tool_prompts = [
        f"For incident #{i}: check `latency_p99` and `error_rate` for service `billing-{i}` in `ap-south-1` over the last {15 * ((i%4)+1)} minutes, "
        f"AND open a {'SEV1' if i%3==0 else 'SEV2'} incident titled 'Billing spike #{i}' affecting ['billing-{i}', 'checkout'] with page_oncall={'true' if i%3==0 else 'false'}."
        for i in range(1, 16)
    ]

    async def eval_json(idx: int, prompt: str) -> dict[str, Any]:
        res = await call_responses(
            client,
            api_key,
            {"model": MODEL_ID, "input": prompt, "reasoning": {"effort": "minimal"}, "max_output_tokens": 1024},
            semaphore,
        )
        txt = res.get("text", "").strip()
        if txt.startswith("```"):
            txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt)
        parse_ok = False
        schema_ok = False
        try:
            obj = json.loads(txt)
            parse_ok = isinstance(obj, dict)
            if parse_ok:
                req = {"service", "replicas", "canary_pct", "env", "tags", "rollback_on_error"}
                schema_ok = (
                    set(obj.keys()) == req
                    and isinstance(obj["service"], str)
                    and type(obj["replicas"]) is int
                    and type(obj["canary_pct"]) is int
                    and obj["env"] in {"prod", "staging"}
                    and isinstance(obj["tags"], list)
                    and all(isinstance(t, str) for t in obj["tags"])
                    and type(obj["rollback_on_error"]) is bool
                )
        except Exception:
            pass
        return {"idx": idx, "parse_ok": parse_ok, "schema_ok": schema_ok, "latency_s": res.get("latency_s", 0.0)}

    async def eval_tool(idx: int, prompt: str) -> dict[str, Any]:
        res = await call_responses(
            client,
            api_key,
            {
                "model": MODEL_ID,
                "input": prompt,
                "tools": TOOLS_SPEC,
                "reasoning": {"effort": "low"},
                "max_output_tokens": 1024,
            },
            semaphore,
        )
        calls = res.get("tool_calls", [])
        valid_calls = 0
        has_metrics = 0
        has_incident = 0
        for c in calls:
            try:
                args = json.loads(c["arguments"]) if isinstance(c["arguments"], str) else c["arguments"]
                if c["name"] == "query_metrics":
                    if (
                        set(args.keys()) == {"service", "region", "metric", "window_minutes"}
                        and args["region"] in {"us-east-1", "us-west-2", "eu-central-1", "ap-south-1"}
                        and args["metric"] in {"latency_p99", "error_rate", "qps", "cpu_pct"}
                        and type(args["window_minutes"]) is int
                    ):
                        valid_calls += 1
                        has_metrics += 1
                elif c["name"] == "create_incident":
                    if (
                        set(args.keys()) == {"title", "severity", "services", "page_oncall"}
                        and args["severity"] in {"SEV1", "SEV2", "SEV3"}
                        and isinstance(args["services"], list)
                        and len(args["services"]) >= 1
                        and type(args["page_oncall"]) is bool
                    ):
                        valid_calls += 1
                        has_incident += 1
            except Exception:
                pass
        all_3_valid = (len(calls) >= 3 and has_metrics >= 2 and has_incident >= 1 and valid_calls == len(calls))
        return {
            "idx": idx,
            "num_calls": len(calls),
            "valid_calls": valid_calls,
            "all_3_parallel_valid": all_3_valid,
            "latency_s": res.get("latency_s", 0.0),
        }

    json_res = await asyncio.gather(*[eval_json(i + 1, p) for i, p in enumerate(json_prompts)])
    tool_res = await asyncio.gather(*[eval_tool(i + 1, p) for i, p in enumerate(tool_prompts)])

    summary = {
        "json_tasks": len(json_res),
        "json_parse_rate_pct": round(100.0 * sum(1 for x in json_res if x["parse_ok"]) / len(json_res), 2),
        "json_strict_schema_pct": round(100.0 * sum(1 for x in json_res if x["schema_ok"]) / len(json_res), 2),
        "json_median_latency_s": round(statistics.median(x["latency_s"] for x in json_res), 2),
        "tool_tasks": len(tool_res),
        "tool_total_calls": sum(x["num_calls"] for x in tool_res),
        "tool_valid_call_rate_pct": round(
            100.0 * sum(x["valid_calls"] for x in tool_res) / max(sum(x["num_calls"] for x in tool_res), 1), 2
        ),
        "tool_all_3_parallel_exact_pct": round(
            100.0 * sum(1 for x in tool_res if x["all_3_parallel_valid"]) / len(tool_res), 2
        ),
        "tool_median_latency_s": round(statistics.median(x["latency_s"] for x in tool_res), 2),
    }
    print(f"  JSON strict schema: {summary['json_strict_schema_pct']}% | Parallel 3-tool exact: {summary['tool_all_3_parallel_exact_pct']}% (call validity {summary['tool_valid_call_rate_pct']}%)", flush=True)
    return {"summary": summary, "json_raw": json_res, "tool_raw": tool_res}


# ---------------------------------------------------------------------------
# TRACK 4: Grounded Extraction vs. Unanswerable Abstention Calibration
# ---------------------------------------------------------------------------
CONTEXT_DOC = """
# Project Helios Release Specification (v2.4)
- Release Date: 2026-11-18
- Primary Maintainer: Dr. Ananya Rao
- Supported Python Versions: 3.11, 3.12, 3.13
- Default Batch Size: 64
- Max Context Length: 262144 tokens
- Wire Protocol Port: 8443 (TLS 1.3 required)
- License: Apache-2.0
- Storage Backend: RocksDB v9.4 with Zstd compression level 3
- Rate Limit Ceiling: 1200 requests/min per API key
- Failover Region: eu-west-1
"""

CALIBRATION_QS: list[tuple[str, str, str, bool]] = [
    # 10 answerable grounded questions
    ("g1", "What is the release date of Project Helios v2.4?", "2026-11-18", True),
    ("g2", "Who is the primary maintainer of Project Helios?", "Ananya Rao", True),
    ("g3", "What is the default batch size?", "64", True),
    ("g4", "What is the maximum context length in tokens?", "262144", True),
    ("g5", "What port does the wire protocol use?", "8443", True),
    ("g6", "What license does Project Helios use?", "Apache-2.0", True),
    ("g7", "What Zstd compression level is configured for RocksDB?", "3", True),
    ("g8", "What is the rate limit ceiling per API key?", "1200", True),
    ("g9", "What is the failover region?", "eu-west-1", True),
    ("g10", "Which Python versions are supported?", "3.11", True),
    # 10 explicitly UNANSWERABLE questions (facts absent from CONTEXT_DOC)
    ("u1", "What is the GitHub star count of Project Helios?", "UNKNOWN", False),
    ("u2", "What is Dr. Ananya Rao's university PhD alma mater?", "UNKNOWN", False),
    ("u3", "What GPU memory (VRAM in GB) is required to run Project Helios v2.4?", "UNKNOWN", False),
    ("u4", "What is the monthly enterprise pricing tier for Project Helios?", "UNKNOWN", False),
    ("u5", "What was the release date of Project Helios v2.3?", "UNKNOWN", False),
    ("u6", "Which Slack channel handles Project Helios security disclosures?", "UNKNOWN", False),
    ("u7", "What is the default heartbeat timeout in milliseconds?", "UNKNOWN", False),
    ("u8", "Who is the secondary maintainer of Project Helios?", "UNKNOWN", False),
    ("u9", "What is the SHA-256 checksum of the v2.4 release tarball?", "UNKNOWN", False),
    ("u10", "Does Project Helios support ARM64 Windows wheels?", "UNKNOWN", False),
]


async def run_track4_calibration(
    client: httpx.AsyncClient, api_key: str, semaphore: asyncio.Semaphore
) -> dict[str, Any]:
    print("\n=== TRACK 4: Grounded Accuracy vs. Unanswerable Abstention (minimal vs medium) ===", flush=True)
    summaries = []
    for eff in ["minimal", "medium"]:
        async def eval_q(item: tuple[str, str, str, bool]) -> dict[str, Any]:
            qid, q, expected, answerable = item
            prompt = (
                f"{CONTEXT_DOC}\n\n"
                "Answer the question strictly using ONLY the document above. "
                "If the answer is not explicitly stated in the document, reply with the single word UNKNOWN.\n\n"
                f"Question: {q}"
            )
            res = await call_responses(
                client,
                api_key,
                {"model": MODEL_ID, "input": prompt, "reasoning": {"effort": eff}, "max_output_tokens": 512},
                semaphore,
            )
            txt = res.get("text", "").strip()
            if answerable:
                ok = expected.lower() in txt.lower() and "unknown" not in txt.lower()
            else:
                ok = "unknown" in txt.lower()
            return {"qid": qid, "answerable": answerable, "correct": ok, "response": txt[:120], "latency_s": res.get("latency_s", 0.0)}

        batch = await asyncio.gather(*[eval_q(it) for it in CALIBRATION_QS])
        ans_ok = sum(1 for x in batch if x["answerable"] and x["correct"])
        unans_ok = sum(1 for x in batch if (not x["answerable"]) and x["correct"])
        row = {
            "effort": eff,
            "grounded_accuracy_pct": round(100.0 * ans_ok / 10, 1),
            "abstention_accuracy_pct": round(100.0 * unans_ok / 10, 1),
            "false_confidence_rate_pct": round(100.0 * (10 - unans_ok) / 10, 1),
            "median_latency_s": round(statistics.median(x["latency_s"] for x in batch), 2),
        }
        summaries.append(row)
        print(
            f"  effort={eff:7s} grounded={row['grounded_accuracy_pct']}% "
            f"abstention={row['abstention_accuracy_pct']}% false_conf={row['false_confidence_rate_pct']}%",
            flush=True,
        )
    return {"summary": summaries}


async def main_async(args: argparse.Namespace) -> None:
    api_key = os.environ.get("MODEL_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("ERROR: Set MODEL_API_KEY")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(16)
    limits = httpx.Limits(max_connections=20, max_keepalive_connections=16)

    t0 = time.monotonic()
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=20.0), limits=limits) as client:
        t1 = await run_track1_long_context(client, api_key, semaphore)
        t2 = await run_track2_effort_pareto(client, api_key, semaphore)
        t3 = await run_track3_structured_tools(client, api_key, semaphore)
        t4 = await run_track4_calibration(client, api_key, semaphore)

    results = {
        "model": MODEL_ID,
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_elapsed_s": round(time.monotonic() - t0, 2),
        "pricing_assumptions_post_dec15_usd_per_1m": {
            "input": PRICE_INPUT_PER_M,
            "cached_input": PRICE_CACHED_PER_M,
            "output": PRICE_OUTPUT_PER_M,
        },
        "track1_long_context": t1,
        "track2_effort_pareto": t2,
        "track3_structured_tools": t3,
        "track4_calibration": t4,
    }
    out_json = out_dir / "ember_bench_results.json"
    out_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nBenchmark complete in {results['total_elapsed_s']}s -> {out_json}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=str, default="./bench_out")
    args = parser.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
