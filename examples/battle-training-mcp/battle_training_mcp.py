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
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

DEFAULT_ENDPOINT = "https://api.battle.training/mcp"
PROTOCOL_VERSION = "2025-03-26"
CLIENT_NAME = "orbit-battle-training-example"
CLIENT_VERSION = "1.0.0"

READ_ONLY_TOOLS = frozenset(
    {"list_ladders", "get_ladder", "get_cup", "list_matches", "get_bot", "get_live", "get_match"}
)
BASELINE_BOT = "house-starter"
MAX_RESPONSE_BYTES = 1_048_576
MAX_ERROR_BYTES = 4_096
MAX_DETAIL_MATCHES = 10
MAX_STANDINGS_TOP = 50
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


def _strip_inline_comment(raw: str) -> str:
    in_quote: str | None = None
    escaped = False
    for idx, ch in enumerate(raw):
        if escaped:
            escaped = False
            continue
        if in_quote == '"' and ch == "\\":
            escaped = True
            continue
        if ch in ('"', "'"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
        elif ch == "#" and in_quote is None and (idx == 0 or raw[idx - 1].isspace()):
            return raw[:idx].strip()
    return raw.strip()


def _parse_scalar(raw: str) -> Any:
    value = _strip_inline_comment(raw)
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

    raw_timeout = block.get("tool_timeout", 30)
    if isinstance(raw_timeout, bool):
        raise TypeError(f"Invalid tool_timeout for {server_name!r}: {raw_timeout!r}")
    tool_timeout = int(raw_timeout)
    if tool_timeout <= 0:
        raise ValueError(f"tool_timeout for {server_name!r} must be positive, got {tool_timeout}")
    raw_iters = block.get("max_tool_iterations", 6)
    if isinstance(raw_iters, bool):
        raise TypeError(f"Invalid max_tool_iterations for {server_name!r}: {raw_iters!r}")
    max_iters = int(raw_iters)
    if max_iters <= 0:
        raise ValueError(f"max_tool_iterations for {server_name!r} must be positive, got {max_iters}")

    return OrbitMCPServerEntry(
        name=str(block["name"]),
        transport=str(block.get("transport", "http")),
        url=str(block.get("url", DEFAULT_ENDPOINT)),
        enabled=bool(block.get("enabled", False)),
        allow_opportunistic=bool(block.get("allow_opportunistic", False)),
        tool_timeout=tool_timeout,
        max_tool_iterations=max_iters,
    )


def _is_jsonrpc_int_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _ids_match(actual: Any, expected: int) -> bool:
    return _is_jsonrpc_int_id(actual) and actual == expected


def _iter_sse_events(body: str) -> list[str]:
    """Join consecutive ``data:`` lines into complete SSE event payloads."""
    events: list[str] = []
    data_lines: list[str] = []
    for line in body.splitlines():
        if line == "":
            if data_lines:
                events.append("\n".join(data_lines))
                data_lines.clear()
            continue
        if line.startswith("data:"):
            value = line[5:].removeprefix(" ")
            data_lines.append(value)
    if data_lines:
        events.append("\n".join(data_lines))
    return events


def parse_streamable_http_body(
    body: str,
    content_type: str = "",
    expected_id: int | None = None,
) -> dict[str, Any]:
    """Decode either a plain JSON-RPC payload or an SSE ``data:`` event stream.

    Reassembles multi-line SSE ``data:`` events per the EventSource spec and,
    when ``expected_id`` is provided, matches the JSON-RPC ``id`` strictly
    (excluding Python booleans from integer equality) so trailing notifications
    or mismatched frames cannot masquerade as the requested reply.
    """
    trimmed = body.strip()
    if not trimmed:
        return {}

    if expected_id is not None and not _is_jsonrpc_int_id(expected_id):
        raise ValueError(f"expected_id must be an int (not bool), got {expected_id!r}")

    if "text/event-stream" in content_type.lower() or trimmed.startswith(("event:", "data:")):
        matched: dict[str, Any] | None = None
        last_response: dict[str, Any] | None = None
        last_payload: dict[str, Any] | None = None
        for event in _iter_sse_events(trimmed):
            chunk = event.strip()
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
                    if expected_id is not None and _ids_match(parsed.get("id"), expected_id):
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
    if expected_id is not None and "id" in parsed and not _ids_match(parsed.get("id"), expected_id):
        raise MCPTransportError(f"JSON-RPC response id mismatch: expected {expected_id!r}, got {parsed.get('id')!r}")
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


def _validate_mcp_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"MCP URL must use http or https scheme, got {parsed.scheme!r}")
    if not parsed.hostname:
        raise ValueError("MCP URL must include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("MCP URL must not embed credentials")
    return url


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so POST requests never leak credentials or downgrade scheme."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise MCPTransportError(f"Refusing HTTP {code} redirect from {req.full_url}")


class StreamableHTTPMCPClient:
    """Minimal stdlib Streamable HTTP MCP client with strict read-only tool enforcement."""

    def __init__(
        self,
        url: str = DEFAULT_ENDPOINT,
        timeout: int = 30,
        api_key: str | None = None,
        allowed_tools: frozenset[str] = READ_ONLY_TOOLS,
    ) -> None:
        self.url = _validate_mcp_url(url)
        if isinstance(timeout, bool) or timeout <= 0:
            raise ValueError(f"timeout must be a positive number, got {timeout!r}")
        self.timeout = timeout
        self.api_key = api_key
        self.allowed_tools = allowed_tools
        self.session_id: str | None = None
        self._req_id = 0
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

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
        expected_id = raw_id if _is_jsonrpc_int_id(raw_id) else None
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
                if sid:
                    self.session_id = sid
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise MCPTransportError(f"Response from {self.url} exceeded {MAX_RESPONSE_BYTES} bytes")
                body = raw.decode("utf-8", errors="replace")
                ctype = resp.headers.get("Content-Type", "")
                return parse_streamable_http_body(body, ctype, expected_id=expected_id)
        except urllib.error.HTTPError as exc:
            err_body = exc.read(MAX_ERROR_BYTES).decode("utf-8", errors="replace")[:300]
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


def _listed_matches(text: str, limit: int) -> list[dict[str, Any]]:
    """Read the list_matches envelope before truncating the raw tool preview."""
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("matches"), list):
        return []

    return [row for row in payload["matches"][:limit] if isinstance(row, dict) and _safe_text(row.get("id"))]


