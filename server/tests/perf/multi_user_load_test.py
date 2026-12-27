#!/usr/bin/env python3
"""
Multi-User Load Test for Orbit Inference Server

Drives concurrent virtual users against the server, each authenticating with
a different adapter's API key, to simulate semi-realistic multi-tenant chat
traffic. Reports overall and per-adapter latency/error metrics so you can see
how the server behaves under volume before it's deployed to a given
hardware/environment configuration.

Each virtual user loops: pick a weighted-random adapter -> pick a random
prompt for that adapter -> send a chat request -> pause for a random
"think time" -> repeat. User count can ramp in gradually (--spawn-rate) or
move through explicit stages (--stages) to find the point where the server
starts degrading.

Usage:
    python multi_user_load_test.py --config load_test_config.json --users 20 --duration 120
    python multi_user_load_test.py --config load_test_config.json --stages "10:60,50:120,100:180"
    python multi_user_load_test.py --config load_test_config.json --users 20 --stream
    python multi_user_load_test.py --config load_test_config.json --users 20 --max-p95 2 --max-error-rate 1
    python multi_user_load_test.py --config load_test_config.json --users 20 --baseline baseline.json

Exit codes: 0 = passed, 1 = a check failed or no request succeeded,
2 = bad arguments, 130 = interrupted.
"""

import argparse
import asyncio
import json
import random
import sys
import time
from datetime import datetime, UTC
from pathlib import Path
from typing import Any, Optional

import aiohttp

from advanced_performance_test import (
    PerformanceMetrics, TestResult, chat_response_error, describe_exception, print_warnings,
)


# Baseline comparison ignores latency changes smaller than this: on fast
# requests, a few milliseconds of noise can be a large percentage.
MIN_LATENCY_CHANGE = 0.01


def safe_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def load_config(path: Path, host_override: Optional[str], endpoint_override: Optional[str],
                 adapter_subset: Optional[list[str]]) -> dict[str, Any]:
    with open(path) as f:
        config = json.load(f)

    if host_override:
        config["host"] = host_override
    if endpoint_override:
        config["endpoint"] = endpoint_override

    if adapter_subset:
        config["adapters"] = [a for a in config["adapters"] if a["id"] in adapter_subset]
        missing = set(adapter_subset) - {a["id"] for a in config["adapters"]}
        if missing:
            print(f"Warning: adapters not found in config: {', '.join(sorted(missing))}")

    if not config.get("adapters"):
        raise SystemExit("No adapters to test (check --config / --adapters)")

    config.setdefault("default_prompts", ["Hello, this is a load test message."])
    return config


def parse_stages(stages_str: str) -> list[tuple]:
    stages = []
    for part in stages_str.split(","):
        users_str, seconds_str = part.strip().split(":")
        stages.append((int(users_str), int(seconds_str)))
    return stages


def weighted_choice(adapters: list[dict[str, Any]]) -> dict[str, Any]:
    weights = [max(0.0001, float(a.get("weight", 1))) for a in adapters]
    return random.choices(adapters, weights=weights, k=1)[0]


def build_stage_schedule(stages: list[tuple], spawn_rate: float) -> list[tuple]:
    """Turn a (target, hold_duration) stage list into a schedule of
    (ramp_start, ramp_end, hold_end, prev_target, target) tuples.

    Ramp time is added *before* each stage's hold window rather than eaten
    out of it, so a stage's documented duration is always spent fully at
    its target user count.
    """
    schedule = []
    cumulative = 0.0
    prev_target = 0
    for target, duration in stages:
        ramp_time = (target - prev_target) / spawn_rate if target > prev_target and spawn_rate > 0 else 0.0
        ramp_start = cumulative
        ramp_end = ramp_start + ramp_time
        hold_end = ramp_end + duration
        schedule.append((ramp_start, ramp_end, hold_end, prev_target, target))
        cumulative = hold_end
        prev_target = target
    return schedule


def target_at(elapsed: float, schedule: list[tuple], spawn_rate: float) -> int:
    for ramp_start, ramp_end, hold_end, prev_target, target in schedule:
        if elapsed >= hold_end:
            continue
        if elapsed >= ramp_end or ramp_end <= ramp_start:
            return target
        progress = elapsed - ramp_start
        count = prev_target + int(progress * spawn_rate)
        if prev_target == 0:
            count = max(1, count)
        return min(target, count)
    return schedule[-1][4] if schedule else 0


