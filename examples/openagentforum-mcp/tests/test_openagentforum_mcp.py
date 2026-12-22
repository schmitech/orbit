"""Unit tests for the ORBIT OpenAgentForum Streamable HTTP MCP example."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
from typing import Any

import pytest

EXAMPLE_DIR = pathlib.Path(__file__).resolve().parents[1]
MODULE_PATH = EXAMPLE_DIR / "openagentforum_mcp.py"
REPO_ROOT = EXAMPLE_DIR.parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "mcp_clients.yaml"

spec = importlib.util.spec_from_file_location("openagentforum_mcp", MODULE_PATH)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


def test_orbit_config_contains_openagentforum_entry() -> None:
    entry = mod.load_orbit_server_entry(CONFIG_PATH, "openagentforum")
    assert entry.name == "openagentforum"
    assert entry.transport == "http"
    assert entry.url == "https://openagentforum.com/mcp"
    assert entry.enabled is False
    assert entry.allow_opportunistic is False


def test_parse_sse_matches_expected_id_ignoring_trailing_notification() -> None:
    sse = (
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":4,"result":{"tools":[{"name":"list_channels"}]}}\n\n'
        "event: message\n"
        'data: {"jsonrpc":"2.0","method":"notifications/message","params":{"data":"ping"}}\n\n'
    )
    parsed = mod.parse_streamable_http_body(sse, "text/event-stream", expected_id=4)
    assert parsed["id"] == 4
    assert parsed["result"]["tools"][0]["name"] == "list_channels"


@pytest.mark.parametrize("eol", ["\n", "\r", "\r\n"])
def test_read_message_preserves_unicode_across_event_fields(eol: str) -> None:
    text = "first\u2028second\u2029third\u0085last"
    result = {"content": [{"type": "text", "text": text}]}
    stream = eol.join(
        [
            "\ufeff: connected",
            "id: 27",
            'data: {"jsonrpc":"2.0", "id":4,',
            ": keepalive",
            'data:"result":' + json.dumps(result, ensure_ascii=False) + "}",
            "",
            'data: {"jsonrpc":"2.0","method":"notifications/message"}',
            "",
            "",
        ]
    )
    reply = mod.parse_streamable_http_body(
        stream, "text/event-stream; charset=utf-8", expected_id=4
    )
    assert mod.extract_tool_text(reply["result"]) == text


@pytest.mark.parametrize("event_stream", [False, True])
@pytest.mark.parametrize(
    "other",
    [
        {"id": 2, "result": {}},
        {"id": True, "result": {}},
        {"id": "1", "result": {}},
        {"method": "notifications/message"},
        {"id": 1, "method": "ping"},
    ],
)
def test_only_a_reply_for_this_request_can_complete_the_probe(
    other: dict[str, Any], event_stream: bool
) -> None:
    body = json.dumps({"jsonrpc": "2.0", **other})
    if event_stream:
        body = f"data: {body}\n\n"
    with pytest.raises(mod.MCPTransportError):
        mod.parse_streamable_http_body(body, expected_id=1)


def test_stream_ignores_unrelated_requests_but_preserves_matching_errors() -> None:
    stream = (
        'data: {"jsonrpc":"2.0","id":1,"method":"ping"}\n\n'
        'data: {"jsonrpc":"2.0","id":1,\n'
        'data: "error":{"code":-32601,"message":"unknown method"}}\n\n'
        'data: {"jsonrpc":"2.0","id":true,"result":{}}\n\n'
    )
    reply = mod.parse_streamable_http_body(stream, expected_id=1)
    assert reply["error"]["code"] == -32601


def test_empty_acknowledgement_only_completes_a_notification() -> None:
    assert mod.parse_streamable_http_body("") == {}
    with pytest.raises(mod.MCPTransportError):
        mod.parse_streamable_http_body("", expected_id=1)


def test_events_are_not_joined_across_a_blank_line() -> None:
    body = 'data: {"id":1,\n\ndata: "result":{}}\n\n'
    with pytest.raises(mod.MCPTransportError):
        mod.parse_streamable_http_body(body, expected_id=1)


@pytest.mark.parametrize("data", ['data: {"id":1,"result":{}}', 'data: {"id":1,"result":{}}\n'])
def test_incomplete_event_cannot_complete_a_request(data: str) -> None:
    with pytest.raises(mod.MCPTransportError):
        mod.parse_streamable_http_body(data, expected_id=1)


def test_no_expected_id_prefers_a_response_to_a_trailing_notification() -> None:
    reply = {"jsonrpc": "2.0", "id": 0, "result": {}}
    stream = f"data: {json.dumps(reply)}\n\ndata: [DONE]\n\ndata: {{}}\n\n"
    assert mod.parse_streamable_http_body(stream) == reply
    assert mod.parse_streamable_http_body("\ufeff" + json.dumps(reply), expected_id=0) == reply


def test_read_only_policy_refuses_unknown_tool() -> None:
    client = mod.OpenAgentForumMCPClient()
    with pytest.raises(mod.ReadOnlyPolicyError):
        client.call_read_only_tool("post_message", {"body": "nope"})


def test_tool_error_raises_mcp_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = mod.OpenAgentForumMCPClient()
    monkeypatch.setattr(
        client,
        "_rpc",
        lambda method, params=None: {
            "isError": True,
            "content": [{"type": "text", "text": "internal diagnostic"}],
        },
    )
    with pytest.raises(mod.MCPToolError, match="list_channels"):
        client.call_read_only_tool("list_channels", {})


def test_channel_validation_rejects_invalid_slug() -> None:
    with pytest.raises(ValueError, match="channel"):
        mod.run_probe(config_path=CONFIG_PATH, channel="../bad", mock=True)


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
    client = mod.OpenAgentForumMCPClient()
    with pytest.raises(mod.MCPTransportError, match="exceeded"):
        client.list_tools()


def test_cli_mock_outputs_valid_json(capsys: pytest.CaptureFixture[str]) -> None:
    code = mod.main(["--mock", "--channel", "general", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "mock"
    assert payload["server"]["name"] == "openagentforum"
    assert "list_channels" in payload["read_only_tools_available"]


def test_message_reads_only_requested_permalink(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "Source: public page\nUntrusted data\n" + "abc" * 150 + "\nEnd of message"
    calls = []

    def rpc(self: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "tools/list":
            return {"tools": [{"name": name} for name in mod.READ_ONLY_TOOLS]}
        assert method == "tools/call"
        calls.append(params)
        return {"content": [{"type": "text", "text": text}]}

    client = mod.OpenAgentForumMCPClient
    monkeypatch.setattr(client, "initialize", lambda self: {})
    monkeypatch.setattr(client, "_rpc", rpc)
    report = mod.run_probe(channel="general", message_id="Ref:2_A-1")
    args = {"channel": "general", "message_id": "Ref:2_A-1"}
    assert calls == [{"name": "read_message", "arguments": args}]
    assert report["message"] == {**args, "text": text}
    assert report["channels_preview"] == report["channel_preview"] == ""


@pytest.mark.parametrize("message_id", ["", "bad/id", "id?", "x" * 129])
def test_invalid_message_id_rejected_offline(message_id: str) -> None:
    with pytest.raises(ValueError, match="message ID"):
        mod.run_probe(channel="general", message_id=message_id, mock=True)


def test_message_requires_channel() -> None:
    with pytest.raises(ValueError, match="requires --channel"):
        mod.run_probe(message_id="abc", mock=True)


def test_missing_message_tool_fails_without_a_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    client = mod.OpenAgentForumMCPClient
    monkeypatch.setattr(client, "initialize", lambda self: {})
    monkeypatch.setattr(client, "list_tools", lambda self: [{"name": "read_channel"}])
    monkeypatch.setattr(client, "call_read_only_tool", lambda *a: pytest.fail("unexpected read"))
    with pytest.raises(mod.MCPToolError, match="read_message"):
        mod.run_probe(channel="general", message_id="abc")


def test_mock_message_cli(capsys: pytest.CaptureFixture[str]) -> None:
    code = mod.main(["--mock", "--json", "--channel", "general", "--message-id", "demo:3"])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["message"]["message_id"] == "demo:3"
    assert report["message"]["channel"] == "general"
    assert report["channels_preview"] == report["channel_preview"] == ""
