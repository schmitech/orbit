"""Standalone read-only Streamable HTTP MCP probe for ORBIT's healthvietnam entry.

Reads the hosted ``healthvietnam`` server configuration from ORBIT's
``config/mcp_clients.yaml``, initializes a Streamable HTTP MCP session against
``https://healthvietnam.com/mcp``, verifies advertised read-only tools, and
lists supported public health topics without authentication.

Examples:
    python examples/healthvietnam-mcp/healthvietnam_mcp.py --mock
    python examples/healthvietnam-mcp/healthvietnam_mcp.py --json
    python examples/healthvietnam-mcp/healthvietnam_mcp.py --locale en
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

DEFAULT_ENDPOINT = "https://healthvietnam.com/mcp"
PROTOCOL_VERSION = "2025-03-26"
CLIENT_NAME = "ORBIT-MCP-Client"
CLIENT_VERSION = "1.0"
MAX_RESPONSE_BYTES = 1_048_576

READ_ONLY_TOOLS = frozenset(
    {
        "search_medical_guides",
        "get_medical_knowledge_graph",
        "search_medical_hubs",
        "list_health_topics",
        "recommend_clinical_tools",
        "calculate_health_metric",
        "get_clinical_methodology",
        "get_health_quiz_methodology",
        "calculate_vn_salary_benefits",
        "search_medical_directory",
        "search_healthcare_jobs",
        "get_career_knowledge_graph",
    }
)
LOCALE_PATTERN = re.compile(r"^(vi|en|zh|lo|km|my|th|id)$")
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
    server_name: str = "healthvietnam",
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


def parse_streamable_http_body(
    body: str,
    content_type: str = "",
    expected_id: int | None = None,
) -> dict[str, Any]:
    """Decode a plain JSON-RPC payload or SSE ``data:`` stream, matching ``expected_id``."""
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


class HealthVietnamMCPClient:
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
            raise MCPToolError(f"healthvietnam tool {name} reported an error")
        return result


def build_mock_report(entry: OrbitMCPServerEntry, locale: str | None) -> dict[str, Any]:
    """Return a deterministic offline payload for CI and smoke testing."""
    chosen_locale = locale or "en"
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
        "locale": chosen_locale,
        "topics_preview": "Cardiology, Nutrition, Maternal Health, Preventive Medicine (non-diagnostic, Zero-PHI)",
    }


def run_probe(
    config_path: pathlib.Path = DEFAULT_CONFIG_PATH,
    locale: str | None = None,
    mock: bool = False,
) -> dict[str, Any]:
    """Load ORBIT's healthvietnam config entry and run a read-only MCP probe."""
    if locale is not None and not LOCALE_PATTERN.fullmatch(locale):
        raise ValueError("locale must be one of vi, en, zh, lo, km, my, th, id")

    entry = load_orbit_server_entry(config_path)
    if mock:
        return build_mock_report(entry, locale=locale)

    client = HealthVietnamMCPClient(url=entry.url, timeout=entry.tool_timeout)
    init_info = client.initialize()
    tools = client.list_tools()
    tool_names = [str(tool.get("name", "")) for tool in tools if isinstance(tool, dict)]
    available_ro = sorted(name for name in tool_names if name in READ_ONLY_TOOLS)

    topics_preview = ""
    if "list_health_topics" in available_ro:
        args = {"locale": locale} if locale else {}
        topics_preview = extract_tool_text(client.call_read_only_tool("list_health_topics", args))[:400]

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
        "locale": locale or "default",
        "topics_preview": topics_preview,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only Health Vietnam MCP probe for ORBIT.")
    parser.add_argument("--config", type=pathlib.Path, default=DEFAULT_CONFIG_PATH, help="Path to mcp_clients.yaml")
    parser.add_argument("--locale", type=str, default=None, help="Optional locale code (vi, en, zh, lo, km, my, th, id)")
    parser.add_argument("--mock", action="store_true", help="Run offline without network calls")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = run_probe(config_path=args.config, locale=args.locale, mock=args.mock)
    except (MCPToolError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"[{report['mode']}] {report['server']['name']} ({report['server']['url']}) — "
            f"{report['tool_count']} tools, read-only={report['read_only_tools_available']}"
        )
        if report["topics_preview"]:
            print(f"Topics: {report['topics_preview'][:220]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