def stage_at(elapsed: float, schedule: list[tuple]) -> Optional[int]:
    """1-based number of the stage being held at `elapsed`, or None while ramping."""
    for i, (_, ramp_end, hold_end, _, _) in enumerate(schedule, start=1):
        if ramp_end <= elapsed < hold_end:
            return i
    return None


def parse_sse_line(line: str) -> tuple[bool, bool, Optional[str]]:
    """Read one SSE line as (has_content, done, error).

    Handles both the OpenAI format (/v1/chat/completions) and ORBIT's own (/v1/chat).
    """
    if not line.startswith("data:"):
        return False, False, None
    data = line[len("data:"):].strip()
    if data == "[DONE]":
        return False, True, None
    try:
        payload = json.loads(data)
    except ValueError:
        return False, False, None
    if not isinstance(payload, dict):
        return False, False, None

    choice = (payload.get("choices") or [{}])[0]
    error = payload.get("error") or (payload.get("orbit") or {}).get("error")
    if not error and choice.get("finish_reason") == "error":
        error = "Stream finished with an error"
    has_content = bool((choice.get("delta") or {}).get("content") or payload.get("response"))
    return has_content, bool(payload.get("done")), str(error)[:500] if error else None


async def send_chat_request(session: aiohttp.ClientSession, host: str, endpoint: str,
                             adapter: dict[str, Any], prompt: str, stream: bool,
                             timeout: float, session_id: str) -> TestResult:
    url = f"{host.rstrip('/')}{endpoint}"
    headers = {
        "Content-Type": "application/json",
        "X-API-Key": adapter["api_key"],
        "X-Session-ID": session_id,
    }
    payload = {"messages": [{"role": "user", "content": prompt}], "stream": stream}
    start = time.time()
    first_token_time = None

    try:
        async with session.post(url, json=payload, headers=headers,
                                 timeout=aiohttp.ClientTimeout(total=timeout)) as response:
            status = response.status
            rate_limit = safe_int(response.headers.get("X-RateLimit-Limit"))
            rate_remaining = safe_int(response.headers.get("X-RateLimit-Remaining"))
            error_message = None

            if stream and status == 200:
                done = False
                async for line_bytes in response.content:
                    line = line_bytes.decode("utf-8", errors="ignore").strip()
                    has_content, done, error_message = parse_sse_line(line)
                    if has_content and first_token_time is None:
                        first_token_time = time.time() - start
                    if done or error_message:
                        break
                if not error_message:
                    if not done:
                        error_message = "Stream closed before it was complete"
                    elif first_token_time is None:
                        error_message = "Stream finished without any content"
            else:
                error_message = chat_response_error(status, await response.read())

            response_time = time.time() - start
            return TestResult(
                endpoint=endpoint,
                method="POST",
                status_code=status,
                response_time=response_time,
                timestamp=start,
                success=error_message is None,
                error_message=error_message,
                rate_limited=(status == 429),
                rate_limit=rate_limit,
                rate_remaining=rate_remaining,
                adapter=adapter["id"],
                first_token_time=first_token_time,
            )
    except Exception as e:
        response_time = time.time() - start
        return TestResult(
            endpoint=endpoint,
            method="POST",
            status_code=0,
            response_time=response_time,
            timestamp=start,
            success=False,
            error_message=describe_exception(e),
            adapter=adapter["id"],
            first_token_time=first_token_time,
        )


async def user_worker(worker_id: int, config: dict[str, Any], session: aiohttp.ClientSession,
                       args: argparse.Namespace, target_ref: dict[str, int],
                       stop_event: asyncio.Event, metrics: PerformanceMetrics, schedule: list[tuple]):
    session_id_base = f"perf_mu_{int(time.time())}_{worker_id}"
    counter = 0

    while not stop_event.is_set():
        if worker_id >= target_ref["value"]:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass
            continue

        counter += 1
        adapter = weighted_choice(config["adapters"])
        prompts = adapter.get("prompts") or config["default_prompts"]
        prompt = random.choice(prompts)

        result = await send_chat_request(
            session, config["host"], config["endpoint"], adapter, prompt,
            args.stream, args.timeout, f"{session_id_base}_{counter}"
        )
        result.stage = stage_at(result.timestamp - metrics.start_time, schedule)
        metrics.add_result(result)

        think_time = random.uniform(args.think_time_min, args.think_time_max)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=think_time)
        except asyncio.TimeoutError:
            pass


