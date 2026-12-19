"""
MCP client server management: listing, CRUD, validation, and hot reload.

Servers live in config/mcp_clients.yaml, a heavily commented file whose
commented-out entries are the catalogue of servers an admin can turn on.
Writes therefore patch individual scalar lines in place (via the shared
_yaml_config helpers, whose _find_adapter_block matches any "- name:" block)
rather than round-tripping through yaml.dump, which would erase every comment.
"""

import asyncio
import ipaddress
import logging
import math
import json
import os
import re
import socket
import yaml
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit
from fastapi import APIRouter, Request, HTTPException, Body

from config.config_manager import reload_adapters_config

from auth.rbac import has_permission
from routes.admin._shared import (
    config_auth,
)
from routes.admin._yaml_config import (
    _find_adapter_block, _write_adapter_config,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _get_mcp_config_path(request: Request) -> Path:
    """Resolve config/mcp_clients.yaml from app state."""
    config_path = Path(getattr(request.app.state, 'config_path', 'config/config.yaml'))
    return config_path.parent / "mcp_clients.yaml"


def _mcp_overridable() -> dict[str, Any]:
    """The settings a server may override, read from the runtime's own table so
    the panel can never drift from what MCPClientManager actually honors."""
    from services.mcp_client_service import MCPClientManager
    return MCPClientManager._OVERRIDABLE


# Accepted range per numeric setting. Served to the admin panel so the inputs
# and this validation cannot disagree, and enforced here because the panel is
# not the only thing that can call these endpoints.
_MCP_SETTING_BOUNDS: dict[str, tuple] = {
    "tool_timeout": (1, 600),
    "discovery_timeout": (1, 120),
    "discovery_retry_interval": (0, 3600),
    "max_tool_iterations": (1, 50),
    "tool_result_max_chars": (100, 200000),
    "pool_size": (0, 20),
    "pool_idle_timeout": (0, 3600),
    "max_total_tokens": (0, 2_147_483_647),
    "max_duration_seconds": (0, 86400),
}

# Allowed values per enumerated (string) setting, served to the panel as
# `type: "choice"` so its select and this validation cannot disagree.
_MCP_SETTING_CHOICES: dict[str, tuple] = {
    "protocol": ("auto", "legacy"),
}

_MCP_GLOBAL_BUDGETS = {
    "max_total_tokens": "integer",
    "max_duration_seconds": "number",
}


def _validate_mcp_settings(settings: Any, overridable: dict[str, Any], *, allow_global: bool = False) -> None:
    """Reject unknown keys, wrong types, and out-of-range values.

    A null value is allowed: it deletes a per-server override so the server
    inherits the mcp_clients-level default again.
    """
    if not settings:
        return
    if not isinstance(settings, dict):
        raise HTTPException(status_code=422, detail="'settings' must be an object")

    allowed = set(overridable) | (set(_MCP_GLOBAL_BUDGETS) if allow_global else set())
    unknown = sorted(set(settings) - allowed)
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown MCP setting(s): {', '.join(unknown)}")

    for key, value in settings.items():
        if value is None:
            continue
        if allow_global and key in _MCP_GLOBAL_BUDGETS:
            valid_type = isinstance(value, int) if key == "max_total_tokens" else isinstance(value, (int, float))
            if (
                isinstance(value, bool) or not valid_type
                or (isinstance(value, float) and not math.isfinite(value))
                or value < 0
            ):
                kind = "whole number" if key == "max_total_tokens" else "finite number"
                raise HTTPException(status_code=422, detail=f"'{key}' must be a non-negative {kind} or null")
            low, high = _MCP_SETTING_BOUNDS[key]
            if not low <= value <= high:
                raise HTTPException(status_code=422, detail=f"'{key}' must be between {low} and {high}")
            continue
        if key in _MCP_SETTING_CHOICES:
            if value not in _MCP_SETTING_CHOICES[key]:
                options = ", ".join(_MCP_SETTING_CHOICES[key])
                raise HTTPException(status_code=422, detail=f"'{key}' must be one of: {options}")
            continue
        _coerce, fallback = overridable[key]
        if isinstance(fallback, bool):
            if not isinstance(value, bool):
                raise HTTPException(status_code=422, detail=f"'{key}' must be true or false")
            continue
        # bool is a subclass of int, so screen it out before the int check.
        if isinstance(value, bool) or not isinstance(value, int):
            raise HTTPException(status_code=422, detail=f"'{key}' must be a whole number")
        low, high = _MCP_SETTING_BOUNDS.get(key, (0, 2_147_483_647))
        if not (low <= value <= high):
            raise HTTPException(
                status_code=422,
                detail=f"'{key}' must be between {low} and {high} (got {value})",
            )


# Transport-identity fields editable from the panel. url is scalar
# lines patched by _patch_yaml_scalars; command is also scalar. args is a
# single-line list patched by _patch_yaml_list. env/headers are nested maps
# patched by _patch_yaml_map.
#
# headers is http-only: MCPClientManager._open_session only reads
# server_config["headers"] in its http branch (via _expand_headers) —
# the stdio branch builds a subprocess from command/args/env alone and never
# looks at headers. Editing it for a stdio server would silently persist a
# value the runtime never consumes.
_HTTP_CONNECTION_KEYS = {"url", "headers", "auth"}
_STDIO_CONNECTION_KEYS = {"command", "args", "env"}
_MCP_CONNECTION_URL_MAX_LENGTH = 2048
_MCP_CONNECTION_COMMAND_MAX_LENGTH = 512
_MCP_CONNECTION_ARG_MAX_LENGTH = 2048
_MCP_CONNECTION_ARGS_MAX_COUNT = 64
_MCP_CONNECTION_ENV_MAX_ENTRIES = 64
_MCP_CONNECTION_ENV_KEY_MAX_LENGTH = 256
_MCP_CONNECTION_ENV_VALUE_MAX_LENGTH = 8192
_MCP_CONNECTION_HEADER_MAX_ENTRIES = 32
_MCP_CONNECTION_HEADER_KEY_MAX_LENGTH = 256
_MCP_CONNECTION_HEADER_VALUE_MAX_LENGTH = 8192

# auth is http-only, like headers, and mutually exclusive with it — see
# MCPClientManager._build_oauth_provider, which raises if a server config
# has both. type is the only supported value today (matches
# _build_oauth_provider); scopes/client_id/client_secret/redirect_port map
# 1:1 onto config/mcp_clients.yaml's auth: block fields.
_MCP_AUTH_TYPES = {"oauth2"}
_MCP_AUTH_FIELDS = {"type", "scopes", "client_id", "client_secret", "redirect_port"}
_MCP_AUTH_SCOPE_MAX_COUNT = 32
_MCP_AUTH_SCOPE_MAX_LENGTH = 512
_MCP_AUTH_CLIENT_FIELD_MAX_LENGTH = 512
_MCP_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MCP_SERVER_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
# Map keys are written unquoted into mcp_clients.yaml (only values are
# json.dumps-quoted — see _patch_yaml_map), and the key is always the first
# non-whitespace character on the line. YAML treats a leading indicator
# character (#, !, *, `, |, ", ', :, etc.) or an embedded " #" as structural,
# not literal — e.g. a key of "X #evil" silently truncates the line into a
# comment, turning `headers:` into a bare scalar on reparse instead of a map.
# Restricting to alphanumerics, hyphen, and underscore (e.g. X-Api-Key,
# Authorization, CMIT_MCP_TOKEN) sidesteps the entire class of issues rather
# than trying to enumerate which indicator characters are unsafe where.
_MCP_HEADER_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _validate_mcp_endpoint_url(url: str) -> None:
    """Require a bounded absolute HTTP(S) endpoint URL.

    MCP's remote transports only support HTTP and SSE over HTTP(S).  Rejecting
    control characters and fragments also prevents ambiguous request targets
    from being written through the admin panel.
    """
    if not url or not url.strip():
        raise HTTPException(status_code=422, detail="'url' must be a non-empty string")
    if len(url) > _MCP_CONNECTION_URL_MAX_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"'url' must be at most {_MCP_CONNECTION_URL_MAX_LENGTH} characters",
        )
    if url != url.strip() or any(ord(char) < 32 or char.isspace() for char in url):
        raise HTTPException(status_code=422, detail="'url' must not contain whitespace or control characters")
    try:
        parsed = urlsplit(url)
        # Accessing port validates it (for example, rejects :99999).
        _ = parsed.port
    except ValueError:
        raise HTTPException(status_code=422, detail="'url' must be a valid HTTP(S) URL")
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.fragment:
        raise HTTPException(status_code=422, detail="'url' must be an absolute HTTP(S) URL without a fragment")