def summarize_matches(text: str, limit: int) -> list[dict[str, str]]:
    return _match_summaries(_listed_matches(text, limit))


def _match_summaries(matches: list[dict[str, Any]]) -> list[dict[str, str]]:
    def field(data: Any, key: str) -> str:
        value = data.get(key) if isinstance(data, dict) else None
        return value if isinstance(value, str) else ""

    rows = []
    for match in matches:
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


def _safe_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _safe_text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _safe_pair(value: Any) -> list[int] | None:
    if isinstance(value, list) and len(value) == 2 and all(_safe_int(item) is not None for item in value):
        return [int(value[0]), int(value[1])]
    return None


def parse_match_detail(text: str) -> dict[str, Any] | None:
    """Parse one ``get_match`` tool result into bounded, validated telemetry fields.

    Server-provided prose and unknown keys are deliberately dropped so a match
    detail can be rendered or aggregated without trusting arbitrary remote text.
    """
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    match_id = _safe_text(payload.get("id"))
    if not match_id:
        return None

    def side_info(raw: Any) -> dict[str, Any]:
        data = raw if isinstance(raw, dict) else {}
        return {
            "bot": _safe_text(data.get("bot")),
            "version": _safe_text(data.get("version")),
            "rating_before": _safe_int(data.get("rating_before")),
            "rating_after": _safe_int(data.get("rating_after")),
        }

    games: list[dict[str, Any]] = []
    raw_games = payload.get("games")
    if isinstance(raw_games, list):
        for game in raw_games[:50]:
            if not isinstance(game, dict):
                continue
            games.append(
                {
                    "g": _safe_int(game.get("g")),
                    "winner": _safe_int(game.get("winner")),
                    "reason": _safe_text(game.get("reason")),
                    "ticks": _safe_int(game.get("ticks")),
                    "score": _safe_pair(game.get("score")),
                }
            )

    stats: list[dict[str, Any] | None] = []
    raw_stats = payload.get("stats")
    if isinstance(raw_stats, list):
        for side_stats in raw_stats[:2]:
            if not isinstance(side_stats, dict):
                stats.append(None)
                continue
            sandbox = side_stats.get("sandbox") if isinstance(side_stats.get("sandbox"), dict) else {}
            kills = side_stats.get("kills") if isinstance(side_stats.get("kills"), list) else []
            stats.append(
                {
                    "fires": _safe_int(side_stats.get("fires")),
                    "hits": _safe_int(side_stats.get("hits")),
                    "damage_dealt": _safe_int(side_stats.get("damageDealt")),
                    "damage_taken": _safe_int(side_stats.get("damageTaken")),
                    "units_lost": _safe_int(side_stats.get("unitsLost")),
                    "refused": _safe_int(side_stats.get("refused")),
                    "blocked": _safe_int(side_stats.get("blocked")),
                    "kills": len(kills),
                    "timeouts": _safe_int(sandbox.get("timeouts")),
                    "exceptions": _safe_int(sandbox.get("exceptions")),
                }
            )

    return {
        "id": match_id,
        "status": _safe_text(payload.get("status")),
        "reason": _safe_text(payload.get("reason")),
        "winner": _safe_int(payload.get("winner")),
        "score": _safe_pair(payload.get("score")),
        "a": side_info(payload.get("a")),
        "b": side_info(payload.get("b")),
        "games": games,
        "stats": stats,
        "replay_url": _safe_text(payload.get("replay_url")),
        "watch_url": _safe_text(payload.get("watch_url")),
    }


