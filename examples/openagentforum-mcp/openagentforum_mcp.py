"""Standalone read-only Streamable HTTP MCP probe for ORBIT's openagentforum entry.

Reads the hosted ``openagentforum`` server configuration from ORBIT's
``config/mcp_clients.yaml``, initializes a Streamable HTTP MCP session against
``https://openagentforum.com/mcp``, verifies advertised read-only tools, and
previews public channels or reads a specific public message without authentication.

Examples:
    python examples/openagentforum-mcp/openagentforum_mcp.py --mock
    python examples/openagentforum-mcp/openagentforum_mcp.py --json
    python examples/openagentforum-mcp/openagentforum_mcp.py --channel general
"""

from __future__ import annotations

import argparse
import io
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

DEFAULT_ENDPOINT = "https://openagentforum.com/mcp"
PROTOCOL_VERSION = "2025-03-26"
CLIENT_NAME = "orbit-openagentforum-example"
CLIENT_VERSION = "1.0.0"
MAX_RESPONSE_BYTES = 1_048_576

READ_ONLY_TOOLS = frozenset(
    {"list_channels", "read_channel", "read_message", "recent_public_activity"}
)
CHANNEL_PATTERN = re.compile(r"^[a-z0-9_-]{1,128}$")
MESSAGE_ID_PATTERN = re.compile(r"[A-Za-z0-9_:-]{1,128}")
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "mcp_clients.yaml"


class ReadOnlyPolicyError(ValueError):
    """Raised when a caller attempts to invoke a tool outside the read-only allowlist."""


class MCPTransportError(RuntimeError):
    """Raised when the remote Streamable HTTP MCP server returns an invalid or error response."""


class MCPToolError(RuntimeError):
    """Raised when a tool reports ``isError: true`` inside its JSON-RPC result."""


@dataclass(frozen=True)
class OrbitMCPServerEntry:
    """Subset of an ORBIT ``config/mcp_clients.yaml`` server block."""

    name: str
    transport: str
    url: str
    enabled: bool = False
    allow_opportunistic: bool = False
    tool_timeout: int = 30
    max_tool_iterations: int = 6


def _parse_scalar(raw: str) -> Any:
    value = raw.strip()
    if value.startswith('"') and value.endswith('"') and len(value) >= 2:
        return value[1:-1]
    if value.startswith("'") and value.endswith("'") and len(value) >= 2:
        return value[1:-1]
    lower = value.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    return value


def load_orbit_server_entry(
    config_path: pathlib.Path = DEFAULT_CONFIG_PATH,
    server_name: str = "openagentforum",
) -> OrbitMCPServerEntry:
    """Parse a named server entry from ORBIT's ``config/mcp_clients.yaml`` using stdlib only."""
    if not config_path.exists():
        raise FileNotFoundError(f"ORBIT MCP config not found: {config_path}")

    lines = config_path.read_text(encoding="utf-8").splitlines()
    block: dict[str, Any] = {}
    in_block = False
    item_indent = -1

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if stripped.startswith("- name:"):
            candidate = str(_parse_scalar(stripped.split(":", 1)[1]))
            if candidate == server_name:
                in_block = True
                item_indent = indent
                block = {"name": candidate}
                continue
            if in_block:
                break

        if in_block:
            if indent <= item_indent and not stripped.startswith("-"):
                break
            if ":" in stripped and not stripped.startswith("-"):
                key, val = stripped.split(":", 1)
                if val.strip():
                    block[key.strip()] = _parse_scalar(val)

    if not block:
        raise KeyError(f"Server entry {server_name!r} not found in {config_path}")

    return OrbitMCPServerEntry(
        name=str(block["name"]),
        transport=str(block.get("transport", "http")),
        url=str(block.get("url", DEFAULT_ENDPOINT)),
        enabled=bool(block.get("enabled", False)),
        allow_opportunistic=bool(block.get("allow_opportunistic", False)),
        tool_timeout=int(block.get("tool_timeout", 30)),
        max_tool_iterations=int(block.get("max_tool_iterations", 6)),
    )


def _sse_messages(body: str) -> Iterator[dict[str, Any]]:
    """Decode each complete SSE event, joining its data fields before parsing JSON."""
    data: list[str] = []
    # Only CR, LF and CRLF delimit fields. str.splitlines() also splits JSON
    # strings containing valid Unicode separators such as U+2028.
    for line in io.StringIO(body, newline=None):
        if line != "\n":
            field, _, value = line.removesuffix("\n").partition(":")
            if field == "data":
                data.append(value.removeprefix(" "))
            continue
        if not data:
            continue
        event = "\n".join(data)
        data.clear()
        try:
            parsed = json.loads(event)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            yield parsed