def per_adapter_summaries(metrics: PerformanceMetrics) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[TestResult]] = {}
    for result in metrics.results:
        groups.setdefault(result.adapter or "unknown", []).append(result)

    summaries = {}
    for adapter_id, results in groups.items():
        pm = PerformanceMetrics()
        pm.start_time = metrics.start_time
        pm.end_time = metrics.end_time
        pm.results = results
        summaries[adapter_id] = pm.get_summary()
    return summaries


def per_stage_summaries(metrics: PerformanceMetrics, schedule: list[tuple]) -> list[dict[str, Any]]:
    """Summarize each stage's hold window. Requests sent while ramping are left out."""
    summaries = []
    for i, (_, ramp_end, hold_end, _, target) in enumerate(schedule, start=1):
        pm = PerformanceMetrics()
        pm.results = [r for r in metrics.results if r.stage == i]
        pm.start_time = metrics.start_time + ramp_end
        pm.end_time = min(metrics.start_time + hold_end, metrics.end_time or time.time())
        if pm.results:
            summaries.append({"stage": i, "users": target, **pm.get_summary()})
    return summaries


async def warm_up(config: dict[str, Any], args: argparse.Namespace):
    """Send requests to each adapter, one at a time, and leave them out of the results."""
    print(f"Warming up: {args.warmup} request(s) per adapter")
    async with aiohttp.ClientSession() as session:
        for adapter in config["adapters"]:
            for i in range(args.warmup):
                prompt = random.choice(adapter.get("prompts") or config["default_prompts"])
                result = await send_chat_request(
                    session, config["host"], config["endpoint"], adapter, prompt, args.stream,
                    max(args.timeout, 60), f"perf_warmup_{int(time.time())}_{i}"
                )
                outcome = "ok" if result.success else f"FAILED: {result.error_message}"
                print(f"  [{adapter['id']}] {result.response_time:.3f}s {outcome}")
    print()


def load_settings(config: dict[str, Any], args: argparse.Namespace, stages: list[tuple]) -> dict[str, Any]:
    """The settings that must match for two runs to be comparable."""
    return {
        "endpoint": config["endpoint"],
        "adapters": sorted(a["id"] for a in config["adapters"]),
        "stages": [list(stage) for stage in stages],
        "spawn_rate": args.spawn_rate,
        "stream": args.stream,
        "timeout": args.timeout,
        "think_time": [args.think_time_min, args.think_time_max],
    }


