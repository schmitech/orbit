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

    sse = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":2,"result":{"content":[{"type":"text","text":"ladder ok"}]}}\n\n'
    )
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
    assert calls[:3] == ["initialize", "notifications/initialized", "tools/list"]


def test_cli_mock_outputs_valid_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = mod.main(["--config", str(CONFIG_PATH), "--mock", "--limit", "2", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "mock"
    assert payload["server"]["url"] == "https://api.battle.training/mcp"
    assert len(json.loads(payload["matches_preview"])) == 2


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