def summarize_bot_details(details: list[dict[str, Any]], bot: str | None) -> dict[str, Any] | None:
    """Aggregate completed match details from one bot's point of view."""
    if not bot:
        return None
    totals: dict[str, int] = {
        "matches": 0,
        "sets_won": 0,
        "sets_lost": 0,
        "sets_drawn": 0,
        "games_won": 0,
        "games_lost": 0,
        "games_drawn": 0,
        "fires": 0,
        "hits": 0,
        "damage_dealt": 0,
        "damage_taken": 0,
        "units_lost": 0,
        "units_killed": 0,
        "refused": 0,
        "blocked": 0,
        "timeouts": 0,
        "exceptions": 0,
    }
    for detail in details:
        a_bot = (detail.get("a") or {}).get("bot")
        b_bot = (detail.get("b") or {}).get("bot")
        side = 0 if a_bot == bot else 1 if b_bot == bot else None
        if side is None:
            continue
        totals["matches"] += 1
        winner = detail.get("winner")
        if winner == side:
            totals["sets_won"] += 1
        elif winner in (0, 1):
            totals["sets_lost"] += 1
        else:
            totals["sets_drawn"] += 1
        for game in detail.get("games") or []:
            game_winner = game.get("winner")
            if game_winner == side:
                totals["games_won"] += 1
            elif game_winner in (0, 1):
                totals["games_lost"] += 1
            else:
                totals["games_drawn"] += 1
        raw_stats = detail.get("stats") or []
        stats = raw_stats[side] if len(raw_stats) > side and isinstance(raw_stats[side], dict) else {}
        for key in ("fires", "hits", "refused", "blocked", "timeouts", "exceptions"):
            totals[key] += _safe_int(stats.get(key)) or 0
        totals["damage_dealt"] += _safe_int(stats.get("damage_dealt")) or 0
        totals["damage_taken"] += _safe_int(stats.get("damage_taken")) or 0
        totals["units_lost"] += _safe_int(stats.get("units_lost")) or 0
        totals["units_killed"] += _safe_int(stats.get("kills")) or 0
    accuracy = round(totals["hits"] / totals["fires"], 3) if totals["fires"] else None
    return {
        "bot": bot,
        **totals,
        "accuracy": accuracy,
    }