_METADATA_NETWORK = ipaddress.ip_network("169.254.0.0/16")
_DEFAULT_SSRF_DENYLIST = [_METADATA_NETWORK]

# Serializes the read-validate-write critical section for config-mutating MCP
# server endpoints. Needed because SSRF validation now awaits a DNS lookup
# between reading mcp_clients.yaml's content and writing it back — without
# this lock, a second request could save during that await and have its
# change silently overwritten when the first request resumes and writes its
# now-stale snapshot.
_mcp_config_lock = asyncio.Lock()


def _parse_ip_literal(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse `hostname` as an IP literal, accepting the alternate numeric forms
    a libc resolver accepts even though `ipaddress.ip_address()` rejects them
    — e.g. "2852039166" (decimal) or "0xA9FEA9FE" (hex) both resolve to
    169.254.169.254 via socket.getaddrinfo/inet_aton, so a bare hostname
    equality check against the dotted-quad form is bypassable."""
    try:
        return ipaddress.ip_address(hostname)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(hostname))
    except (OSError, ValueError):
        return None


def _parse_ssrf_denylist(config: dict[str, Any] | None) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Read `security.ssrf_denylist` from the live config, always including the
    cloud-metadata range (the existing, pre-Phase-3 behavior) in addition to
    whatever the operator configures.

    RFC1918/loopback are deliberately NOT in the default — many deployments
    legitimately point MCP servers at private-network hosts — but an operator
    can opt into blocking them by listing the ranges explicitly. Configuring
    additional ranges is additive, never a replacement: the metadata range
    stays blocked even if it's left out of `ssrf_denylist`.
    """
    networks = list(_DEFAULT_SSRF_DENYLIST)
    for entry in (config or {}).get("security", {}).get("ssrf_denylist") or []:
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid security.ssrf_denylist entry: %r", entry)
    return networks


async def _reject_denylisted_host(url: str, denylist: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> None:
    """Block a configurable set of networks (the cloud-metadata range by
    default) for both the one-off reachability probe and saved MCP server
    config writes.

    The probe endpoint dials an admin-supplied URL immediately; a saved
    config is dialed later by the running server — either way, a URL
    pointed at 169.254.169.254 reaches the same cloud-metadata service, so
    both surfaces enforce the same policy. Handles both an IP literal (in
    any form a resolver would accept) and a hostname that resolves to a
    denylisted address (DNS rebinding).
    """
    hostname = urlsplit(url).hostname or ""
    if not hostname or not denylist:
        return

    literal = _parse_ip_literal(hostname)
    if literal is not None:
        addresses = [literal]
    else:
        try:
            loop = asyncio.get_running_loop()
            infos = await loop.run_in_executor(None, socket.getaddrinfo, hostname, None)
            addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
        except (OSError, ValueError):
            # Unresolvable host — let the connection attempt itself fail/report below.
            return

    for addr in addresses:
        # Check the address as resolved first — an IPv6-specific denylist
        # entry (e.g. "::ffff:0:0/96") must still match a mapped address —
        # then also check its unwrapped IPv4 form, since most denylist
        # entries (including the metadata-range default) are IPv4 networks
        # a mapped address would otherwise never match.
        candidates = [addr]
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            candidates.append(addr.ipv4_mapped)
        if any(candidate in network for candidate in candidates for network in denylist):
            raise HTTPException(status_code=422, detail="'url' may not target a denylisted network address")


def _require_admin_for_stdio(current_user: dict[str, Any], transport: Any, connection: Any) -> None:
    """stdio servers run `command` as a host subprocess, so defining or
    changing what they run (command/args/env) is code execution and needs
    the admin role, not just config.manage (GHSA-w4cx-pc8q-3cf3)."""
    if transport != "stdio" or not isinstance(connection, dict) or not set(connection) & _STDIO_CONNECTION_KEYS:
        return
    if not has_permission(current_user, "*"):
        raise HTTPException(
            status_code=403,
            detail="Admin access required to create or change the command of a stdio MCP server",
        )


# Characters that begin a variable reference in either expansion stage a saved
# MCP value goes through: config_manager._process_env_vars (${VAR},
# ${VAR:-default}, resolved from the secrets backend and os.environ) and
# os.path.expandvars in MCPClientManager._expand_headers ($VAR, ${VAR}, and
# %VAR% on Windows). The url is only expanded by the first stage, and "%" is
# ordinary percent-encoding there, so only "$" is refused in it.
_VAR_REFERENCE_CHARS = ("$", "%")
_URL_VAR_REFERENCE_CHARS = ("$",)


def _contains_var_reference(value: Any, chars: tuple[str, ...]) -> bool:
    if isinstance(value, str):
        return any(ch in value for ch in chars)
    if isinstance(value, dict):
        return any(_contains_var_reference(v, chars) for v in value.values())
    if isinstance(value, list):
        return any(_contains_var_reference(v, chars) for v in value)
    return False


def _require_admin_for_var_references(current_user: dict[str, Any], connection: Any) -> None:
    """Values in mcp_clients.yaml are expanded against the secrets backend and
    the server-process environment before they are sent to the MCP endpoint,
    so a non-admin who could write a reference would read any server secret
    by name. Only admins may write one (GHSA-xv37-8qqc-j674)."""
    if not isinstance(connection, dict):
        return
    found = _contains_var_reference(connection.get("url"), _URL_VAR_REFERENCE_CHARS) or any(
        _contains_var_reference(connection.get(key), _VAR_REFERENCE_CHARS) for key in ("headers", "auth")
    )
    if found and not has_permission(current_user, "*"):
        raise HTTPException(
            status_code=403,
            detail="Admin access required to use '$' or '%' in an MCP server's url, headers or auth",
        )


def _require_admin_to_retarget_credentials(
    current_user: dict[str, Any], entry: dict[str, Any], connection: Any
) -> None:
    """Changing the url of a server that has stored headers/auth would send
    those credentials to the new destination, so only an admin may do it; a
    non-admin must clear the credentials first (GHSA-xv37-8qqc-j674)."""
    if not isinstance(connection, dict) or "url" not in connection or connection["url"] == entry.get("url"):
        return
    if not (entry.get("headers") or entry.get("auth")):
        return
    if not has_permission(current_user, "*"):
        raise HTTPException(
            status_code=403,
            detail="Admin access required to change the url of an MCP server with stored headers or auth; "
                   "remove them first",
        )


def _validate_mcp_command(command: Any) -> None:
    if not isinstance(command, str) or not command.strip():
        raise HTTPException(status_code=422, detail="'command' must be a non-empty string")
    if len(command) > _MCP_CONNECTION_COMMAND_MAX_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"'command' must be at most {_MCP_CONNECTION_COMMAND_MAX_LENGTH} characters",
        )
    if command != command.strip() or any(ord(ch) < 32 for ch in command):
        raise HTTPException(status_code=422, detail="'command' must not contain control characters")


def _validate_mcp_args(args: Any) -> None:
    if args is None:
        return
    if not isinstance(args, list):
        raise HTTPException(status_code=422, detail="'args' must be a list of strings")
    if len(args) > _MCP_CONNECTION_ARGS_MAX_COUNT:
        raise HTTPException(
            status_code=422,
            detail=f"'args' must contain at most {_MCP_CONNECTION_ARGS_MAX_COUNT} entries",
        )
    for arg in args:
        if not isinstance(arg, str):
            raise HTTPException(status_code=422, detail="'args' entries must be strings")
        if len(arg) > _MCP_CONNECTION_ARG_MAX_LENGTH:
            raise HTTPException(
                status_code=422,
                detail=f"'args' entries must be at most {_MCP_CONNECTION_ARG_MAX_LENGTH} characters",
            )
        if any(ord(ch) < 32 for ch in arg):
            raise HTTPException(status_code=422, detail="'args' entries must not contain control characters")


def _validate_mcp_env(env: Any) -> None:
    if env is None:
        return
    if not isinstance(env, dict):
        raise HTTPException(status_code=422, detail="'env' must be an object")
    if len(env) > _MCP_CONNECTION_ENV_MAX_ENTRIES:
        raise HTTPException(
            status_code=422,
            detail=f"'env' must contain at most {_MCP_CONNECTION_ENV_MAX_ENTRIES} entries",
        )
    for key, value in env.items():
        if not isinstance(key, str) or not _MCP_ENV_KEY_RE.match(key) or len(key) > _MCP_CONNECTION_ENV_KEY_MAX_LENGTH:
            raise HTTPException(status_code=422, detail=f"'env' key '{key}' is not a valid environment variable name")
        if not isinstance(value, str):
            raise HTTPException(status_code=422, detail=f"'env.{key}' must be a string")
        if len(value) > _MCP_CONNECTION_ENV_VALUE_MAX_LENGTH:
            raise HTTPException(
                status_code=422,
                detail=f"'env.{key}' must be at most {_MCP_CONNECTION_ENV_VALUE_MAX_LENGTH} characters",
            )


def _validate_mcp_headers(headers: Any) -> None:
    if headers is None:
        return
    if not isinstance(headers, dict):
        raise HTTPException(status_code=422, detail="'headers' must be an object")
    if len(headers) > _MCP_CONNECTION_HEADER_MAX_ENTRIES:
        raise HTTPException(
            status_code=422,
            detail=f"'headers' must contain at most {_MCP_CONNECTION_HEADER_MAX_ENTRIES} entries",
        )
    for key, value in headers.items():
        if (
            not isinstance(key, str)
            or not _MCP_HEADER_KEY_RE.match(key)
            or len(key) > _MCP_CONNECTION_HEADER_KEY_MAX_LENGTH
        ):
            raise HTTPException(status_code=422, detail=f"'headers' key '{key}' is not a valid header name")
        if not isinstance(value, str):
            raise HTTPException(status_code=422, detail=f"'headers.{key}' must be a string")
        if len(value) > _MCP_CONNECTION_HEADER_VALUE_MAX_LENGTH:
            raise HTTPException(
                status_code=422,
                detail=f"'headers.{key}' must be at most {_MCP_CONNECTION_HEADER_VALUE_MAX_LENGTH} characters",
            )


def _validate_mcp_auth(auth: Any) -> None:
    if auth is None:
        return
    if not isinstance(auth, dict):
        raise HTTPException(status_code=422, detail="'auth' must be an object")
    unknown = sorted(set(auth) - _MCP_AUTH_FIELDS)
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown auth field(s): {', '.join(unknown)}")
    if auth.get("type") not in _MCP_AUTH_TYPES:
        raise HTTPException(status_code=422, detail="'auth.type' must be 'oauth2'")
    if "scopes" in auth:
        scopes = auth["scopes"]
        if not isinstance(scopes, list) or len(scopes) > _MCP_AUTH_SCOPE_MAX_COUNT:
            raise HTTPException(
                status_code=422,
                detail=f"'auth.scopes' must be a list of at most {_MCP_AUTH_SCOPE_MAX_COUNT} strings",
            )
        for scope in scopes:
            if not isinstance(scope, str) or not scope or len(scope) > _MCP_AUTH_SCOPE_MAX_LENGTH:
                raise HTTPException(status_code=422, detail="'auth.scopes' entries must be non-empty strings")
    if "client_id" in auth:
        value = auth["client_id"]
        if not isinstance(value, str) or not value or len(value) > _MCP_AUTH_CLIENT_FIELD_MAX_LENGTH:
            raise HTTPException(status_code=422, detail="'auth.client_id' must be a non-empty string")
    if "client_secret" in auth:
        # None is the explicit "remove the stored secret" signal (update_mcp_server
        # merges an omitted client_secret in before this ever runs) — distinct
        # from the key being absent, which means "no change requested."
        value = auth["client_secret"]
        if value is not None and (
            not isinstance(value, str) or not value or len(value) > _MCP_AUTH_CLIENT_FIELD_MAX_LENGTH
        ):
            raise HTTPException(
                status_code=422, detail="'auth.client_secret' must be a non-empty string or null"
            )
    if "redirect_port" in auth:
        port = auth["redirect_port"]
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            raise HTTPException(status_code=422, detail="'auth.redirect_port' must be an integer between 1 and 65535")


def _redact_mcp_auth(auth: Any) -> Optional[dict[str, Any]]:
    """Replace a literal `client_secret` with `client_secret_set: true/false`
    in every response that can echo back a server's `auth:` block (create,
    update, list) — see the roadmap's "Secret contract". `headers:` values
    have the same raw-value exposure today, noted as a separate, pre-existing
    gap this doesn't fix.
    """
    if not isinstance(auth, dict):
        return auth
    redacted = {k: v for k, v in auth.items() if k != "client_secret"}
    redacted["client_secret_set"] = bool(auth.get("client_secret"))
    return redacted


async def _validate_new_mcp_server(
    body: Any, block: dict[str, Any], denylist: list[ipaddress.IPv4Network | ipaddress.IPv6Network]
) -> dict[str, Any]:
    """Validate and normalize the payload accepted by POST /mcp/servers."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Request body must be an object")
    unknown = sorted(set(body) - {"name", "transport", "connection"})
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown field(s): {', '.join(unknown)}")

    name = body.get("name")
    if not isinstance(name, str) or not _MCP_SERVER_NAME_RE.match(name):
        raise HTTPException(
            status_code=422,
            detail="'name' must be a 1–64 character lowercase slug (letters, digits, hyphens)",
        )
    if any(isinstance(server, dict) and server.get("name") == name for server in (block.get("servers") or [])):
        raise HTTPException(status_code=409, detail=f"MCP server '{name}' already exists")

    transport = body.get("transport")
    if transport not in ("http", "stdio"):
        raise HTTPException(status_code=422, detail="'transport' must be 'http' or 'stdio'")
    connection = body.get("connection")
    if not isinstance(connection, dict):
        raise HTTPException(status_code=422, detail="'connection' must be an object")
    entry = {"name": name, "transport": transport, "enabled": True}
    await _validate_mcp_connection(entry, connection, denylist)

    required = "url" if transport == "http" else "command"
    if required not in connection:
        raise HTTPException(status_code=422, detail=f"'{required}' is required for {transport} servers")
    entry.update(connection)
    return entry


async def _validate_mcp_connection(
    entry: dict[str, Any],
    connection: Any,
    denylist: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = _DEFAULT_SSRF_DENYLIST,
) -> None:
    """Reject connection edits for transports/fields that don't support them.

    url may not be cleared, since a server with no endpoint can never be
    dialed. env/headers are full-replace maps: the
    submitted value is the complete desired map, not a diff.
    """
    if not connection:
        return
    if not isinstance(connection, dict):
        raise HTTPException(status_code=422, detail="'connection' must be an object")

    transport = entry.get("transport", "stdio")
    if transport == "stdio":
        allowed = _STDIO_CONNECTION_KEYS
    elif transport == "http":
        allowed = _HTTP_CONNECTION_KEYS
    else:
        raise HTTPException(
            status_code=422,
            detail=f"Connection fields are only editable for stdio/http servers, not '{transport}'.",
        )

    unknown = sorted(set(connection) - allowed)
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown connection field(s): {', '.join(unknown)}")

    if "url" in connection:
        url = connection["url"]
        if not isinstance(url, str):
            raise HTTPException(status_code=422, detail="'url' must be a string")
        _validate_mcp_endpoint_url(url)
        await _reject_denylisted_host(url, denylist)

    if "command" in connection:
        _validate_mcp_command(connection["command"])
    if "args" in connection:
        _validate_mcp_args(connection["args"])
    if "env" in connection:
        _validate_mcp_env(connection["env"])
    if "headers" in connection:
        _validate_mcp_headers(connection["headers"])
    if "auth" in connection:
        _validate_mcp_auth(connection["auth"])

    # Mutual exclusion must be checked against the *resulting* state, not
    # just the incoming payload: an update that sends only `auth` must still
    # be rejected if the entry already has `headers` on disk (and a partial
    # update leaves it there) — see MCPClientManager._build_oauth_provider,
    # which enforces the same rule server-side at connection time.
    resulting_headers = connection["headers"] if "headers" in connection else entry.get("headers")
    resulting_auth = connection["auth"] if "auth" in connection else entry.get("auth")
    if resulting_headers and resulting_auth:
        raise HTTPException(
            status_code=422,
            detail="'headers' and 'auth' are mutually exclusive — use one or the other.",
        )


async def _compute_oauth_status(
    entry: dict[str, Any], resolved_entry: Optional[dict[str, Any]] = None
) -> Optional[dict[str, Any]]:
    """`oauth_status`/`last_error` for one oauth2-configured server — see
    docs/roadmap/complete/mcp-oauth-admin-panel.md's "Two separate status fields".
    Returns None for a server with no `auth: {type: oauth2}` block (not an
    OAuth server; CLI/panel both call this `not_configured`).

    `resolved_entry` is the *already env/secrets-expanded* server config the
    live MCPClientManager itself holds (its `_server_configs[name]`, built
    from `reload_adapters_config`, which resolves `${VAR}`, `${VAR:-default}`,
    and a configured secrets backend) — pass it whenever a manager is live,
    so this agrees exactly with what MCPClientManager._build_oauth_provider
    computes. `_read_mcp_config`'s raw yaml.safe_load has none of that.

    Every field the fingerprint is built from (url, client_id, scopes,
    redirect_port) is resolved the same way: take it from `resolved_entry`
    when available, otherwise fall back to the raw entry only if that raw
    value contains no unresolved `${...}` reference. A literal/absent value
    is exact straight from the raw entry and needs no `resolved_entry`.
    `${VAR:-default}` and a secrets backend can't be reproduced with a
    plain substitution, so if *any* field still references one and no
    `resolved_entry` is available (e.g. right after startup, before the
    warm-up dial brings a manager up), computing a fingerprint here could
    disagree with what MCPClientManager would compute and destructively
    clear a still-valid token. In that case this skips fingerprint
    invalidation entirely and only reports whatever is already recorded on
    disk, deferring invalidation to the first live connection attempt
    (which always has the real resolved config) instead.

    Read-only except for that same fingerprint-invalidation pre-warm
    MCPClientManager itself runs before using a stored token, and only when
    every field going into the fingerprint is actually known to be correct
    — so this never clears credentials on a guess.
    """
    auth_cfg = entry.get("auth")
    if not isinstance(auth_cfg, dict) or auth_cfg.get("type") != "oauth2":
        return None

    from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

    def _has_unresolved_reference(value: Any) -> bool:
        if isinstance(value, str):
            return "${" in value
        if isinstance(value, list):
            return any(_has_unresolved_reference(v) for v in value)
        return False

    resolved_auth = resolved_entry.get("auth") if isinstance(resolved_entry, dict) else None
    resolved_auth = resolved_auth if isinstance(resolved_auth, dict) else {}

    def _resolve_field(key: str, raw_value: Any, *, from_entry_level: bool = False) -> tuple[Any, bool]:
        source = resolved_entry if from_entry_level else resolved_auth
        if isinstance(source, dict) and key in source:
            return source[key], True
        return raw_value, not _has_unresolved_reference(raw_value)

    url, url_ok = _resolve_field("url", entry.get("url", ""), from_entry_level=True)
    client_id, client_id_ok = _resolve_field("client_id", auth_cfg.get("client_id"))
    scopes, scopes_ok = _resolve_field("scopes", auth_cfg.get("scopes") or [])
    redirect_port, redirect_port_ok = _resolve_field("redirect_port", auth_cfg.get("redirect_port", 8765))
    fingerprint_is_trustworthy = url_ok and client_id_ok and scopes_ok and redirect_port_ok

    fingerprint = None
    if fingerprint_is_trustworthy:
        fingerprint = compute_fingerprint(url, client_id, scopes, redirect_port)
    # FileTokenStorage treats fingerprint=None as "nothing to check" — see
    # check_and_apply_fingerprint — so this is a genuine no-op, not a guess,
    # whenever fingerprint_is_trustworthy is False.
    storage = FileTokenStorage(entry["name"], fingerprint=fingerprint)
    await storage.check_and_apply_fingerprint()
    tokens = await storage.get_tokens()
    last_error = await storage.get_last_error()

    if last_error is not None:
        oauth_status = "needs_relogin"
    elif tokens is not None:
        oauth_status = "ready"
    else:
        oauth_status = "not_logged_in"

    return {"oauth_status": oauth_status, "last_error": last_error}


def _mcp_endpoint_label(server: dict[str, Any]) -> str:
    """One-line human description of where a server lives."""
    transport = server.get("transport", "stdio")
    if transport == "stdio":
        parts = [str(server.get("command", ""))] + [str(a) for a in (server.get("args") or [])]
        return " ".join(p for p in parts if p)
    return str(server.get("url", ""))


def _serialize_mcp_tools(tools: list, annotations: Optional[dict[str, Any]] = None) -> list:
    """Convert the manager's OpenAI-format cached schemas to the compact
    admin-panel shape. Both the server-list and explicit discovery endpoints
    use this so a cached server can show its tools/playbooks without a second
    round trip or a needless re-dial.

    `annotations` (namespaced tool name -> hint dict, from
    MCPClientManager.tool_annotations/_tool_annotations) is display-only, per
    the MCP spec's own warning that these are unverified server-reported
    hints — never used for tool-use decisions, and never part of the schema
    sent to the model.
    """
    annotations = annotations or {}
    serialized = []
    for tool in tools:
        fn = tool.get("function", {})
        name = fn.get("name", "")
        params = fn.get("parameters", {}) or {}
        required = params.get("required", []) or []
        serialized.append({
            "name": name,
            "description": fn.get("description", ""),
            "parameters": [
                {
                    "name": pname,
                    "type": (pspec or {}).get("type", "string"),
                    "required": pname in required,
                    "description": (pspec or {}).get("description", ""),
                }
                for pname, pspec in (params.get("properties") or {}).items()
            ],
            "annotations": annotations.get(name),
        })
    return serialized


def _read_mcp_config(request: Request) -> tuple[Path, str, dict[str, Any]]:
    """Return (path, raw_text, parsed mcp_clients block)."""
    path = _get_mcp_config_path(request)
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"MCP config not found at {path}")
    content = path.read_text(encoding="utf-8")
    try:
        parsed = yaml.safe_load(content) or {}
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid YAML in mcp_clients.yaml: {exc}")
    block = parsed.get("mcp_clients")
    if not isinstance(block, dict):
        raise HTTPException(status_code=404, detail="mcp_clients.yaml has no 'mcp_clients' section")
    return path, content, block


@router.get("/mcp/servers", dependencies=[config_auth])
async def list_mcp_servers(request: Request):
    """Configured MCP servers with their effective settings and provenance."""
    import services.mcp_client_service as mcp_client_service

    path, _, block = _read_mcp_config(request)
    overridable = _mcp_overridable()

    # Read-only: never constructs or dials a manager. One is normally already
    # live by the time the admin panel loads, via the startup warm-up task
    # (see inference_server.py), so the panel can show real status on first
    # paint instead of a blank "Not checked" until someone clicks Ping.
    manager = mcp_client_service.get_current_mcp_client_manager()

    defaults = {}
    for key, (_coerce, fallback) in overridable.items():
        defaults[key] = block[key] if key in block else fallback

    entries = [e for e in (block.get("servers") or []) if isinstance(e, dict) and e.get("name")]

    async def _oauth_for(entry: dict) -> dict:
        resolved_entry = manager._server_configs.get(entry["name"]) if manager is not None else None
        return await _compute_oauth_status(entry, resolved_entry)

    # Each OAuth status does its own file-backed token/fingerprint/error
    # reads; run the http-transport ones concurrently instead of one at a
    # time, matching each result back to its entry by list position.
    http_indices = [i for i, e in enumerate(entries) if e.get("transport", "stdio") == "http"]
    oauth_results = await asyncio.gather(*(_oauth_for(entries[i]) for i in http_indices))
    oauth_by_index = dict(zip(http_indices, oauth_results))

    servers = []
    for i, entry in enumerate(entries):
        name = entry["name"]
        overrides = {k: entry[k] for k in overridable if k in entry}
        effective = dict(defaults)
        effective.update(overrides)
        transport = entry.get("transport", "stdio")
        connection = None
        oauth = oauth_by_index.get(i)
        if transport == "http":
            connection = {
                "url": entry.get("url", ""),
                "headers": entry.get("headers") or {},
                "auth": _redact_mcp_auth(entry.get("auth")),
            }
        elif transport == "stdio":
            connection = {
                "command": entry.get("command", ""),
                "args": entry.get("args") or [],
                "env": entry.get("env") or {},
            }
        # Only report a status once the server has actually been discovered
        # at least once — is_reachable() defaults an undiscovered server to
        # "reachable", which would otherwise flash green before the startup
        # warm-up (or first ping) has actually dialed it.
        status = None
        connection_status = "not_checked"
        if manager is not None and name in manager._tools_cache:
            reachable = manager.is_reachable(name)
            status = {
                "reachable": reachable,
                "tool_count": len(manager._tools_cache[name]),
                # This is the manager's already-discovered cache: returning
                # it is read-only and never dials a server. The panel uses it
                # to resolve Playbooks immediately on first view.
                "tools": _serialize_mcp_tools(
                    manager._tools_cache[name], manager._tool_annotations.get(name)
                ),
                # Server-authored guidance from MCP `server/discover` or
                # `initialize`, display-only (see MCPClientManager._server_instructions).
                "instructions": manager.server_instructions(name),
                # Negotiated MCP protocol version, e.g. "2026-07-28", or a
                # handshake-era version when the server fell back.
                "protocol_version": manager.server_protocol_version(name),
            }
            connection_status = "reachable" if reachable else "unreachable"
        servers.append({
            "name": name,
            "transport": transport,
            "enabled": entry.get("enabled", True),
            "endpoint": _mcp_endpoint_label(entry),
            "overrides": overrides,
            "effective": effective,
            "connection": connection,
            "status": status,
            # connection_status is breaker-derived and never distinguishes
            # OAuth from network failures; oauth_status (from `oauth`, only
            # present for auth.type=="oauth2" servers) is the authoritative
            # signal for whether an "unreachable" was actually a credential
            # problem — see "Two separate status fields" in the roadmap doc.
            "connection_status": connection_status,
            "oauth": oauth,
        })

    return {
        "enabled": block.get("enabled", False),
        "path": path.name,
        "settings": [
            {
                "key": key,
                "default": defaults[key],
                "type": "choice" if key in _MCP_SETTING_CHOICES
                else "boolean" if isinstance(fallback, bool) else "number",
                "min": _MCP_SETTING_BOUNDS.get(key, (0, 0))[0],
                "max": _MCP_SETTING_BOUNDS.get(key, (0, 0))[1],
                **({"options": list(_MCP_SETTING_CHOICES[key])} if key in _MCP_SETTING_CHOICES else {}),
            }
            for key, (_c, fallback) in overridable.items()
        ],
        "global_settings": [
            {
                "key": key, "type": kind, "nullable": True, "global_only": True,
                "min": _MCP_SETTING_BOUNDS[key][0], "max": _MCP_SETTING_BOUNDS[key][1],
                "max_length": 10 if kind == "integer" else 16,
            }
            for key, kind in _MCP_GLOBAL_BUDGETS.items()
        ],
        "defaults": {**defaults, **{key: block.get(key) for key in _MCP_GLOBAL_BUDGETS}},
        "servers": servers,
    }


async def _reload_mcp_clients(request: Request, server_name: Optional[str] = None) -> dict[str, Any]:
    """Re-read config from disk and apply the change.

    Reuses reload_adapters_config so mcp_clients.yaml's ${VAR} references
    expand exactly as they do at startup, then splices only the mcp_clients
    key into the live app-state config in place (it is the same dict object
    registered as 'config' in the pipeline DI container, so pipeline steps
    see the update without any other live service being touched).

    When `server_name` is given and a manager already exists and stays
    enabled, only that server's entry is rebuilt and re-dialed — every other
    configured server keeps its live tool cache untouched, so editing one
    server never forces an unrelated one to redial. Any other case (MCP newly
    enabled, MCP disabled, or a defaults-level change) rebuilds the whole
    manager, since defaults feed every server's effective settings.
    """
    import services.mcp_client_service as mcp_client_service

    config_path = getattr(request.app.state, "config_path", None)
    if not config_path:
        raise RuntimeError("Server config path is not available")

    new_config = reload_adapters_config(config_path)
    app_config = getattr(request.app.state, "config", None)
    if app_config is None:
        app_config = {}
        request.app.state.config = app_config
    new_mcp_config = new_config.get("mcp_clients", {})
    app_config["mcp_clients"] = new_mcp_config

    existing_manager = mcp_client_service.get_current_mcp_client_manager()
    scoped = (
        server_name is not None
        and existing_manager is not None
        and new_mcp_config.get("enabled", False)
    )

    if scoped:
        manager = existing_manager
        entry = next(
            (
                s for s in (new_mcp_config.get("servers") or [])
                if isinstance(s, dict) and s.get("name") == server_name
            ),
            None,
        )
        await manager.update_server(server_name, entry)
        try:
            await manager.refresh_tool_cache([server_name])
        except Exception as exc:  # noqa: BLE001 - best-effort tool discovery must not fail the reload request
            logger.warning("MCP tool discovery failed after reload: %s", exc)
    else:
        manager = await mcp_client_service.reload_mcp_client_manager(app_config)
        if manager is not None:
            try:
                await manager.refresh_tool_cache()
            except Exception as exc:  # noqa: BLE001 - best-effort tool discovery must not fail the reload request
                logger.warning("MCP tool discovery failed after reload: %s", exc)

    servers: dict[str, Any] = {}
    if manager is not None:
        for name in manager._server_configs:
            servers[name] = {
                "reachable": manager.is_reachable(name),
                "tool_count": len(manager._tools_cache.get(name, [])),
            }

    # In multi-worker mode the manager singleton lives independently in every
    # worker. The serving worker already applied the efficient scoped update
    # above; siblings receive a generation signal and perform a full reload so
    # coalesced or concurrent saves can never leave an older server stale.
    if os.environ.get("ORBIT_SUPERVISOR_PID"):
        from services import adapter_reload_state

        new_generation = await adapter_reload_state.bump_generation(
            request.app.state, "mcp_config"
        )
        if new_generation is not None:
            last_seen = getattr(request.app.state, "_adapter_reload_last_seen", None)
            if last_seen is not None:
                last_seen["mcp_config"] = new_generation
        else:
            logger.warning("Failed to propagate MCP reload to other workers")

    return {"enabled": manager is not None, "servers": servers}


@router.post("/mcp/reload", dependencies=[config_auth])
async def reload_mcp_clients(request: Request):
    """Manually re-apply mcp_clients.yaml without restarting the server."""
    return await _reload_mcp_clients(request)


@router.get("/mcp/tools", dependencies=[config_auth])
async def discover_mcp_tools(request: Request, server: Optional[str] = None):
    """Re-dial MCP server(s) and report reachability plus their tools.

    Uses the live MCPClientManager as-is — the PATCH endpoints already apply
    config changes to it immediately, so this only needs to force a fresh
    re-dial for current reachability, not reload config from disk (which
    would rebuild the manager and re-dial every server on every click). Use
    POST /mcp/reload to pick up out-of-band edits to mcp_clients.yaml.

    With `server` omitted, every enabled server is re-dialed and reported.
    With `server` set, only that one is re-dialed and the response's
    `servers` map contains just that entry — letting the UI ping a single
    server without disturbing the reachability/tools already known for
    every other one.
    """
    from services.mcp_client_service import get_mcp_client_manager

    manager = get_mcp_client_manager(getattr(request.app.state, "config", {}) or {})
    if manager is None:
        return {
            "available": False,
            "reason": "MCP is disabled. Set mcp_clients.enabled: true.",
            "servers": {},
        }

    if server is not None and server not in manager._server_configs:
        raise HTTPException(status_code=404, detail=f"Unknown MCP server: {server}")

    try:
        await manager.refresh_tool_cache([server] if server is not None else None)
    except Exception as exc:  # noqa: BLE001 - best-effort tool discovery must not fail the request
        logger.warning("MCP tool discovery failed: %s", exc)

    servers: dict[str, Any] = {}
    names = [server] if server is not None else list(manager._server_configs)
    for name in names:
        servers[name] = {
            "reachable": manager.is_reachable(name),
            "tools": _serialize_mcp_tools(
                manager._tools_cache.get(name, []), manager._tool_annotations.get(name)
            ),
            "instructions": manager.server_instructions(name),
            "protocol_version": manager.server_protocol_version(name),
        }

    return {"available": True, "servers": servers}


@router.post("/mcp/test-connection", dependencies=[config_auth])
async def test_mcp_connection(request: Request, payload: dict = Body(...), current_user: dict = config_auth):
    """One-off connectivity check for an HTTP MCP endpoint, using whatever
    URL/headers are currently in the form — not yet saved, and not the live
    MCPClientManager's config for this server (if it already exists).

    Opens and immediately tears down its own connection outside any pool or
    tools cache, so a check while editing never disturbs a saved server's
    live reachability state or cached tools.
    """
    if payload.get("transport", "http") != "http":
        raise HTTPException(status_code=422, detail="Only 'http' connections can be tested from the form.")
    url = payload.get("url", "")
    _validate_mcp_endpoint_url(url)
    denylist = _parse_ssrf_denylist(getattr(request.app.state, "config", None))
    await _reject_denylisted_host(url, denylist)
    headers = payload.get("headers") or {}
    if not isinstance(headers, dict) or any(
        not isinstance(k, str) or not _MCP_HEADER_KEY_RE.match(k) or not isinstance(v, str)
        for k, v in headers.items()
    ):
        raise HTTPException(status_code=422, detail="'headers' must be a flat object of string keys/values")
    # The probe expands header values with os.path.expandvars, the same as a
    # saved server, so the same admin-only rule for references applies here.
    _require_admin_for_var_references(current_user, {"url": url, "headers": headers})
    # The mode the form's server will dial with (its draft or inherited
    # `protocol`), so a pass here holds for the saved config. Omitted means
    # the built-in default.
    protocol = payload.get("protocol")
    if protocol is not None:
        _validate_mcp_settings({"protocol": protocol}, _mcp_overridable())

    from services.mcp_client_service import MCPClientManager

    manager = MCPClientManager({})
    server_config = {"name": payload.get("name") or "connection-test", "transport": "http", "url": url, "headers": headers}
    if protocol is not None:
        server_config["protocol"] = protocol
    try:
        conn = await manager._create_connection(server_config)
    except Exception as exc:  # noqa: BLE001 - reachability check must report, not raise
        return {"reachable": False, "error": str(exc)}
    try:
        result = await conn.session.list_tools()
    except Exception as exc:  # noqa: BLE001 - reachability check must report, not raise
        # Initialization succeeded but tools/list didn't — e.g. a non-MCP
        # endpoint that happens to accept the handshake, or one that rejects
        # the tools request. A server ORBIT can't list tools on is not one
        # it can load tools from, so this counts as a failed test, not a
        # best-effort partial success.
        return {"reachable": False, "error": str(exc)}
    finally:
        await conn.close()
    return {"reachable": True, "tool_count": len(result.tools)}


def _last_key_line(lines: list, start: int, end: int, indent: str) -> int:
    """Index after the block's last real `key:` line at `indent`.

    A block's end can sit far past its last setting — the final server entry
    in mcp_clients.yaml runs to EOF, past ~240 lines of commented-out server
    templates. Appending at `end` would drop a new setting into the middle of
    that catalogue: still valid YAML, but orphaned from the server it
    configures. Insert against the last real key instead.
    """
    insert_at = start + 1
    for i in range(start + 1, min(end, len(lines))):
        stripped = lines[i].lstrip()
        if not stripped or stripped.startswith("#") or stripped.startswith("- "):
            continue
        if len(lines[i]) - len(stripped) != len(indent):
            continue
        insert_at = i + 1
    return insert_at


def _patch_yaml_scalars(lines: list, start: int, end: int, values: dict[str, Any], indent: str) -> list:
    """Set or insert `key: value` scalar lines within lines[start:end].

    Keys mapped to None are removed, which is how an override reverts to
    inheriting the mcp_clients-level default.
    """
    for key, value in values.items():
        if isinstance(value, bool):
            rendered = "true" if value else "false"
        elif isinstance(value, (int, float)):
            rendered = str(value)
        else:
            # Strings are quoted so ${VAR} references, colons, and
            # other YAML-significant characters can never be misparsed — json's
            # double-quote escaping is a valid subset of YAML's.
            rendered = json.dumps(str(value))

        found = -1
        for i in range(start, min(end, len(lines))):
            stripped = lines[i].lstrip()
            if stripped.startswith(key + ":") and len(lines[i]) - len(stripped) == len(indent):
                found = i
                break

        if value is None:
            if found >= 0:
                del lines[found]
                end -= 1
            continue

        if found >= 0:
            lines[found] = f"{indent}{key}: {rendered}"
        else:
            lines.insert(_last_key_line(lines, start, end, indent), f"{indent}{key}: {rendered}")
            end += 1
    return lines


def _find_block_header(lines: list, start: int, end: int, key: str, indent: str) -> tuple[int, int]:
    """Find a nested `key:` block within lines[start:end] at `indent`.

    Returns (header_index, body_end) where lines[header_index+1:body_end] is
    the block's body (deeper-indented subkey lines). (-1, -1) if not found.
    """
    header = -1
    for i in range(start, min(end, len(lines))):
        stripped = lines[i].lstrip()
        if stripped.startswith(key + ":") and len(lines[i]) - len(stripped) == len(indent):
            header = i
            break
    if header < 0:
        return -1, -1

    body_end = min(end, len(lines))
    for i in range(header + 1, min(end, len(lines))):
        stripped = lines[i].lstrip()
        if not stripped:
            # A blank line ends the map body — these config files use blank
            # lines as separators between entries, never inside one.
            body_end = i
            break
        if stripped.startswith("#"):
            continue
        if len(lines[i]) - len(stripped) <= len(indent):
            body_end = i
            break
    return header, body_end


def _patch_yaml_map(lines: list, start: int, end: int, key: str, target_map: dict[str, str], indent: str) -> list:
    """Replace a nested `key:` block (env/headers) with `target_map` in full.

    `target_map` is the complete desired map, not a diff: any subkey
    currently in the block but absent from `target_map` is deleted, every
    entry in `target_map` is set. An empty `target_map` removes the block
    (including its header line) entirely.
    """
    sub_indent = indent + "  "
    header, body_end = _find_block_header(lines, start, end, key, indent)

    if header < 0:
        if not target_map:
            return lines
        insert_at = _last_key_line(lines, start, end, indent)
        new_lines = [f"{indent}{key}:"]
        for subkey, value in target_map.items():
            new_lines.append(f"{sub_indent}{subkey}: {json.dumps(str(value))}")
        lines[insert_at:insert_at] = new_lines
        return lines

    remaining = dict(target_map)
    i = header + 1
    while i < body_end:
        stripped = lines[i].lstrip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        matched_key = None
        for subkey in list(remaining):
            if stripped.startswith(subkey + ":") and len(lines[i]) - len(stripped) == len(sub_indent):
                matched_key = subkey
                break
        if matched_key is not None:
            lines[i] = f"{sub_indent}{matched_key}: {json.dumps(str(remaining.pop(matched_key)))}"
            i += 1
            continue
        # Subkey not present in target_map: drop the line.
        del lines[i]
        body_end -= 1

    for subkey, value in remaining.items():
        lines.insert(body_end, f"{sub_indent}{subkey}: {json.dumps(str(value))}")
        body_end += 1

    if body_end == header + 1:
        # Body is now empty: drop the header line too.
        del lines[header]

    return lines


def _render_yaml_scalar_or_list(value: Any) -> str:
    """Render one auth: subvalue the same way _patch_yaml_scalars renders a
    top-level scalar — bool/int unquoted, string quoted — plus a flow-style
    list for `scopes`. Keeps `redirect_port` an int on disk so callers
    (MCPClientManager._build_oauth_provider, bin/orbit/commands/mcp.py) that
    pass it straight into HTTPServer(...) don't receive a str.
    """
    if isinstance(value, list):
        return json.dumps(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value))


def _patch_yaml_auth(lines: list, start: int, end: int, auth_cfg: dict[str, Any] | None, indent: str) -> list:
    """Replace a nested `auth:` block (oauth2 config) with `auth_cfg` in full.

    Unlike _patch_yaml_map, subvalues may be a scalar (type, client_id,
    client_secret, redirect_port) or a list (scopes) rendered flow-style —
    so the whole block is dropped and rewritten rather than patched
    line-by-line. `auth_cfg` of None/empty removes the block entirely.
    """
    sub_indent = indent + "  "
    header, body_end = _find_block_header(lines, start, end, "auth", indent)
    if header >= 0:
        del lines[header:body_end]
        end -= (body_end - header)

    if not auth_cfg:
        return lines

    new_lines = [f"{indent}auth:"]
    for subkey, value in auth_cfg.items():
        new_lines.append(f"{sub_indent}{subkey}: {_render_yaml_scalar_or_list(value)}")

    insert_at = header if header >= 0 else _last_key_line(lines, start, end, indent)
    lines[insert_at:insert_at] = new_lines
    return lines


def _patch_yaml_list(lines: list, start: int, end: int, key: str, values: Any, indent: str) -> list:
    """Rewrite a flow- or block-style YAML list as one flow-style line.

    `values` of None deletes the line entirely; an explicit empty list is
    still written since it differs in meaning from "field untouched".
    """
    found = -1
    body_end = -1
    for i in range(start, min(end, len(lines))):
        stripped = lines[i].lstrip()
        if stripped.startswith(key + ":") and len(lines[i]) - len(stripped) == len(indent):
            found = i
            break

    if found >= 0:
        body_end = found + 1
        for i in range(found + 1, min(end, len(lines))):
            stripped = lines[i].lstrip()
            if not stripped:
                break
            if stripped.startswith("#"):
                continue
            if len(lines[i]) - len(stripped) <= len(indent):
                break
            body_end = i + 1

    if values is None:
        if found >= 0:
            del lines[found:body_end]
        return lines

    rendered = f"{indent}{key}: {json.dumps(list(values))}"
    if found >= 0:
        lines[found:body_end] = [rendered]
    else:
        lines.insert(_last_key_line(lines, start, end, indent), rendered)
    return lines


def _insert_mcp_server(lines: list, entry: dict[str, Any]) -> list:
    """Insert a newly validated server before the commented example catalogue."""
    servers_line = next((i for i, line in enumerate(lines) if line.lstrip().startswith("servers:")), -1)
    if servers_line < 0:
        raise HTTPException(status_code=422, detail="mcp_clients.yaml has no 'servers:' list")
    servers_indent = len(lines[servers_line]) - len(lines[servers_line].lstrip())
    entry_indent = " " * (servers_indent + 2)
    field_indent = entry_indent + "  "

    starts = [
        i for i in range(servers_line + 1, len(lines))
        if lines[i].lstrip().startswith("- name:")
        and len(lines[i]) - len(lines[i].lstrip()) == len(entry_indent)
    ]
    insert_at = servers_line + 1
    if starts:
        start = starts[-1]
        # This is the last active entry. Its block may run past a long
        # commented catalogue, and _last_key_line deliberately skips that.
        insert_at = _last_key_line(lines, start, len(lines), field_indent)

    rendered = [
        f"{entry_indent}- name: {json.dumps(entry['name'])}",
        f"{field_indent}transport: {json.dumps(entry['transport'])}",
    ]
    if entry["transport"] == "http":
        rendered.append(f"{field_indent}url: {json.dumps(entry['url'])}")
        if entry.get("headers"):
            rendered.append(f"{field_indent}headers:")
            rendered.extend(f"{field_indent}  {key}: {json.dumps(str(value))}" for key, value in entry["headers"].items())
        if entry.get("auth"):
            rendered.append(f"{field_indent}auth:")
            for key, value in entry["auth"].items():
                rendered.append(f"{field_indent}  {key}: {_render_yaml_scalar_or_list(value)}")
    else:
        rendered.append(f"{field_indent}command: {json.dumps(entry['command'])}")
        if "args" in entry:
            rendered.append(f"{field_indent}args: {json.dumps(entry['args'])}")
        if entry.get("env"):
            rendered.append(f"{field_indent}env:")
            rendered.extend(f"{field_indent}  {key}: {json.dumps(str(value))}" for key, value in entry["env"].items())
    rendered.append(f"{field_indent}enabled: true")
    prefix = [""] if starts else []
    lines[insert_at:insert_at] = prefix + rendered
    return lines


def _remove_mcp_server(lines: list, server_name: str) -> list:
    """Remove one active MCP server entry without consuming surrounding docs.

    mcp_clients.yaml doubles as a commented server catalogue.  The shared
    _find_adapter_block deliberately includes those comments in an entry's
    range so editing can find the next active peer, but deletion must retain
    them.  Remove only the YAML-bearing lines for the matched list item and
    its nested fields; blank lines and comments remain in place.
    """
    start, end = _find_adapter_block(lines, server_name)
    if start < 0:
        raise HTTPException(status_code=404, detail=f"MCP server '{server_name}' not found")

    remove_indices = [start]
    for i in range(start + 1, end):
        stripped = lines[i].lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        # _find_adapter_block has already bounded this range at the next
        # active peer or parent section. Remove every YAML-bearing line in
        # it, rather than relying on a field being indented more deeply than
        # the `- name:` marker. That keeps no orphaned scalar behind if a
        # hand-edited config uses unconventional indentation.
        remove_indices.append(i)

    for i in reversed(remove_indices):
        del lines[i]
    return lines


@router.post("/mcp/servers", dependencies=[config_auth])
async def create_mcp_server(request: Request, body: dict = Body(...), current_user: dict = config_auth):
    """Create an enabled HTTP or stdio MCP server and apply it immediately."""
    if isinstance(body, dict) and body.get("transport") == "stdio" and not has_permission(current_user, "*"):
        raise HTTPException(status_code=403, detail="Admin access required to create a stdio MCP server")
    if isinstance(body, dict):
        _require_admin_for_var_references(current_user, body.get("connection"))
    denylist = _parse_ssrf_denylist(getattr(request.app.state, "config", None))
    async with _mcp_config_lock:
        path, content, block = _read_mcp_config(request)
        entry = await _validate_new_mcp_server(body, block, denylist)
        lines = _insert_mcp_server(content.split("\n"), entry)
        new_content = "\n".join(lines)
        try:
            reparsed = yaml.safe_load(new_content) or {}
        except yaml.YAMLError as exc:
            raise HTTPException(status_code=422, detail=f"Create produced invalid YAML: {exc}")
        servers = ((reparsed.get("mcp_clients") or {}).get("servers") or [])
        if not any(isinstance(server, dict) and server.get("name") == entry["name"] for server in servers):
            raise HTTPException(status_code=422, detail="Create would not add the requested MCP server")

        _write_adapter_config(path, new_content)

    reload_summary, reload_error = None, None
    try:
        reload_summary = await _reload_mcp_clients(request, server_name=entry["name"])
    except Exception as exc:  # noqa: BLE001 - config is already written; reload is best-effort and must not fail the request
        reload_error = str(exc)
        logger.error("MCP config saved but reload failed: %s", exc)
    message = (
        f"'{entry['name']}' created and applied." if reload_error is None
        else f"'{entry['name']}' created, but reload failed ({reload_error}). Restart to apply."
    )
    redacted_entry = {**entry, "auth": _redact_mcp_auth(entry.get("auth"))} if "auth" in entry else entry
    return {
        "message": message, "server": redacted_entry, "reload_summary": reload_summary, "reload_error": reload_error,
    }


@router.delete("/mcp/servers/{server_name}", dependencies=[config_auth])
async def delete_mcp_server(server_name: str, request: Request):
    """Delete one MCP server configuration and remove it from the live manager."""
    path, content, block = _read_mcp_config(request)
    if not any(
        isinstance(server, dict) and server.get("name") == server_name
        for server in (block.get("servers") or [])
    ):
        raise HTTPException(status_code=404, detail=f"MCP server '{server_name}' not found")

    lines = _remove_mcp_server(content.split("\n"), server_name)
    new_content = "\n".join(lines)
    try:
        reparsed = yaml.safe_load(new_content) or {}
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=422, detail=f"Delete produced invalid YAML: {exc}")
    servers = ((reparsed.get("mcp_clients") or {}).get("servers") or [])
    if any(isinstance(server, dict) and server.get("name") == server_name for server in servers):
        raise HTTPException(status_code=422, detail="Delete would not remove the requested MCP server")

    _write_adapter_config(path, new_content)

    from services.mcp_oauth_token_storage import FileTokenStorage

    try:
        FileTokenStorage(server_name).path.unlink(missing_ok=True)
    except OSError as exc:  # noqa: BLE001 - config is already written; token cleanup is best-effort
        logger.warning("Failed to delete OAuth token file for '%s': %s", server_name, exc)

    reload_summary, reload_error = None, None
    try:
        reload_summary = await _reload_mcp_clients(request, server_name=server_name)
    except Exception as exc:  # noqa: BLE001 - config is already written; reload is best-effort and must not fail the request
        reload_error = str(exc)
        logger.error("MCP config deleted but reload failed: %s", exc)

    message = (
        f"'{server_name}' removed and applied." if reload_error is None
        else f"'{server_name}' removed, but reload failed ({reload_error}). Restart to apply."
    )
    return {"message": message, "reload_summary": reload_summary, "reload_error": reload_error}


@router.patch("/mcp/servers/{server_name}", dependencies=[config_auth])
async def update_mcp_server(
    server_name: str, request: Request, body: dict = Body(...), current_user: dict = config_auth
):
    """Update one server's enabled flag, setting overrides, and transport-
    specific connection fields.

    `settings` values of null delete the override so the server inherits the
    mcp_clients-level default again. `connection.url` may not be null.
    """
    overridable = _mcp_overridable()
    settings = body.get("settings") or {}
    _validate_mcp_settings(settings, overridable)
    connection = body.get("connection") or {}
    # Checked on the payload as sent, before an existing client_secret is
    # merged in below, so an admin-written reference doesn't block an edit.
    _require_admin_for_var_references(current_user, connection)
    denylist = _parse_ssrf_denylist(getattr(request.app.state, "config", None))

    async with _mcp_config_lock:
        path, content, block = _read_mcp_config(request)

        entry = next(
            (
                s for s in (block.get("servers") or [])
                if isinstance(s, dict) and s.get("name") == server_name
            ),
            None,
        )
        if entry is None:
            raise HTTPException(status_code=404, detail=f"MCP server '{server_name}' not found")

        # "Omit client_secret to preserve it" can't be implemented inside
        # _patch_yaml_auth (full-replace, no merge semantics) — the route
        # merges it in from the existing on-disk entry before validation, so
        # an edit to just e.g. scopes doesn't silently drop a configured
        # secret. A key explicitly present (including `null`, the deletion
        # signal) always wins over this merge.
        incoming_auth = connection.get("auth") if isinstance(connection, dict) else None
        if isinstance(connection, dict) and "auth" in connection and isinstance(incoming_auth, dict) \
                and "client_secret" not in incoming_auth:
            existing_auth = entry.get("auth")
            if isinstance(existing_auth, dict) and existing_auth.get("client_secret"):
                connection = {**connection, "auth": {**incoming_auth, "client_secret": existing_auth["client_secret"]}}

        # Switching `auth:` away from oauth2 entirely (replaced by headers:,
        # or removed outright) is not a "maybe I'll switch back" edit like a
        # scopes/client_id/redirect_port change — there's no fingerprint left
        # to preserve a tombstone against, so the stored token file is
        # deleted outright rather than just invalidated in place.
        has_auth_key = isinstance(connection, dict) and "auth" in connection
        was_oauth2 = isinstance(entry.get("auth"), dict) and entry["auth"].get("type") == "oauth2"
        will_be_oauth2 = has_auth_key and isinstance(incoming_auth, dict) and incoming_auth.get("type") == "oauth2"
        delete_oauth_token_file = was_oauth2 and has_auth_key and not will_be_oauth2

        _require_admin_for_stdio(current_user, entry.get("transport", "stdio"), connection)
        _require_admin_to_retarget_credentials(current_user, entry, connection)
        await _validate_mcp_connection(entry, connection, denylist)

        lines = content.split("\n")
        start, end = _find_adapter_block(lines, server_name)
        if start < 0:
            raise HTTPException(status_code=404, detail=f"MCP server '{server_name}' not found")

        name_line = lines[start]
        indent = " " * (len(name_line) - len(name_line.lstrip()) + 2)

        map_fields = {k: connection[k] for k in ("env", "headers") if k in connection}
        list_fields = {k: connection[k] for k in ("args",) if k in connection}
        # auth isn't a flat string map (scopes is a list), so it can't go
        # through _patch_yaml_map like env/headers — it gets its own patcher.
        nested_fields = {k: connection[k] for k in ("auth",) if k in connection}
        scalar_connection = {
            k: v for k, v in connection.items()
            if k not in map_fields and k not in list_fields and k not in nested_fields
        }

        values: dict[str, Any] = dict(settings)
        values.update(scalar_connection)
        if "enabled" in body:
            values["enabled"] = bool(body["enabled"])

        lines = _patch_yaml_scalars(lines, start, end, values, indent)

        for map_key, target_map in map_fields.items():
            start, end = _find_adapter_block(lines, server_name)
            name_line = lines[start]
            indent = " " * (len(name_line) - len(name_line.lstrip()) + 2)
            lines = _patch_yaml_map(lines, start, end, map_key, target_map or {}, indent)

        for list_key, list_values in list_fields.items():
            start, end = _find_adapter_block(lines, server_name)
            name_line = lines[start]
            indent = " " * (len(name_line) - len(name_line.lstrip()) + 2)
            lines = _patch_yaml_list(lines, start, end, list_key, list_values, indent)

        if "auth" in nested_fields:
            start, end = _find_adapter_block(lines, server_name)
            name_line = lines[start]
            indent = " " * (len(name_line) - len(name_line.lstrip()) + 2)
            auth_value = nested_fields["auth"]
            # None subvalues (currently only client_secret) mean "delete this
            # field" per _validate_mcp_auth, not a literal null to render.
            if isinstance(auth_value, dict):
                auth_value = {k: v for k, v in auth_value.items() if v is not None}
            lines = _patch_yaml_auth(lines, start, end, auth_value, indent)

        new_content = "\n".join(lines)

        try:
            reparsed = yaml.safe_load(new_content) or {}
        except yaml.YAMLError as exc:
            raise HTTPException(status_code=422, detail=f"Edit produced invalid YAML: {exc}")
        if not isinstance(reparsed.get("mcp_clients"), dict):
            raise HTTPException(status_code=422, detail="Edit would remove the mcp_clients section")

        _write_adapter_config(path, new_content)

    if delete_oauth_token_file:
        from services.mcp_oauth_token_storage import FileTokenStorage

        try:
            FileTokenStorage(server_name).path.unlink(missing_ok=True)
        except OSError as exc:  # noqa: BLE001 - config is already written; token cleanup is best-effort
            logger.warning("Failed to delete OAuth token file for '%s': %s", server_name, exc)

    reload_summary, reload_error = None, None
    try:
        reload_summary = await _reload_mcp_clients(request, server_name=server_name)
    except Exception as exc:  # noqa: BLE001 - config is already written; reload is best-effort and must not fail the request
        reload_error = str(exc)
        logger.error("MCP config saved but reload failed: %s", exc)

    message = (
        f"'{server_name}' saved and applied." if reload_error is None
        else f"'{server_name}' saved, but reload failed ({reload_error}). Restart to apply."
    )
    return {"message": message, "reload_summary": reload_summary, "reload_error": reload_error}


@router.patch("/mcp/defaults", dependencies=[config_auth])
async def update_mcp_defaults(request: Request, body: dict = Body(...)):
    """Update the mcp_clients-level defaults and the global enabled gate."""
    path, content, block = _read_mcp_config(request)
    overridable = _mcp_overridable()

    settings = body.get("settings") or {}
    _validate_mcp_settings(settings, overridable, allow_global=True)

    lines = content.split("\n")
    start = -1
    for i, line in enumerate(lines):
        if line.startswith("mcp_clients:"):
            start = i
            break
    if start < 0:
        raise HTTPException(status_code=404, detail="mcp_clients.yaml has no 'mcp_clients' section")

    # Defaults are the scalars between "mcp_clients:" and the "servers:" list.
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].lstrip().startswith("servers:"):
            end = i
            break

    values: dict[str, Any] = dict(settings)
    if "enabled" in body:
        values["enabled"] = bool(body["enabled"])

    lines = _patch_yaml_scalars(lines, start + 1, end, values, "  ")
    new_content = "\n".join(lines)

    try:
        reparsed = yaml.safe_load(new_content) or {}
    except yaml.YAMLError as exc:
        raise HTTPException(status_code=422, detail=f"Edit produced invalid YAML: {exc}")
    if not isinstance(reparsed.get("mcp_clients"), dict):
        raise HTTPException(status_code=422, detail="Edit would remove the mcp_clients section")

    _write_adapter_config(path, new_content)

    reload_summary, reload_error = None, None
    try:
        reload_summary = await _reload_mcp_clients(request)
    except Exception as exc:  # noqa: BLE001 - config is already written; reload is best-effort and must not fail the request
        reload_error = str(exc)
        logger.error("MCP config saved but reload failed: %s", exc)

    message = (
        "Defaults saved and applied." if reload_error is None
        else f"Defaults saved, but reload failed ({reload_error}). Restart to apply."
    )
    return {"message": message, "reload_summary": reload_summary, "reload_error": reload_error}
