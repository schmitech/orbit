"""
MCP Client Service

Manages connections to external MCP servers, discovers their tools, and
executes tool calls. Exposed as a module-level singleton so any pipeline
step can call get_mcp_client_manager(config) without threading the
instance through the full service-injection chain.

Tool names are namespaced as "<server_name>__<tool_name>" to avoid
collisions across servers.

Transport support:
  - stdio: spawns a local subprocess
  - http:  connects to a remote Streamable HTTP endpoint

Each server keeps a small pool of warm connections (subprocess+session for
stdio, HTTP session for http) that are reused across tool calls instead of
reconnecting every time; a broken connection is discarded and rebuilt
transparently. Set a server's `pool_size` to 0 to fall back to a fresh
one-shot connection per call. Tool schemas are cached after the first
successful list_tools call.

Pooling and circuit-breaking themselves live in mcp_connection_pool.py —
this file owns settings resolution, tool discovery/caching, and transport
construction (stdio subprocess vs. HTTP session), and hands each server's
ServerConnectionPool a `build` callable plus the session operation to run.
"""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager, AsyncExitStack
from typing import Optional, Any

from services.mcp_connection_pool import MCPConnection, ServerConnectionPool
from utils.text_utils import mask_api_key

logger = logging.getLogger(__name__)

_instance: Optional["MCPClientManager"] = None

# Sentinel for "caller passed no fallback" — distinct from any real config value.
_UNSET = object()

# Minimal safe environment to pass to stdio subprocesses.
# We intentionally do NOT forward the full process environment to avoid
# leaking API keys, database credentials, and other secrets to MCP server
# subprocesses. Only PATH/HOME/USER/TMPDIR (needed by npx, uvx, etc.) plus
# any keys explicitly listed in the server's 'env:' config are forwarded.
_SAFE_ENV_KEYS = {"PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "TEMP", "TMP",
                  "LANG", "LC_ALL", "LC_CTYPE", "SHELL", "TERM"}


_PROTOCOL_MODES = ("auto", "legacy")


def _coerce_protocol(value: Any) -> str:
    """Coerce a `protocol` setting; an unknown value raises so _coerce falls
    back to the next level down with a warning."""
    mode = str(value).strip().lower()
    if mode not in _PROTOCOL_MODES:
        raise ValueError(f"protocol must be one of {_PROTOCOL_MODES}")
    return mode


def _compat_attr(obj: Any, snake_name: str, camel_name: str, default: Any = None) -> Any:
    """Read `snake_name` (MCP 2.x) off `obj`, falling back to `camel_name`
    (MCP 1.x) — the SDK renamed several fields to snake_case, and this lets
    deployments on either version work without a hard dependency bump."""
    value = getattr(obj, snake_name, None)
    return value if value is not None else getattr(obj, camel_name, default)


def get_mcp_client_manager(config: dict[str, Any]) -> Optional["MCPClientManager"]:
    """Return the singleton MCPClientManager, or None if MCP is not enabled."""
    global _instance
    if _instance is None:
        mcp_config = config.get("mcp_clients", {})
        if mcp_config.get("enabled", False):
            _instance = MCPClientManager(mcp_config, runtime_config=config)
    return _instance


async def reload_mcp_client_manager(config: dict[str, Any]) -> Optional["MCPClientManager"]:
    """Rebuild the singleton from `config`, returning the new manager (or None
    if MCP is now disabled).

    Safe to call while requests are in flight: consumers re-fetch the manager
    per request and only hold a local reference for the duration of one tool
    loop. The outgoing manager's pooled connections are drained (idle ones
    closed, in-flight ones closed on release) before being discarded, so
    replacing the singleton never leaks subprocesses or open sockets.
    """
    global _instance
    outgoing_manager, _instance = _instance, None
    if outgoing_manager is not None:
        await outgoing_manager.aclose()
    mcp_config = config.get("mcp_clients", {})
    _instance = (
        MCPClientManager(mcp_config, runtime_config=config)
        if mcp_config.get("enabled", False) else None
    )
    return _instance


def get_current_mcp_client_manager() -> Optional["MCPClientManager"]:
    """Return the singleton if one already exists, without creating one.

    Unlike get_mcp_client_manager, never constructs a manager from config —
    callers that need to distinguish "no manager yet" from "manager exists"
    (e.g. to decide whether an update can be scoped to one server) use this.
    """
    return _instance