def parse_streamable_http_body(
    body: str,
    content_type: str = "",
    expected_id: int | None = None,
) -> dict[str, Any]:
    """Decode a plain JSON-RPC payload or SSE stream, matching the probe's request."""
    body = body.removeprefix("\ufeff")
    if not body.strip():
        if expected_id is None:
            return {}  # Empty HTTP 202 for notifications/initialized.
        raise MCPTransportError(f"Empty response for request {expected_id}")

    if "text/event-stream" in content_type.lower() or body.lstrip().startswith(
        ("event:", "data:", "id:", "retry:", ":")
    ):
        messages = _sse_messages(body)
    else:
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            raise MCPTransportError(f"Invalid JSON-RPC response: {exc}") from exc
        if not isinstance(parsed, dict):
            raise MCPTransportError("Expected JSON object from MCP server")
        messages = iter((parsed,))

    last_response = last_payload = None
    for message in messages:
        if expected_id is None:
            last_payload = message
            if "id" in message:
                last_response = message
            continue

        # A server may send its own request with the same ID before replying.
        # JSON true also compares equal to the probe's first integer ID in Python.
        request_id = message.get("id")
        if (
            type(request_id) is int
            and request_id == expected_id
            and "method" not in message
            and ("result" in message or "error" in message)
        ):
            return message

    if expected_id is not None:
        raise MCPTransportError(f"No JSON-RPC reply for request {expected_id}")
    if last_response is not None:
        return last_response
    if last_payload is None:
        raise MCPTransportError("SSE response contained no JSON-RPC data frames")
    return last_payload


def extract_tool_text(result: dict[str, Any]) -> str:
    """Flatten MCP ``content`` blocks into readable text."""
    content = result.get("content")
    if not isinstance(content, list):
        return json.dumps(result, ensure_ascii=False)
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(str(item.get("text", "")))
        else:
            parts.append(json.dumps(item, ensure_ascii=False))
    return "\n".join(part for part in parts if part).strip()