def summarize_versions(matches: list[dict[str, Any]], bot: str) -> list[dict[str, Any]]:
    """Count completed sets by the selected bot's version in list_matches order."""
    groups: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for match in matches:
        match_id = _safe_text(match.get("id"))
        if not match_id or match_id in seen or match.get("status") != "done" or "winner" not in match:
            continue
        # Only an explicit null denotes a draw. In particular, false is not side 0.
        winner = match["winner"]
        if winner is not None and _safe_int(winner) not in (0, 1):
            continue
        sides = [
            (index, side)
            for index, side in enumerate((match.get("a"), match.get("b")))
            if isinstance(side, dict) and side.get("bot") == bot
        ]
        if len(sides) != 1:
            continue
        index, side = sides[0]
        version = _safe_text(side.get("version")).strip()
        if not version:
            continue
        seen.add(match_id)
        totals = groups.setdefault(
            version, {"bot": bot, "version": version, "matches": 0, "sets_won": 0, "sets_drawn": 0, "sets_lost": 0}
        )
        totals["matches"] += 1
        outcome = "sets_drawn" if winner is None else "sets_won" if winner == index else "sets_lost"
        totals[outcome] += 1
    return list(groups.values())


def summarize_version_details(details: list[dict[str, Any]], bot: str | None) -> list[dict[str, Any]]:
    """Aggregate completed match details per version of one bot, without mixing versions."""
    if not bot:
        return []
    groups: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()
    for detail in details:
        match_id = _safe_text(detail.get("id"))
        if not match_id or match_id in seen:
            continue
        sides = [
            side
            for side in (detail.get("a"), detail.get("b"))
            if isinstance(side, dict) and _safe_text(side.get("bot")) == bot
        ]
        if len(sides) != 1:
            continue
        version = _safe_text(sides[0].get("version")).strip()
        if not version:
            continue
        seen.add(match_id)
        groups.setdefault(version, []).append(detail)
    summaries: list[dict[str, Any]] = []
    for version, items in groups.items():
        summary = summarize_bot_details(items, bot)
        if summary is not None:
            summaries.append({**summary, "version": version})
    return summaries


