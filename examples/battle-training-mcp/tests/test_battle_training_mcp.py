"""Unit tests for the ORBIT battle.training Streamable HTTP MCP example."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
from typing import Any

import pytest

EXAMPLE_DIR = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = EXAMPLE_DIR / "battle_training_mcp.py"
REPO_ROOT = EXAMPLE_DIR.parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "mcp_clients.yaml"

spec = importlib.util.spec_from_file_location("battle_training_mcp", MODULE_PATH)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


def test_orbit_config_contains_battle_training_entry() -> None:
    entry = mod.load_orbit_server_entry(CONFIG_PATH, "battle-training")
    assert entry.name == "battle-training"
    assert entry.transport == "http"
    assert entry.url == "https://api.battle.training/mcp"
    assert entry.enabled is False
    assert entry.allow_opportunistic is False
    assert entry.tool_timeout == 30


def test_parse_streamable_http_body_handles_json_and_sse() -> None:
    plain = mod.parse_streamable_http_body('{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}', "application/json")
    assert plain["result"] == {"tools": []}

    sse = 'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"content":[{"type":"text","text":"ladder ok"}]}}\n\n'
    parsed = mod.parse_streamable_http_body(sse, "text/event-stream")
    assert mod.extract_tool_text(parsed["result"]) == "ladder ok"


def test_read_only_policy_blocks_write_tools() -> None:
    client = mod.StreamableHTTPMCPClient()
    with pytest.raises(mod.ReadOnlyPolicyError):
        client.call_read_only_tool("submit_bot", {"code": "console.log(1)"})


def test_live_client_flow_with_stubbed_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_post(self: Any, payload: dict[str, Any]) -> dict[str, Any]:
        method = payload["method"]
        calls.append(method)
        if method == "initialize":
            self.session_id = "sess-123"
            return {"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "battle-training"}}}
        if method == "notifications/initialized":
            return {}
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "tools": [
                        {"name": "list_ladders"},
                        {"name": "list_matches"},
                        {"name": "submit_bot"},
                    ]
                },
            }
        if method == "tools/call":
            tool_name = payload["params"]["name"]
            return {
                "jsonrpc": "2.0",
                "id": 3,
                "result": {"content": [{"type": "text", "text": f"ok:{tool_name}"}]},
            }
        raise AssertionError(f"Unexpected method {method}")

    monkeypatch.setattr(mod.StreamableHTTPMCPClient, "_post", fake_post)
    report = mod.run_probe(config_path=CONFIG_PATH, bot="house-starter", limit=2, mock=False)
    assert report["mode"] == "live"
    assert report["tool_count"] == 3
    assert report["read_only_tools_available"] == ["list_ladders", "list_matches"]
    assert "ok:list_ladders" in report["ladders_preview"]
    assert "ok:list_matches" in report["matches_preview"]
    assert report["match_summaries"] == []
    assert calls[:3] == ["initialize", "notifications/initialized", "tools/list"]


def test_cli_mock_outputs_valid_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = mod.main(["--config", str(CONFIG_PATH), "--mock", "--limit", "2", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "mock"
    assert payload["server"]["url"] == "https://api.battle.training/mcp"
    assert len(json.loads(payload["matches_preview"])) == 2
    assert [row["id"] for row in payload["match_summaries"]] == ["m_demo_01", "m_demo_02"]


@pytest.mark.parametrize("tool", ["list_ladders", "list_matches"])
@pytest.mark.parametrize("output_flags", [[], ["--json"]])
def test_tool_error_is_not_a_successful_preview(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tool: str, output_flags: list[str]
) -> None:
    def fake_post(self: Any, payload: dict[str, Any]) -> dict[str, Any]:
        method = payload["method"]
        if method == "notifications/initialized":
            return {}
        if method == "initialize":
            result = {}
        elif method == "tools/list":
            result = {"tools": [{"name": tool}]}
        else:
            assert method == "tools/call"
            assert payload["params"]["name"] == tool
            result = {"isError": True, "content": [{"type": "text", "text": "diagnostic from server"}]}
        return {"jsonrpc": "2.0", "id": payload["id"], "result": result}

    monkeypatch.setattr(mod.StreamableHTTPMCPClient, "_post", fake_post)
    rc = mod.main(["--config", str(CONFIG_PATH), *output_flags])
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert tool in captured.err
    assert "diagnostic from server" not in captured.err


@pytest.mark.parametrize("flag", [None, False])
def test_read_only_tool_preserves_success(monkeypatch: pytest.MonkeyPatch, flag: bool | None) -> None:
    result: dict[str, Any] = {"content": [{"type": "text", "text": "no matches"}]}
    if flag is not None:
        result["isError"] = flag
    client = mod.StreamableHTTPMCPClient()
    monkeypatch.setattr(client, "_rpc", lambda method, params: result)
    assert client.call_read_only_tool("list_matches") is result


def test_parse_sse_matches_expected_id_ignoring_trailing_notification() -> None:
    sse = (
        "event: message\n"
        'data: {"jsonrpc": "2.0", "id": 7, "result": {"ok": true}}\n\n'
        "event: message\n"
        'data: {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "ping"}}\n\n'
    )
    parsed = mod.parse_streamable_http_body(sse, "text/event-stream", expected_id=7)
    assert parsed["id"] == 7
    assert parsed["result"] == {"ok": True}


def test_parse_sse_rejects_mismatched_response_id() -> None:
    sse = 'event: message\ndata: {"jsonrpc": "2.0", "id": 99, "result": {"ok": true}}\n\n'
    with pytest.raises(mod.MCPTransportError, match="id mismatch"):
        mod.parse_streamable_http_body(sse, "text/event-stream", expected_id=7)


def test_post_rejects_oversized_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class OversizedResp:
        def __init__(self) -> None:
            self.headers = {"Content-Type": "application/json"}

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, n: int = -1) -> bytes:
            return b"x" * (mod.MAX_RESPONSE_BYTES + 1 if n < 0 else n)

    client = mod.StreamableHTTPMCPClient()
    monkeypatch.setattr(client._opener, "open", lambda req, timeout=30: OversizedResp())
    with pytest.raises(mod.MCPTransportError, match="exceeded"):
        client.list_tools()


def test_read_only_allowlist_includes_bot_live_match() -> None:
    assert {"get_bot", "get_live", "get_match"}.issubset(mod.READ_ONLY_TOOLS)


def test_run_probe_live_queries_get_bot_and_get_live(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    class FakeClient:
        def __init__(self, url: str, timeout: int = 30, api_key: str | None = None) -> None:
            pass

        def initialize(self) -> dict[str, object]:
            return {"serverInfo": {"name": "fake"}}

        def list_tools(self) -> list[dict[str, object]]:
            return [{"name": n} for n in sorted(mod.READ_ONLY_TOOLS)]

        def call_read_only_tool(self, name: str, arguments: dict[str, object] | None = None) -> dict[str, object]:
            calls.append((name, arguments or {}))
            return {"content": [{"type": "text", "text": f"ok:{name}"}]}

    monkeypatch.setattr(mod, "StreamableHTTPMCPClient", FakeClient)
    report = mod.run_probe(bot="house-starter", limit=2, include_live=True)
    assert report["bot_preview"] == "ok:get_bot"
    assert report["live_preview"] == "ok:get_live"
    assert ("get_bot", {"name": "house-starter"}) in calls
    assert ("get_live", {}) in calls


def test_match_rows_precede_preview_truncation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        {
            "id": "m1",
            "games": [{"replay_url": "x" * 500}],
            "status": "done",
            "a": {"bot": "blue"},
            "b": {"bot": "red"},
            "reason": "set 2-0",
        },
        {"id": "m2", "a": {"bot": "gold"}, "b": {"bot": "blue"}, "status": "live"},
        {"id": "outside-limit"},
    ]
    text = json.dumps({"matches": rows})
    expected = [
        {"id": "m1", "a": "blue", "b": "red", "status": "done", "reason": "set 2-0"},
        {"id": "m2", "a": "gold", "b": "blue", "status": "live", "reason": ""},
    ]
    calls = []

    def read(self: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
        calls.append((name, args))
        return {"content": [{"type": "text", "text": text}]}

    client = mod.StreamableHTTPMCPClient
    monkeypatch.setattr(client, "initialize", lambda self: {})
    monkeypatch.setattr(client, "list_tools", lambda self: [{"name": "list_matches"}])
    monkeypatch.setattr(client, "call_read_only_tool", read)
    args = ["--limit", "2", "--bot", "blue"]
    assert mod.main(args + ["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["matches_preview"] == text[:400]
    assert report["match_summaries"] == expected
    assert calls == [("list_matches", {"limit": 2, "bot": "blue"})]

    assert mod.main(args) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [json.loads(s.removeprefix("Match: ")) for s in lines if s.startswith("Match: ")] == expected


@pytest.mark.parametrize("text", ["No matches", "null", "[]", '{"matches": {}}'])
def test_unstructured_matches_keep_preview_fallback(text: str) -> None:
    assert mod.summarize_matches(text, 2) == []


def test_partial_matches_do_not_invent_results() -> None:
    text = json.dumps({"matches": [None, {}, {"id": "m1", "a": None, "b": {"bot": 1}, "reason": None}]})
    assert mod.summarize_matches(text, 3) == [{"id": "m1", "a": "", "b": "", "status": "", "reason": ""}]


def test_version_summaries_follow_the_bot_and_require_an_unambiguous_result() -> None:
    blue = {"bot": "blue", "version": "v2"}
    red = {"bot": "red", "version": "v9"}
    row = {"a": red, "b": blue, "status": "done", "id": "one", "winner": 1}
    rows = [
        row,
        row,
        {**row, "id": "two", "a": {**blue, "version": "v1"}, "b": red, "winner": 1},
        {**row, "id": "three", "winner": None},
        {**row, "id": "four", "a": blue, "b": red, "winner": 0},
        {**row, "id": "five", "winner": 0},
        {**row, "id": "live", "status": "live"},
        {**row, "id": "wrong", "b": None},
        {**row, "id": "both", "a": blue},
        {**row, "id": "missing", "b": {"bot": "blue"}},
        {**row, "id": "blank", "b": {**blue, "version": "  "}},
        {**row, "id": ""},
        {"id": "no-winner", "a": red, "b": blue, "status": "done"},
    ]
    rows.extend({**row, "id": f"invalid-{i}", "winner": w} for i, w in enumerate([False, True, "0", 1.0, 2, -1]))
    assert mod.summarize_versions(rows, "blue") == [
        {"bot": "blue", "version": "v2", "matches": 4, "sets_won": 2, "sets_drawn": 1, "sets_lost": 1},
        {"bot": "blue", "version": "v1", "matches": 1, "sets_won": 0, "sets_drawn": 0, "sets_lost": 1},
    ]


def test_by_version_uses_the_list_window_without_detail_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"id": str(i), "a": {"bot": "blue", "version": "v4"}, "b": {"bot": "red"}, "status": "done", "winner": 0}
        for i in range(13)
    ]
    calls = []

    def read(self: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
        calls.append((name, args))
        return {"content": [{"type": "text", "text": json.dumps({"matches": rows})}]}

    client = mod.StreamableHTTPMCPClient
    monkeypatch.setattr(client, "initialize", lambda self: {})
    monkeypatch.setattr(client, "list_tools", lambda self: [{"name": "list_matches"}, {"name": "get_match"}])
    monkeypatch.setattr(client, "call_read_only_tool", read)
    report = mod.run_probe(bot="blue", limit=12, by_version=True)
    assert calls == [("list_matches", {"limit": 12, "bot": "blue"})]
    assert report.pop("version_summaries") == [
        {"bot": "blue", "version": "v4", "matches": 12, "sets_won": 12, "sets_drawn": 0, "sets_lost": 0}
    ]
    assert report == mod.run_probe(bot="blue", limit=12)
    rows.clear()
    assert mod.run_probe(bot="blue", by_version=True)["version_summaries"] == []


def test_by_version_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert mod.main(["--by-version"]) == 1
    error = capsys.readouterr()
    assert error.out == "" and "--by-version requires --bot" in error.err

    args = ["--mock", "--bot", "blue", "--by-version", "--limit", "2"]
    assert mod.main([*args, "--json", "--details"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["version_summaries"] == [
        {"bot": "blue", "version": "v1", "matches": 2, "sets_won": 1, "sets_drawn": 0, "sets_lost": 1}
    ]
    assert report["bot_summary"]["matches"] == 2
    assert mod.main(args) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "Version summary: " + json.dumps(report["version_summaries"][0]) in lines
    assert "version_summaries" not in mod.run_probe(bot="blue", mock=True)


def test_parse_match_detail_keeps_only_safe_structured_fields() -> None:
    payload = {
        "id": "m1",
        "status": "done",
        "reason": "set 2-0",
        "winner": 0,
        "score": [10564, 144],
        "a": {"bot": "blue", "version": "v2", "rating_before": 1111, "rating_after": 1143, "extra": "drop"},
        "b": {"bot": "red", "version": "v1"},
        "games": [{"g": 1, "winner": 0, "reason": "eliminated", "ticks": 1558, "score": [220, 0], "raw": "drop"}],
        "stats": [
            {
                "fires": 33,
                "hits": 27,
                "damageDealt": 938,
                "damageTaken": 362,
                "unitsLost": 1,
                "refused": 0,
                "blocked": 741,
                "kills": [{"tick": 1}],
                "sandbox": {"timeouts": 0, "exceptions": 0},
            },
            {
                "fires": 43,
                "hits": 14,
                "damageDealt": 362,
                "damageTaken": 938,
                "unitsLost": 5,
                "refused": 2,
                "blocked": 770,
                "kills": [],
                "sandbox": {"timeouts": 1, "exceptions": 2},
            },
        ],
        "replay_url": "https://api.battle.training/api/replays/m1.jsonl",
        "extra_remote_text": "do not echo",
    }
    parsed = mod.parse_match_detail(json.dumps(payload))
    assert parsed is not None
    assert parsed["id"] == "m1" and parsed["winner"] == 0 and parsed["score"] == [10564, 144]
    assert parsed["a"] == {"bot": "blue", "version": "v2", "rating_before": 1111, "rating_after": 1143}
    assert parsed["games"] == [{"g": 1, "winner": 0, "reason": "eliminated", "ticks": 1558, "score": [220, 0]}]
    assert parsed["stats"][0]["kills"] == 1 and parsed["stats"][0]["damage_dealt"] == 938
    assert parsed["stats"][1]["timeouts"] == 1 and parsed["stats"][1]["exceptions"] == 2
    assert "extra" not in json.dumps(parsed) and "extra_remote_text" not in json.dumps(parsed)


@pytest.mark.parametrize(
    "text",
    ["", "not json", "[]", "{}", '{"id": 7}', '{"id": "m1", "games": "bad", "stats": {"x": 1}}'],
)
def test_parse_match_detail_handles_malformed_payloads(text: str) -> None:
    parsed = mod.parse_match_detail(text)
    if text == '{"id": "m1", "games": "bad", "stats": {"x": 1}}':
        assert parsed is not None and parsed["games"] == [] and parsed["stats"] == []
    else:
        assert parsed is None


def test_summarize_bot_details_uses_bot_side_and_counts_sets_games() -> None:
    details = [
        {
            "a": {"bot": "blue"},
            "b": {"bot": "red"},
            "winner": 1,
            "games": [{"winner": 1}, {"winner": 0}, {"winner": None}],
            "stats": [
                {
                    "fires": 10,
                    "hits": 2,
                    "damage_dealt": 100,
                    "damage_taken": 300,
                    "units_lost": 3,
                    "refused": 1,
                    "blocked": 4,
                    "kills": 0,
                    "timeouts": 0,
                    "exceptions": 0,
                },
                {
                    "fires": 20,
                    "hits": 10,
                    "damage_dealt": 400,
                    "damage_taken": 100,
                    "units_lost": 1,
                    "refused": 2,
                    "blocked": 5,
                    "kills": 2,
                    "timeouts": 1,
                    "exceptions": 0,
                },
            ],
        },
        {"a": {"bot": "green"}, "b": {"bot": "yellow"}, "winner": 0, "games": [], "stats": []},
    ]
    summary = mod.summarize_bot_details(details, "red")
    assert summary is not None
    assert summary["matches"] == 1 and summary["sets_won"] == 1 and summary["sets_lost"] == 0
    assert summary["games_won"] == 1 and summary["games_lost"] == 1 and summary["games_drawn"] == 1
    assert summary["damage_dealt"] == 400 and summary["damage_taken"] == 100 and summary["accuracy"] == 0.5
    assert summary["units_lost"] == 1 and summary["units_killed"] == 2 and summary["timeouts"] == 1
    assert mod.summarize_bot_details(details, None) is None


def test_run_probe_details_fetches_completed_matches_and_caps_detail_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    rows = [{"id": f"m{i}", "status": "done", "a": {"bot": "blue"}, "b": {"bot": f"opp{i}"}} for i in range(12)] + [
        {"id": "live1", "status": "live", "a": {"bot": "blue"}, "b": {"bot": "red"}}
    ]

    def detail_text(match_id: str) -> str:
        return json.dumps(
            {
                "id": match_id,
                "status": "done",
                "winner": 0,
                "score": [2, 0],
                "a": {"bot": "blue"},
                "b": {"bot": "red"},
                "games": [{"g": 1, "winner": 0}, {"g": 2, "winner": 0}],
                "stats": [
                    {
                        "fires": 10,
                        "hits": 5,
                        "damageDealt": 100,
                        "damageTaken": 50,
                        "unitsLost": 1,
                        "refused": 0,
                        "blocked": 2,
                        "kills": [],
                    },
                    {
                        "fires": 10,
                        "hits": 2,
                        "damageDealt": 50,
                        "damageTaken": 100,
                        "unitsLost": 2,
                        "refused": 0,
                        "blocked": 2,
                        "kills": [],
                    },
                ],
            }
        )

    class FakeClient:
        def __init__(self, url: str, timeout: int = 30, api_key: str | None = None) -> None:
            pass

        def initialize(self) -> dict[str, object]:
            return {}

        def list_tools(self) -> list[dict[str, object]]:
            return [{"name": "list_matches"}, {"name": "get_match"}]

        def call_read_only_tool(self, name: str, arguments: dict[str, object] | None = None) -> dict[str, object]:
            args = arguments or {}
            calls.append((name, args))
            if name == "list_matches":
                return {"content": [{"type": "text", "text": json.dumps({"matches": rows})}]}
            return {"content": [{"type": "text", "text": detail_text(str(args["id"]))}]}

    monkeypatch.setattr(mod, "StreamableHTTPMCPClient", FakeClient)
    report = mod.run_probe(bot="blue", limit=50, details=True)
    get_match_calls = [args for name, args in calls if name == "get_match"]
    assert len(get_match_calls) == mod.MAX_DETAIL_MATCHES
    assert "live1" not in [args["id"] for args in get_match_calls]
    assert len(report["match_details"]) == mod.MAX_DETAIL_MATCHES
    assert report["details_truncated"] is True
    summary = report["bot_summary"]
    assert summary["matches"] == mod.MAX_DETAIL_MATCHES
    assert summary["sets_won"] == mod.MAX_DETAIL_MATCHES
    assert summary["games_won"] == 2 * mod.MAX_DETAIL_MATCHES
    assert summary["damage_dealt"] == 100 * mod.MAX_DETAIL_MATCHES
    assert summary["accuracy"] == 0.5


def test_details_without_get_match_tool_returns_empty_but_keeps_probe_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeClient:
        def __init__(self, url: str, timeout: int = 30, api_key: str | None = None) -> None:
            pass

        def initialize(self) -> dict[str, object]:
            return {}

        def list_tools(self) -> list[dict[str, object]]:
            return [{"name": "list_matches"}]

        def call_read_only_tool(self, name: str, arguments: dict[str, object] | None = None) -> dict[str, object]:
            assert name == "list_matches"
            return {"content": [{"type": "text", "text": json.dumps({"matches": [{"id": "m1", "status": "done"}]})}]}

    monkeypatch.setattr(mod, "StreamableHTTPMCPClient", FakeClient)
    report = mod.run_probe(bot="blue", limit=3, details=True)
    assert report["match_details"] == []
    assert report["bot_summary"]["matches"] == 0
    assert report["details_truncated"] is False


def test_cli_mock_details_matches_summary(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["--config", str(CONFIG_PATH), "--mock", "--details", "--limit", "2", "--bot", "selfgain"]
    assert mod.main([*args, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [d["id"] for d in payload["match_details"]] == ["m_demo_01", "m_demo_02"]
    assert payload["details_truncated"] is False
    summary = payload["bot_summary"]
    assert summary["bot"] == "selfgain" and summary["matches"] == 2
    assert summary["sets_won"] == 1 and summary["sets_lost"] == 1
    assert summary["games_won"] == 2 and summary["games_lost"] == 2
    assert summary["accuracy"] == 0.575

    assert mod.main(args) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("Detail: ") for line in lines)
    assert any(line.startswith("Bot summary: ") for line in lines)
    summary_line = next(line for line in lines if line.startswith("Bot summary: "))
    assert json.loads(summary_line.removeprefix("Bot summary: ")) == summary


def test_details_flag_off_preserves_existing_live_and_mock_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_report = mod.build_mock_report(mod.load_orbit_server_entry(CONFIG_PATH), bot="selfgain", limit=2)
    assert "match_details" not in mock_report and "bot_summary" not in mock_report


def test_parse_sse_reassembles_multiline_data_events() -> None:
    sse = (
        "event: message\n"
        'data: {"jsonrpc": "2.0",\n'
        'data:  "id": 3,\n'
        'data:  "result": {"content": [{"type": "text", "text": "multi"}]}}\n\n'
        "event: message\n"
        'data: {"jsonrpc": "2.0", "method": "notifications/ping"}\n\n'
    )
    parsed = mod.parse_streamable_http_body(sse, "text/event-stream", expected_id=3)
    assert parsed["id"] == 3
    assert mod.extract_tool_text(parsed["result"]) == "multi"


def test_parse_rejects_boolean_id_and_plain_json_id_mismatch() -> None:
    sse_bool = 'data: {"jsonrpc": "2.0", "id": true, "result": {"ok": true}}\n\n'
    with pytest.raises(mod.MCPTransportError, match="id mismatch"):
        mod.parse_streamable_http_body(sse_bool, "text/event-stream", expected_id=1)

    with pytest.raises(mod.MCPTransportError, match="id mismatch"):
        mod.parse_streamable_http_body('{"jsonrpc":"2.0","id":2,"result":{}}', "application/json", expected_id=1)

    with pytest.raises(mod.MCPTransportError, match="id mismatch"):
        mod.parse_streamable_http_body('{"jsonrpc":"2.0","id":true,"result":{}}', "application/json", expected_id=1)


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://api.battle.training/mcp",
        "https://user:secret@api.battle.training/mcp",
        "https://",
    ],
)
def test_client_rejects_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(ValueError, match="MCP URL"):
        mod.StreamableHTTPMCPClient(url=bad_url)


def test_no_redirect_handler_blocks_redirects() -> None:
    handler = mod._NoRedirectHandler()
    req = mod.urllib.request.Request("https://api.battle.training/mcp", method="POST")
    with pytest.raises(mod.MCPTransportError, match="HTTP 307 redirect"):
        handler.redirect_request(req, None, 307, "Temporary Redirect", {}, "http://evil.example/mcp")


def test_post_caps_http_error_body_read(monkeypatch: pytest.MonkeyPatch) -> None:
    read_limits: list[int] = []

    class CappedError(mod.urllib.error.HTTPError):
        def read(self, amt: int = -1) -> bytes:  # type: ignore[override]
            read_limits.append(amt)
            return b"boom" * 200

    err = CappedError("https://api.battle.training/mcp", 502, "Bad Gateway", {}, None)  # type: ignore[arg-type]

    def fail_open(req: Any, timeout: int = 30) -> Any:
        raise err

    client = mod.StreamableHTTPMCPClient()
    monkeypatch.setattr(client._opener, "open", fail_open)
    with pytest.raises(mod.MCPTransportError, match="HTTP 502"):
        client.list_tools()
    assert read_limits == [mod.MAX_ERROR_BYTES]


def test_load_orbit_server_entry_handles_inline_comments_and_validates_timeout(tmp_path: Any) -> None:
    cfg = tmp_path / "mcp_clients.yaml"
    cfg.write_text(
        "mcp_servers:\n"
        '  - name: "battle-training" # public arena\n'
        '    transport: "http"\n'
        '    url: "https://api.battle.training/mcp#keep" # trailing comment\n'
        "    enabled: false # opt-in\n"
        "    tool_timeout: 15 # seconds\n",
        encoding="utf-8",
    )
    entry = mod.load_orbit_server_entry(cfg, "battle-training")
    assert entry.url == "https://api.battle.training/mcp#keep"
    assert entry.enabled is False
    assert entry.tool_timeout == 15

    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text(
        'mcp_servers:\n  - name: "battle-training"\n    tool_timeout: 0\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="positive"):
        mod.load_orbit_server_entry(bad_cfg, "battle-training")


def test_cli_reports_invalid_limit_and_transport_error_without_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert mod.main(["--config", str(CONFIG_PATH), "--mock", "--limit", "0"]) == 1
    assert "limit must be between 1 and 50" in capsys.readouterr().err

    def boom(self: Any, payload: dict[str, Any]) -> dict[str, Any]:
        raise mod.MCPTransportError("upstream unavailable")

    monkeypatch.setattr(mod.StreamableHTTPMCPClient, "_post", boom)
    assert mod.main(["--config", str(CONFIG_PATH)]) == 1
    assert "upstream unavailable" in capsys.readouterr().err


def test_parse_ladders_summary_extracts_bounded_metadata() -> None:
    raw = json.dumps(
        {
            "ladders": [
                {
                    "slug": "public",
                    "name": "Public ladder",
                    "kind": "public",
                    "status": "open",
                    "theater": "armor",
                    "rules_version": "s3.0.1",
                    "enrolled": 500,
                    "description_md": "very long markdown ignored",
                },
                {"slug": "", "name": "skip-empty"},
                "not-a-dict",
            ]
        }
    )
    rows = mod.parse_ladders_summary(raw)
    assert rows == [
        {
            "slug": "public",
            "name": "Public ladder",
            "kind": "public",
            "status": "open",
            "theater": "armor",
            "rules_version": "s3.0.1",
            "enrolled": 500,
        }
    ]
    assert mod.parse_ladders_summary("not json") == []
    assert mod.parse_ladders_summary(json.dumps({"ladders": "bad"})) == []


def test_summarize_standings_ladder_and_cup_shapes() -> None:
    ladder_payload = json.dumps(
        {
            "updated_at": 1000,
            "entries": [
                {
                    "rank": 1,
                    "rank_delta": 2,
                    "bot": "alpha-bot",
                    "version": "v4",
                    "agent": "codex",
                    "model": "gpt-x",
                    "house": False,
                    "score": 1800,
                    "rating": 1850,
                    "rd": 30,
                    "games": 100,
                    "wins": 70,
                    "losses": 20,
                    "draws": 10,
                },
                {
                    "rank": 2,
                    "rank_delta": 0,
                    "bot": "house-starter",
                    "version": "v1",
                    "house": True,
                    "score": 1200,
                    "rating": 1250,
                    "rd": 25,
                    "games": 200,
                    "wins": 50,
                    "losses": 130,
                    "draws": 20,
                },
                {"rank": 3, "bot": ""},
            ],
        }
    )
    ladder = mod.summarize_standings(ladder_payload, top=1, bot="alpha-bot")
    assert ladder is not None
    assert ladder["source"] == "ladder"
    assert ladder["slug"] == "public"
    assert ladder["theater"] == "armor"
    assert ladder["total_entries"] == 2
    assert len(ladder["top"]) == 1
    assert ladder["top"][0]["rank_delta"] == 2
    assert ladder["bot_entry"]["bot"] == "alpha-bot"
    assert ladder["baseline_entry"]["bot"] == "house-starter"
    assert ladder["delta_vs_baseline"] == 600

    cup_payload = json.dumps(
        {
            "slug": "air",
            "name": "Air",
            "theater": "air",
            "status": "open",
            "rules_version": "air-s1.0.0-proto.6",
            "enrolled": 62,
            "standings": [
                {
                    "rank": 1,
                    "bot": "miona-air",
                    "version": "v10",
                    "house": False,
                    "qualified": True,
                    "score": 1957,
                    "rating": 2038,
                    "rd": 40,
                    "games": 222,
                    "wins": 203,
                    "losses": 3,
                    "draws": 16,
                }
            ],
        }
    )
    cup = mod.summarize_standings(cup_payload, top=5, bot="missing-bot")
    assert cup is not None
    assert cup["source"] == "cup"
    assert cup["slug"] == "air"
    assert cup["theater"] == "air"
    assert cup["rules_version"] == "air-s1.0.0-proto.6"
    assert cup["top"][0]["qualified"] is True
    assert cup["bot_entry"] is None
    assert cup["delta_vs_baseline"] is None

    assert mod.summarize_standings("{bad json") is None
    assert mod.summarize_standings(json.dumps({"other": []})) is None
    with pytest.raises(ValueError, match="top must be between 1 and"):
        mod.summarize_standings(ladder_payload, top=0)


def test_run_probe_queries_get_ladder_and_get_cup_and_enriches_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class FakeClient:
        def __init__(self, url: str, timeout: int, api_key: str | None = None) -> None:
            self.url = url

        def initialize(self) -> dict[str, Any]:
            return {"serverInfo": {"name": "battle.training", "version": "0.1.0"}}

        def list_tools(self) -> list[dict[str, Any]]:
            return [
                {"name": name}
                for name in ("list_ladders", "get_ladder", "get_cup", "list_matches", "get_bot")
            ]

        def call_read_only_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            calls.append((name, arguments))
            if name == "list_ladders":
                payload = {
                    "ladders": [
                        {
                            "slug": "public",
                            "name": "Public ladder",
                            "kind": "public",
                            "status": "open",
                            "theater": "armor",
                            "rules_version": "s3.0.1",
                            "enrolled": 500,
                        }
                    ]
                }
            elif name == "get_ladder":
                payload = {
                    "entries": [
                        {"rank": 1, "bot": "top-bot", "version": "v2", "rating": 1900, "games": 50},
                        {"rank": 2, "bot": "house-starter", "version": "v1", "rating": 1200, "games": 100},
                    ]
                }
            elif name == "get_cup":
                payload = {
                    "slug": arguments["slug"],
                    "name": "Air",
                    "theater": "air",
                    "status": "open",
                    "rules_version": "air-s1.0.0-proto.6",
                    "enrolled": 62,
                    "standings": [
                        {"rank": 1, "bot": "jet-bot", "version": "v1", "rating": 1700, "qualified": True}
                    ],
                }
            elif name == "list_matches":
                payload = {"matches": []}
            else:
                payload = {"name": arguments.get("name")}
            return {"content": [{"type": "text", "text": json.dumps(payload)}]}

    monkeypatch.setattr(mod, "StreamableHTTPMCPClient", FakeClient)

    ladder_report = mod.run_probe(config_path=CONFIG_PATH, bot="top-bot", standings=True, top=1)
    assert ("get_ladder", {}) in calls
    s = ladder_report["standings_summary"]
    assert s["rules_version"] == "s3.0.1"
    assert s["enrolled"] == 500
    assert s["delta_vs_baseline"] == 700
    assert len(s["top"]) == 1

    calls.clear()
    cup_report = mod.run_probe(config_path=CONFIG_PATH, bot="jet-bot", cup="air", top=3)
    assert ("get_cup", {"slug": "air"}) in calls
    assert not any(name == "get_ladder" for name, _ in calls)
    assert cup_report["standings_summary"]["source"] == "cup"
    assert cup_report["standings_summary"]["bot_entry"]["bot"] == "jet-bot"


def test_run_probe_standings_missing_tool_and_cli_mock(capsys: pytest.CaptureFixture[str]) -> None:
    assert mod.main(["--config", str(CONFIG_PATH), "--mock", "--standings", "--bot", "demo-bot", "--top", "2"]) == 0
    out = capsys.readouterr().out
    assert "Standings (public, armor): 3 entries" in out
    assert "Bot standing:" in out
    assert "Delta vs house-starter: +340 rating" in out

    assert mod.main(["--config", str(CONFIG_PATH), "--mock", "--cup", "air", "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["standings_summary"]["source"] == "cup"
    assert parsed["standings_summary"]["slug"] == "air"

    assert mod.main(["--config", str(CONFIG_PATH), "--mock", "--top", "0"]) == 1
    assert "top must be between 1 and" in capsys.readouterr().err

    assert mod.main(["--config", str(CONFIG_PATH), "--mock", "--cup", "   "]) == 1
    assert "--cup requires a non-empty ladder or cup slug" in capsys.readouterr().err



def test_version_details_split_versions_and_reject_ambiguous_entries() -> None:
    def detail(match_id: str, version: Any, winner: Any, *, bot_side: str = "a") -> dict[str, Any]:
        blue = {"bot": "blue", "version": version}
        red = {"bot": "red", "version": "v9"}
        stats = [
            {"fires": 10, "hits": 5, "damage_dealt": 100, "damage_taken": 50, "units_lost": 1, "kills": [1]},
            {"fires": 99, "hits": 99, "damage_dealt": 999, "damage_taken": 1, "units_lost": 0, "kills": []},
        ]
        if bot_side == "b":
            stats.reverse()
        return {
            "id": match_id,
            "status": "done",
            "winner": winner,
            "a": blue if bot_side == "a" else red,
            "b": red if bot_side == "a" else blue,
            "games": [{"winner": winner}],
            "stats": stats,
        }

    details = [
        detail("m1", "v2", 0),
        detail("m1", "v2", 0),
        detail("m2", "v1", 1, bot_side="b"),
        detail("m3", None, 0),
        detail("m4", "  ", 0),
        {**detail("m5", "v2", 0), "b": {"bot": "blue", "version": "v3"}},
    ]
    summaries = mod.summarize_version_details(details, "blue")
    assert [row["version"] for row in summaries] == ["v2", "v1"]
    v2, v1 = summaries
    assert (v2["matches"], v2["sets_won"], v2["sets_lost"], v2["games_won"]) == (1, 1, 0, 1)
    assert (v2["damage_dealt"], v2["accuracy"]) == (100, 0.5)
    assert (v1["matches"], v1["sets_won"], v1["sets_lost"], v1["damage_dealt"]) == (1, 1, 0, 100)
    assert mod.summarize_version_details(details, None) == []
    assert mod.summarize_version_details(details, "") == []


def test_run_probe_details_and_by_version_returns_separate_version_summaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    rows = [
        {"id": "m1", "status": "done", "winner": 0, "a": {"bot": "blue", "version": "v2"}, "b": {"bot": "red"}},
        {"id": "m2", "status": "done", "winner": 1, "a": {"bot": "red"}, "b": {"bot": "blue", "version": "v1"}},
        {"id": "m3", "status": "live", "a": {"bot": "blue", "version": "v3"}, "b": {"bot": "red"}},
    ]

    def payload(match_id: str, winner: int, version: str, side: str) -> str:
        blue = {"bot": "blue", "version": version}
        red = {"bot": "red"}
        return json.dumps(
            {
                "id": match_id,
                "status": "done",
                "winner": winner,
                "a": blue if side == "a" else red,
                "b": red if side == "a" else blue,
                "games": [{"winner": winner}],
                "stats": [{"fires": 10, "hits": 5}, {"fires": 20, "hits": 10}],
            }
        )

    class FakeClient:
        def __init__(self, url: str, timeout: int = 30, api_key: str | None = None) -> None:
            pass

        def initialize(self) -> dict[str, object]:
            return {}

        def list_tools(self) -> list[dict[str, object]]:
            return [{"name": "list_matches"}, {"name": "get_match"}]

        def call_read_only_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, object]:
            args = arguments or {}
            calls.append((name, args))
            if name == "list_matches":
                return {"content": [{"type": "text", "text": json.dumps({"matches": rows})}]}
            if args["id"] == "m1":
                text = payload("m1", 0, "v2", "a")
            else:
                text = payload("m2", 1, "v1", "b")
            return {"content": [{"type": "text", "text": text}]}

    monkeypatch.setattr(mod, "StreamableHTTPMCPClient", FakeClient)
    report = mod.run_probe(bot="blue", limit=10, details=True, by_version=True)
    assert [args["id"] for name, args in calls if name == "get_match"] == ["m1", "m2"]
    assert report["version_summaries"] == [
        {"bot": "blue", "version": "v2", "matches": 1, "sets_won": 1, "sets_drawn": 0, "sets_lost": 0},
        {"bot": "blue", "version": "v1", "matches": 1, "sets_won": 1, "sets_drawn": 0, "sets_lost": 0},
    ]
    v2, v1 = report["version_details_summary"]
    assert (v2["version"], v2["matches"], v2["accuracy"]) == ("v2", 1, 0.5)
    assert (v1["version"], v1["matches"], v1["accuracy"]) == ("v1", 1, 0.5)
    assert report["bot_summary"]["matches"] == 2


def test_version_details_only_when_both_flags_are_active(capsys: pytest.CaptureFixture[str]) -> None:
    entry = mod.load_orbit_server_entry(CONFIG_PATH)
    assert "version_details_summary" not in mod.build_mock_report(entry, bot="blue", limit=2)
    assert "version_details_summary" not in mod.build_mock_report(entry, bot="blue", limit=2, by_version=True)
    assert "version_details_summary" not in mod.build_mock_report(entry, bot="blue", limit=2, details=True)
    combined = mod.build_mock_report(entry, bot="blue", limit=2, details=True, by_version=True)
    assert len(combined["version_details_summary"]) == 1
    assert combined["version_details_summary"][0]["version"] == "v1"
    assert mod.main(["--config", str(CONFIG_PATH), "--mock", "--bot", "blue", "--by-version", "--details", "--limit", "2"]) == 0
    out = capsys.readouterr().out
    assert "Version details summary: " in out