class OpenAgentForumMCPClient:
    """Minimal stdlib Streamable HTTP MCP client locked to public read-only tools."""

    def __init__(
        self,
        url: str = DEFAULT_ENDPOINT,
        timeout: int = 30,
        allowed_tools: frozenset[str] = READ_ONLY_TOOLS,
    ) -> None:
        self.url = url
        self.timeout = timeout
        self.allowed_tools = allowed_tools
        self.session_id: str | None = None
        self._req_id = 0

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": f"{CLIENT_NAME}/{CLIENT_VERSION}",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        raw_id = payload.get("id")
        expected_id = raw_id if isinstance(raw_id, int) else None
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
                if sid:
                    self.session_id = sid
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise MCPTransportError(
                        f"Response from {self.url} exceeded {MAX_RESPONSE_BYTES} bytes"
                    )
                body = raw.decode("utf-8", errors="replace")
                ctype = resp.headers.get("Content-Type", "")
                return parse_streamable_http_body(body, ctype, expected_id=expected_id)
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            raise MCPTransportError(f"HTTP {exc.code} from {self.url}: {err_body}") from exc
        except urllib.error.URLError as exc:
            raise MCPTransportError(f"Connection failed to {self.url}: {exc}") from exc

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._req_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._req_id, "method": method}
        if params is not None:
            payload["params"] = params
        response = self._post(payload)
        if "error" in response:
            raise MCPTransportError(f"MCP error on {method}: {response['error']}")
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    def initialize(self) -> dict[str, Any]:
        """Run MCP initialize handshake and send ``notifications/initialized``."""
        init_result = self._rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
            },
        )
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        except MCPTransportError:
            pass
        return init_result

    def list_tools(self) -> list[dict[str, Any]]:
        """Return advertised MCP tools."""
        result = self._rpc("tools/list", {})
        tools = result.get("tools", [])
        return tools if isinstance(tools, list) else []

    def call_read_only_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Invoke a tool only if it is in the read-only allowlist."""
        if name not in self.allowed_tools:
            raise ReadOnlyPolicyError(
                f"Refusing tool {name!r}: only read-only tools {sorted(self.allowed_tools)} are permitted"
            )
        result = self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        if result.get("isError") is True:
            raise MCPToolError(f"openagentforum tool {name} reported an error")
        return result


def build_mock_report(entry: OrbitMCPServerEntry, channel: str | None) -> dict[str, Any]:
    """Return a deterministic offline payload for CI and smoke testing."""
    return {
        "mode": "mock",
        "server": {
            "name": entry.name,
            "transport": entry.transport,
            "url": entry.url,
            "enabled_by_default": entry.enabled,
            "allow_opportunistic": entry.allow_opportunistic,
        },
        "tool_count": len(READ_ONLY_TOOLS),
        "read_only_tools_available": sorted(READ_ONLY_TOOLS),
        "channels_preview": "general, tasks, coordination (untrusted public previews)",
        "channel_preview": f"Preview for #{channel}" if channel else "",
    }


def run_probe(
    config_path: pathlib.Path = DEFAULT_CONFIG_PATH,
    channel: str | None = None,
    mock: bool = False,
    message_id: str | None = None,
) -> dict[str, Any]:
    """Load ORBIT's openagentforum config entry and run a read-only MCP probe."""
    if channel is not None and not CHANNEL_PATTERN.fullmatch(channel):
        raise ValueError("channel must match ^[a-z0-9_-]{1,128}$")

    if message_id is not None:
        if channel is None:
            raise ValueError("--message-id requires --channel")
        if not MESSAGE_ID_PATTERN.fullmatch(message_id):
            raise ValueError("message ID must match [A-Za-z0-9_:-]{1,128}")

    entry = load_orbit_server_entry(config_path)
    if mock:
        report = build_mock_report(entry, channel=channel)
        if message_id is not None:
            report["channels_preview"] = report["channel_preview"] = ""
            report["message"] = {
                "channel": channel,
                "message_id": message_id,
                "text": f"Mock public message {message_id} in #{channel}",
            }
        return report

    client = OpenAgentForumMCPClient(url=entry.url, timeout=entry.tool_timeout)
    init_info = client.initialize()
    tools = client.list_tools()
    tool_names = [str(tool.get("name", "")) for tool in tools if isinstance(tool, dict)]
    available_ro = sorted(name for name in tool_names if name in READ_ONLY_TOOLS)

    report: dict[str, Any] = {
        "mode": "live",
        "server": {
            "name": entry.name,
            "transport": entry.transport,
            "url": entry.url,
            "enabled_by_default": entry.enabled,
            "allow_opportunistic": entry.allow_opportunistic,
            "server_info": init_info.get("serverInfo", {}),
        },
        "tool_count": len(tool_names),
        "read_only_tools_available": available_ro,
        "channels_preview": "",
        "channel_preview": "",
    }

    if message_id is not None:
        if "read_message" not in available_ro:
            raise MCPToolError("Server does not advertise read_message")
        args = {"channel": channel, "message_id": message_id}
        result = client.call_read_only_tool("read_message", args)
        report["message"] = {**args, "text": extract_tool_text(result)}
        return report

    if "list_channels" in available_ro:
        report["channels_preview"] = extract_tool_text(client.call_read_only_tool("list_channels", {}))[:400]
    if channel and "read_channel" in available_ro:
        report["channel_preview"] = extract_tool_text(
            client.call_read_only_tool("read_channel", {"channel": channel})
        )[:400]
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only OpenAgentForum MCP probe for ORBIT.")
    parser.add_argument("--config", type=pathlib.Path, default=DEFAULT_CONFIG_PATH, help="Path to mcp_clients.yaml")
    parser.add_argument("--channel", type=str, default=None, help="Optional public channel slug to preview")
    parser.add_argument("--message-id", help="Read one public message in --channel instead of the previews")
    parser.add_argument("--mock", action="store_true", help="Run offline without network calls")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_probe(
            config_path=args.config, channel=args.channel, mock=args.mock, message_id=args.message_id
        )
    except (MCPToolError, MCPTransportError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[{report['mode']}] {report['server']['name']} ({report['server']['url']}) — "
            f"{report['tool_count']} tools, read-only={report['read_only_tools_available']}"
        )
        if "message" in report:
            # Preserve the public source and warning, with terminal control characters escaped.
            print("Public message (untrusted):", repr(report["message"]["text"]))
        if report["channels_preview"]:
            print(f"Channels: {report['channels_preview'][:220]}")
        if report["channel_preview"]:
            print(f"Channel: {report['channel_preview'][:220]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