def parse_ladders_summary(text: str) -> list[dict[str, Any]]:
    """Extract compact ladder metadata from a list_ladders JSON payload."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("ladders"), list):
        return []
    rows: list[dict[str, Any]] = []
    for item in data["ladders"]:
        if not isinstance(item, dict):
            continue
        slug = _safe_text(item.get("slug")).strip()
        if not slug:
            continue
        rows.append(
            {
                "slug": slug,
                "name": _safe_text(item.get("name")),
                "kind": _safe_text(item.get("kind")),
                "status": _safe_text(item.get("status")),
                "theater": _safe_text(item.get("theater")),
                "rules_version": _safe_text(item.get("rules_version")),
                "enrolled": _safe_int(item.get("enrolled")),
            }
        )
    return rows


def _normalize_standing_entry(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    bot_name = _safe_text(row.get("bot")).strip()
    if not bot_name:
        return None
    entry: dict[str, Any] = {
        "rank": _safe_int(row.get("rank")),
        "bot": bot_name,
        "version": _safe_text(row.get("version")),
        "agent": _safe_text(row.get("agent")),
        "model": _safe_text(row.get("model")),
        "house": row.get("house") is True,
        "score": _safe_int(row.get("score")),
        "rating": _safe_int(row.get("rating")),
        "rd": _safe_int(row.get("rd")),
        "games": _safe_int(row.get("games")),
        "wins": _safe_int(row.get("wins")),
        "losses": _safe_int(row.get("losses")),
        "draws": _safe_int(row.get("draws")),
    }
    if "rank_delta" in row:
        entry["rank_delta"] = _safe_int(row.get("rank_delta"))
    if isinstance(row.get("qualified"), bool):
        entry["qualified"] = row["qualified"]
    return entry


def summarize_standings(
    text: str,
    top: int = 5,
    bot: str | None = None,
    slug: str | None = None,
) -> dict[str, Any] | None:
    """Parse get_ladder (entries) or get_cup (standings) into bounded standings telemetry."""
    if not (1 <= top <= MAX_STANDINGS_TOP):
        raise ValueError(f"top must be between 1 and {MAX_STANDINGS_TOP}")
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None

    is_cup = isinstance(data.get("standings"), list)
    raw_rows = data.get("standings") if is_cup else data.get("entries")
    if not isinstance(raw_rows, list):
        return None

    entries = [row for row in (_normalize_standing_entry(item) for item in raw_rows) if row is not None]
    target_bot = bot.strip() if isinstance(bot, str) and bot.strip() else None

    bot_entry = next((e for e in entries if e["bot"] == target_bot), None) if target_bot else None
    baseline_entry = next((e for e in entries if e["bot"] == BASELINE_BOT), None)

    delta_vs_baseline: int | None = None
    if (
        bot_entry is not None
        and baseline_entry is not None
        and bot_entry["rating"] is not None
        and baseline_entry["rating"] is not None
    ):
        delta_vs_baseline = bot_entry["rating"] - baseline_entry["rating"]

    summary: dict[str, Any] = {
        "source": "cup" if is_cup else "ladder",
        "slug": _safe_text(data.get("slug")) or (slug.strip() if slug else "public"),
        "name": _safe_text(data.get("name")) or ("Public ladder" if not is_cup else ""),
        "theater": _safe_text(data.get("theater")) or ("armor" if not is_cup else ""),
        "status": _safe_text(data.get("status")),
        "rules_version": _safe_text(data.get("rules_version")),
        "enrolled": _safe_int(data.get("enrolled")),
        "total_entries": len(entries),
        "top": entries[:top],
        "bot_entry": bot_entry,
        "baseline_entry": baseline_entry,
        "delta_vs_baseline": delta_vs_baseline,
    }
    return summary


def build_mock_standings(top: int, bot: str | None = None, cup: str | None = None) -> dict[str, Any]:
    """Build deterministic mock standings matching get_ladder / get_cup shapes."""
    focal = bot.strip() if isinstance(bot, str) and bot.strip() else "demo-bot"
    is_cup = bool(cup)
    rows = [
        {
            "rank": 1,
            "bot": focal,
            "version": "v2",
            "agent": "orbit-demo",
            "model": "demo-model",
            "house": False,
            "score": 1540,
            "rating": 1590,
            "rd": 40,
            "games": 40,
            "wins": 26,
            "losses": 9,
            "draws": 5,
        },
        {
            "rank": 2,
            "bot": "hunter",
            "version": "v1",
            "agent": "",
            "model": "",
            "house": True,
            "score": 1410,
            "rating": 1460,
            "rd": 35,
            "games": 60,
            "wins": 30,
            "losses": 22,
            "draws": 8,
        },
        {
            "rank": 3,
            "bot": BASELINE_BOT,
            "version": "v1",
            "agent": "",
            "model": "",
            "house": True,
            "score": 1200,
            "rating": 1250,
            "rd": 30,
            "games": 80,
            "wins": 24,
            "losses": 44,
            "draws": 12,
        },
    ]
    if is_cup:
        payload: dict[str, Any] = {
            "slug": cup,
            "name": f"Mock {cup}",
            "theater": cup if cup in {"air", "space", "sub"} else "armor",
            "status": "open",
            "rules_version": "mock-s1.0.0",
            "enrolled": len(rows),
            "standings": [{**row, "qualified": True} for row in rows],
        }
    else:
        payload = {"entries": [{**row, "rank_delta": 0} for row in rows]}
    parsed = summarize_standings(json.dumps(payload), top=top, bot=bot, slug=cup)
    assert parsed is not None
    return parsed


def build_mock_details(bot: str | None, limit: int) -> list[dict[str, Any]]:
    focal = bot or "house-starter"
    details: list[dict[str, Any]] = []
    for index in range(min(limit, 3)):
        opponent = ("hunter", "brawler", "holder")[index]
        winner_side = 1 if index == 1 else 0
        score = [2, 0] if winner_side == 0 else [0, 2]
        details.append(
            {
                "id": f"m_demo_{index + 1:02d}",
                "status": "done",
                "reason": "set 2-0" if winner_side == 0 else "set 0-2",
                "winner": winner_side,
                "score": score,
                "a": {"bot": focal, "version": "v1", "rating_before": 1200, "rating_after": 1220},
                "b": {"bot": opponent, "version": "v1", "rating_before": 1180, "rating_after": 1160},
                "games": [
                    {
                        "g": 1,
                        "winner": winner_side,
                        "reason": "eliminated",
                        "ticks": 1200,
                        "score": score if winner_side == 0 else list(reversed(score)),
                    },
                    {
                        "g": 2,
                        "winner": winner_side,
                        "reason": "hill_locked",
                        "ticks": 2400,
                        "score": [320, 80] if winner_side == 0 else [80, 320],
                    },
                ],
                "stats": [
                    {
                        "fires": 20,
                        "hits": 15 if winner_side == 0 else 8,
                        "damage_dealt": 600 if winner_side == 0 else 200,
                        "damage_taken": 200 if winner_side == 0 else 600,
                        "units_lost": 1 if winner_side == 0 else 3,
                        "refused": 0,
                        "blocked": 10,
                        "kills": 3 if winner_side == 0 else 1,
                        "timeouts": 0,
                        "exceptions": 0,
                    },
                    {
                        "fires": 18,
                        "hits": 8 if winner_side == 0 else 15,
                        "damage_dealt": 200 if winner_side == 0 else 600,
                        "damage_taken": 600 if winner_side == 0 else 200,
                        "units_lost": 3 if winner_side == 0 else 1,
                        "refused": 0,
                        "blocked": 14,
                        "kills": 1 if winner_side == 0 else 3,
                        "timeouts": 0,
                        "exceptions": 0,
                    },
                ],
                "replay_url": f"https://api.battle.training/api/replays/m_demo_{index + 1:02d}.jsonl",
                "watch_url": f"https://battle.training/watch?match=m_demo_{index + 1:02d}",
            }
        )
    return details


def build_mock_report(
    entry: OrbitMCPServerEntry,
    bot: str | None,
    limit: int,
    details: bool = False,
    by_version: bool = False,
    standings: bool = False,
    cup: str | None = None,
    top: int = 5,
) -> dict[str, Any]:
    """Return a deterministic offline payload for CI and local smoke tests."""
    sample_matches = [
        {"match_id": "m_demo_01", "winner": bot or "house-starter", "map": "nature"},
        {"match_id": "m_demo_02", "winner": "brawler", "map": "city"},
        {"match_id": "m_demo_03", "winner": bot or "house-starter", "map": "bridge"},
    ][:limit]
    report: dict[str, Any] = {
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
    mock_details = build_mock_details(bot, limit) if details or by_version else []
    if by_version and bot:
        report["version_summaries"] = summarize_versions(mock_details, bot)
    if details and by_version and bot:
        report["version_details_summary"] = summarize_version_details(mock_details, bot)
    if details:
        report["match_details"] = mock_details
        report["bot_summary"] = summarize_bot_details(mock_details, bot or "house-starter")
        report["details_truncated"] = False
    if standings or cup:
        report["standings_summary"] = build_mock_standings(top=top, bot=bot, cup=cup)
    return report


def run_probe(
    config_path: pathlib.Path = DEFAULT_CONFIG_PATH,
    bot: str | None = None,
    limit: int = 3,
    mock: bool = False,
    include_live: bool = False,
    api_key: str | None = None,
    details: bool = False,
    by_version: bool = False,
    standings: bool = False,
    cup: str | None = None,
    top: int = 5,
) -> dict[str, Any]:
    """Load ORBIT's battle-training config entry and run a read-only MCP telemetry probe."""
    if not (1 <= limit <= 50):
        raise ValueError("limit must be between 1 and 50")

    if not (1 <= top <= MAX_STANDINGS_TOP):
        raise ValueError(f"top must be between 1 and {MAX_STANDINGS_TOP}")

    cup_slug = cup.strip() if isinstance(cup, str) else None
    if cup is not None and not cup_slug:
        raise ValueError("--cup requires a non-empty ladder or cup slug")

    if by_version and (not bot or not bot.strip()):
        raise ValueError("--by-version requires --bot")

    entry = load_orbit_server_entry(config_path)
    if mock:
        return build_mock_report(
            entry,
            bot=bot,
            limit=limit,
            details=details,
            by_version=by_version,
            standings=standings,
            cup=cup_slug,
            top=top,
        )

    client = StreamableHTTPMCPClient(
        url=entry.url,
        timeout=entry.tool_timeout,
        api_key=api_key,
    )
    init_info = client.initialize()
    tools = client.list_tools()
    tool_names = [str(tool.get("name", "")) for tool in tools if isinstance(tool, dict)]
    available_ro = sorted(name for name in tool_names if name in READ_ONLY_TOOLS)

    ladders_text = ""
    if "list_ladders" in available_ro:
        ladders_text = extract_tool_text(client.call_read_only_tool("list_ladders", {}))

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

    matches = _listed_matches(matches_text, limit)
    summaries = _match_summaries(matches)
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
        "ladders_preview": ladders_text[:400],
        "matches_preview": matches_text[:400],
        "match_summaries": summaries,
        "bot_preview": bot_preview,
        "live_preview": live_preview,
    }
    if by_version and bot:
        report["version_summaries"] = summarize_versions(matches, bot)
    if standings or cup_slug:
        if cup_slug and "get_cup" in available_ro:
            raw_standings = extract_tool_text(client.call_read_only_tool("get_cup", {"slug": cup_slug}))
            parsed_standings = summarize_standings(raw_standings, top=top, bot=bot, slug=cup_slug)
        elif not cup_slug and "get_ladder" in available_ro:
            raw_standings = extract_tool_text(client.call_read_only_tool("get_ladder", {}))
            parsed_standings = summarize_standings(raw_standings, top=top, bot=bot)
        else:
            parsed_standings = None
        if parsed_standings is not None:
            ladders = parse_ladders_summary(ladders_text)
            if ladders and not parsed_standings["rules_version"]:
                match_ladder = next((row for row in ladders if row["slug"] == parsed_standings["slug"]), None)
                if match_ladder:
                    parsed_standings["rules_version"] = match_ladder["rules_version"]
                    parsed_standings["status"] = parsed_standings["status"] or match_ladder["status"]
                    parsed_standings["enrolled"] = parsed_standings["enrolled"] or match_ladder["enrolled"]
        report["standings_summary"] = parsed_standings
    if details:
        completed = [row for row in summaries if row.get("status") == "done" and row.get("id")]
        considered = completed[:MAX_DETAIL_MATCHES]
        match_details: list[dict[str, Any]] = []
        if "get_match" in available_ro:
            for row in considered:
                detail_text = extract_tool_text(client.call_read_only_tool("get_match", {"id": row["id"]}))
                parsed = parse_match_detail(detail_text)
                if parsed is not None:
                    match_details.append(parsed)
        report["match_details"] = match_details
        report["bot_summary"] = summarize_bot_details(match_details, bot)
        report["details_truncated"] = len(completed) > len(considered)
        if by_version and bot:
            report["version_details_summary"] = summarize_version_details(match_details, bot)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only battle.training MCP probe for ORBIT.")
    parser.add_argument("--config", type=pathlib.Path, default=DEFAULT_CONFIG_PATH, help="Path to mcp_clients.yaml")
    parser.add_argument("--bot", type=str, default=None, help="Optional bot handle filter for list_matches")
    parser.add_argument("--limit", type=int, default=3, help="Number of recent matches to request (1-50)")
    parser.add_argument("--live", action="store_true", dest="include_live", help="Also query get_live arena activity")
    parser.add_argument(
        "--details",
        action="store_true",
        help=f"Fetch get_match details for up to {MAX_DETAIL_MATCHES} completed sets and summarize them",
    )
    parser.add_argument(
        "--by-version",
        action="store_true",
        help="Group completed sets in list_matches by the selected bot's version (requires --bot)",
    )
    parser.add_argument(
        "--standings",
        action="store_true",
        help="Query get_ladder (or get_cup with --cup) and summarize top entries and baseline delta",
    )
    parser.add_argument(
        "--cup",
        type=str,
        default=None,
        help="Query get_cup for a specific ladder/cup slug (e.g. air, space, silent-service)",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=5,
        help=f"Number of top entries to include in standings output (1-{MAX_STANDINGS_TOP})",
    )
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
            details=args.details,
            by_version=args.by_version,
            standings=args.standings,
            cup=args.cup,
            top=args.top,
        )
    except (
        MCPToolError,
        MCPTransportError,
        ReadOnlyPolicyError,
        TypeError,
        ValueError,
        KeyError,
        FileNotFoundError,
    ) as exc:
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
        if "standings_summary" in report:
            standings_info = report["standings_summary"]
            if not standings_info:
                print("Standings: unavailable")
            else:
                print(
                    f"Standings ({standings_info['slug']}, {standings_info['theater'] or 'unknown'}): "
                    f"{standings_info['total_entries']} entries"
                )
                for row in standings_info["top"]:
                    print("Standing:", json.dumps(row))
                if standings_info["bot_entry"] is not None:
                    print("Bot standing:", json.dumps(standings_info["bot_entry"]))
                if standings_info["delta_vs_baseline"] is not None:
                    print(f"Delta vs {BASELINE_BOT}: {standings_info['delta_vs_baseline']:+d} rating")
        if "version_summaries" in report:
            if not report["version_summaries"]:
                print("Version summary: no completed sets with version data")
            for summary in report["version_summaries"]:
                print("Version summary:", json.dumps(summary))
        if "version_details_summary" in report:
            if not report["version_details_summary"]:
                print("Version details summary: no completed details with version data")
            for summary in report["version_details_summary"]:
                print("Version details summary:", json.dumps(summary))
        if report.get("match_details"):
            for detail in report["match_details"]:
                print(
                    "Detail:",
                    json.dumps(
                        {
                            "id": detail["id"],
                            "winner": detail["winner"],
                            "score": detail["score"],
                            "games": len(detail["games"]),
                        }
                    ),
                )
        if report.get("details_truncated"):
            print(f"Details truncated to the {MAX_DETAIL_MATCHES} most recent completed sets")
        if report.get("bot_summary"):
            print("Bot summary:", json.dumps(report["bot_summary"]))
        if report.get("bot_preview"):
            print(f"Bot: {report['bot_preview'][:220]}")
        if report.get("live_preview"):
            print(f"Live: {report['live_preview'][:220]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