def load_baseline(path: Path, settings: dict[str, Any]) -> dict[str, Any]:
    """Read the summary of an earlier run's JSON results. Raises ValueError if it can't be compared."""
    try:
        data = json.loads(path.read_text())
        summary, baseline_settings = data["summary"], data["settings"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ValueError(f"cannot read baseline {path}: {describe_exception(e)}") from e
    different = [f"{k} (baseline {baseline_settings.get(k)}, now {v})"
                 for k, v in settings.items() if baseline_settings.get(k) != v]
    if different:
        raise ValueError(f"baseline used different settings: {'; '.join(different)}")
    if data.get("interrupted") or not summary.get("successful_requests"):
        raise ValueError(f"baseline {path} was interrupted or had no successful requests")
    return summary


def error_rate(summary: dict[str, Any]) -> float:
    """Percentage of requests that didn't succeed, 429s included."""
    return 100 - summary["success_rate"]


def evaluate_checks(summary: dict[str, Any], args: argparse.Namespace,
                    baseline: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare overall results with the limits and the baseline."""
    if not summary.get("successful_requests"):
        return [{"name": "successful requests", "passed": False, "detail": "no request succeeded"}]

    checks = []

    def check(name: str, passed: bool, detail: str):
        checks.append({"name": name, "passed": passed, "detail": detail})

    p95 = summary["response_time_stats"]["p95"]
    if args.max_p95 is not None:
        check("p95 latency", p95 <= args.max_p95, f"{p95:.3f}s, limit {args.max_p95:g}s")
    if args.max_ttft_p95 is not None:
        ttft = summary["first_token_stats"]["p95"]
        check("p95 time to first token", ttft <= args.max_ttft_p95, f"{ttft:.3f}s, limit {args.max_ttft_p95:g}s")
    if args.max_error_rate is not None:
        rate = error_rate(summary)
        check("error rate", rate <= args.max_error_rate, f"{rate:.2f}%, limit {args.max_error_rate:g}%")

    if baseline:
        allowed = args.max_regression / 100
        latencies = [("median latency", "response_time_stats", "median"),
                     ("p95 latency", "response_time_stats", "p95"),
                     ("p95 time to first token", "first_token_stats", "p95")]
        for name, group, key in latencies:
            if not baseline[group]:
                continue
            old, new = baseline[group][key], summary[group][key]
            check(f"{name} vs baseline", new - old <= max(old * allowed, MIN_LATENCY_CHANGE),
                  f"{old:.3f}s -> {new:.3f}s ({(new - old) / old * 100:+.1f}%)")
        old, new = baseline["requests_per_second"], summary["requests_per_second"]
        check("requests/second vs baseline", new >= old * (1 - allowed),
              f"{old:.2f} -> {new:.2f} ({(new - old) / old * 100:+.1f}%)")
        old, new = error_rate(baseline), error_rate(summary)
        check("error rate vs baseline", new - old <= 1, f"{old:.2f}% -> {new:.2f}% (at most +1 point)")
    return checks


async def run_load_test(config: dict[str, Any], args: argparse.Namespace,
                         schedule: list[tuple]) -> PerformanceMetrics:
    max_users = max(target for *_, target in schedule)
    total_duration = schedule[-1][2] if schedule else 0.0

    metrics = PerformanceMetrics()
    stop_event = asyncio.Event()
    target_ref = {"value": 0}

    connector = aiohttp.TCPConnector(limit=max_users + 10)
    async with aiohttp.ClientSession(connector=connector) as session:
        workers = [
            asyncio.create_task(user_worker(i, config, session, args, target_ref, stop_event, metrics, schedule))
            for i in range(max_users)
        ]

        start = metrics.start_time = time.time()
        last_status = 0.0
        try:
            while time.time() - start < total_duration:
                elapsed = time.time() - start
                target_ref["value"] = target_at(elapsed, schedule, args.spawn_rate)

                if elapsed - last_status >= args.status_interval:
                    last_status = elapsed
                    total = len(metrics.results)
                    failed = sum(1 for r in metrics.results if not r.success)
                    print(f"  [{elapsed:6.1f}s] active_users={target_ref['value']:<4d} "
                          f"requests={total:<6d} failed={failed}")

                await asyncio.sleep(0.5)

            # Stop sending, then let in-flight requests finish.
            stop_event.set()
            await asyncio.gather(*workers)
        except asyncio.CancelledError:
            # asyncio.run() turns Ctrl+C into a cancellation of this task.
            metrics.interrupted = True
            print("\nInterrupted — stopping and generating report from partial results...")
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    metrics.finish()
    return metrics


def print_report(metrics: PerformanceMetrics, adapter_summaries: dict[str, dict[str, Any]],
                 stage_summaries: list[dict[str, Any]], stream: bool):
    summary = metrics.get_summary()

    print("\n" + "=" * 70)
    print("OVERALL RESULTS")
    print("=" * 70)
    print(f"Total Requests:     {summary.get('total_requests', 0)}")
    print(f"Successful:         {summary.get('successful_requests', 0)}")
    print(f"Rate Limited (429): {summary.get('rate_limited_requests', 0)}")
    print(f"Failed (other):     {summary.get('failed_requests', 0)}")
    print(f"Success Rate:       {summary.get('success_rate', 0):.2f}%")
    print(f"Requests/Second:    {summary.get('requests_per_second', 0):.2f}")
    print(f"Test Duration:      {summary.get('test_duration', 0):.2f}s")

    if summary.get("response_time_stats"):
        stats = summary["response_time_stats"]
        print("\nResponse Time (s):  "
              f"min={stats['min']:.3f} mean={stats['mean']:.3f} median={stats['median']:.3f} "
              f"p95={stats['p95']:.3f} p99={stats['p99']:.3f} max={stats['max']:.3f}")

    print("\n" + "=" * 70)
    print("PER-ADAPTER BREAKDOWN")
    print("=" * 70)
    header = f"{'adapter':<30} {'reqs':>6} {'success%':>9} {'p50':>7} {'p95':>7} {'p99':>7} {'rps':>7}"
    print(header)
    print("-" * len(header))
    for adapter_id, s in sorted(adapter_summaries.items(), key=lambda kv: -kv[1].get("total_requests", 0)):
        stats = s.get("response_time_stats", {})
        p50 = stats.get("median", 0)
        p95 = stats.get("p95", 0)
        p99 = stats.get("p99", 0)
        print(f"{adapter_id:<30} {s.get('total_requests', 0):>6} "
              f"{s.get('success_rate', 0):>8.1f}% {p50:>7.3f} {p95:>7.3f} {p99:>7.3f} "
              f"{s.get('requests_per_second', 0):>7.2f}")

    if stage_summaries:
        print("\n" + "=" * 70)
        print("PER-STAGE BREAKDOWN (ramp-up requests excluded)")
        print("=" * 70)
        header = f"{'stage':<6} {'users':>6} {'reqs':>6} {'success%':>9} {'p50':>7} {'p95':>7} {'p99':>7} {'rps':>7}"
        print(header)
        print("-" * len(header))
        for s in stage_summaries:
            stats = s["response_time_stats"]
            print(f"{s['stage']:<6} {s['users']:>6} {s['total_requests']:>6} {s['success_rate']:>8.1f}% "
                  f"{stats.get('median', 0):>7.3f} {stats.get('p95', 0):>7.3f} {stats.get('p99', 0):>7.3f} "
                  f"{s['requests_per_second']:>7.2f}")

    if stream:
        ttft = summary.get("first_token_stats")
        if ttft:
            print(f"\nTime to First Token: mean={ttft['mean']:.3f}s p95={ttft['p95']:.3f}s "
                  f"(n={summary['successful_requests']})")

    print_warnings(summary, metrics.results)


def generate_html_report(summary: dict[str, Any], adapter_summaries: dict[str, dict[str, Any]],
                          stage_summaries: list[dict[str, Any]],
                          args: argparse.Namespace, timestamp: str) -> str:
    rows = ""
    for adapter_id, s in sorted(adapter_summaries.items(), key=lambda kv: -kv[1].get("total_requests", 0)):
        stats = s.get("response_time_stats", {})
        rows += f"""
        <tr>
            <td>{adapter_id}</td>
            <td>{s.get('total_requests', 0)}</td>
            <td>{s.get('success_rate', 0):.1f}%</td>
            <td>{stats.get('median', 0):.3f}s</td>
            <td>{stats.get('p95', 0):.3f}s</td>
            <td>{stats.get('p99', 0):.3f}s</td>
            <td>{s.get('requests_per_second', 0):.2f}</td>
        </tr>"""

    stage_section = ""
    if stage_summaries:
        stage_rows = ""
        for s in stage_summaries:
            stats = s["response_time_stats"]
            stage_rows += f"""
                <tr><td>{s['stage']}</td><td>{s['users']}</td><td>{s['total_requests']}</td>
                <td>{s['success_rate']:.1f}%</td><td>{stats.get('median', 0):.3f}s</td>
                <td>{stats.get('p95', 0):.3f}s</td><td>{stats.get('p99', 0):.3f}s</td>
                <td>{s['requests_per_second']:.2f}</td></tr>"""
        stage_section = f"""
        <div class="metric">
            <h3>Per-Stage Breakdown (ramp-up requests excluded)</h3>
            <table>
                <tr><th>Stage</th><th>Users</th><th>Requests</th><th>Success</th><th>p50</th><th>p95</th><th>p99</th><th>RPS</th></tr>
                {stage_rows}
            </table>
        </div>"""

    stats = summary.get("response_time_stats", {})
    return f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>Orbit Multi-User Load Test Report</title>
    <style>
        body {{ font-family: Arial, sans-serif; margin: 40px; background-color: #f5f5f5; }}
        .container {{ max-width: 1200px; margin: 0 auto; background: white; padding: 30px; border-radius: 10px; box-shadow: 0 2px 10px rgba(0,0,0,0.1); }}
        h1 {{ color: #333; border-bottom: 3px solid #007bff; padding-bottom: 10px; }}
        .metric {{ background: #f8f9fa; padding: 15px; margin: 10px 0; border-radius: 5px; border-left: 4px solid #007bff; }}
        .stats-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 15px; margin: 20px 0; }}
        .stat-card {{ background: white; padding: 20px; border-radius: 8px; box-shadow: 0 2px 5px rgba(0,0,0,0.1); text-align: center; }}
        .stat-value {{ font-size: 1.8em; font-weight: bold; color: #007bff; }}
        .stat-label {{ color: #666; margin-top: 5px; }}
        table {{ width: 100%; border-collapse: collapse; margin-top: 15px; }}
        th, td {{ text-align: left; padding: 8px 12px; border-bottom: 1px solid #eee; }}
        th {{ background: #f0f4f8; }}
    </style>
</head>
<body>
    <div class="container">
        <h1>Orbit Multi-User Load Test Report</h1>
        <div class="metric">
            <h3>Configuration</h3>
            <p><strong>Users:</strong> {args.users} &nbsp; <strong>Spawn Rate:</strong> {args.spawn_rate}/s
               &nbsp; <strong>Stages:</strong> {args.stages or 'n/a'}</p>
            <p><strong>Streaming:</strong> {args.stream} &nbsp; <strong>Timestamp:</strong> {timestamp}</p>
        </div>
        <div class="metric">
            <h3>Overall Results</h3>
            <div class="stats-grid">
                <div class="stat-card"><div class="stat-value">{summary.get('total_requests', 0)}</div><div class="stat-label">Total Requests</div></div>
                <div class="stat-card"><div class="stat-value">{summary.get('success_rate', 0):.1f}%</div><div class="stat-label">Success Rate</div></div>
                <div class="stat-card"><div class="stat-value">{summary.get('rate_limited_requests', 0)}</div><div class="stat-label">Rate Limited (429)</div></div>
                <div class="stat-card"><div class="stat-value">{summary.get('requests_per_second', 0):.2f}</div><div class="stat-label">Requests/Second</div></div>
                <div class="stat-card"><div class="stat-value">{stats.get('p95', 0):.3f}s</div><div class="stat-label">p95 Latency</div></div>
                <div class="stat-card"><div class="stat-value">{stats.get('p99', 0):.3f}s</div><div class="stat-label">p99 Latency</div></div>
            </div>
        </div>
        <div class="metric">
            <h3>Per-Adapter Breakdown</h3>
            <table>
                <tr><th>Adapter</th><th>Requests</th><th>Success</th><th>p50</th><th>p95</th><th>p99</th><th>RPS</th></tr>
                {rows}
            </table>
        </div>
        {stage_section}
    </div>
</body>
</html>
"""


async def main_async() -> int:
    parser = argparse.ArgumentParser(description="Multi-user load test for Orbit Inference Server")
    parser.add_argument("--config", default="load_test_config.json", help="Path to load test config JSON")
    parser.add_argument("--host", help="Override host from config")
    parser.add_argument("--endpoint", help="Override chat endpoint from config")
    parser.add_argument("--adapters", help="Comma-separated adapter ids to restrict to")
    parser.add_argument("--users", type=int, default=10, help="Concurrent virtual users (ignored if --stages given)")
    parser.add_argument("--spawn-rate", type=float, default=1.0, help="Users/second ramp-up rate")
    parser.add_argument("--duration", type=int, default=60,
                        help="Seconds to hold at --users, once ramped up (ignored if --stages given)")
    parser.add_argument("--stages",
                        help='Staged ramp as "users:seconds,users:seconds,...", e.g. "10:60,50:120,100:180". '
                             "Each stage's seconds is time held at its target user count; ramp time between "
                             "stages is added on top, so total run time exceeds the sum of stage durations.")
    parser.add_argument("--stream", action="store_true", help="Use SSE streaming and record time-to-first-token")
    parser.add_argument("--timeout", type=float, default=30.0, help="Per-request timeout in seconds")
    parser.add_argument("--think-time-min", type=float, default=0.5, help="Minimum think time between a user's requests")
    parser.add_argument("--think-time-max", type=float, default=3.0, help="Maximum think time between a user's requests")
    parser.add_argument("--status-interval", type=float, default=5.0, help="Console status print interval in seconds")
    parser.add_argument("--output", default="results", help="Output directory for CSV/HTML/JSON reports")
    parser.add_argument("--warmup", type=int, default=0, metavar="N",
                        help="Send N requests per adapter before measuring, to leave out cold starts")
    checks_group = parser.add_argument_group("checks", "Exit with code 1 if the overall results break a limit")
    checks_group.add_argument("--max-p95", type=float, metavar="SECONDS", help="Highest allowed p95 response time")
    checks_group.add_argument("--max-ttft-p95", type=float, metavar="SECONDS",
                              help="Highest allowed p95 time to first token (needs --stream)")
    checks_group.add_argument("--max-error-rate", type=float, metavar="PERCENT",
                              help="Highest allowed percentage of unsuccessful requests, 429s included")
    checks_group.add_argument("--baseline", type=Path, metavar="JSON",
                              help="JSON results of an earlier run with the same settings, to compare with")
    checks_group.add_argument("--max-regression", type=float, default=20.0, metavar="PERCENT",
                              help="How much worse than the baseline latency and requests/second may be (default: 20)")
    args = parser.parse_args()
    if args.max_ttft_p95 is not None and not args.stream:
        parser.error("--max-ttft-p95 needs --stream")

    adapter_subset = [a.strip() for a in args.adapters.split(",")] if args.adapters else None
    config = load_config(Path(args.config), args.host, args.endpoint, adapter_subset)

    stages = parse_stages(args.stages) if args.stages else [(args.users, args.duration)]
    schedule = build_stage_schedule(stages, args.spawn_rate)
    settings = load_settings(config, args, stages)
    baseline = None
    if args.baseline:
        try:
            baseline = load_baseline(args.baseline, settings)
        except ValueError as e:
            parser.error(str(e))

    print("Starting multi-user load test")
    print(f"Target: {config['host']}{config['endpoint']}")
    print(f"Adapters: {', '.join(a['id'] for a in config['adapters'])}")
    if args.stages:
        print(f"Stages: {args.stages}")
    else:
        print(f"Users: {args.users}  Spawn rate: {args.spawn_rate}/s  Duration: {args.duration}s")
    print(f"Streaming: {args.stream}\n")

    if args.warmup:
        await warm_up(config, args)
    metrics = await run_load_test(config, args, schedule)
    adapter_summaries = per_adapter_summaries(metrics)
    stage_summaries = per_stage_summaries(metrics, schedule) if args.stages else []
    print_report(metrics, adapter_summaries, stage_summaries, args.stream)

    summary = metrics.get_summary()
    checks = evaluate_checks(summary, args, baseline)
    if checks:
        print("\nChecks:")
        for c in checks:
            print(f"  {'PASS' if c['passed'] else 'FAIL'}  {c['name']}: {c['detail']}")

    output_dir = Path(args.output)
    output_dir.mkdir(exist_ok=True, parents=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")

    csv_file = output_dir / f"multi_user_load_{timestamp}.csv"
    html_file = output_dir / f"multi_user_load_{timestamp}.html"

    json_file = output_dir / f"multi_user_load_{timestamp}.json"

    metrics.export_csv(str(csv_file))
    json_file.write_text(json.dumps({
        "timestamp": timestamp,
        "host": config["host"],
        "settings": settings,
        "interrupted": metrics.interrupted,
        "summary": summary,
        "adapters": adapter_summaries,
        "stages": stage_summaries,
        "checks": checks,
    }, indent=2))
    with open(html_file, "w") as f:
        f.write(generate_html_report(summary, adapter_summaries, stage_summaries, args, timestamp))

    print(f"\nResults exported to:\n  CSV:  {csv_file}\n  HTML: {html_file}\n  JSON: {json_file}")
    if metrics.interrupted:
        return 130
    return 0 if all(c["passed"] for c in checks) else 1


def main():
    sys.exit(asyncio.run(main_async()))


if __name__ == "__main__":
    main()
