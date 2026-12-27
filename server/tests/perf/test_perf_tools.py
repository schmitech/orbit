"""Unit tests for the load testing tools. They run against in-process stubs, not ORBIT."""

import argparse
import asyncio
import csv
import json
import sys
import time

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import mock_llm
import multi_user_load_test
from advanced_performance_test import (
    LoadGenerator, PerformanceMetrics, TestResult, chat_response_error, response_error,
)
from multi_user_load_test import (
    build_stage_schedule, parse_sse_line, per_stage_summaries, run_load_test, send_chat_request, stage_at,
)

pytestmark = pytest.mark.unit

ADAPTER = {"id": "a", "api_key": "k"}
PATH = "/v1/chat/completions"


def result(status=200, success=True, **kwargs):
    return TestResult(endpoint="/", method="POST", status_code=status, response_time=0.1, timestamp=0,
                      success=success, rate_limited=status == 429, **kwargs)


async def serve(handler):
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handler)
    server = TestServer(app)
    await server.start_server()
    return server


async def send(server, stream=False, timeout=5.0):
    async with aiohttp.ClientSession() as session:
        return await send_chat_request(session, str(server.make_url("")), PATH, ADAPTER, "hi", stream, timeout, "s")


def sse_handler(*events):
    async def handler(_request):
        return web.Response(text="".join(f"data: {e}\n\n" for e in events), content_type="text/event-stream")
    return handler


def test_rate_limited_requests_are_not_also_failures():
    metrics = PerformanceMetrics()
    metrics.results = [result(), result(429, False), result(500, False)]
    summary = metrics.get_summary()
    assert (summary["successful_requests"], summary["rate_limited_requests"], summary["failed_requests"]) == (1, 1, 1)


def test_rps_is_reported_when_every_request_fails():
    metrics = PerformanceMetrics()
    metrics.start_time, metrics.end_time = 100, 110
    metrics.results = [result(500, False)] * 20
    assert metrics.get_summary()["requests_per_second"] == 2


def test_response_error_detects_error_body_with_status_200():
    assert response_error(200, b'{"error": "boom"}') == "boom"
    assert response_error(200, b'{"response": "ok"}') is None
    assert response_error(500, b"") == "HTTP 500"


@pytest.mark.parametrize("body, ok", [
    (b'{"response": "hi"}', True),
    (b'{"choices": [{"message": {"content": "hi"}}]}', True),
    (b'', False),
    (b'{"response": "hi"', False),
    (b'"hi"', False),
    (b'{"response": ""}', False),
    (b'{"choices": []}', False),
    (b'{"choices": [{"message": {"content": null}}]}', False),
    (b'{"choices": [{"message": {"content": " "}}]}', False),
])
async def test_unusable_chat_replies_are_failures_in_both_tools(body, ok):
    async def handler(_request):
        return web.Response(body=body)

    assert (chat_response_error(200, body) is None) == ok
    server = await serve(handler)
    multi_user = await send(server)
    async with LoadGenerator(str(server.make_url(""))) as loader:
        advanced = await loader.make_request("POST", "/v1/chat")
        health = await loader.make_request("GET", "/health")
    await server.close()
    assert (multi_user.success, advanced.success, health.success) == (ok, ok, True)


@pytest.mark.parametrize("payload, expected", [
    ({"choices": [{"delta": {"content": "x"}}]}, (True, False, None)),
    ({"choices": [{"delta": {}, "finish_reason": "error"}], "orbit": {"error": "boom"}}, (False, False, "boom")),
    ({"choices": [], "usage": {}}, (False, False, None)),
    ({"request_id": "r"}, (False, False, None)),
    ({"response": "x"}, (True, False, None)),
    ({"done": True}, (False, True, None)),
    ({"error": "boom", "done": True}, (False, True, "boom")),
])
def test_parse_sse_line(payload, expected):
    assert parse_sse_line(f"data: {json.dumps(payload)}") == expected


async def test_stream_error_followed_by_done_is_a_failure():
    error = json.dumps({"choices": [{"delta": {}, "finish_reason": "error"}], "orbit": {"error": "boom"}})
    server = await serve(sse_handler(error, "[DONE]"))
    res = await send(server, stream=True)
    await server.close()
    assert not res.success
    assert res.error_message == "boom"