class MCPClientManager:
    """
    Connects to configured MCP servers, caches their tool schemas, and
    executes tool calls.
    """

    # Settings that may appear at the mcp_clients level (as defaults) and be
    # overridden per server entry: key -> (coercion, hardcoded default).
    _OVERRIDABLE: dict[str, Any] = {
        "tool_timeout": (int, 30),
        # Servers that are unavailable during startup remain retryable.  A
        # retry is triggered by the next request after this interval, so a
        # temporary remote MCP outage does not require restarting ORBIT. Also
        # governs how long the connection-pool circuit breaker stays open
        # after a failed connection attempt.
        "discovery_retry_interval": (lambda v: max(0, int(v)), 30),
        # Discovery is only protocol negotiation (server/discover, or the
        # initialize handshake) + tools/list, so it gets a much tighter budget
        # than tool_timeout (which is sized for real tool work).  This bounds
        # how long a request can stall on an unreachable server.
        "discovery_timeout": (int, 5),
        # Protocol negotiation. "auto" probes `server/discover` (2026-07-28)
        # and falls back to the `initialize` handshake when the server rejects
        # the probe. "legacy" skips the probe and sends `initialize` directly —
        # needed for a server that ignores the probe without replying, since
        # the SDK waits 10s for it, longer than discovery_timeout.
        "protocol": (_coerce_protocol, "auto"),
        "max_tool_iterations": (int, 5),
        # Cap on tool result text injected into the model context (not just
        # preview). Prevents unbounded context growth and limits
        # prompt-injection surface area.
        "tool_result_max_chars": (int, 8000),
        # Defense-in-depth gate for opportunistic (non-skill) tool calling.
        # Does not affect the explicit "mcp-agent" skill, which is governed
        # only by the global `enabled` flag.
        "allow_opportunistic": (bool, False),
        # Number of warm connections kept per server. 0 disables pooling:
        # every call opens and tears down its own one-shot connection.
        "pool_size": (lambda v: max(0, int(v)), 2),
        # Seconds a pooled connection may sit idle before it is discarded and
        # rebuilt on next use. 0 means never evict for idleness.
        "pool_idle_timeout": (lambda v: max(0, int(v)), 300),
    }

    # Per-server keys that are not settings (transport/identity/lifecycle).
    _SERVER_KEYS = {
        "name", "enabled", "transport", "command", "args", "env",
        "url", "headers", "auth",
    }

    def __init__(
        self,
        mcp_config: dict[str, Any],
        runtime_config: Optional[dict[str, Any]] = None,
    ):
        self._runtime_config = runtime_config
        servers_list = mcp_config.get("servers") or []
        self._server_configs: dict[str, dict[str, Any]] = {
            s["name"]: s for s in servers_list if s.get("enabled", True)
        }
        # mcp_clients-level values act as defaults for every server; each
        # server entry may override any of them.
        self._defaults: dict[str, Any] = {
            key: self._coerce(key, mcp_config[key])
            for key in self._OVERRIDABLE
            if key in mcp_config
        }
        self._warn_unknown_server_keys()

        # cache: server_name -> list of OpenAI-format tool dicts
        self._tools_cache: dict[str, list[dict[str, Any]]] = {}
        # server_name -> the MCP protocol version the last successful
        # connection negotiated ("2026-07-28", or a handshake-era version such
        # as "2025-11-25" when the server fell back). Admin-panel visibility.
        self._server_protocol_versions: dict[str, str] = {}
        # server_name -> the free-text `instructions` the server returned at
        # MCP `server/discover` or `initialize` (server-authored guidance for the whole toolset,
        # separate from any one tool's description). Admin-panel/diagnostic
        # visibility only — third-party server content, so it is never fed
        # into a model prompt or otherwise used for tool-use decisions.
        self._server_instructions: dict[str, str] = {}
        # server_name -> {namespaced_tool_name: {hint_name: value}}, the
        # optional per-tool `annotations` (title/read-only/destructive/
        # idempotent/open-world hints) a server may attach to a Tool. Same
        # admin-panel-only, untrusted-hint treatment as _server_instructions
        # above — the spec itself warns these are unverified and must not
        # drive tool-use decisions, so they never reach _to_openai_tool.
        self._tool_annotations: dict[str, dict[str, dict[str, Any]]] = {}
        # namespaced_tool_name -> its OpenAI-format tool dict, for O(1)
        # _validate_arguments lookup instead of a per-server linear scan.
        # Lazily rebuilt from _tools_cache — see _ensure_derived_caches.
        self._tool_schema_index: dict[str, dict[str, Any]] = {}
        # Flattened, unfiltered view of _tools_cache's values. Lazily rebuilt
        # as one new list (never mutated in place) so a concurrent
        # get_all_tools() snapshot never observes a partially-rebuilt list.
        # get_all_tools reads this instead of rebuilding the flatten on every
        # call, then applies its allowed_servers/opportunistic_only filter
        # (cheap) uncached.
        self._flattened_tools_cache: Optional[list[dict[str, Any]]] = None
        # True whenever _tools_cache may have changed since the derived
        # caches above were last built. Set on every _tools_cache mutation;
        # cleared by _ensure_derived_caches.
        self._derived_caches_dirty = True
        # id() of _tools_cache as of the last derived-cache rebuild.
        # _ensure_derived_caches also rebuilds when this no longer matches
        # the live _tools_cache, so a wholesale reassignment of _tools_cache
        # (a new dict object, e.g. by a test or by refresh_tool_cache())
        # is caught even if it didn't go through an instrumented mutation
        # site that sets _derived_caches_dirty.
        self._tools_cache_identity: Optional[int] = None
        self._cache_lock = asyncio.Lock()
        self._cache_populated = False
        # server_name -> pool of warm connections + its circuit breaker.
        # Created lazily on first discovery/connection.
        self._pools: dict[str, ServerConnectionPool] = {}

    def _coerce(self, key: str, value: Any, fallback: Any = _UNSET) -> Any:
        """Coerce a configured value, falling back one level down the
        precedence chain (server → mcp_clients default → hardcoded) if it is
        unusable, rather than skipping straight to the hardcoded default."""
        coerce, default = self._OVERRIDABLE[key]
        if fallback is _UNSET:
            fallback = default
        try:
            return coerce(value)
        except (TypeError, ValueError):
            logger.warning(
                "Invalid value %r for MCP setting '%s'; using %r instead",
                value, key, fallback,
            )
            return fallback

    def _warn_unknown_server_keys(self) -> None:
        """Flag per-server keys that are neither transport config nor a known
        overridable setting — a typo there would otherwise fail silently."""
        known = self._SERVER_KEYS | set(self._OVERRIDABLE)
        for name, cfg in self._server_configs.items():
            unknown = sorted(set(cfg) - known)
            if unknown:
                logger.warning(
                    "MCP server '%s': unrecognized config key(s) %s — ignored",
                    name, ", ".join(unknown),
                )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def setting(self, server_name: str, key: str) -> Any:
        """Per-server value for `key` if present, else the mcp_clients-level
        default, else the hardcoded default."""
        server_config = self._server_configs.get(server_name) or {}
        default = self._defaults.get(key, self._OVERRIDABLE[key][1])
        if key in server_config:
            # An unusable per-server override falls back to the admin's
            # mcp_clients-level value, not past it to the hardcoded default.
            return self._coerce(key, server_config[key], fallback=default)
        return default

    def protocol_for(self, server_config: dict[str, Any]) -> str:
        """`protocol` for this connection, read from the config actually being
        dialed: the admin test-connection passes an unsaved entry that isn't
        in _server_configs, so setting() alone would miss its value. Also used
        by `orbit mcp login`, so the CLI negotiates exactly as the server."""
        default = self.setting(server_config.get("name", ""), "protocol")
        if "protocol" in server_config:
            return self._coerce("protocol", server_config["protocol"], fallback=default)
        return default

    def is_reachable(self, server_name: str) -> bool:
        """Whether the server's circuit breaker is currently closed (i.e. not
        marked as failed). Servers never discovered yet are reported reachable."""
        pool = self._pools.get(server_name)
        return pool is None or pool.is_reachable()

    def server_protocol_version(self, server_name: str) -> str | None:
        """The protocol version the last successful connection to this server
        negotiated, or None if it has never connected."""
        return self._server_protocol_versions.get(server_name)

    def server_instructions(self, server_name: str) -> Optional[str]:
        """The server's self-described `instructions` from MCP `server/discover` or `initialize`,
        if any connection has negotiated one. Admin-panel display only — see
        the field comment on `_server_instructions`."""
        return self._server_instructions.get(server_name)

    def tool_annotations(self, namespaced_name: str) -> Optional[dict[str, Any]]:
        """The optional hint annotations (title/read-only/destructive/
        idempotent/open-world) a server attached to one tool, if any.
        Admin-panel display only — see the field comment on
        `_tool_annotations`."""
        server_name = namespaced_name.split("__", 1)[0]
        return self._tool_annotations.get(server_name, {}).get(namespaced_name)

    def opportunistic_servers(
        self, allowed_servers: Optional[list[str]] = None
    ) -> list[str]:
        """Enabled servers that opted into opportunistic (non-skill) tool
        calling, intersected with the adapter's mcp_servers allowlist."""
        return [
            name for name in self._server_configs
            if (not allowed_servers or name in allowed_servers)
            and self.setting(name, "allow_opportunistic")
        ]

    def max_tool_iterations_for(self, server_names) -> int:
        """Iteration budget for a request touching `server_names`: the most
        permissive participating server wins. Falls back to the configured
        default when no server is known."""
        budgets = [
            self.setting(name, "max_tool_iterations")
            for name in server_names
            if name in self._server_configs
        ]
        if budgets:
            return max(budgets)
        return self._defaults.get(
            "max_tool_iterations", self._OVERRIDABLE["max_tool_iterations"][1]
        )

    @staticmethod
    def servers_in_tools(tools: list[dict[str, Any]]) -> set:
        """Server names participating in a tool list, from the '<server>__<tool>'
        namespacing — lets callers resolve per-server settings from tools alone."""
        names = set()
        for tool in tools:
            fn_name = tool.get("function", {}).get("name", "")
            if "__" in fn_name:
                names.add(fn_name.split("__", 1)[0])
        return names

    async def get_all_tools(
        self,
        allowed_servers: Optional[list[str]] = None,
        opportunistic_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Return all cached tools as OpenAI-format tool dicts."""
        await self._ensure_cache_populated()
        # Rebuild (if stale) and read the flattened-cache reference in one
        # locked step — a refresh publishes a whole new list rather than
        # mutating this one in place, so the reference can be iterated
        # afterward without the lock without ever mixing pre-/post-refresh
        # tools.
        async with self._cache_lock:
            self._ensure_derived_caches()
            flattened = self._flattened_tools_cache or []
        if not allowed_servers and not opportunistic_only:
            # A copy, not the cached reference — callers have historically
            # gotten a freshly-built list here and some mutate it in place
            # (e.g. pop()/append() while assembling a request); handing back
            # the cache itself would let that mutation corrupt every
            # subsequent get_all_tools() result until the next refresh.
            return list(flattened)
        tools = []
        for tool in flattened:
            fn_name = tool.get("function", {}).get("name", "")
            server_name = fn_name.split("__", 1)[0] if "__" in fn_name else ""
            if allowed_servers and server_name not in allowed_servers:
                continue
            if opportunistic_only and not self.setting(server_name, "allow_opportunistic"):
                continue
            tools.append(tool)
        return tools

    async def call_tool(
        self, namespaced_name: str, arguments: dict[str, Any]
    ) -> str:
        """
        Call a tool identified by '<server_name>__<tool_name>'.

        Validates required parameters against the cached schema before spawning
        a subprocess, so missing-argument errors are caught cheaply and the
        model receives a precise error message it can act on immediately.

        Returns the result as a string capped at tool_result_max_chars.
        """
        if "__" not in namespaced_name:
            raise ValueError(
                f"Invalid namespaced tool name '{namespaced_name}'. "
                "Expected '<server>__<tool>'."
            )
        server_name, tool_name = namespaced_name.split("__", 1)
        server_config = self._server_configs.get(server_name)
        if not server_config:
            raise ValueError(
                f"Unknown MCP server '{server_name}'. "
                f"Known: {list(self._server_configs.keys())}"
            )

        # Validate required arguments against the cached schema — avoids
        # spinning up a subprocess only to get a validation error back.
        validation_error = self._validate_arguments(namespaced_name, arguments)
        if validation_error:
            logger.warning("Pre-call validation failed for '%s': %s", namespaced_name, validation_error)
            return f"Tool error: {validation_error}"

        tool_timeout = self.setting(server_name, "tool_timeout")
        try:
            result = await asyncio.wait_for(
                self._call_tool_on_server(server_config, tool_name, arguments),
                timeout=tool_timeout,
            )
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"MCP tool call '{namespaced_name}' timed out after {tool_timeout}s"
            )
        # Cap result size before it enters the model context.
        max_chars = self.setting(server_name, "tool_result_max_chars")
        if len(result) > max_chars:
            logger.warning(
                "MCP tool '%s' result truncated from %d to %d chars",
                namespaced_name, len(result), max_chars,
            )
            result = result[:max_chars] + "\n[...result truncated]"
        return result

    def _validate_arguments(
        self, namespaced_name: str, arguments: dict[str, Any]
    ) -> Optional[str]:
        """
        Check that all required parameters are present for the given tool.

        Returns an error string describing what is missing, or None if valid.
        The error is phrased to be actionable for the model on its next attempt.
        """
        self._ensure_derived_caches()
        tool_schema = self._tool_schema_index.get(namespaced_name)
        if not tool_schema:
            return None  # Schema not cached yet — let the server validate

        params = tool_schema.get("function", {}).get("parameters", {})
        required = params.get("required", [])
        properties = params.get("properties", {})

        missing = [p for p in required if p not in arguments or arguments[p] is None]
        if not missing:
            return None

        # Build a helpful message: name each missing param and its expected type
        details = []
        for p in missing:
            prop = properties.get(p, {})
            ptype = prop.get("type", "string")
            desc = prop.get("description", "")
            details.append(f"'{p}' ({ptype}){': ' + desc if desc else ''}")

        return (
            f"Missing required parameter(s) for {namespaced_name}: "
            + ", ".join(details)
            + ". Please retry with all required arguments."
        )

    # ------------------------------------------------------------------
    # Tool cache
    # ------------------------------------------------------------------

    async def update_server(self, name: str, entry: Optional[dict[str, Any]]) -> None:
        """Add, replace, or remove one server's config on this live instance.

        `entry=None` (or a disabled entry) removes the server: subsequent
        calls to it fail via call_tool's "Unknown MCP server" check, exactly
        as if it had never been configured. Any cached tools/failure state and
        pooled connections for the server are dropped so it cannot linger in
        get_all_tools() after removal. Callers should follow with
        refresh_tool_cache([name]) to re-dial when the server is still enabled.
        """
        async with self._cache_lock:
            self._tools_cache.pop(name, None)
            self._server_instructions.pop(name, None)
            self._server_protocol_versions.pop(name, None)
            self._tool_annotations.pop(name, None)
            self._derived_caches_dirty = True
            if entry is None or not entry.get("enabled", True):
                self._server_configs.pop(name, None)
            else:
                self._server_configs[name] = entry
        await self._drain_pool(name)
        self._warn_unknown_server_keys()

    async def refresh_tool_cache(self, server_names: Optional[list[str]] = None) -> None:
        """Discard cached schemas and re-dial servers.

        With server_names omitted, re-dials every enabled server. With a
        specific list, only those servers' caches are touched — other
        configured servers keep their live tool cache and failure state,
        so an edit to one server never forces an unrelated one to redial.
        """
        if server_names is None:
            async with self._cache_lock:
                self._tools_cache = {}
                self._derived_caches_dirty = True
                for pool in self._pools.values():
                    pool.reset_breaker()
                self._cache_populated = False
            await self._ensure_cache_populated()
            return

        names = [n for n in server_names if n in self._server_configs]
        if not names:
            return
        async with self._cache_lock:
            for name in names:
                self._tools_cache.pop(name, None)
                self._pool_for(name).reset_breaker()
            self._derived_caches_dirty = True
            await asyncio.gather(*(self._discover_server(n) for n in names))
            self._cache_populated = True
        self._warn_tool_skill_catalog_overflow()

    async def _ensure_cache_populated(self) -> None:
        async with self._cache_lock:
            if self._cache_populated and not self._any_server_marked_failed():
                return

            # On first discovery, try every enabled server. After that, only
            # retry servers whose prior discovery failed and whose breaker
            # allows a retry now; healthy tool caches remain usable while
            # another server recovers.
            if not self._cache_populated:
                server_names = list(self._server_configs.keys())
            else:
                server_names = [
                    name for name in sorted(self._server_configs)
                    if self._pool_for(name).should_retry_discovery()
                ]
                if not server_names:
                    return

            # Dial concurrently so the worst case is one discovery_timeout
            # rather than one per unreachable server.
            await asyncio.gather(*(self._discover_server(n) for n in server_names))
            self._cache_populated = True
            self._derived_caches_dirty = True
            self._warn_tool_skill_catalog_overflow()

    def _warn_tool_skill_catalog_overflow(self) -> None:
        """Re-emit static surfaced-set diagnostics after tool discovery."""
        if self._runtime_config is None:
            return
        try:
            from services.tool_skill_service import (
                get_tool_skill_registry,
                warn_catalog_overflow,
            )
            registry = get_tool_skill_registry(self._runtime_config)
            warn_catalog_overflow(self._runtime_config, registry, self)
        except Exception as exc:  # noqa: BLE001 - diagnostic only; must not affect discovery outcome
            # Discovery succeeded; a diagnostic must not change that outcome.
            logger.debug("Could not evaluate tool-skill catalog overflow: %s", exc)

    def _any_server_marked_failed(self) -> bool:
        return any(not p.is_reachable() for p in self._pools.values())

    def _ensure_derived_caches(self) -> None:
        """Rebuild the flattened tool list and per-tool schema index from
        _tools_cache if either might be stale. Both are published as brand
        new objects in one atomic assignment each — never mutated in place —
        so a concurrent reader never observes a partially-rebuilt cache.
        Callers touching _tools_cache should hold _cache_lock; this method
        itself does not (it's also called from the unlocked, sync
        _validate_arguments)."""
        if not self._derived_caches_dirty and id(self._tools_cache) == self._tools_cache_identity:
            return
        self._flattened_tools_cache = [
            tool for tools in self._tools_cache.values() for tool in tools
        ]
        self._tool_schema_index = {
            tool["function"]["name"]: tool for tool in self._flattened_tools_cache
        }
        self._derived_caches_dirty = False
        self._tools_cache_identity = id(self._tools_cache)

    async def _discover_server(self, server_name: str) -> None:
        """List tools on one server, recording it as failed on any error.

        Breaker success/failure is recorded once, centrally, by the
        ServerConnectionPool that `_list_tools_on_server` goes through — not
        here, to avoid recording the same outcome twice.
        """
        try:
            tools = await asyncio.wait_for(
                self._list_tools_on_server(self._server_configs[server_name]),
                timeout=self.setting(server_name, "discovery_timeout"),
            )
            self._tools_cache[server_name] = [
                self._to_openai_tool(server_name, t) for t in tools
            ]
            self._tool_annotations[server_name] = {
                name: annotations
                for name, annotations in (
                    (f"{server_name}__{t.name}", self._extract_annotations(t)) for t in tools
                )
                if annotations
            }
            logger.info("MCP server '%s': discovered %d tools", server_name, len(tools))
        except TimeoutError:
            # In "auto" mode a handshake-era server that ignores the
            # `server/discover` probe (never replies) can't connect inside
            # this budget: the SDK waits 10s for the probe before falling
            # back to `initialize`. Name the fix, since nothing else points
            # at it.
            hint = (
                " If this server ignores the 2026-07-28 `server/discover` probe, set "
                "`protocol: legacy` on its mcp_clients.yaml entry."
                if self.setting(server_name, "protocol") == "auto" else ""
            )
            logger.warning(
                "MCP server '%s': tool discovery timed out after %ss.%s",
                server_name, self.setting(server_name, "discovery_timeout"), hint,
            )
            self._tools_cache[server_name] = []
            self._tool_annotations[server_name] = {}
        except Exception as exc:  # noqa: BLE001 - MCP SDK collapses transport errors into one generic type
            # The MCP SDK's Streamable HTTP transport collapses every non-2xx
            # response into the same generic JSON-RPC error ("Server returned
            # an error response"), discarding the actual status code/body —
            # so this message alone can't distinguish a 401 from a 500. The
            # real HTTP exchange is logged separately by _log_http_response
            # (attached to the connection's http client) at the moment the
            # bad response is received; point admins there instead of trying
            # to recover status details from `exc`, which no longer has them.
            logger.warning(
                "MCP server '%s': failed to list tools (%s): %s — enable DEBUG "
                "logging for '%s' to see the raw HTTP request/response",
                server_name, type(exc).__name__, exc, __name__,
            )
            self._tools_cache[server_name] = []
            self._tool_annotations[server_name] = {}

    # ------------------------------------------------------------------
    # Low-level transport helpers
    # ------------------------------------------------------------------

    def _pool_for(self, server_name: str) -> ServerConnectionPool:
        pool = self._pools.get(server_name)
        if pool is None:
            pool = ServerConnectionPool(
                pool_size=self.setting(server_name, "pool_size"),
                idle_timeout=self.setting(server_name, "pool_idle_timeout"),
                breaker_recovery_timeout=self.setting(server_name, "discovery_retry_interval"),
            )
            self._pools[server_name] = pool
        return pool

    async def _drain_pool(self, server_name: str) -> None:
        """Close a server's idle connections and flag in-flight ones to close
        on release, then drop the pool (and its breaker) so a future call
        rebuilds both fresh."""
        pool = self._pools.pop(server_name, None)
        if pool is not None:
            await pool.drain()

    async def aclose(self) -> None:
        """Drain every server's pool. Called before this manager is replaced
        (e.g. on a full config reload) so its connections are not leaked."""
        pools = list(self._pools.values())
        self._pools = {}
        await asyncio.gather(*(p.drain() for p in pools), return_exceptions=True)

    async def _create_connection(self, server_config: dict[str, Any]) -> MCPConnection:
        """Build and connect a new MCP client that stays open until its stack
        is closed (i.e. does not tear down when this call returns).

        The connection is an `mcp.client.Client`: in "auto" mode it probes
        `server/discover` (2026-07-28) and falls back to the `initialize`
        handshake; in "legacy" mode it sends `initialize` directly (see the
        `protocol` setting). ORBIT still builds the transport itself, so its
        HTTP hooks, OAuth provider and stdio env scrubbing stay on the wire
        path. `Client.call_tool` also recovers from a 2026-07-28
        HEADER_MISMATCH by re-listing tools, which a pooled connection that
        never ran `tools/list` itself relies on."""
        from mcp.client import Client

        server_name = server_config.get("name", "")
        transport = server_config.get("transport", "stdio")
        stack = AsyncExitStack()
        oauth_storage = None
        oauth_had_valid_token = False
        # Tracks whether this connection attempt actually saw the server
        # issue a 401 — i.e. the endpoint demonstrably checks credentials
        # (as opposed to one that accepts discovery/`tools/list`
        # unauthenticated regardless of what's sent, per the CLI login
        # flow's own note on this). Only this positive signal can confirm a
        # previously recorded refresh_rejected is now resolved; a bare
        # successful handshake against an endpoint that never challenges the
        # request proves nothing about the credential itself.
        oauth_401_observed = {"value": False}
        try:
            if transport == "stdio":
                from mcp.client.stdio import stdio_client, StdioServerParameters

                # Start from a minimal safe environment (PATH, HOME, etc.)
                # rather than forwarding the full process env, which would
                # expose all API keys and credentials to the subprocess.
                env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV_KEYS}
                for key, val in (server_config.get("env") or {}).items():
                    # Expand ${VAR} references for explicitly configured keys only.
                    env[key] = os.path.expandvars(str(val)) if isinstance(val, str) else str(val)

                params = StdioServerParameters(
                    command=server_config["command"],
                    args=server_config.get("args") or [],
                    env=env,
                )
                client_transport = stdio_client(params)

            elif transport == "http":
                from mcp.client.streamable_http import streamable_http_client
                from mcp.shared._httpx_utils import create_mcp_http_client

                url = server_config.get("url", "")
                headers = self._expand_headers(server_config)
                # MCP Streamable HTTP requires both JSON and SSE content types.
                headers.setdefault("Accept", "application/json, text/event-stream")
                oauth_result = await self._build_oauth_provider(server_name, server_config, url)
                auth_provider = None
                oauth_access_token_before: Optional[str] = None
                if oauth_result is not None:
                    auth_provider, oauth_storage, oauth_had_valid_token = oauth_result
                    if auth_provider.context.current_tokens is not None:
                        oauth_access_token_before = auth_provider.context.current_tokens.access_token
                # Use create_mcp_http_client so the client inherits MCP defaults:
                # follow_redirects=True, 30s general timeout, 300s SSE read timeout.
                http_client = await stack.enter_async_context(
                    create_mcp_http_client(headers=headers, auth=auth_provider)
                )
                # The MCP SDK swallows the real status/body of a failed HTTP
                # exchange into a generic error (see the comment in
                # _discover_server), so attach our own hooks here — this is
                # the only place the actual request/response is visible.
                response_hooks = [*http_client.event_hooks.get("response", []), self._log_http_response(server_name)]
                if oauth_storage is not None:
                    # Only a 401 from the MCP resource endpoint itself proves
                    # the server actually checked and rejected our token (and
                    # that a subsequent success is therefore real proof of a
                    # fix). OAuthClientProvider.async_auth_flow yields its
                    # token-refresh and metadata-discovery requests through
                    # this same httpx client too — a 401 from the token
                    # endpoint (a failed refresh) must not count, or a failed
                    # refresh followed by an endpoint that allows anonymous
                    # discovery/`initialize` would be wrongly treated as proof
                    # the credential now works.
                    _resource_url = url.rstrip("/")

                    async def _observe_oauth_401(response, _flag=oauth_401_observed, _resource_url=_resource_url) -> None:
                        if response.status_code == 401 and str(response.request.url).rstrip("/") == _resource_url:
                            _flag["value"] = True
                    response_hooks.append(_observe_oauth_401)
                http_client.event_hooks = {
                    "request": [*http_client.event_hooks.get("request", []),
                                self._log_http_request(server_name)],
                    "response": response_hooks,
                }
                client_transport = streamable_http_client(url, http_client=http_client)

            else:
                raise ValueError(
                    f"Unsupported MCP transport '{transport}'. Use 'stdio' or 'http'."
                )

            # cache=None: ORBIT owns tool-schema caching (refresh_tool_cache
            # must always reach the server), so opt out of the SDK's
            # ttlMs-driven response cache.
            client = await stack.enter_async_context(
                Client(client_transport, mode=self.protocol_for(server_config), cache=None)
            )
            self._record_server_instructions(server_name, client.instructions)
            self._server_protocol_versions[server_name] = client.protocol_version
        except BaseException as exc:
            await stack.aclose()
            oauth_exc = self._find_oauth_error(exc)
            if oauth_exc is not None:
                # Raised when OAuthClientProvider has no usable (or
                # refreshable) token and was built with no redirect/callback
                # handler (the server never pops a browser itself) — covers
                # both "never logged in" and "refresh_token was revoked" —
                # see _build_oauth_provider. streamable_http_client runs
                # requests inside an anyio task group, so this can arrive
                # wrapped in a BaseExceptionGroup rather than directly.
                if oauth_storage is not None and oauth_had_valid_token:
                    # A token existed and matched the current fingerprint
                    # (otherwise _build_oauth_provider's pre-warm would
                    # already have cleared it and recorded
                    # fingerprint_mismatch) but the connection attempt still
                    # failed for an OAuth reason — the refresh token was
                    # rejected/revoked. A "no token at all" failure (first
                    # login never run) is not recorded as an error.
                    await oauth_storage.set_last_error("refresh_rejected")
                logger.warning(
                    "MCP server '%s': OAuth login required or refresh failed "
                    "(%s) — run: ./bin/orbit.sh mcp login %s",
                    server_name, oauth_exc, server_name,
                )
                raise RuntimeError(
                    f"MCP server '{server_name}' requires OAuth login — "
                    f"run: ./bin/orbit.sh mcp login {server_name}"
                ) from exc
            raise

        if oauth_storage is not None and oauth_had_valid_token:
            # Only a completed handshake against a token that actually
            # existed and matched the current fingerprint proves that
            # credential still works — never clear last_error from the
            # pre-warm path alone, and not just because the handshake
            # happened to succeed (some OAuth-configured MCP endpoints allow
            # unauthenticated discovery/`initialize`, so a successful connection
            # with no valid/matching token on hand proves nothing about
            # credentials and must not erase a recorded fingerprint_mismatch
            # or refresh_rejected).
            previous_error = await oauth_storage.get_last_error()
            # See _should_clear_oauth_last_error for exactly what counts as
            # proof when previous_error is refresh_rejected specifically.
            oauth_access_token_after = (
                auth_provider.context.current_tokens.access_token
                if oauth_result is not None and auth_provider.context.current_tokens is not None
                else None
            )
            # A failed refresh calls context.clear_tokens(), so the access
            # token also "changes" (to None) on that path — require the new
            # token to be a real, present value, not just different from
            # before, or a failed refresh followed by an endpoint that
            # accepts anonymous discovery/`initialize` would be misread as proof.
            token_was_refreshed = (
                oauth_access_token_after is not None and oauth_access_token_after != oauth_access_token_before
            )
            if self._should_clear_oauth_last_error(
                previous_error, observed_401=oauth_401_observed["value"], token_was_refreshed=token_was_refreshed,
            ):
                await oauth_storage.clear_last_error()

        return MCPConnection(session=client, stack=stack)

    @staticmethod
    def _should_clear_oauth_last_error(
        previous_error: Optional[dict[str, Any]], *, observed_401: bool, token_was_refreshed: bool,
    ) -> bool:
        """Whether a successful handshake (with a token that existed and
        matched the current fingerprint) is enough to clear `previous_error`.

        `refresh_rejected` specifically means "the server previously
        rejected this exact credential" — clearing it needs positive proof
        the server actually checked and accepted credentials this time, not
        just a silent 200 that an endpoint accepting unauthenticated
        requests would produce regardless (per the CLI login flow's own
        note that discovery/tools-list don't require auth on every
        provider). Either of two signals counts as proof: the server issued
        a 401 that this attempt recovered from (`observed_401`), or the
        access token actually changed (`token_was_refreshed` — a refresh
        round-trip to the authorization server succeeded; it would only
        ever reject, not silently no-op). `fingerprint_mismatch`/None don't
        need this stronger bar: a fingerprint mismatch already implies no
        token survived to reach this call at all (the caller only invokes
        this when a valid, matching token existed), and no recorded error
        needs no proof to stay cleared.
        """
        if previous_error is None or previous_error.get("code") != "refresh_rejected":
            return True
        return observed_401 or token_was_refreshed

    @asynccontextmanager
    async def _open_session(self, server_config: dict[str, Any]):
        """Async context manager that yields a connected `mcp.client.Client` for
        a single one-shot use, torn down on exit. Used directly by callers
        that opt out of pooling (pool_size: 0)."""
        conn = await self._create_connection(server_config)
        try:
            yield conn.session
        finally:
            await conn.close()

    async def _list_tools_on_server(self, server_config: dict[str, Any]) -> list:
        """List tools on one server, via a pooled connection when enabled.

        Discovery gets one transparent retry: a just-started subprocess or a
        transient HTTP handshake should not make the admin panel require a
        second manual ping before it can show the server as connected.
        """
        server_name = server_config.get("name", "")

        async def op(session):
            result = await session.list_tools()
            return result.tools

        return await self._pool_for(server_name).run(
            lambda: self._create_connection(server_config), op, retries=1
        )

    async def _call_tool_on_server(
        self, server_config: dict[str, Any], tool_name: str, arguments: dict[str, Any]
    ) -> str:
        """Call a tool, via a pooled connection when enabled. Retries once,
        transparently rebuilding the connection, if the first attempt fails."""
        server_name = server_config.get("name", "")

        async def op(session):
            return await session.call_tool(tool_name, arguments=arguments)

        result = await self._pool_for(server_name).run(
            lambda: self._create_connection(server_config), op, retries=1
        )

        # MCP 2 Python models use snake_case; MCP 1 used camelCase. Avoid
        # treating a mock/dynamic attribute as truthy when testing the
        # compatibility fallback by accepting only a real boolean here.
        is_error = getattr(result, "is_error", None)
        if not isinstance(is_error, bool):
            is_error = getattr(result, "isError", False)
        if is_error:
            # Return the server's own error message (safe — it came from the MCP
            # server itself, not from an internal exception). The model receives
            # this and can reason about it (e.g. retry with corrected arguments).
            content_text = self._extract_text_content(result)
            logger.warning("MCP tool '%s' returned isError=True: %s", tool_name, content_text[:200])
            return f"Tool error: {content_text}"

        return self._extract_text_content(result)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    # Header names that commonly carry a credential — matched by substring,
    # case-insensitively, so a deployment's own header (e.g. "X-My-Api-Key")
    # is caught without needing an exhaustive exact-name list.
    _SENSITIVE_HEADER_HINTS = ("authorization", "cookie", "token", "secret", "key", "auth")
    # Prefix of the per-argument headers the SDK sends on 2026-07-28
    # `tools/call` requests (mcp.shared.inbound.MCP_PARAM_HEADER_PREFIX).
    _MIRRORED_ARGUMENT_HEADER_PREFIX = "mcp-param-"

    @classmethod
    def _header_display_value(cls, name: str, value: str) -> str:
        """Mask a header value if its name looks sensitive — first/last 4
        characters plus a length, e.g. 'Bear...k123 (len=41)', enough to
        confirm against a working `curl` call (same token, same length, no
        stray whitespace) without ever logging the secret itself."""
        lname = name.lower()
        if lname.startswith(cls._MIRRORED_ARGUMENT_HEADER_PREFIX):
            # 2026-07-28 mirrors `x-mcp-header` tool arguments into these
            # headers. They are tool-call data (possibly private, whatever
            # the parameter is called), not transport config: keep the name
            # for diagnosis, never the value or any part of it.
            return f"<redacted tool argument, len={len(str(value))}>"
        if any(hint in lname for hint in cls._SENSITIVE_HEADER_HINTS):
            return mask_api_key(str(value), show_both=True)
        return value

    @classmethod
    def _log_http_request(cls, server_name: str):
        """Build an httpx request event hook that logs the outgoing request
        at DEBUG — method, URL, and every header (secrets masked to their
        boundary characters, never in full) — so a "works with curl, fails
        from ORBIT" report can be diagnosed against what ORBIT actually
        sent."""
        async def hook(request) -> None:
            if not logger.isEnabledFor(logging.DEBUG):
                return
            headers_display = {
                name: cls._header_display_value(name, value)
                for name, value in request.headers.items()
            }
            logger.debug(
                "MCP server '%s': -> %s %s\n  headers: %s",
                server_name, request.method, request.url, headers_display,
            )
        return hook

    @classmethod
    def _log_http_response(cls, server_name: str):
        """Build an httpx response event hook that logs the real status code
        and a body snippet for any non-2xx response, at WARNING — this is
        the only point the actual HTTP failure (401, 403, 500, ...) is
        observable; the MCP SDK discards it once it wraps the response into
        a generic JSON-RPC error further up the stack."""
        async def hook(response) -> None:
            if response.is_success:
                if logger.isEnabledFor(logging.DEBUG):
                    logger.debug(
                        "MCP server '%s': <- %d %s", server_name,
                        response.status_code, response.request.url,
                    )
                return
            if 300 <= response.status_code < 400:
                # The SDK decides on a redirect (follow within the origin,
                # reject a cross-origin one) from its headers alone. Never
                # touch the body: reading even part of a slow one would
                # delay that decision just to log it.
                logger.warning(
                    "MCP server '%s': HTTP %d %s from %s %s — redirect to %s (body not read)",
                    server_name, response.status_code, response.reason_phrase,
                    response.request.method, response.request.url,
                    response.headers.get("location", "<no Location header>"),
                )
                return
            # Some non-2xx bodies carry an error the SDK acts on, and it
            # reads those in full with aread() (see _sdk_reads_error_body).
            # Read exactly those the same way: httpx caches the content, so
            # the SDK's read gets the same bytes. A partial read would leave
            # the stream consumed and break that handling (e.g. 2026-07-28's
            # HEADER_MISMATCH 400, which Client.call_tool recovers from).
            #
            # Every other body (e.g. the standalone SSE GET, where the SDK
            # checks only the status) gets a bounded read: a large or
            # slow-drip error body must not stall failure handling or be
            # buffered in full just to log 500 chars of it. Leaving those
            # streams partially consumed costs nothing.
            try:
                if cls._sdk_reads_error_body(response):
                    body = bytearray(await response.aread())
                else:
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=500):
                        body += chunk
                        if len(body) >= 500:
                            break
                encoding = response.encoding or "utf-8"
                snippet = bytes(body[:500]).decode(encoding, errors="replace")
            except Exception:  # noqa: BLE001 - best-effort diagnostic body read over an httpx stream
                snippet = "<body unavailable>"
            logger.warning(
                "MCP server '%s': HTTP %d %s from %s %s — response body: %s",
                server_name, response.status_code, response.reason_phrase,
                response.request.method, response.request.url, snippet,
            )
        return hook

    # Keys of an RFC 7591 client-metadata document, the body the SDK POSTs
    # to an OAuth dynamic-registration endpoint (OAuthClientMetadata).
    _CLIENT_REGISTRATION_KEYS = frozenset({
        "redirect_uris", "grant_types", "response_types", "token_endpoint_auth_method",
    })

    @classmethod
    def _sdk_reads_error_body(cls, response) -> bool:
        """Whether the MCP SDK reads this non-2xx response's body itself,
        decided from the request it answers (mirrors the SDK's handlers):

        - a JSON-RPC request, when the reply is JSON (streamable_http parses
          the JSON-RPC error);
        - an OAuth token request, form-encoded with `grant_type=` (the
          token-exchange handler reads the body for its error message);
        - an OAuth dynamic-registration request (the registration handler
          reads the body for OAuthRegistrationError).

        Everything else is status-only for the SDK.
        """
        request = response.request
        if request.method != "POST":
            return False
        try:
            content = request.content
        except Exception:  # noqa: BLE001 - a streamed request body can't be inspected; treat as status-only
            return False
        request_type = request.headers.get("content-type", "").lower()
        if request_type.startswith("application/x-www-form-urlencoded"):
            return b"grant_type=" in content
        if not request_type.startswith("application/json"):
            return False
        try:
            message = json.loads(content)
        except ValueError:
            return False
        if not isinstance(message, dict):
            return False
        if "method" in message and "id" in message:
            return response.headers.get("content-type", "").lower().startswith("application/json")
        return not cls._CLIENT_REGISTRATION_KEYS.isdisjoint(message)

    @staticmethod
    def _find_oauth_error(exc: BaseException):
        """Find an OAuthFlowError anywhere in `exc`, including nested inside
        a BaseExceptionGroup — streamable_http_client runs each request in
        an anyio task group, so an OAuth failure during connection setup
        often arrives wrapped in one rather than as a bare exception."""
        from mcp.client.auth.exceptions import OAuthFlowError

        if isinstance(exc, OAuthFlowError):
            return exc
        if isinstance(exc, BaseExceptionGroup):
            for sub in exc.exceptions:
                found = MCPClientManager._find_oauth_error(sub)
                if found is not None:
                    return found
        return None

    @staticmethod
    def _expand_headers(server_config: dict[str, Any]) -> dict[str, str]:
        """Build request headers from server config, expanding ${VAR} references.

        Authentication is configured as a normal ``Authorization`` header.
        """
        result: dict[str, str] = {}
        for k, v in (server_config.get("headers") or {}).items():
            result[k] = os.path.expandvars(str(v)) if isinstance(v, str) else str(v)
        return result

    @staticmethod
    async def _build_oauth_provider(server_name: str, server_config: dict[str, Any], url: str):
        """Build the OAuthClientProvider for a server's ``auth: {type: oauth2}``
        block, or return None if the server uses static headers instead.

        The provider is built with no redirect/callback handler: this process
        never pops a browser itself. If no usable token is on disk yet (an
        admin hasn't run ``mcp login``), the SDK raises OAuthFlowError on the
        first authenticated request, which _create_connection turns into a
        clear "run mcp login" error. Token refresh, once a token exists, is
        fully automatic via the stored refresh_token.
        """
        auth_cfg = server_config.get("auth") or {}
        if auth_cfg.get("type") != "oauth2":
            return None
        if server_config.get("headers"):
            raise ValueError(
                f"MCP server '{server_name}': 'headers' and 'auth' are mutually "
                "exclusive — use one or the other."
            )

        from mcp.client.auth import OAuthClientProvider
        from mcp.shared.auth import OAuthClientMetadata

        from services.mcp_oauth_token_storage import (
            FileTokenStorage,
            build_static_client_info,
            compute_fingerprint,
        )

        redirect_port = auth_cfg.get("redirect_port", 8765)
        scopes = auth_cfg.get("scopes") or []
        redirect_uris = [f"http://127.0.0.1:{redirect_port}/callback"]
        metadata = OAuthClientMetadata(
            redirect_uris=redirect_uris,
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope=" ".join(scopes) or None,
            client_name="ORBIT",
        )
        client_id = auth_cfg.get("client_id")
        fingerprint = compute_fingerprint(url, client_id, scopes, redirect_port)
        storage = FileTokenStorage(server_name, fingerprint=fingerprint)
        # Must run before any of the pre-warm reads below: a stored token
        # for a different identity (config changed, or a legacy
        # pre-fingerprint file) must never be loaded into the provider.
        await storage.check_and_apply_fingerprint()
        provider = OAuthClientProvider(
            server_url=url,
            client_metadata=metadata,
            storage=storage,
            redirect_handler=None,
            callback_handler=None,
        )

        # Pre-warm the provider's in-memory state from disk (plus the
        # configured static client_id, if any) rather than relying on the
        # SDK's own lazy _initialize(), for two reasons:
        #  1. _initialize() loads current_tokens but never calls
        #     update_token_expiry(), so a token restored after a process
        #     restart would otherwise be (wrongly) treated as permanently
        #     valid — see FileTokenStorage.get_token_expiry.
        #  2. _initialize() always sets client_info from `storage`, which
        #     would clobber a statically-configured client_id/client_secret
        #     with whatever (or nothing) was last persisted, defeating the
        #     opt-out of dynamic client registration below.
        # Setting _initialized = True unconditionally (even with no token
        # yet) makes this pre-warm authoritative and skips _initialize()
        # entirely, in both cases.
        if client_id:
            provider.context.client_info = build_static_client_info(
                client_id, auth_cfg.get("client_secret"), redirect_uris, metadata.scope,
            )
        else:
            provider.context.client_info = await storage.get_client_info()

        provider.context.current_tokens = await storage.get_tokens()
        provider.context.token_expiry_time = await storage.get_token_expiry()
        # RFC 8414 authorization-server metadata (notably token_endpoint):
        # the SDK only ever discovers this in-memory during a live
        # authorization flow and never persists it itself. Without
        # restoring it, a refresh after a restart falls back to
        # OAuthClientProvider's default "<MCP resource origin>/token",
        # which is wrong whenever the token endpoint is on another origin
        # (e.g. Google Drive) — see FileTokenStorage.get_oauth_metadata.
        provider.context.oauth_metadata = await storage.get_oauth_metadata()
        provider._initialized = True

        had_valid_token = provider.context.current_tokens is not None
        return provider, storage, had_valid_token

    @staticmethod
    def _binary_note(label: str, item, data: str) -> str:
        """Name base64 content by type and size. The base64 itself means
        nothing to the model and would use up tool_result_max_chars."""
        mime_type = _compat_attr(item, "mime_type", "mimeType") or "unknown type"
        size = len(data) * 3 // 4 - data[-2:].count("=")
        return f"[{label}: {mime_type}, {size} bytes, content not shown]"

    @classmethod
    def _extract_text_content(cls, result) -> str:
        """Turn an MCP tool result into the text the model reads."""
        parts = []
        for item in result.content:
            item_type = getattr(item, "type", "text")
            if item_type == "resource":
                resource = item.resource
                text = getattr(resource, "text", None)
                if text is not None:
                    parts.append(f"[resource: {resource.uri}]\n{text}")
                else:
                    parts.append(cls._binary_note(f"resource: {resource.uri}", resource, resource.blob))
            elif item_type == "resource_link":
                parts.append(f"[resource link: {item.name}, {item.uri}]")
            elif item_type in ("image", "audio"):
                parts.append(cls._binary_note(item_type, item, item.data))
            elif getattr(item, "text", None):
                parts.append(item.text)

        # Only for an empty content list: servers normally repeat structured
        # content there, images included.
        structured = _compat_attr(result, "structured_content", "structuredContent")
        if not parts and isinstance(structured, (dict, list)):
            parts.append(json.dumps(structured, ensure_ascii=False))
        return "\n".join(parts)

    @staticmethod
    def _to_openai_tool(server_name: str, mcp_tool) -> dict[str, Any]:
        """Convert an mcp.types.Tool to an OpenAI function-calling tool dict."""
        namespaced = f"{server_name}__{mcp_tool.name}"
        # MCP 2 Python models renamed fields to snake_case. Retain MCP 1's
        # camelCase field so deployments can upgrade independently.
        input_schema = _compat_attr(mcp_tool, "input_schema", "inputSchema")
        input_schema = input_schema or {
            "type": "object",
            "properties": {},
        }
        return {
            "type": "function",
            "function": {
                "name": namespaced,
                "description": mcp_tool.description or "",
                "parameters": input_schema,
            },
        }

    def _record_server_instructions(self, server_name: str, instructions: Optional[str]) -> None:
        """Cache the free-text `instructions` a server returned at
        `server/discover` or `initialize` (once any connection successfully
        negotiates one).
        Admin-panel/diagnostic display only — see the field comment on
        `_server_instructions` for why this never reaches a model prompt."""
        if instructions:
            self._server_instructions[server_name] = instructions

    @staticmethod
    def _extract_annotations(mcp_tool) -> Optional[dict[str, Any]]:
        """Pull a tool's optional hint annotations (title, read-only,
        destructive, idempotent, open-world) for admin-panel display.

        Per the MCP spec these are *hints* a server can misreport — "clients
        should never make tool use decisions based on ToolAnnotations
        received from untrusted servers" — so, like _server_instructions,
        this is display-only and deliberately kept out of _to_openai_tool.
        """
        annotations = getattr(mcp_tool, "annotations", None)
        if annotations is None:
            return None

        fields = {
            "title": getattr(annotations, "title", None),
            "read_only_hint": _compat_attr(annotations, "read_only_hint", "readOnlyHint"),
            "destructive_hint": _compat_attr(annotations, "destructive_hint", "destructiveHint"),
            "idempotent_hint": _compat_attr(annotations, "idempotent_hint", "idempotentHint"),
            "open_world_hint": _compat_attr(annotations, "open_world_hint", "openWorldHint"),
        }
        result = {k: v for k, v in fields.items() if v is not None}
        return result or None
