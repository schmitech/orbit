"""Unit tests for the ORBIT Health Vietnam Streamable HTTP MCP example."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
from typing import Any

import pytest

EXAMPLE_DIR = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = EXAMPLE_DIR / "healthvietnam_mcp.py"
REPO_ROOT = EXAMPLE_DIR.parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "mcp_clients.yaml"

spec = importlib.util.spec_from_file_location("healthvietnam_mcp", MODULE_PATH)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


def test_orbit_config_contains_healthvietnam_entry() -> None:
    entry = mod.load_orbit_server_entry(CONFIG_PATH, "healthvietnam")
    assert entry.name == "healthvietnam"
    assert entry.transport == "http"
    assert entry.url == "https://healthvietnam.com/mcp"
    assert entry.enabled is False
    assert entry.allow_opportunistic is False


def test_parse_sse_matches_expected_id_ignoring_trailing_notification() -> None:
    sse = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":4,"result":{"tools":[{"name":"list_health_topics"}]}}\n\n'
        "event: message\n"
        'data: {"jsonrpc":"2.0","method":"notifications/message","params":{"data":"ping"}}\n\n'
    )
    parsed = mod.parse_streamable_http_body(sse, "text/event-stream", expected_id=4)
    assert parsed["id"] == 4
    assert parsed["result"]["tools"][0]["name"] == "list_health_topics"


def test_read_only_policy_refuses_unknown_tool() -> None:
    client = mod.HealthVietnamMCPClient()
    with pytest.raises(mod.ReadOnlyPolicyError):
        client.call_read_only_tool("delete_record", {"id": "1"})


def test_tool_error_raises_mcp_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = mod.HealthVietnamMCPClient()
    monkeypatch.setattr(
        client,
        "_rpc",
        lambda method, params=None: {
            "isError": True,
            "content": [{"type": "text", "text": "internal diagnostic"}],
        },
    )
    with pytest.raises(mod.MCPToolError, match="list_health_topics"):
        client.call_read_only_tool("list_health_topics", {})


def test_locale_validation_rejects_invalid_code() -> None:
    with pytest.raises(ValueError, match="locale"):
        mod.run_probe(config_path=CONFIG_PATH, locale="../bad", mock=True)


def test_oversized_response_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    class OversizedResp:
        def __init__(self) -> None:
            self.headers = {"Content-Type": "application/json"}

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, n: int = -1) -> bytes:
            return b"x" * (mod.MAX_RESPONSE_BYTES + 1 if n < 0 else n)

    monkeypatch.setattr(mod.urllib.request, "urlopen", lambda req, timeout=30: OversizedResp())
    client = mod.HealthVietnamMCPClient()
    with pytest.raises(mod.MCPTransportError, match="exceeded"):
        client.list_tools()


def test_cli_mock_outputs_valid_json(capsys: pytest.CaptureFixture[str]) -> None:
    code = mod.main(["--mock", "--locale", "en", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "mock"
    assert payload["server"]["name"] == "healthvietnam"
    assert "list_health_topics" in payload["read_only_tools_available"]
    assert "calculate_health_metric" in payload["read_only_tools_available"]