async def test_empty_stream_is_a_failure():
    server = await serve(sse_handler("[DONE]"))
    res = await send(server, stream=True)
    await server.close()
    assert not res.success


async def test_timeout_has_an_error_message():
    async def slow(_request):
        await asyncio.sleep(0.5)
        return web.json_response({})

    server = await serve(slow)
    res = await send(server, timeout=0.05)
    await server.close()
    assert not res.success
    assert "Timeout" in res.error_message


async def test_load_rate_holds_when_server_is_slow():
    async def slow(_request):
        await asyncio.sleep(1)
        return web.json_response({})

    server = await serve(slow)
    async with LoadGenerator(str(server.make_url("")), "k") as loader:
        await loader.chat_load(duration=1, requests_per_second=20)
    await server.close()
    assert len(loader.metrics.results) == pytest.approx(20, abs=1)
    assert loader.metrics.offered_rps == pytest.approx(20, rel=0.2)


def test_stages_are_summarized_separately_without_ramp():
    schedule = build_stage_schedule([(10, 60), (20, 30)], spawn_rate=1)
    assert [stage_at(t, schedule) for t in (5, 10, 69, 75, 80, 110)] == [None, 1, 1, None, 2, None]

    metrics = PerformanceMetrics()
    metrics.start_time, metrics.end_time = 0, 115
    metrics.results = [result(stage=None)] + [result(stage=1)] * 60 + [result(500, False, stage=2)] * 60
    first, second = per_stage_summaries(metrics, schedule)
    assert (first["users"], first["success_rate"], first["requests_per_second"]) == (10, 100, 1)
    assert (second["users"], second["success_rate"], second["requests_per_second"]) == (20, 0, 2)


async def test_stage_comes_from_request_start_time_and_matches_csv(tmp_path):
    async def ok(_request):
        return web.json_response({"response": "hi"})

    server = await serve(ok)
    config = {"host": str(server.make_url("")), "endpoint": PATH, "adapters": [ADAPTER], "default_prompts": ["hi"]}
    args = argparse.Namespace(spawn_rate=5, stream=False, timeout=5, think_time_min=0.01, think_time_max=0.02,
                              status_interval=60)
    # Holds are 0.2-0.9s and 1.1-1.8s, so no boundary lines up with the controller's 0.5s updates.
    schedule = build_stage_schedule([(1, 0.7), (2, 0.7)], spawn_rate=5)
    metrics = await run_load_test(config, args, schedule)
    await server.close()
    assert {r.stage for r in metrics.results} == {None, 1, 2}
    for r in metrics.results:
        assert r.stage == stage_at(r.timestamp - metrics.start_time, schedule)

    metrics.export_csv(str(tmp_path / "out.csv"))
    with open(tmp_path / "out.csv") as f:
        exported = [row["stage"] for row in csv.DictReader(f)]
    for summary in per_stage_summaries(metrics, schedule):
        assert exported.count(str(summary["stage"])) == summary["total_requests"]
    assert exported.count("") == sum(1 for r in metrics.results if r.stage is None)


@pytest.mark.parametrize("load, shown", [(["--stages", "1:1"], True), (["--users", "1", "--duration", "1"], False)])
async def test_single_stage_breakdown_is_reported_for_staged_runs(load, shown, tmp_path, monkeypatch, capsys):
    server = TestServer(mock_llm.create_app(ttft=0.01, tokens=1))
    await server.start_server()
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"host": str(server.make_url("")), "endpoint": PATH, "adapters": [ADAPTER]}))
    monkeypatch.setattr(sys, "argv", ["x", "--config", str(config), "--output", str(tmp_path), "--spawn-rate", "10",
                                      "--think-time-min", "0.01", "--think-time-max", "0.02", *load])
    await multi_user_load_test.main_async()
    await server.close()
    html = next(tmp_path.glob("*.html")).read_text()
    assert ("PER-STAGE BREAKDOWN" in capsys.readouterr().out) == shown
    assert ("Per-Stage Breakdown" in html) == shown


def test_ttft_p95_is_interpolated_like_other_percentiles(capsys):
    metrics = PerformanceMetrics()
    metrics.results = [result(first_token_time=1.0), result(first_token_time=2.0)]
    multi_user_load_test.print_report(metrics, {}, [], stream=True)
    assert "mean=1.500s p95=1.950s" in capsys.readouterr().out


