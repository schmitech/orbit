"""Standalone Streamable HTTP MCP probe for ORBIT's battle-training entry.

Reads the hosted ``battle-training`` server configuration from ORBIT's
``config/mcp_clients.yaml``, initializes a Streamable HTTP MCP session against
``https://api.battle.training/mcp``, discovers available tools, and executes
strictly read-only ladder/match telemetry calls.

Examples:
    python examples/battle-training-mcp/battle_training_mcp.py --mock
    python examples/battle-training-mcp/battle_training_mcp.py --limit 3
    python examples/battle-training-mcp/battle_training_mcp.py --bot house-starter --json
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

DEFAULT_ENDPOINT = "https://api.battle.training/mcp"
PROTOCOL_VERSION = "2025-03-26"
CLIENT_NAME = "orbit-battle-training-example"
CLIENT_VERSION = "1.0.0"

READ_ONLY_TOOLS = frozenset({"list_ladders", "get_ladder", "list_matches", "get_bot", "get_live", "get_match"})
MAX_RESPONSE_BYTES = 1_048_576
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "mcp_clients.yaml"


class ReadOnlyPolicyError(ValueError):
    """Raised when a caller attempts to invoke a tool outside the read-only allowlist."""


class MCPTransportError(RuntimeError):
    """Raised when the remote Streamable HTTP MCP server returns an invalid or error response."""


class MCPToolError(RuntimeError):
    """A tool ran but reported a failure inside its JSON-RPC result."""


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
    server_name: str = "battle-training",
) -> OrbitMCPServerEntry:
    """Parse a named server entry from ORBIT's ``config/mcp_clients.yaml`` without extra deps."""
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


def parse_streamable_http_body(
    body: str,
    content_type: str = "",
    expected_id: int | None = None,
) -> dict[str, Any]:
    """Decode either a plain JSON-RPC payload or an SSE ``data:`` event stream.

    When ``expected_id`` is provided, prefers the frame whose JSON-RPC ``id``
    matches so trailing server notifications cannot clobber the actual reply.
    """
    trimmed = body.strip()
    if not trimmed:
        return {}

    if "text/event-stream" in content_type.lower() or trimmed.startswith(("event:", "data:")):
        matched: dict[str, Any] | None = None
        last_response: dict[str, Any] | None = None
        last_payload: dict[str, Any] | None = None
        for line in trimmed.splitlines():
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if not chunk or chunk == "[DONE]":
                continue
            try:
                parsed = json.loads(chunk)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                last_payload = parsed
                if "id" in parsed:
                    last_response = parsed
                    if expected_id is not None and parsed.get("id") == expected_id:
                        matched = parsed
        if matched is not None:
            return matched
        if expected_id is not None and last_response is not None:
            raise MCPTransportError(
                f"SSE response id mismatch: expected {expected_id!r}, got {last_response.get('id')!r}"
            )
        if last_response is not None:
            return last_response
        if last_payload is None:
            raise MCPTransportError("SSE response contained no JSON-RPC data frames")
        return last_payload

    try:
        parsed = json.loads(trimmed)
    except json.JSONDecodeError as exc:
        raise MCPTransportError(f"Invalid JSON-RPC response: {exc}") from exc
    if not isinstance(parsed, dict):
        raise MCPTransportError("Expected JSON object from MCP server")
    return parsed


def extract_tool_text(result: dict[str, Any]) -> str:
    """Flatten MCP ``content`` blocks into a readable summary string."""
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