async def run_cli(monkeypatch, tmp_path, *cli, **mock_options):
    """Run the CLI against a mock LLM. Returns (exit code, JSON results, requests the server received)."""
    received = []

    @web.middleware
    async def count(request, handler):
        received.append(request)
        return await handler(request)

    app = mock_llm.create_app(**{"ttft": 0.05, "tokens": 1, **mock_options})
    app.middlewares.append(count)
    server = TestServer(app)
    await server.start_server()
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"host": str(server.make_url("")), "endpoint": PATH, "adapters": [ADAPTER]}))
    output = tmp_path / f"out{len(list(tmp_path.iterdir()))}"
    monkeypatch.setattr(sys, "argv", ["x", "--config", str(config), "--output", str(output), "--users", "2",
                                      "--duration", "1", "--spawn-rate", "10", "--stream",
                                      "--think-time-min", "0.01", "--think-time-max", "0.02", *cli])
    code = await multi_user_load_test.main_async()
    await server.close()
    results = next(output.glob("*.json"))
    return code, json.loads(results.read_text()), len(received), results


async def test_limits_set_the_exit_code(monkeypatch, tmp_path):
    limits = ["--max-p95", "1", "--max-ttft-p95", "1", "--max-error-rate", "0"]
    code, data, _, _ = await run_cli(monkeypatch, tmp_path, *limits)
    assert code == 0
    assert [c["passed"] for c in data["checks"]] == [True, True, True]

    code, data, _, _ = await run_cli(monkeypatch, tmp_path, "--max-p95", "0.01", "--max-ttft-p95", "0.01")
    assert code == 1
    assert [c["passed"] for c in data["checks"]] == [False, False]


async def test_run_without_any_success_fails_even_without_limits(monkeypatch, tmp_path):
    code, _, _, _ = await run_cli(monkeypatch, tmp_path, error_rate=1)
    assert code == 1


async def test_baseline_flags_a_slowdown(monkeypatch, tmp_path):
    code, data, _, baseline = await run_cli(monkeypatch, tmp_path)
    assert code == 0
    assert '"api_key"' not in baseline.read_text()

    code, _, _, _ = await run_cli(monkeypatch, tmp_path, "--baseline", str(baseline))
    assert code == 0
    code, data, _, _ = await run_cli(monkeypatch, tmp_path, "--baseline", str(baseline), ttft=0.2)
    assert code == 1
    assert "p95 latency vs baseline" in [c["name"] for c in data["checks"] if not c["passed"]]


async def test_baseline_with_different_settings_is_rejected(monkeypatch, tmp_path, capsys):
    _, _, _, baseline = await run_cli(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as exit_info:
        await run_cli(monkeypatch, tmp_path, "--baseline", str(baseline), "--users", "3")
    assert exit_info.value.code == 2
    assert "different settings: stages" in capsys.readouterr().err


async def test_warmup_requests_are_not_in_the_results(monkeypatch, tmp_path):
    _, data, received, _ = await run_cli(monkeypatch, tmp_path, "--warmup", "3")
    assert received == data["summary"]["total_requests"] + 3


async def test_interrupt_keeps_partial_results():
    async def ok(_request):
        return web.json_response({})

    server = await serve(ok)
    config = {"host": str(server.make_url("")), "endpoint": PATH, "adapters": [ADAPTER], "default_prompts": ["hi"]}
    args = argparse.Namespace(spawn_rate=10, stream=False, timeout=5, think_time_min=0.01, think_time_max=0.02,
                              status_interval=60)
    task = asyncio.create_task(run_load_test(config, args, build_stage_schedule([(2, 60)], 10)))
    await asyncio.sleep(1)
    task.cancel()
    metrics = await task
    await server.close()
    assert metrics.results
    assert metrics.end_time
    assert metrics.interrupted


async def test_mock_llm_paces_stream_and_reports_errors():
    server = TestServer(mock_llm.create_app(ttft=0.2, tokens_per_second=50, tokens=11))
    await server.start_server()
    start = time.time()
    res = await send(server, stream=True)
    elapsed = time.time() - start
    await server.close()
    assert res.success, res.error_message
    assert 0.19 <= res.first_token_time < 0.35
    assert 0.39 <= elapsed < 0.7

    server = TestServer(mock_llm.create_app(error_rate=1))
    await server.start_server()
    res = await send(server)
    await server.close()
    assert res.status_code == 500