class StreamableHTTPMCPClient:
    """Minimal stdlib Streamable HTTP MCP client with strict read-only tool enforcement."""

    def __init__(
        self,
        url: str = DEFAULT_ENDPOINT,
        timeout: int = 30,
        api_key: str | None = None,
        allowed_tools: frozenset[str] = READ_ONLY_TOOLS,
    ) -> None:
        self.url = url
        self.timeout = timeout
        self.api_key = api_key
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
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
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
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._req_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        response = self._post(payload)
        if "error" in response:
            raise MCPTransportError(f"MCP error on {method}: {response['error']}")
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    def initialize(self) -> dict[str, Any]:
        """Perform MCP initialize handshake and send ``notifications/initialized``."""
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
            # Stateless Streamable HTTP servers may ignore notifications or return 202/400.
            pass
        return init_result

    def list_tools(self) -> list[dict[str, Any]]:
        """Return advertised MCP tools."""
        result = self._rpc("tools/list", {})
        tools = result.get("tools", [])
        return tools if isinstance(tools, list) else []

    def call_read_only_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Invoke a tool only if it is explicitly present in ``allowed_tools``."""
        if name not in self.allowed_tools:
            raise ReadOnlyPolicyError(
                f"Refusing tool {name!r}: only read-only tools {sorted(self.allowed_tools)} are permitted"
            )
        result = self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        # MCP can report execution failure inside an otherwise successful response.
        # Never include server-supplied diagnostics in a telemetry preview.
        if result.get("isError") is True:
            raise MCPToolError(f"battle.training tool {name} reported an error")
        return result


def summarize_matches(text: str, limit: int) -> list[dict[str, str]]:
    """Read the list_matches envelope before truncating the raw tool preview."""
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("matches"), list):
        return []

    def field(data: Any, key: str) -> str:
        value = data.get(key) if isinstance(data, dict) else None
        return value if isinstance(value, str) else ""

    rows = []
    for match in payload["matches"][:limit]:
        if not isinstance(match, dict) or not field(match, "id"):
            continue
        rows.append(
            {
                "id": match["id"],
                "a": field(match.get("a"), "bot"),
                "b": field(match.get("b"), "bot"),
                "status": field(match, "status"),
                "reason": field(match, "reason"),
            }
        )
    return rows


def build_mock_report(entry: OrbitMCPServerEntry, bot: str | None, limit: int) -> dict[str, Any]:
    """Return a deterministic offline payload for CI and local smoke tests."""
    sample_matches = [
        {"match_id": "m_demo_01", "winner": bot or "house-starter", "map": "nature"},
        {"match_id": "m_demo_02", "winner": "brawler", "map": "city"},
        {"match_id": "m_demo_03", "winner": bot or "house-starter", "map": "bridge"},
    ][:limit]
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
        "ladders_preview": "season-3 (active, public)",
        "matches_preview": json.dumps(sample_matches),
        "match_summaries": [
            {
                "id": match["match_id"],
                "a": bot or "house-starter",
                "b": opponent,
                "status": "done",
                "reason": f"won by {match['winner']}",
            }
            for match, opponent in zip(sample_matches, ("hunter", "brawler", "holder"))
        ],
        "bot_preview": json.dumps({"name": bot, "rating": 1200}) if bot else "",
        "live_preview": json.dumps({"active_matches": 2}),
    }


def run_probe(
    config_path: pathlib.Path = DEFAULT_CONFIG_PATH,
    bot: str | None = None,
    limit: int = 3,
    mock: bool = False,
    include_live: bool = False,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Load ORBIT's battle-training config entry and run a read-only MCP telemetry probe."""
    if not (1 <= limit <= 50):
        raise ValueError("limit must be between 1 and 50")

    entry = load_orbit_server_entry(config_path)
    if mock:
        return build_mock_report(entry, bot=bot, limit=limit)

    client = StreamableHTTPMCPClient(
        url=entry.url,
        timeout=entry.tool_timeout,
        api_key=api_key,
    )
    init_info = client.initialize()
    tools = client.list_tools()
    tool_names = [str(tool.get("name", "")) for tool in tools if isinstance(tool, dict)]
    available_ro = sorted(name for name in tool_names if name in READ_ONLY_TOOLS)

    ladders_preview = ""
    if "list_ladders" in available_ro:
        ladders_preview = extract_tool_text(client.call_read_only_tool("list_ladders", {}))[:400]

    matches_text = ""
    if "list_matches" in available_ro:
        args: dict[str, Any] = {"limit": limit}
        if bot:
            args["bot"] = bot
        matches_text = extract_tool_text(client.call_read_only_tool("list_matches", args))

    bot_preview = ""
    if bot and "get_bot" in available_ro:
        bot_preview = extract_tool_text(client.call_read_only_tool("get_bot", {"name": bot}))[:400]

    live_preview = ""
    if include_live and "get_live" in available_ro:
        live_preview = extract_tool_text(client.call_read_only_tool("get_live", {}))[:400]

    return {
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
        "ladders_preview": ladders_preview,
        "matches_preview": matches_text[:400],
        "match_summaries": summarize_matches(matches_text, limit),
        "bot_preview": bot_preview,
        "live_preview": live_preview,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only battle.training MCP probe for ORBIT.")
    parser.add_argument("--config", type=pathlib.Path, default=DEFAULT_CONFIG_PATH, help="Path to mcp_clients.yaml")
    parser.add_argument("--bot", type=str, default=None, help="Optional bot handle filter for list_matches")
    parser.add_argument("--limit", type=int, default=3, help="Number of recent matches to request (1-50)")
    parser.add_argument("--live", action="store_true", dest="include_live", help="Also query get_live arena activity")
    parser.add_argument("--mock", action="store_true", help="Run offline without network calls")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_probe(
            config_path=args.config,
            bot=args.bot,
            limit=args.limit,
            mock=args.mock,
            include_live=args.include_live,
            api_key=os.environ.get("BATTLE_TRAINING_API_KEY"),
        )
    except MCPToolError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[{report['mode']}] {report['server']['name']} ({report['server']['url']}) — "
            f"{report['tool_count']} tools, read-only={report['read_only_tools_available']}"
        )
        if report["ladders_preview"]:
            print(f"Ladders: {report['ladders_preview'][:220]}")
        if report["match_summaries"]:
            for row in report["match_summaries"]:
                print("Match:", json.dumps(row))
        elif report["matches_preview"]:
            print(f"Matches: {report['matches_preview'][:220]}")
        if report.get("bot_preview"):
            print(f"Bot: {report['bot_preview'][:220]}")
        if report.get("live_preview"):
            print(f"Live: {report['live_preview'][:220]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
