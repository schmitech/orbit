#!/usr/bin/env python3
"""
Unit tests for MCPClientManager (server/services/mcp_client_service.py).

Covers the logic that does not require a live MCP server:
  - tool namespacing / OpenAI schema conversion
  - the server allowlist in get_all_tools
  - pre-call argument validation against the cached schema
  - the namespaced-name split and unknown-server handling in call_tool
  - the tool-result size cap
  - the text the model gets for each kind of MCP content
  - _expand_headers (explicit headers and env-var expansion)
  - transport selection: http uses streamable_http_client

The actual transport (_call_tool_on_server / _list_tools_on_server) is mocked
so no subprocess is spawned.
"""

import asyncio
import base64
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import mcp.types as mcp_types
import pytest

server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(server_dir)

import services.mcp_connection_pool as pool_mod
from services.mcp_client_service import MCPClientManager, get_mcp_client_manager


class _FakeMCPTool:
    """Mimics the attributes of mcp.types.Tool used by _to_openai_tool."""

    def __init__(self, name, description, input_schema):
        self.name = name
        self.description = description
        self.inputSchema = input_schema


class _FakeMCP2Tool:
    """Mimics MCP 2's snake_case Tool model fields."""

    def __init__(self, name, description, input_schema):
        self.name = name
        self.description = description
        self.input_schema = input_schema


def _stub_list_tools(mgr, fn):
    """Wrap an async `_list_tools_on_server` replacement so it also records
    its outcome on the server's breaker. These stubs bypass
    ServerConnectionPool.run() entirely (which is what records breaker
    outcomes in production), so the test must model that side effect itself
    rather than relying on the production call chain to produce it.
    """
    async def wrapped(server_config):
        breaker = mgr._pool_for(server_config["name"]).breaker
        try:
            result = await fn(server_config)
        except BaseException:
            # BaseException so a real wait_for-triggered CancelledError (not
            # just a plain Exception) still records the failure, mirroring
            # ServerConnectionPool.run()'s handling.
            breaker.record_failure()
            raise
        breaker.record_success()
        return result

    return AsyncMock(side_effect=wrapped)


class _FakeClock:
    """Stand-in for time.monotonic with an explicitly advanced value."""

    def __init__(self, now=1000.0):
        self._now = now

    def __call__(self):
        return self._now

    def advance(self, seconds):
        self._now += seconds


def _manager_with_cache():
    """Build a manager with one server config and a pre-populated tool cache."""
    mgr = MCPClientManager(
        {
            "servers": [
                {"name": "filesystem", "command": "noop", "enabled": True},
                {"name": "github", "command": "noop", "enabled": True},
            ],
            "tool_result_max_chars": 50,
        }
    )
    mgr._tools_cache = {
        "filesystem": [
            MCPClientManager._to_openai_tool(
                "filesystem",
                _FakeMCPTool(
                    "read_file",
                    "Read a file",
                    {
                        "type": "object",
                        "properties": {"path": {"type": "string", "description": "abs path"}},
                        "required": ["path"],
                    },
                ),
            )
        ],
        "github": [
            MCPClientManager._to_openai_tool(
                "github",
                _FakeMCPTool("list_issues", "List issues", {"type": "object", "properties": {}}),
            )
        ],
    }
    mgr._cache_populated = True
    return mgr


class TestToOpenAITool:
    def test_namespacing_and_shape(self):
        tool = MCPClientManager._to_openai_tool(
            "filesystem",
            _FakeMCPTool("read_file", "Read a file", {"type": "object", "properties": {}}),
        )
        assert tool["type"] == "function"
        assert tool["function"]["name"] == "filesystem__read_file"
        assert tool["function"]["description"] == "Read a file"
        assert tool["function"]["parameters"] == {"type": "object", "properties": {}}

    def test_missing_input_schema_defaults_to_empty_object(self):
        tool = MCPClientManager._to_openai_tool(
            "srv", _FakeMCPTool("t", "", None)
        )
        assert tool["function"]["parameters"] == {"type": "object", "properties": {}}

    def test_mcp2_snake_case_input_schema(self):
        schema = {"type": "object", "properties": {"query": {"type": "string"}}}
        tool = MCPClientManager._to_openai_tool(
            "srv", _FakeMCP2Tool("search", "Search", schema)
        )
        assert tool["function"]["parameters"] == schema


class TestGetAllTools:
    async def test_allowlist_filters_servers(self):
        mgr = _manager_with_cache()

        all_tools = await mgr.get_all_tools()
        names = {t["function"]["name"] for t in all_tools}
        assert names == {"filesystem__read_file", "github__list_issues"}

        only_fs = await mgr.get_all_tools(allowed_servers=["filesystem"])
        names = {t["function"]["name"] for t in only_fs}
        assert names == {"filesystem__read_file"}

    async def test_empty_allowlist_returns_all(self):
        # None == "all"; an explicit empty list is falsy and also means "no filter"
        mgr = _manager_with_cache()
        tools = await mgr.get_all_tools(allowed_servers=None)
        assert len(tools) == 2

    async def test_unfiltered_result_is_a_snapshot_not_the_live_cache(self):
        """Mutating the returned list must not corrupt the cache used by
        subsequent, unrelated get_all_tools() calls."""
        mgr = _manager_with_cache()
        tools = await mgr.get_all_tools()
        assert len(tools) == 2

        tools.pop()
        tools.append({"function": {"name": "injected__bogus"}})

        fresh = await mgr.get_all_tools()
        names = {t["function"]["name"] for t in fresh}
        assert names == {"filesystem__read_file", "github__list_issues"}

    async def test_wholesale_tools_cache_reassignment_invalidates_cache(self):
        """Replacing _tools_cache directly (not through an instrumented
        mutation site) must still be picked up on the next read."""
        mgr = _manager_with_cache()
        await mgr.get_all_tools()  # populate the derived caches once

        mgr._tools_cache = {
            "other": [{"function": {"name": "other__tool"}}],
        }
        tools = await mgr.get_all_tools()
        assert [t["function"]["name"] for t in tools] == ["other__tool"]

    async def test_failed_discovery_is_retried_after_retry_interval(self):
        tool = _FakeMCPTool(
            "recovered_tool", "Available after recovery", {"type": "object", "properties": {}}
        )
        mgr = MCPClientManager({
            "servers": [{"name": "remote", "transport": "http", "url": "http://example.test/mcp"}],
            "discovery_retry_interval": 30,
        })
        outcomes = [RuntimeError("server unavailable"), [tool]]

        async def fake(_server_config):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        mgr._list_tools_on_server = _stub_list_tools(mgr, fake)

        clock = _FakeClock()
        with patch("time.monotonic", clock):
            assert await mgr.get_all_tools() == []
            assert not mgr.is_reachable("remote")

            # Inside the retry interval, an unavailable server is not re-dialed.
            clock.advance(29)
            assert await mgr.get_all_tools() == []
            assert mgr._list_tools_on_server.await_count == 1

            # Once the interval has elapsed, the recovered endpoint is rediscovered.
            clock.advance(2)
            tools = await mgr.get_all_tools()

        assert [tool_["function"]["name"] for tool_ in tools] == ["remote__recovered_tool"]
        assert mgr.is_reachable("remote")

    async def test_retry_interval_measured_from_end_of_dial_loop(self):
        """A server that hangs until discovery_timeout must still be throttled."""
        mgr = MCPClientManager({
            "servers": [{"name": "remote", "transport": "http", "url": "http://example.test/mcp"}],
            "discovery_timeout": 30,
            "discovery_retry_interval": 30,
        })
        clock = _FakeClock()

        async def _hang(_server_config):
            # Simulate a black-holed connection burning the whole discovery_timeout.
            clock.advance(30)
            raise RuntimeError("timed out")

        mgr._list_tools_on_server = _stub_list_tools(mgr, _hang)

        with patch("time.monotonic", clock):
            assert await mgr.get_all_tools() == []
            assert mgr._list_tools_on_server.await_count == 1

            # The next request must not immediately re-dial (and stall again).
            assert await mgr.get_all_tools() == []
            assert mgr._list_tools_on_server.await_count == 1

    async def test_unreachable_servers_are_dialed_concurrently(self):
        """N unreachable servers must cost one discovery_timeout, not N."""
        mgr = MCPClientManager({
            "servers": [
                {"name": f"remote{i}", "transport": "http", "url": "http://example.test/mcp"}
                for i in range(3)
            ],
        })
        # Sub-second budget: the config value is coerced to int, so set it directly.
        mgr._defaults["discovery_timeout"] = 0.05
        async def _hang(_server_config):
            # Never resolves, so each dial can only end via wait_for's timeout.
            await asyncio.Event().wait()

        mgr._list_tools_on_server = _stub_list_tools(mgr, _hang)

        loop = asyncio.get_running_loop()
        started = loop.time()
        assert await mgr.get_all_tools() == []
        elapsed = loop.time() - started

        assert all(not mgr.is_reachable(n) for n in ("remote0", "remote1", "remote2"))
        # Serial dials would take ~0.15s; concurrent ones ~0.05s.
        assert elapsed < 0.12, f"dials appear serial ({elapsed:.3f}s)"

    async def test_healthy_server_cache_survives_another_servers_outage(self):
        healthy_tool = _FakeMCPTool("ok", "Healthy", {"type": "object", "properties": {}})
        mgr = MCPClientManager({
            "servers": [
                {"name": "healthy", "command": "noop", "enabled": True},
                {"name": "broken", "command": "noop", "enabled": True},
            ],
            "discovery_retry_interval": 30,
        })

        async def _list(server_config):
            if server_config["name"] == "healthy":
                return [healthy_tool]
            raise RuntimeError("server unavailable")

        mgr._list_tools_on_server = _stub_list_tools(mgr, _list)

        clock = _FakeClock()
        with patch("time.monotonic", clock):
            tools = await mgr.get_all_tools()
            assert [t["function"]["name"] for t in tools] == ["healthy__ok"]
            assert mgr.is_reachable("healthy") and not mgr.is_reachable("broken")

            # The retry pass only re-dials 'broken' and leaves the healthy cache intact.
            clock.advance(31)
            tools = await mgr.get_all_tools()

        assert [t["function"]["name"] for t in tools] == ["healthy__ok"]
        assert [c.args[0]["name"] for c in mgr._list_tools_on_server.await_args_list] == [
            "healthy",
            "broken",
            "broken",
        ]


class TestValidateArguments:
    def test_missing_required_param_reported(self):
        mgr = _manager_with_cache()
        err = mgr._validate_arguments("filesystem__read_file", {})
        assert err is not None
        assert "path" in err
        assert "Missing required parameter" in err

    def test_none_value_counts_as_missing(self):
        mgr = _manager_with_cache()
        err = mgr._validate_arguments("filesystem__read_file", {"path": None})
        assert err is not None and "path" in err

    def test_valid_args_pass(self):
        mgr = _manager_with_cache()
        assert mgr._validate_arguments("filesystem__read_file", {"path": "/tmp/x"}) is None

    def test_uncached_schema_skips_validation(self):
        mgr = _manager_with_cache()
        # Tool not present in cache → let the server validate (returns None)
        assert mgr._validate_arguments("filesystem__unknown_tool", {}) is None


class TestCallTool:
    async def test_rejects_unnamespaced_name(self):
        mgr = _manager_with_cache()
        with pytest.raises(ValueError, match="Expected '<server>__<tool>'"):
            await mgr.call_tool("read_file", {"path": "/tmp/x"})

    async def test_unknown_server_raises(self):
        mgr = _manager_with_cache()
        with pytest.raises(ValueError, match="Unknown MCP server"):
            await mgr.call_tool("nope__read_file", {})

    async def test_validation_error_returned_without_calling_server(self):
        mgr = _manager_with_cache()
        mgr._call_tool_on_server = AsyncMock()  # must NOT be called
        result = await mgr.call_tool("filesystem__read_file", {})
        assert result.startswith("Tool error:")
        assert "path" in result
        mgr._call_tool_on_server.assert_not_called()

    async def test_result_truncated_to_cap(self):
        mgr = _manager_with_cache()  # cap = 50
        mgr._call_tool_on_server = AsyncMock(return_value="x" * 500)
        result = await mgr.call_tool("filesystem__read_file", {"path": "/tmp/x"})
        assert result.endswith("[...result truncated]")
        assert len(result) <= 50 + len("\n[...result truncated]")

    async def test_short_result_passed_through(self):
        mgr = _manager_with_cache()
        mgr._call_tool_on_server = AsyncMock(return_value="hello")
        result = await mgr.call_tool("filesystem__read_file", {"path": "/tmp/x"})
        assert result == "hello"

    async def test_mcp2_snake_case_tool_error(self):
        mgr = MCPClientManager({
            "servers": [{"name": "srv", "command": "noop", "pool_size": 0}],
        })
        result = SimpleNamespace(
            is_error=True,
            content=[SimpleNamespace(text="MCP 2 tool failure")],
        )
        session = MagicMock()
        session.call_tool = AsyncMock(return_value=result)
        stack = MagicMock()
        stack.aclose = AsyncMock()
        mgr._create_connection = AsyncMock(
            return_value=pool_mod.MCPConnection(session=session, stack=stack)
        )

        response = await mgr._call_tool_on_server({"name": "srv"}, "tool", {})

        assert response == "Tool error: MCP 2 tool failure"



class TestToolResultContent:
    """What the model gets for each kind of MCP content, using the SDK's own models."""

    async def _call(self, content, max_chars=8000, **fields):
        mgr = MCPClientManager({
            "servers": [{
                "name": "srv", "command": "noop", "pool_size": 0, "tool_result_max_chars": max_chars,
            }],
        })
        mgr._cache_populated = True
        result = mcp_types.CallToolResult.model_validate({"content": content, **fields})
        session = MagicMock()
        session.call_tool = AsyncMock(return_value=result)
        stack = MagicMock()
        stack.aclose = AsyncMock()
        mgr._create_connection = AsyncMock(
            return_value=pool_mod.MCPConnection(session=session, stack=stack)
        )
        return await mgr.call_tool("srv__tool", {})

    async def test_embedded_text_file_reaches_the_model(self):
        # The shape github-mcp-server returns from get_file_contents.
        response = await self._call([
            {"type": "text", "text": "successfully downloaded text file (SHA: abc)"},
            {"type": "resource", "resource": {
                "uri": "repo://acme/demo/contents/README.md", "mimeType": "text/plain", "text": "# Demo\nملف تجريبي",
            }},
        ])
        assert response == (
            "successfully downloaded text file (SHA: abc)\n"
            "[resource: repo://acme/demo/contents/README.md]\n"
            "# Demo\nملف تجريبي"
        )

    async def test_embedded_text_file_keeps_the_result_cap(self):
        response = await self._call(
            [{"type": "resource", "resource": {"uri": "file:///big.txt", "text": "x" * 500}}], max_chars=100
        )
        assert response.startswith("[resource: file:///big.txt]\nxxx")
        assert response.endswith("x\n[...result truncated]")
        assert len(response) == 100 + len("\n[...result truncated]")

    @pytest.mark.parametrize("size", [1, 2, 3, 3000])
    async def test_binary_content_is_named_by_type_and_size(self, size):
        data = base64.b64encode(b"\x89" * size).decode()
        response = await self._call([
            {"type": "image", "data": data, "mimeType": "image/png"},
            {"type": "audio", "data": data, "mimeType": "audio/wav"},
            {"type": "resource", "resource": {"uri": "file:///a.pdf", "mimeType": "application/pdf", "blob": data}},
            {"type": "resource", "resource": {"uri": "file:///b", "blob": data}},
        ])
        assert response.splitlines() == [
            f"[image: image/png, {size} bytes, content not shown]",
            f"[audio: audio/wav, {size} bytes, content not shown]",
            f"[resource: file:///a.pdf: application/pdf, {size} bytes, content not shown]",
            f"[resource: file:///b: unknown type, {size} bytes, content not shown]",
        ]

    async def test_resource_link_gives_name_and_uri(self):
        response = await self._call([{"type": "resource_link", "name": "Report", "uri": "https://example.com/r.csv"}])
        assert response == "[resource link: Report, https://example.com/r.csv]"

    async def test_structured_content_used_when_content_is_empty(self):
        response = await self._call([], structuredContent={"city": "النجف", "temp": 31})
        assert response == '{"city": "النجف", "temp": 31}'

    async def test_structured_content_not_added_to_other_content(self):
        # server-filesystem repeats a picture's base64 in structuredContent.
        image = {"type": "image", "data": "iVBORw0K", "mimeType": "image/png"}
        assert await self._call(
            [{"type": "text", "text": "31 degrees"}], structuredContent={"temp": 31}
        ) == "31 degrees"
        assert await self._call(
            [image], structuredContent={"content": [image]}
        ) == "[image: image/png, 6 bytes, content not shown]"

    async def test_error_details_in_a_resource_are_still_an_error(self):
        response = await self._call(
            [{"type": "resource", "resource": {"uri": "log://build", "text": "line 3: syntax error"}}], isError=True
        )
        assert response == "Tool error: [resource: log://build]\nline 3: syntax error"

    async def test_plain_text_and_empty_results_are_unchanged(self):
        assert await self._call([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]) == "a\nb"
        assert await self._call([{"type": "text", "text": ""}]) == ""
        assert await self._call([]) == ""


class TestPerServerSettings:
    """mcp_clients-level values are defaults; server entries override them."""

    def _mgr(self):
        return MCPClientManager({
            "tool_timeout": 30,
            "max_tool_iterations": 5,
            "allow_opportunistic": False,
            "tool_result_max_chars": 8000,
            "servers": [
                {"name": "fast", "command": "noop"},
                {
                    "name": "slow",
                    "command": "noop",
                    "tool_timeout": 90,
                    "max_tool_iterations": 9,
                    "allow_opportunistic": True,
                    "tool_result_max_chars": 100,
                },
            ],
        })

    def test_server_override_wins_over_default(self):
        mgr = self._mgr()
        assert mgr.setting("fast", "tool_timeout") == 30
        assert mgr.setting("slow", "tool_timeout") == 90

    def test_null_servers_key_does_not_crash(self):
        # YAML parses a `servers:` key with every entry underneath it
        # commented out as `servers: null`, not `servers: []` — the shape
        # config/mcp_clients.yaml ships with before any server is added.
        mgr = MCPClientManager({"enabled": True, "servers": None})
        assert mgr._server_configs == {}

    def test_falls_back_to_hardcoded_default_when_unset_everywhere(self):
        mgr = MCPClientManager({"servers": [{"name": "s", "command": "noop"}]})
        assert mgr.setting("s", "discovery_timeout") == 5
        assert mgr.setting("s", "allow_opportunistic") is False

    def test_invalid_value_falls_back_to_hardcoded_default(self):
        mgr = MCPClientManager({
            "servers": [{"name": "s", "command": "noop", "tool_timeout": "abc"}],
        })
        assert mgr.setting("s", "tool_timeout") == 30

    def test_invalid_override_falls_back_to_configured_default_not_hardcoded(self):
        """An unusable per-server value must not skip past the admin's
        mcp_clients-level value down to the hardcoded default."""
        mgr = MCPClientManager({
            "tool_timeout": 45,
            "servers": [{"name": "s", "command": "noop", "tool_timeout": "abc"}],
        })
        assert mgr.setting("s", "tool_timeout") == 45

    def test_invalid_top_level_default_falls_back_to_hardcoded(self):
        mgr = MCPClientManager({
            "tool_timeout": "nonsense",
            "servers": [{"name": "s", "command": "noop"}],
        })
        assert mgr.setting("s", "tool_timeout") == 30

    def test_opportunistic_servers_filters_by_optin_and_allowlist(self):
        mgr = self._mgr()
        assert mgr.opportunistic_servers() == ["slow"]
        assert mgr.opportunistic_servers(["fast"]) == []
        assert mgr.opportunistic_servers(["fast", "slow"]) == ["slow"]

    def test_max_tool_iterations_takes_most_permissive(self):
        mgr = self._mgr()
        assert mgr.max_tool_iterations_for(["fast"]) == 5
        assert mgr.max_tool_iterations_for(["fast", "slow"]) == 9
        # No known server → the mcp_clients-level default.
        assert mgr.max_tool_iterations_for([]) == 5
        assert mgr.max_tool_iterations_for(["unknown"]) == 5

    def test_servers_in_tools_derives_names_from_namespacing(self):
        tools = [
            {"function": {"name": "fast__a"}},
            {"function": {"name": "slow__b"}},
            {"function": {"name": "not_namespaced"}},
        ]
        assert MCPClientManager.servers_in_tools(tools) == {"fast", "slow"}

    async def test_per_server_tool_result_cap(self):
        mgr = self._mgr()
        mgr._cache_populated = True
        mgr._call_tool_on_server = AsyncMock(return_value="x" * 500)

        slow = await mgr.call_tool("slow__t", {})
        assert slow.endswith("[...result truncated]")
        assert len(slow) <= 100 + len("\n[...result truncated]")

        fast = await mgr.call_tool("fast__t", {})
        assert fast == "x" * 500  # under the 8000 default

    async def test_per_server_tool_timeout_applied(self):
        """The per-server budget, not the global default, is what wait_for gets."""
        mgr = self._mgr()
        mgr._cache_populated = True
        mgr._call_tool_on_server = AsyncMock(return_value="ok")

        seen = []
        real_wait_for = asyncio.wait_for

        async def _spy(awaitable, timeout):
            seen.append(timeout)
            return await real_wait_for(awaitable, timeout)

        with patch("services.mcp_client_service.asyncio.wait_for", _spy):
            await mgr.call_tool("slow__t", {})
            await mgr.call_tool("fast__t", {})

        assert seen == [90, 30]

    async def test_timeout_message_reports_per_server_budget(self):
        mgr = self._mgr()
        mgr._cache_populated = True
        mgr._server_configs["slow"]["tool_timeout"] = 0  # fires immediately

        async def _hang(*_args, **_kwargs):
            await asyncio.Event().wait()

        mgr._call_tool_on_server = AsyncMock(side_effect=_hang)
        with pytest.raises(RuntimeError, match="timed out after 0s"):
            await mgr.call_tool("slow__t", {})

    async def test_opportunistic_only_filters_get_all_tools(self):
        mgr = self._mgr()
        mgr._tools_cache = {
            "fast": [{"function": {"name": "fast__a"}}],
            "slow": [{"function": {"name": "slow__b"}}],
        }
        mgr._cache_populated = True
        tools = await mgr.get_all_tools(opportunistic_only=True)
        assert [t["function"]["name"] for t in tools] == ["slow__b"]
        assert len(await mgr.get_all_tools()) == 2

    async def test_per_server_discovery_retry_intervals_are_independent(self):
        mgr = MCPClientManager({
            "discovery_retry_interval": 30,
            "servers": [
                {"name": "quick", "command": "noop", "discovery_retry_interval": 5},
                {"name": "patient", "command": "noop"},
            ],
        })
        async def _fail(_server_config):
            raise RuntimeError("down")

        mgr._list_tools_on_server = _stub_list_tools(mgr, _fail)

        clock = _FakeClock()
        with patch("time.monotonic", clock):
            await mgr.get_all_tools()
            assert not mgr.is_reachable("quick") and not mgr.is_reachable("patient")

            # After 6s only 'quick' is due for a retry.
            clock.advance(6)
            await mgr.get_all_tools()
            dialed = [c.args[0]["name"] for c in mgr._list_tools_on_server.await_args_list]
            assert dialed.count("quick") == 2 and dialed.count("patient") == 1

            # After the full 30s, 'patient' is retried too.
            clock.advance(25)
            await mgr.get_all_tools()

        dialed = [c.args[0]["name"] for c in mgr._list_tools_on_server.await_args_list]
        assert dialed.count("quick") == 3 and dialed.count("patient") == 2


class TestSingletonGate:
    def test_disabled_returns_none(self):
        import services.mcp_client_service as mod
        mod._instance = None
        assert get_mcp_client_manager({"mcp_clients": {"enabled": False}}) is None

    def test_enabled_returns_manager(self):
        import services.mcp_client_service as mod
        mod._instance = None
        mgr = get_mcp_client_manager({"mcp_clients": {"enabled": True, "servers": []}})
        assert isinstance(mgr, MCPClientManager)
        # idempotent — same instance on second call
        assert get_mcp_client_manager({"mcp_clients": {"enabled": True}}) is mgr
        mod._instance = None


class TestReloadMcpClientManager:
    async def test_reload_rebuilds_with_new_settings(self):
        import services.mcp_client_service as mod
        mod._instance = None
        mgr = get_mcp_client_manager({
            "mcp_clients": {"enabled": True, "tool_timeout": 30, "servers": []},
        })
        new_mgr = await mod.reload_mcp_client_manager({
            "mcp_clients": {"enabled": True, "tool_timeout": 99, "servers": []},
        })
        assert new_mgr is not mgr
        assert new_mgr.setting("anything", "tool_timeout") == 99
        assert mod._instance is new_mgr
        mod._instance = None

    async def test_reload_disabling_returns_none(self):
        import services.mcp_client_service as mod
        mod._instance = None
        get_mcp_client_manager({"mcp_clients": {"enabled": True, "servers": []}})
        result = await mod.reload_mcp_client_manager({"mcp_clients": {"enabled": False}})
        assert result is None
        assert mod._instance is None
        assert get_mcp_client_manager({"mcp_clients": {"enabled": False}}) is None

    async def test_reload_enabling_builds_manager(self):
        import services.mcp_client_service as mod
        mod._instance = None
        result = await mod.reload_mcp_client_manager({
            "mcp_clients": {"enabled": True, "servers": []},
        })
        assert isinstance(result, MCPClientManager)
        mod._instance = None

    async def test_failed_drain_does_not_leave_closed_manager_as_singleton(self):
        import services.mcp_client_service as mod

        old_manager = MagicMock()
        old_manager.aclose = AsyncMock(side_effect=RuntimeError("close failed"))
        mod._instance = old_manager

        with pytest.raises(RuntimeError, match="close failed"):
            await mod.reload_mcp_client_manager({"mcp_clients": {"enabled": True, "servers": []}})

        assert mod._instance is None

    async def test_reload_drains_old_managers_pools(self):
        """The outgoing manager's pooled connections must be closed, not leaked."""
        import services.mcp_client_service as mod
        mod._instance = None
        mgr = get_mcp_client_manager({
            "mcp_clients": {"enabled": True, "servers": [{"name": "a", "command": "noop"}]},
        })
        closed = []
        fake_conn = pool_mod.MCPConnection(session=MagicMock(), stack=MagicMock())
        fake_conn.close = AsyncMock(side_effect=lambda: closed.append(True))
        pool = pool_mod.ServerConnectionPool(pool_size=2, idle_timeout=0, breaker_recovery_timeout=30)
        pool._idle = [fake_conn]
        pool._all = {fake_conn}
        mgr._pools["a"] = pool

        await mod.reload_mcp_client_manager({"mcp_clients": {"enabled": True, "servers": []}})
        assert closed == [True]


class TestRefreshToolCache:
    @pytest.mark.asyncio
    async def test_refresh_rechecks_static_tool_skill_catalog(self, tmp_path):
        runtime_config = {
            "tool_skills": {"directory": str(tmp_path)},
            "adapters": [],
        }
        mgr = MCPClientManager(
            {"servers": [{"name": "a", "transport": "stdio", "command": "x"}]},
            runtime_config=runtime_config,
        )
        mgr._list_tools_on_server = AsyncMock(return_value=[])

        with patch("services.tool_skill_service.warn_catalog_overflow") as warn:
            await mgr.refresh_tool_cache()

        warn.assert_called_once()
        assert warn.call_args.args[0] is runtime_config
        assert warn.call_args.args[2] is mgr

    @pytest.mark.asyncio
    async def test_refresh_clears_failures_and_redials(self):
        mgr = MCPClientManager({
            "servers": [{"name": "flaky", "transport": "stdio", "command": "x"}],
        })
        async def _fail(_server_config):
            raise RuntimeError("down")

        mgr._list_tools_on_server = _stub_list_tools(mgr, _fail)
        await mgr.get_all_tools()
        assert not mgr.is_reachable("flaky")

        async def _succeed(_server_config):
            return []

        mgr._list_tools_on_server = _stub_list_tools(mgr, _succeed)
        await mgr.refresh_tool_cache()
        assert mgr.is_reachable("flaky")
        assert mgr._cache_populated is True
        mgr._list_tools_on_server.assert_awaited()

    @pytest.mark.asyncio
    async def test_scoped_refresh_only_redials_named_servers(self):
        mgr = MCPClientManager({
            "servers": [
                {"name": "a", "transport": "stdio", "command": "x"},
                {"name": "b", "transport": "stdio", "command": "y"},
            ],
        })
        mgr._list_tools_on_server = AsyncMock(return_value=[])
        await mgr.get_all_tools()
        assert set(mgr._tools_cache) == {"a", "b"}

        # 'b' fails, then a scoped refresh of only 'a' must not touch 'b'.
        mgr._pool_for("b").breaker.record_failure()
        mgr._tools_cache["b"] = []
        redial = AsyncMock(return_value=[])
        mgr._list_tools_on_server = redial
        await mgr.refresh_tool_cache(["a"])

        assert redial.await_count == 1
        assert redial.await_args.args[0]["name"] == "a"
        assert not mgr.is_reachable("b")

    @pytest.mark.asyncio
    async def test_scoped_refresh_ignores_unknown_server(self):
        mgr = MCPClientManager({
            "servers": [{"name": "a", "transport": "stdio", "command": "x"}],
        })
        mgr._list_tools_on_server = AsyncMock(return_value=[])
        await mgr.refresh_tool_cache(["does-not-exist"])
        mgr._list_tools_on_server.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_refresh_invalidates_flattened_cache_and_schema_index(self):
        """A stale schema/tool-list must never be served after a server's
        tools change — covers get_all_tools' flattened cache and
        _validate_arguments' schema index together."""
        mgr = MCPClientManager({
            "servers": [{"name": "a", "transport": "stdio", "command": "x"}],
        })
        old_tool = _FakeMCPTool(
            "old_tool", "old", {"type": "object", "properties": {"p": {"type": "string"}}, "required": ["p"]}
        )

        async def _list_old(_cfg):
            return [old_tool]

        mgr._list_tools_on_server = _stub_list_tools(mgr, _list_old)
        await mgr.get_all_tools()
        assert [t["function"]["name"] for t in await mgr.get_all_tools()] == ["a__old_tool"]
        assert mgr._validate_arguments("a__old_tool", {}) is not None

        new_tool = _FakeMCPTool("new_tool", "new", {"type": "object", "properties": {}})

        async def _list_new(_cfg):
            return [new_tool]

        mgr._list_tools_on_server = _stub_list_tools(mgr, _list_new)
        await mgr.refresh_tool_cache(["a"])

        tools = await mgr.get_all_tools()
        assert [t["function"]["name"] for t in tools] == ["a__new_tool"]
        # Old schema must be gone, not just shadowed.
        assert mgr._validate_arguments("a__old_tool", {}) is None
        assert mgr._validate_arguments("a__new_tool", {}) is None

    @pytest.mark.asyncio
    async def test_get_all_tools_concurrent_with_refresh_never_mixes_results(self):
        """get_all_tools() running concurrently with refresh_tool_cache()
        must observe either the fully-old or fully-new tool set, never a
        mix of pre-/post-refresh servers."""
        mgr = MCPClientManager({
            "servers": [
                {"name": "a", "transport": "stdio", "command": "x"},
                {"name": "b", "transport": "stdio", "command": "y"},
            ],
        })
        async def _list_old(cfg):
            return [_FakeMCPTool(f"{cfg['name']}_old", "old", {"type": "object", "properties": {}})]

        mgr._list_tools_on_server = _stub_list_tools(mgr, _list_old)
        await mgr.get_all_tools()

        release_b = asyncio.Event()

        async def _slow_list(server_config):
            if server_config["name"] == "b":
                await release_b.wait()
            return [_FakeMCPTool(f"{server_config['name']}_new", "new", {"type": "object", "properties": {}})]

        mgr._list_tools_on_server = _stub_list_tools(mgr, _slow_list)

        refresh_task = asyncio.create_task(mgr.refresh_tool_cache())
        await asyncio.sleep(0)  # let refresh acquire the lock and start 'a'

        results: list[list[str]] = []

        async def _read():
            tools = await mgr.get_all_tools()
            results.append(sorted(t["function"]["name"] for t in tools))

        read_task = asyncio.create_task(_read())
        await asyncio.sleep(0)
        release_b.set()
        await asyncio.gather(refresh_task, read_task)

        assert results[0] in (
            ["a__a_old", "b__b_old"],
            ["a__a_new", "b__b_new"],
        )


class TestUpdateServer:
    @pytest.mark.asyncio
    async def test_update_server_adds_new_entry(self):
        mgr = MCPClientManager({"servers": []})
        await mgr.update_server("new", {"name": "new", "transport": "stdio", "command": "x", "enabled": True})
        assert "new" in mgr._server_configs

    @pytest.mark.asyncio
    async def test_update_server_replaces_existing_entry(self):
        mgr = MCPClientManager({
            "servers": [{"name": "a", "transport": "stdio", "command": "x", "tool_timeout": 10}],
        })
        await mgr.update_server("a", {"name": "a", "transport": "stdio", "command": "x", "tool_timeout": 99})
        assert mgr.setting("a", "tool_timeout") == 99

    @pytest.mark.asyncio
    async def test_update_server_none_removes_and_clears_cache(self):
        mgr = MCPClientManager({
            "servers": [{"name": "a", "transport": "stdio", "command": "x"}],
        })
        mgr._tools_cache["a"] = [{"function": {"name": "a__tool"}}]
        mgr._pool_for("a").breaker.record_failure()
        await mgr.update_server("a", None)
        assert "a" not in mgr._server_configs
        assert "a" not in mgr._tools_cache
        assert "a" not in mgr._pools

    @pytest.mark.asyncio
    async def test_update_server_disabled_entry_removes(self):
        mgr = MCPClientManager({
            "servers": [{"name": "a", "transport": "stdio", "command": "x"}],
        })
        await mgr.update_server("a", {"name": "a", "transport": "stdio", "command": "x", "enabled": False})
        assert "a" not in mgr._server_configs

    @pytest.mark.asyncio
    async def test_update_server_removal_invalidates_flattened_cache(self):
        """get_all_tools() must not keep serving a removed server's tools
        from a stale flattened cache after update_server(None)."""
        mgr = MCPClientManager({
            "servers": [{"name": "a", "transport": "stdio", "command": "x"}],
        })
        mgr._tools_cache["a"] = [{"function": {"name": "a__tool"}}]
        mgr._cache_populated = True
        assert [t["function"]["name"] for t in await mgr.get_all_tools()] == ["a__tool"]

        await mgr.update_server("a", None)

        assert await mgr.get_all_tools() == []

    @pytest.mark.asyncio
    async def test_update_server_leaves_other_servers_untouched(self):
        mgr = MCPClientManager({
            "servers": [
                {"name": "a", "transport": "stdio", "command": "x"},
                {"name": "b", "transport": "stdio", "command": "y"},
            ],
        })
        mgr._tools_cache["b"] = [{"function": {"name": "b__tool"}}]
        await mgr.update_server("a", {"name": "a", "transport": "stdio", "command": "x", "tool_timeout": 5})
        assert mgr._tools_cache["b"] == [{"function": {"name": "b__tool"}}]
        assert "b" in mgr._server_configs


class TestGetCurrentMcpClientManager:
    def test_returns_none_when_unset(self):
        import services.mcp_client_service as mod
        mod._instance = None
        assert mod.get_current_mcp_client_manager() is None

    def test_returns_existing_without_constructing(self):
        import services.mcp_client_service as mod
        mod._instance = None
        mgr = get_mcp_client_manager({"mcp_clients": {"enabled": True, "servers": []}})
        assert mod.get_current_mcp_client_manager() is mgr
        mod._instance = None


# ---------------------------------------------------------------------------
# _expand_headers
# ---------------------------------------------------------------------------

class TestExpandHeaders:
    def test_empty_config_returns_empty_dict(self):
        assert MCPClientManager._expand_headers({}) == {}

    def test_legacy_token_key_is_ignored(self):
        assert MCPClientManager._expand_headers({"token": "abc123"}) == {}

    def test_explicit_authorization_header_is_preserved(self):
        headers = MCPClientManager._expand_headers({
            "headers": {"Authorization": "Bearer explicit-token", "X-Custom": "yes"},
        })
        assert headers["Authorization"] == "Bearer explicit-token"
        assert headers["X-Custom"] == "yes"

    def test_authorization_env_var_expanded(self, monkeypatch):
        monkeypatch.setenv("TEST_MCP_TOKEN", "secret-from-env")
        headers = MCPClientManager._expand_headers({"headers": {"Authorization": "Bearer ${TEST_MCP_TOKEN}"}})
        assert headers["Authorization"] == "Bearer secret-from-env"

    def test_header_values_env_var_expanded(self, monkeypatch):
        monkeypatch.setenv("MY_KEY", "key-value")
        headers = MCPClientManager._expand_headers({"headers": {"X-Key": "${MY_KEY}"}})
        assert headers["X-Key"] == "key-value"

    def test_non_string_header_value_converted(self):
        headers = MCPClientManager._expand_headers({"headers": {"X-Number": 42}})
        assert headers["X-Number"] == "42"


# ---------------------------------------------------------------------------
# _build_oauth_provider
# ---------------------------------------------------------------------------

class TestBuildOAuthProvider:
    @pytest.mark.asyncio
    async def test_no_auth_block_returns_none(self):
        assert await MCPClientManager._build_oauth_provider(
            "s", {"transport": "http", "url": "https://example.com/mcp"}, "https://example.com/mcp"
        ) is None

    @pytest.mark.asyncio
    async def test_non_oauth2_auth_type_returns_none(self):
        assert await MCPClientManager._build_oauth_provider(
            "s", {"auth": {"type": "other"}}, "https://example.com/mcp"
        ) is None

    @pytest.mark.asyncio
    async def test_headers_and_auth_together_raises(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            await MCPClientManager._build_oauth_provider(
                "s",
                {"headers": {"Authorization": "Bearer x"}, "auth": {"type": "oauth2"}},
                "https://example.com/mcp",
            )

    @pytest.mark.asyncio
    async def test_oauth2_config_builds_provider_with_no_handlers(self):
        from mcp.client.auth import OAuthClientProvider

        provider, storage, had_valid_token = await MCPClientManager._build_oauth_provider(
            "google-drive",
            {"auth": {"type": "oauth2", "scopes": ["a", "b"], "redirect_port": 9999}},
            "https://drivemcp.googleapis.com/mcp/v1",
        )
        assert isinstance(provider, OAuthClientProvider)
        assert provider.context.redirect_handler is None
        assert provider.context.callback_handler is None
        assert provider.context.client_metadata.scope == "a b"
        assert str(provider.context.client_metadata.redirect_uris[0]) == "http://127.0.0.1:9999/callback"
        assert had_valid_token is False

    @pytest.mark.asyncio
    async def test_prewarms_expiry_from_a_token_already_on_disk(self, tmp_path):
        # Regression test: the SDK's own lazy _initialize() loads
        # current_tokens but never calls update_token_expiry(), so a token
        # restored after a restart must have its real expiry set here, or
        # it's treated as permanently valid until the first 401 (which then
        # fails, since this process has no redirect/callback handler).
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        fingerprint = compute_fingerprint("https://drivemcp.googleapis.com/mcp/v1", None, [], 8765)
        storage = FileTokenStorage("google-drive", state_dir=tmp_path, fingerprint=fingerprint)
        await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            provider, _storage, had_valid_token = await MCPClientManager._build_oauth_provider(
                "google-drive",
                {"auth": {"type": "oauth2"}},
                "https://drivemcp.googleapis.com/mcp/v1",
            )

        assert provider.context.current_tokens.access_token == "a"
        assert provider.context.token_expiry_time is not None
        assert provider.context.is_token_valid()
        assert provider._initialized is True
        assert had_valid_token is True

    @pytest.mark.asyncio
    async def test_prewarms_oauth_metadata_from_disk(self, tmp_path):
        # Regression test: the SDK only discovers authorization-server
        # metadata (notably token_endpoint) in-memory during a live
        # authorization flow and never persists it — without restoring it
        # here, a refresh after a restart falls back to
        # OAuthClientProvider's default "<MCP resource origin>/token",
        # which is wrong whenever the real token endpoint is on a different
        # origin (e.g. Google Drive).
        from mcp.shared.auth import OAuthMetadata, OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        fingerprint = compute_fingerprint("https://drivemcp.googleapis.com/mcp/v1", None, [], 8765)
        storage = FileTokenStorage("google-drive", state_dir=tmp_path, fingerprint=fingerprint)
        await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))
        await storage.set_oauth_metadata(
            OAuthMetadata(
                issuer="https://accounts.google.com",
                authorization_endpoint="https://accounts.google.com/o/oauth2/auth",
                token_endpoint="https://oauth2.googleapis.com/token",
                response_types_supported=["code"],
            )
        )

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            provider, _storage, _had_valid_token = await MCPClientManager._build_oauth_provider(
                "google-drive",
                {"auth": {"type": "oauth2"}},
                "https://drivemcp.googleapis.com/mcp/v1",
            )

        assert str(provider.context.oauth_metadata.token_endpoint) == "https://oauth2.googleapis.com/token"

    @pytest.mark.asyncio
    async def test_no_oauth_metadata_on_disk_leaves_it_unset(self, tmp_path):
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        fingerprint = compute_fingerprint("https://drivemcp.googleapis.com/mcp/v1", None, [], 8765)
        storage = FileTokenStorage("google-drive", state_dir=tmp_path, fingerprint=fingerprint)
        await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            provider, _storage, _had_valid_token = await MCPClientManager._build_oauth_provider(
                "google-drive",
                {"auth": {"type": "oauth2"}},
                "https://drivemcp.googleapis.com/mcp/v1",
            )

        assert provider.context.oauth_metadata is None

    @pytest.mark.asyncio
    async def test_static_client_id_skips_dynamic_registration(self, tmp_path):
        # A preregistered client_id must be used as-is: OAuthClientProvider
        # only performs RFC 7591 dynamic client registration when
        # context.client_info is still unset at that step, so presetting it
        # here is what actually opts out.
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            provider, _storage, _had_valid_token = await MCPClientManager._build_oauth_provider(
                "google-drive",
                {"auth": {"type": "oauth2", "client_id": "preregistered-id", "client_secret": "shh"}},
                "https://drivemcp.googleapis.com/mcp/v1",
            )

        assert provider.context.client_info.client_id == "preregistered-id"
        assert provider.context.client_info.client_secret == "shh"
        assert provider.context.client_info.token_endpoint_auth_method == "client_secret_post"
        assert provider._initialized is True

    @pytest.mark.asyncio
    async def test_static_client_id_without_secret_is_a_public_client(self, tmp_path):
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            provider, _storage, _had_valid_token = await MCPClientManager._build_oauth_provider(
                "google-drive",
                {"auth": {"type": "oauth2", "client_id": "preregistered-id"}},
                "https://drivemcp.googleapis.com/mcp/v1",
            )

        assert provider.context.client_info.client_id == "preregistered-id"
        assert provider.context.client_info.client_secret is None
        assert provider.context.client_info.token_endpoint_auth_method is None

    @pytest.mark.asyncio
    async def test_no_client_id_falls_back_to_stored_client_info(self, tmp_path):
        # No static client_id configured: whatever a prior dynamic
        # registration (run during `mcp login`) persisted to disk should
        # still be honored, so registration doesn't happen again.
        from mcp.shared.auth import OAuthClientInformationFull
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        fingerprint = compute_fingerprint("https://drivemcp.googleapis.com/mcp/v1", None, [], 8765)
        storage = FileTokenStorage("google-drive", state_dir=tmp_path, fingerprint=fingerprint)
        await storage.set_client_info(
            OAuthClientInformationFull(client_id="dynamically-registered", redirect_uris=[])
        )

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            provider, _storage, _had_valid_token = await MCPClientManager._build_oauth_provider(
                "google-drive",
                {"auth": {"type": "oauth2"}},
                "https://drivemcp.googleapis.com/mcp/v1",
            )

        assert provider.context.client_info.client_id == "dynamically-registered"


# ---------------------------------------------------------------------------
# _find_oauth_error
# ---------------------------------------------------------------------------

class TestFindOAuthError:
    def test_finds_bare_oauth_flow_error(self):
        from mcp.client.auth.exceptions import OAuthFlowError

        exc = OAuthFlowError("no token")
        assert MCPClientManager._find_oauth_error(exc) is exc

    def test_returns_none_for_unrelated_exception(self):
        assert MCPClientManager._find_oauth_error(ValueError("nope")) is None

    def test_finds_oauth_error_nested_in_exception_group(self):
        # streamable_http_client runs requests inside an anyio task group,
        # so an OAuth failure during connection setup can arrive wrapped in
        # a BaseExceptionGroup rather than directly.
        from mcp.client.auth.exceptions import OAuthFlowError

        inner = OAuthFlowError("no token")
        group = BaseExceptionGroup("transport failed", [RuntimeError("unrelated"), inner])
        assert MCPClientManager._find_oauth_error(group) is inner

    def test_finds_oauth_error_nested_two_levels_deep(self):
        from mcp.client.auth.exceptions import OAuthFlowError

        inner = OAuthFlowError("no token")
        nested_group = BaseExceptionGroup("inner group", [inner])
        outer_group = BaseExceptionGroup("outer group", [RuntimeError("unrelated"), nested_group])
        assert MCPClientManager._find_oauth_error(outer_group) is inner

    def test_returns_none_for_exception_group_with_no_oauth_error(self):
        group = BaseExceptionGroup("transport failed", [RuntimeError("a"), ValueError("b")])
        assert MCPClientManager._find_oauth_error(group) is None


# ---------------------------------------------------------------------------
# Transport selection in _open_session
# ---------------------------------------------------------------------------

def _make_manager():
    return MCPClientManager({"servers": [], "tool_timeout": 5})


def _fake_client(instructions=None, protocol_version="2026-07-28", seen=None):
    """A stand-in for `mcp.client.Client`. Like the real one it enters the
    transport it is given (so a fake transport's own side effects, e.g. HTTP
    calls through the hooked client, still happen), then yields an object
    carrying the negotiated-connection fields _create_connection reads.
    `seen`, if given, records the constructor kwargs (mode, cache)."""

    @asynccontextmanager
    async def fake(transport, **kwargs):
        if seen is not None:
            seen.update(kwargs)
        async with transport:
            yield SimpleNamespace(instructions=instructions, protocol_version=protocol_version)

    return fake


class TestOpenSessionTransportSelection:
    async def test_http_transport_uses_streamable_http_client(self):
        mgr = _make_manager()
        server_cfg = {
            "transport": "http",
            "url": "http://example.com/mcp",
            "headers": {"Authorization": "Bearer mytoken"},
        }

        @asynccontextmanager
        async def fake_streamable_http_client(url, http_client=None):
            yield MagicMock(), MagicMock(), MagicMock(return_value=None)

        @asynccontextmanager
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            yield MagicMock()

        with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
             patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
             patch("mcp.client.Client", _fake_client()):
            async with mgr._open_session(server_cfg) as session:
                assert session is not None

    async def test_http_transport_accepts_mcp2_two_stream_shape(self):
        mgr = _make_manager()

        @asynccontextmanager
        async def fake_streamable_http_client(url, http_client=None):
            yield MagicMock(), MagicMock()

        @asynccontextmanager
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            yield MagicMock()

        with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
             patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
             patch("mcp.client.Client", _fake_client()):
            async with mgr._open_session({"transport": "http", "url": "http://example.com/mcp"}) as session:
                assert session is not None

    async def test_http_transport_sets_accept_header_by_default(self):
        mgr = _make_manager()
        server_cfg = {"transport": "http", "url": "http://example.com/mcp"}

        received_headers: dict = {}

        @asynccontextmanager
        async def fake_streamable_http_client(url, http_client=None):
            yield MagicMock(), MagicMock(), MagicMock()

        @asynccontextmanager
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            received_headers.update(headers or {})
            yield MagicMock()

        with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
             patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
             patch("mcp.client.Client", _fake_client()):
            async with mgr._open_session(server_cfg):
                pass

        assert received_headers.get("Accept") == "application/json, text/event-stream"

    async def test_http_transport_passes_authorization_header(self):
        mgr = _make_manager()
        server_cfg = {"transport": "http", "url": "http://example.com/mcp", "headers": {"Authorization": "Bearer tok-xyz"}}

        received_headers: dict = {}

        @asynccontextmanager
        async def fake_streamable_http_client(url, http_client=None):
            yield MagicMock(), MagicMock(), MagicMock()

        @asynccontextmanager
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            received_headers.update(headers or {})
            yield MagicMock()

        with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
             patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
             patch("mcp.client.Client", _fake_client()):
            async with mgr._open_session(server_cfg):
                pass

        assert received_headers.get("Authorization") == "Bearer tok-xyz"

    async def test_unsupported_transport_raises(self):
        mgr = _make_manager()
        with pytest.raises(ValueError, match="Unsupported MCP transport 'ws'"):
            async with mgr._open_session({"transport": "ws", "url": "ws://x"}):
                pass

    async def test_error_message_lists_all_valid_transports(self):
        mgr = _make_manager()
        try:
            async with mgr._open_session({"transport": "grpc"}):
                pass
        except ValueError as exc:
            assert "stdio" in str(exc)
            assert "http" in str(exc)

    async def test_http_transport_captures_server_instructions(self):
        """The negotiated connection's `instructions` (server-authored
        guidance for the whole toolset, from `server/discover` or
        `initialize`) must be captured for admin-panel display."""
        mgr = _make_manager()

        @asynccontextmanager
        async def fake_streamable_http_client(url, http_client=None):
            yield MagicMock(), MagicMock()

        @asynccontextmanager
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            yield MagicMock()

        with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
             patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
             patch("mcp.client.Client", _fake_client(instructions="Call search before write_file.")):
            async with mgr._open_session(
                {"transport": "http", "url": "http://example.com/mcp", "name": "srv"}
            ):
                pass

        assert mgr.server_instructions("srv") == "Call search before write_file."

    async def test_stdio_transport_captures_server_instructions(self):
        mgr = _make_manager()

        @asynccontextmanager
        async def fake_stdio_client(params):
            yield MagicMock(), MagicMock()

        with patch("mcp.client.stdio.stdio_client", fake_stdio_client), \
             patch("mcp.client.Client", _fake_client(instructions="Only touch files under /data.")):
            async with mgr._open_session({"transport": "stdio", "command": "x", "name": "fs"}):
                pass

        assert mgr.server_instructions("fs") == "Only touch files under /data."

    async def test_no_instructions_leaves_server_instructions_unset(self):
        mgr = _make_manager()

        @asynccontextmanager
        async def fake_streamable_http_client(url, http_client=None):
            yield MagicMock(), MagicMock()

        @asynccontextmanager
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            yield MagicMock()

        with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
             patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
             patch("mcp.client.Client", _fake_client()):
            async with mgr._open_session(
                {"transport": "http", "url": "http://example.com/mcp", "name": "srv"}
            ):
                pass

        assert mgr.server_instructions("srv") is None


class TestProtocolNegotiationSetting:
    """`protocol` picks the mcp.client.Client mode: "auto" (default) probes
    `server/discover` and falls back; "legacy" sends `initialize` directly."""

    @staticmethod
    @asynccontextmanager
    async def _fake_stdio_client(params):
        yield MagicMock(), MagicMock()

    async def _connect(self, mgr, server_config, **fake_kwargs):
        seen: dict = {}
        with patch("mcp.client.stdio.stdio_client", self._fake_stdio_client), \
             patch("mcp.client.Client", _fake_client(seen=seen, **fake_kwargs)):
            async with mgr._open_session(server_config):
                pass
        return seen

    async def test_default_is_auto_with_sdk_response_cache_disabled(self):
        mgr = MCPClientManager({"servers": [{"name": "fs", "transport": "stdio", "command": "x"}]})
        seen = await self._connect(mgr, mgr._server_configs["fs"])
        assert seen["mode"] == "auto"
        # ORBIT owns tool-schema caching; refresh_tool_cache must reach the server.
        assert seen["cache"] is None

    async def test_per_server_legacy_override(self):
        mgr = MCPClientManager({
            "protocol": "auto",
            "servers": [{"name": "old", "transport": "stdio", "command": "x", "protocol": "legacy"}],
        })
        seen = await self._connect(mgr, mgr._server_configs["old"])
        assert seen["mode"] == "legacy"

    async def test_mcp_clients_level_default_applies(self):
        mgr = MCPClientManager({
            "protocol": "legacy",
            "servers": [{"name": "old", "transport": "stdio", "command": "x"}],
        })
        seen = await self._connect(mgr, mgr._server_configs["old"])
        assert seen["mode"] == "legacy"

    async def test_unknown_value_falls_back_with_warning(self, caplog):
        mgr = MCPClientManager({
            "servers": [{"name": "fs", "transport": "stdio", "command": "x", "protocol": "2026"}],
        })
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            seen = await self._connect(mgr, mgr._server_configs["fs"])
        assert seen["mode"] == "auto"
        assert "protocol" in caplog.text

    async def test_unsaved_config_protocol_is_honored(self):
        # The admin test-connection dials an entry that isn't in
        # _server_configs; its own `protocol` must still apply.
        mgr = _make_manager()
        seen = await self._connect(
            mgr, {"name": "draft", "transport": "stdio", "command": "x", "protocol": "legacy"}
        )
        assert seen["mode"] == "legacy"

    async def test_negotiated_version_is_recorded_and_cleared_on_removal(self):
        mgr = MCPClientManager({"servers": [{"name": "fs", "transport": "stdio", "command": "x"}]})
        assert mgr.server_protocol_version("fs") is None
        await self._connect(mgr, mgr._server_configs["fs"], protocol_version="2025-11-25")
        assert mgr.server_protocol_version("fs") == "2025-11-25"

        await mgr.update_server("fs", None)
        assert mgr.server_protocol_version("fs") is None

    def test_protocol_is_not_an_unknown_server_key(self, caplog):
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            MCPClientManager({"servers": [{"name": "fs", "transport": "stdio", "command": "x", "protocol": "legacy"}]})
        assert "unrecognized" not in caplog.text


# ---------------------------------------------------------------------------
# Server `instructions` (MCP initialize) and per-tool `annotations` hints
#
# Both are display-only diagnostics for the admin panel — the MCP spec warns
# annotations are unverified server-reported hints, and instructions are
# third-party server content — so neither may ever reach _to_openai_tool /
# the schema actually sent to the model.
# ---------------------------------------------------------------------------

class _FakeAnnotatedTool:
    def __init__(self, name, annotations=None):
        self.name = name
        self.description = "desc"
        self.inputSchema = {"type": "object", "properties": {}}
        self.annotations = annotations


class TestToolAnnotations:
    def test_extract_annotations_returns_none_without_annotations(self):
        assert MCPClientManager._extract_annotations(_FakeAnnotatedTool("t")) is None

    def test_extract_annotations_filters_out_unset_hints(self):
        annotations = SimpleNamespace(
            title="Read File", read_only_hint=True, destructive_hint=None,
            idempotent_hint=None, open_world_hint=None,
        )
        result = MCPClientManager._extract_annotations(_FakeAnnotatedTool("t", annotations))
        assert result == {"title": "Read File", "read_only_hint": True}

    def test_extract_annotations_reads_mcp1_camelcase_hints(self):
        """MCP 1.x's ToolAnnotations exposes readOnlyHint/destructiveHint/
        idempotentHint/openWorldHint instead of the snake_case MCP 2 names —
        without an object attribute for the snake_case name at all, so a
        default of None on getattr can't mask a missed fallback."""
        class _LegacyAnnotations:
            def __init__(self):
                self.title = "Read File"
                self.readOnlyHint = True
                self.destructiveHint = False
                self.idempotentHint = True
                self.openWorldHint = False

        result = MCPClientManager._extract_annotations(_FakeAnnotatedTool("t", _LegacyAnnotations()))
        assert result == {
            "title": "Read File",
            "read_only_hint": True,
            "destructive_hint": False,
            "idempotent_hint": True,
            "open_world_hint": False,
        }

    def test_extract_annotations_all_unset_returns_none(self):
        annotations = SimpleNamespace(
            title=None, read_only_hint=None, destructive_hint=None,
            idempotent_hint=None, open_world_hint=None,
        )
        assert MCPClientManager._extract_annotations(_FakeAnnotatedTool("t", annotations)) is None

    async def test_discovery_populates_tool_annotations(self):
        mgr = MCPClientManager({"servers": [{"name": "srv", "transport": "stdio", "command": "x"}]})
        annotations = SimpleNamespace(
            title=None, read_only_hint=True, destructive_hint=False,
            idempotent_hint=None, open_world_hint=None,
        )
        tool = _FakeAnnotatedTool("read_file", annotations)

        async def _list(_server_config):
            return [tool]

        mgr._list_tools_on_server = _stub_list_tools(mgr, _list)
        await mgr.get_all_tools()

        assert mgr.tool_annotations("srv__read_file") == {
            "read_only_hint": True, "destructive_hint": False,
        }
        assert mgr.tool_annotations("srv__unknown_tool") is None

    async def test_annotations_never_reach_openai_tool_schema(self):
        """Regression guard for the scoping decision: annotations are
        admin-panel-only and must never be part of what's sent to the model."""
        mgr = MCPClientManager({"servers": [{"name": "srv", "transport": "stdio", "command": "x"}]})
        annotations = SimpleNamespace(
            title="Reader", read_only_hint=True, destructive_hint=None,
            idempotent_hint=None, open_world_hint=None,
        )
        tool = _FakeAnnotatedTool("read_file", annotations)

        async def _list(_server_config):
            return [tool]

        mgr._list_tools_on_server = _stub_list_tools(mgr, _list)
        tools = await mgr.get_all_tools()

        assert len(tools) == 1
        assert set(tools[0]["function"].keys()) == {"name", "description", "parameters"}
        assert "annotations" not in json.dumps(tools[0])

    async def test_failed_discovery_clears_tool_annotations(self):
        mgr = MCPClientManager({"servers": [{"name": "srv", "transport": "stdio", "command": "x"}]})
        annotations = SimpleNamespace(
            title=None, read_only_hint=True, destructive_hint=None,
            idempotent_hint=None, open_world_hint=None,
        )
        tool = _FakeAnnotatedTool("read_file", annotations)
        outcomes = [[tool], RuntimeError("down")]

        async def _list(_server_config):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        mgr._list_tools_on_server = _stub_list_tools(mgr, _list)
        await mgr.get_all_tools()
        assert mgr.tool_annotations("srv__read_file") is not None

        await mgr.refresh_tool_cache()
        assert mgr.tool_annotations("srv__read_file") is None

    async def test_update_server_removal_clears_instructions_and_annotations(self):
        mgr = MCPClientManager({"servers": [{"name": "srv", "transport": "stdio", "command": "x"}]})
        mgr._server_instructions["srv"] = "Some guidance."
        mgr._tool_annotations["srv"] = {"srv__t": {"read_only_hint": True}}

        await mgr.update_server("srv", None)

        assert mgr.server_instructions("srv") is None
        assert mgr.tool_annotations("srv__t") is None


# ---------------------------------------------------------------------------
# Connection pooling
# ---------------------------------------------------------------------------

def _fake_connection(mgr, fail=False):
    """Build a real MCPConnection wrapping a mock session, without touching
    a real transport (its stack is a no-op AsyncMock)."""
    session = MagicMock()
    if fail:
        session.call_tool = AsyncMock(side_effect=RuntimeError("boom"))
        session.list_tools = AsyncMock(side_effect=RuntimeError("boom"))
    else:
        result = MagicMock(isError=False)
        result.content = []
        session.call_tool = AsyncMock(return_value=result)
        session.list_tools = AsyncMock(return_value=MagicMock(tools=[]))
    stack = MagicMock()
    stack.aclose = AsyncMock()
    return pool_mod.MCPConnection(session=session, stack=stack)


class TestConnectionPooling:
    def _pooled_manager(self, pool_size=2, pool_idle_timeout=300):
        return MCPClientManager({
            "servers": [{
                "name": "srv", "transport": "stdio", "command": "x",
                "pool_size": pool_size, "pool_idle_timeout": pool_idle_timeout,
            }],
        })

    async def test_pool_size_one_serializes_concurrent_calls(self):
        mgr = self._pooled_manager(pool_size=1)
        created = []

        async def build(server_config):
            conn = _fake_connection(mgr)
            created.append(conn)
            return conn

        mgr._create_connection = build
        mgr._cache_populated = True
        mgr._tools_cache["srv"] = []

        order = []

        async def call(i):
            order.append(("start", i))
            result = await mgr._call_tool_on_server({"name": "srv"}, "t", {})
            order.append(("end", i))
            return result

        await asyncio.gather(call(1), call(2))

        # Only one connection ever created — the second call reused it,
        # it did not open a second concurrent one.
        assert len(created) == 1
        # The first call's 'end' must precede the second call's 'start'
        # given a single-slot pool serializes access.
        assert order.index(("end", 1)) < order.index(("start", 2)) or \
            order.index(("end", 2)) < order.index(("start", 1))

    async def test_connection_reused_across_calls(self):
        mgr = self._pooled_manager(pool_size=2)
        created = []

        async def build(server_config):
            conn = _fake_connection(mgr)
            created.append(conn)
            return conn

        mgr._create_connection = build

        await mgr._call_tool_on_server({"name": "srv"}, "t", {})
        await mgr._call_tool_on_server({"name": "srv"}, "t", {})

        assert len(created) == 1  # second call reused the idle connection

    async def test_reconnect_after_failure_retries_once(self):
        mgr = self._pooled_manager(pool_size=2)
        connections = [_fake_connection(mgr, fail=True), _fake_connection(mgr, fail=False)]

        async def build(server_config):
            return connections.pop(0)

        mgr._create_connection = build

        result = await mgr._call_tool_on_server({"name": "srv"}, "t", {})
        assert not result.startswith("Tool error:")
        assert not connections  # both connections were consumed

    async def test_tool_discovery_retries_once_after_a_transient_failure(self):
        mgr = self._pooled_manager(pool_size=2)
        connections = [_fake_connection(mgr, fail=True), _fake_connection(mgr, fail=False)]

        async def build(server_config):
            return connections.pop(0)

        mgr._create_connection = build

        tools = await mgr._list_tools_on_server({"name": "srv"})
        assert tools == []
        assert not connections  # discovery used its transparent retry

    async def test_second_consecutive_failure_propagates_and_opens_breaker(self):
        mgr = self._pooled_manager(pool_size=2)

        async def build(server_config):
            return _fake_connection(mgr, fail=True)

        mgr._create_connection = build

        with pytest.raises(RuntimeError, match="boom"):
            await mgr._call_tool_on_server({"name": "srv"}, "t", {})
        assert not mgr.is_reachable("srv")

    async def test_shared_breaker_gates_discovery_and_pool(self):
        """A pooled call-tool failure must also block discovery for that
        server until the shared breaker's recovery window elapses."""
        mgr = self._pooled_manager(pool_size=2)
        mgr._server_configs["srv"]["discovery_retry_interval"] = 30

        async def build(server_config):
            return _fake_connection(mgr, fail=True)

        mgr._create_connection = build
        with pytest.raises(RuntimeError):
            await mgr._call_tool_on_server({"name": "srv"}, "t", {})

        mgr._cache_populated = True  # force the "retry only if due" path
        mgr._list_tools_on_server = AsyncMock(return_value=[])
        await mgr.get_all_tools()
        # Breaker still open (recovery_timeout not elapsed) — discovery skipped.
        mgr._list_tools_on_server.assert_not_awaited()

    async def test_cancelled_call_releases_connection_instead_of_leaking_permit(self):
        """A tool_timeout (asyncio.CancelledError) must not exhaust the pool."""
        mgr = self._pooled_manager(pool_size=1)
        conn = _fake_connection(mgr)
        conn.session.call_tool = AsyncMock(side_effect=asyncio.CancelledError())

        async def build(server_config):
            return conn

        mgr._create_connection = build

        with pytest.raises(asyncio.CancelledError):
            await mgr._call_tool_on_server({"name": "srv"}, "t", {})

        # The cancellation also (correctly) opened the breaker; reset it here
        # since this test is specifically about the pool permit, not breaker
        # semantics (covered separately below).
        mgr._pool_for("srv").reset_breaker()

        # The single permit must have been released, not leaked.
        conn2 = _fake_connection(mgr)

        async def build2(server_config):
            return conn2

        mgr._create_connection = build2
        result = await asyncio.wait_for(
            mgr._call_tool_on_server({"name": "srv"}, "t", {}), timeout=1
        )
        assert not result.startswith("Tool error:")

    async def test_connection_build_failure_retries_and_records_breaker_failure(self):
        """A failure while opening the replacement connection (not just after
        it's open) must still hit the retry/breaker path, not bypass it."""
        mgr = self._pooled_manager(pool_size=2)
        calls = []

        async def build(server_config):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("connect failed")
            return _fake_connection(mgr, fail=False)

        mgr._create_connection = build

        result = await mgr._call_tool_on_server({"name": "srv"}, "t", {})
        assert not result.startswith("Tool error:")
        assert len(calls) == 2  # first build failed, second succeeded
        assert mgr.is_reachable("srv")  # recovered after the successful retry

    async def test_connection_build_failure_opens_breaker_after_final_attempt(self):
        mgr = self._pooled_manager(pool_size=2)

        async def build(server_config):
            raise RuntimeError("connect failed")

        mgr._create_connection = build

        with pytest.raises(RuntimeError, match="connect failed"):
            await mgr._call_tool_on_server({"name": "srv"}, "t", {})
        assert not mgr.is_reachable("srv")

    async def test_idle_timeout_evicts_stale_connection(self):
        mgr = self._pooled_manager(pool_size=2, pool_idle_timeout=10)
        created = []

        async def build(server_config):
            conn = _fake_connection(mgr)
            created.append(conn)
            return conn

        mgr._create_connection = build

        clock = _FakeClock()
        with patch("time.monotonic", clock):
            await mgr._call_tool_on_server({"name": "srv"}, "t", {})
            clock.advance(11)
            await mgr._call_tool_on_server({"name": "srv"}, "t", {})

        assert len(created) == 2  # first connection discarded as stale

    async def test_pool_size_zero_opens_fresh_connection_each_call(self):
        mgr = self._pooled_manager(pool_size=0)
        created = []

        async def build(server_config):
            conn = _fake_connection(mgr)
            created.append(conn)
            return conn

        mgr._create_connection = build

        await mgr._call_tool_on_server({"name": "srv"}, "t", {})
        await mgr._call_tool_on_server({"name": "srv"}, "t", {})

        assert len(created) == 2  # no reuse — a fresh connection every call
        assert all(c.stack.aclose.await_count == 1 for c in created)  # each torn down immediately

    async def test_scoped_drain_does_not_touch_other_servers_pool(self):
        mgr = MCPClientManager({
            "servers": [
                {"name": "a", "transport": "stdio", "command": "x"},
                {"name": "b", "transport": "stdio", "command": "y"},
            ],
        })
        conn_a = _fake_connection(mgr)
        conn_b = _fake_connection(mgr)
        pool_a = pool_mod.ServerConnectionPool(pool_size=2, idle_timeout=0, breaker_recovery_timeout=30)
        pool_a._idle = [conn_a]
        pool_a._all = {conn_a}
        pool_b = pool_mod.ServerConnectionPool(pool_size=2, idle_timeout=0, breaker_recovery_timeout=30)
        pool_b._idle = [conn_b]
        pool_b._all = {conn_b}
        mgr._pools["a"] = pool_a
        mgr._pools["b"] = pool_b

        await mgr.update_server("a", {"name": "a", "transport": "stdio", "command": "x", "tool_timeout": 5})

        assert conn_a.stack.aclose.await_count == 1
        assert conn_b.stack.aclose.await_count == 0
        assert "b" in mgr._pools and mgr._pools["b"] is pool_b

    async def test_drain_closes_connection_built_by_a_late_acquirer(self):
        """A caller already waiting on the semaphore when drain() runs can
        still build a brand new connection afterward — that connection must
        not be handed out as reusable, since nothing will ever drain this
        pool again once it's dropped from the manager."""
        pool = pool_mod.ServerConnectionPool(pool_size=1, idle_timeout=0, breaker_recovery_timeout=30)
        # Saturate the only slot so the next acquire has to wait.
        holder = _fake_connection(None)

        async def build_holder():
            return holder

        held = await pool._acquire(build_holder)

        waiter_conn = _fake_connection(None)

        async def build_after_wait():
            return waiter_conn

        waiter_task = asyncio.create_task(pool._acquire(build_after_wait))
        await asyncio.sleep(0)  # let the waiter block on the semaphore

        await pool.drain()
        await pool._release(held, healthy=True)  # frees the slot for the waiter

        acquired = await waiter_task
        assert acquired is waiter_conn
        await pool._release(acquired, healthy=True)

        # A connection built after drain() must close on release, not sit
        # idle in a pool nothing will ever drain again.
        assert waiter_conn.closing is True
        assert waiter_conn.stack.aclose.await_count == 1
        assert pool._idle == []

    async def test_cancelled_call_opens_breaker(self):
        """A cancellation is a real outcome (e.g. our own timeout firing
        against a hanging server) and must still trip the breaker, or a
        hanging server would be redialed on every single request forever."""
        mgr = self._pooled_manager(pool_size=1)
        conn = _fake_connection(mgr)
        conn.session.call_tool = AsyncMock(side_effect=asyncio.CancelledError())

        async def build(server_config):
            return conn

        mgr._create_connection = build

        with pytest.raises(asyncio.CancelledError):
            await mgr._call_tool_on_server({"name": "srv"}, "t", {})

        assert not mgr.is_reachable("srv")


# ---------------------------------------------------------------------------
# ServerConnectionPool.is_reachable() / should_retry_discovery()
#
# The breaker (services.cache_backends.base.CircuitBreaker) has three states:
# closed -> open -> half_open -> closed. Reading `is_open` while `open` and
# past its recovery timeout is what actually flips it to `half_open` — these
# tests exercise that full transition, not just "non-closed".
# ---------------------------------------------------------------------------

class TestServerConnectionPoolReachability:

    def _pool(self, recovery_timeout=30):
        return pool_mod.ServerConnectionPool(
            pool_size=2, idle_timeout=0, breaker_recovery_timeout=recovery_timeout
        )

    def test_closed_breaker_is_reachable_and_not_retryable(self):
        pool = self._pool()
        assert pool.is_reachable()
        assert not pool.should_retry_discovery()

    def test_open_breaker_before_recovery_timeout_is_unreachable_and_not_retryable(self):
        pool = self._pool(recovery_timeout=9999)
        pool.breaker.record_failure()
        assert pool.breaker.state == "open"
        assert not pool.is_reachable()
        assert not pool.should_retry_discovery()

    def test_open_breaker_past_recovery_timeout_becomes_retryable_and_transitions_to_half_open(self):
        pool = self._pool(recovery_timeout=0)
        pool.breaker.record_failure()
        assert pool.breaker.state == "open"
        # recovery_timeout=0 means elapsed immediately.
        assert pool.should_retry_discovery()
        assert pool.breaker.state == "half_open"
        # Still not reachable while half_open.
        assert not pool.is_reachable()

    def test_is_reachable_never_mutates_open_or_half_open_state(self):
        pool = self._pool(recovery_timeout=0)
        pool.breaker.record_failure()
        assert pool.breaker.state == "open"
        assert not pool.is_reachable()
        # is_reachable() must not itself trigger the open->half_open
        # transition (only reading is_open, via should_retry_discovery, may).
        assert pool.breaker.state == "open"

    def test_half_open_success_closes_breaker(self):
        pool = self._pool(recovery_timeout=0)
        pool.breaker.record_failure()
        assert pool.should_retry_discovery()
        assert pool.breaker.state == "half_open"
        pool.breaker.record_success()
        assert pool.breaker.state == "closed"
        assert pool.is_reachable()
        assert not pool.should_retry_discovery()

    def test_half_open_failure_reopens_breaker(self):
        pool = self._pool(recovery_timeout=0)
        pool.breaker.record_failure()
        assert pool.should_retry_discovery()
        assert pool.breaker.state == "half_open"
        pool.breaker.record_failure()
        assert pool.breaker.state == "open"
        assert not pool.is_reachable()


# ---------------------------------------------------------------------------
# HTTP diagnostic hooks (_log_http_request / _log_http_response)
#
# These surface the real request/response the MCP SDK's Streamable HTTP
# transport otherwise discards once it collapses any non-2xx status into the
# same generic "Server returned an error response" JSON-RPC error.
# ---------------------------------------------------------------------------

_LOGGER_NAME = "services.mcp_client_service"


class _NeverEndingStream(httpx.AsyncByteStream):
    """An AsyncByteStream that would run forever if fully drained — used to
    prove the response hook's read is actually bounded, not just capped
    after the fact."""

    def __init__(self, chunk: bytes = b"y" * 300):
        self._chunk = chunk
        self.chunks_served = 0

    async def __aiter__(self):
        while True:
            self.chunks_served += 1
            yield self._chunk

    async def aclose(self):
        pass


class TestHttpRequestDiagnosticHook:
    async def test_logs_method_url_and_header_names_at_debug(self, caplog):
        hook = MCPClientManager._log_http_request("myServer")
        request = httpx.Request(
            "POST", "https://example.test/mcp",
            headers={"Authorization": "Bearer super-secret", "X-Foo": "bar"},
        )
        with caplog.at_level(logging.DEBUG, logger=_LOGGER_NAME):
            await hook(request)

        assert "myServer" in caplog.text
        assert "POST" in caplog.text
        assert "https://example.test/mcp" in caplog.text
        assert "authorization" in caplog.text  # header name...
        assert "super-secret" not in caplog.text  # ...but never its value

    async def test_non_sensitive_headers_shown_in_full(self, caplog):
        """Accept/Content-Type/etc. aren't secrets — showing them verbatim is
        what lets an admin diff ORBIT's request against a working curl call."""
        hook = MCPClientManager._log_http_request("myServer")
        request = httpx.Request(
            "POST", "https://example.test/mcp",
            headers={"Accept": "application/json, text/event-stream", "X-Trace-Id": "abc123"},
        )
        with caplog.at_level(logging.DEBUG, logger=_LOGGER_NAME):
            await hook(request)

        assert "application/json, text/event-stream" in caplog.text
        assert "abc123" in caplog.text

    async def test_sensitive_header_masked_to_boundary_characters(self, caplog):
        """Long secrets are masked to first/last 4 chars + length — enough to
        confirm it's the *same* token as a manual curl call without ever
        logging the token itself."""
        hook = MCPClientManager._log_http_request("myServer")
        token = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
        request = httpx.Request(
            "POST", "https://example.test/mcp",
            headers={"Authorization": f"Bearer {token}", "X-Api-Key": "short"},
        )
        with caplog.at_level(logging.DEBUG, logger=_LOGGER_NAME):
            await hook(request)

        assert token not in caplog.text
        assert "short" not in caplog.text
        assert f"(len={len('Bearer ' + token)})" in caplog.text
        assert "*****" in caplog.text  # the short X-Api-Key masks fully

    async def test_mirrored_tool_arguments_are_redacted(self, caplog):
        """2026-07-28 mirrors x-mcp-header tool arguments into Mcp-Param-*
        headers. Their values are tool-call data, so no part of them may be
        logged, whatever the parameter is called."""
        from mcp.shared.inbound import MCP_PARAM_HEADER_PREFIX

        assert MCP_PARAM_HEADER_PREFIX.lower() == MCPClientManager._MIRRORED_ARGUMENT_HEADER_PREFIX
        hook = MCPClientManager._log_http_request("myServer")
        request = httpx.Request(
            "POST", "https://example.test/mcp",
            headers={"Mcp-Param-Region": "patient-4711-oncology", "Mcp-Name": "route"},
        )
        with caplog.at_level(logging.DEBUG, logger=_LOGGER_NAME):
            await hook(request)

        assert "mcp-param-region" in caplog.text  # name kept for diagnosis
        assert "patient" not in caplog.text and "4711" not in caplog.text and "ogy" not in caplog.text
        assert "len=21" in caplog.text
        assert "route" in caplog.text  # the tool name header is not an argument

    async def test_silent_when_debug_not_enabled(self, caplog):
        hook = MCPClientManager._log_http_request("myServer")
        request = httpx.Request("GET", "https://example.test/mcp")
        with caplog.at_level(logging.INFO, logger=_LOGGER_NAME):
            await hook(request)
        assert caplog.text == ""


class TestHttpResponseDiagnosticHook:
    async def test_success_logs_nothing_at_warning(self, caplog):
        hook = MCPClientManager._log_http_response("myServer")
        request = httpx.Request("GET", "https://example.test/mcp")
        response = httpx.Response(200, request=request)
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await hook(response)
        assert caplog.text == ""

    async def test_error_response_logs_status_and_body(self, caplog):
        request = httpx.Request("POST", "https://example.test/mcp")
        response = httpx.Response(
            401,
            content=b'{"error": "invalid api key"}',
            headers={"content-type": "application/json"},
            request=request,
        )
        hook = MCPClientManager._log_http_response("myServer")
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await hook(response)

        assert "myServer" in caplog.text
        assert "401" in caplog.text
        assert "invalid api key" in caplog.text

    async def test_body_snippet_capped_at_500_chars(self, caplog):
        request = httpx.Request("GET", "https://example.test/mcp")
        response = httpx.Response(500, content=b"e" * 10_000, request=request)
        hook = MCPClientManager._log_http_response("myServer")
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await hook(response)

        record = next(r for r in caplog.records if "HTTP 500" in r.message)
        snippet = record.message.split("response body: ", 1)[1]
        assert len(snippet) == 500

    async def test_never_ending_body_does_not_fully_drain(self, caplog):
        """The bound must stop pulling chunks once ~500 bytes are in hand,
        not merely truncate the snippet after reading everything."""
        stream = _NeverEndingStream()
        request = httpx.Request("GET", "https://example.test/mcp")
        response = httpx.Response(500, request=request, stream=stream)
        hook = MCPClientManager._log_http_response("myServer")
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await hook(response)

        # 2 chunks of 300 bytes cross the 500-byte threshold; far short of
        # what "fully drained" would mean for a stream that never ends.
        assert stream.chunks_served <= 2
        record = next(r for r in caplog.records if "HTTP 500" in r.message)
        snippet = record.message.split("response body: ", 1)[1]
        assert len(snippet) == 500

    @staticmethod
    def _chunked_stream(body: bytes):
        class _ChunkedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for i in range(0, len(body), 100):
                    yield body[i:i + 100]

        return _ChunkedStream()

    async def test_jsonrpc_error_body_stays_readable_for_the_sdk(self, caplog):
        """2026-07-28 sends JSON-RPC errors (e.g. HEADER_MISMATCH) at HTTP
        4xx. The SDK reads the body afterwards to recover the error code, so
        the hook must not leave the stream partially consumed."""
        body = json.dumps({
            "jsonrpc": "2.0", "id": 2,
            "error": {"code": -32020, "message": "Mcp-Param-Region header is missing " + "x" * 600},
        }).encode()
        request = httpx.Request(
            "POST", "https://example.test/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "route"}},
        )
        response = httpx.Response(
            400, request=request, stream=self._chunked_stream(body), headers={"content-type": "application/json"},
        )
        hook = MCPClientManager._log_http_response("myServer")
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await hook(response)

        assert await response.aread() == body
        assert "-32020" in caplog.text

    async def test_token_endpoint_error_body_stays_readable_for_the_sdk(self):
        """The OAuth refresh handler parses a rejected token response."""
        body = b'{"error": "invalid_grant", "error_description": "' + b"x" * 600 + b'"}'
        request = httpx.Request(
            "POST", "https://auth.example.test/token",
            content=b"grant_type=refresh_token&refresh_token=r",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        response = httpx.Response(
            401, request=request, stream=self._chunked_stream(body), headers={"content-type": "application/json"},
        )
        await MCPClientManager._log_http_response("myServer")(response)
        assert await response.aread() == body

    async def test_status_only_json_error_body_stays_bounded(self, caplog):
        """A JSON error the SDK only checks the status of (e.g. on the
        standalone SSE GET) must not be read in full just to log it."""
        stream = _NeverEndingStream()
        request = httpx.Request("GET", "https://example.test/mcp")
        response = httpx.Response(
            405, request=request, stream=stream, headers={"content-type": "application/json"},
        )
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await MCPClientManager._log_http_response("myServer")(response)
        assert stream.chunks_served <= 2
        assert "HTTP 405" in caplog.text

    # The cases below use httpx2, the client ORBIT's MCP transport actually
    # runs on, and hand the response to the SDK's own handler afterwards.

    @staticmethod
    def _counting_stream(chunks):
        import httpx2

        class _Stream(httpx2.AsyncByteStream):
            served = 0

            async def __aiter__(self):
                for chunk in chunks:
                    type(self).served += 1
                    yield chunk

        return _Stream()

    async def test_registration_error_body_reaches_the_sdk_handler(self):
        """The SDK's dynamic-registration handler reads the failed response
        body to build OAuthRegistrationError; a partially consumed stream
        would raise StreamConsumed instead."""
        import httpx2
        from mcp.client.auth import OAuthRegistrationError
        from mcp.client.auth.utils import create_client_registration_request, handle_registration_response
        from mcp.shared.auth import OAuthClientMetadata

        request = create_client_registration_request(
            None,
            OAuthClientMetadata(redirect_uris=["http://127.0.0.1:8765/callback"], client_name="ORBIT"),
            "https://auth.example.test",
        )
        stream = self._counting_stream([b'{"error": "invalid_client_metadata", "pad": "'] + [b"x" * 100] * 8 + [b'"}'])
        response = httpx2.Response(400, request=request, stream=stream, headers={"content-type": "application/json"})

        await MCPClientManager._log_http_response("myServer")(response)

        with pytest.raises(OAuthRegistrationError, match="invalid_client_metadata"):
            await handle_registration_response(response)

    async def test_token_exchange_non_json_error_body_stays_readable(self):
        """The token-exchange handler reads the error body whatever its
        content type."""
        import httpx2

        body = b"<html>" + b"x" * 800 + b"</html>"
        request = httpx2.Request(
            "POST", "https://auth.example.test/token",
            content=b"grant_type=authorization_code&code=c",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        response = httpx2.Response(
            400, request=request, stream=self._counting_stream([body[i:i + 100] for i in range(0, len(body), 100)]),
            headers={"content-type": "text/html"},
        )
        await MCPClientManager._log_http_response("myServer")(response)
        assert await response.aread() == body

    async def test_redirect_body_is_never_read(self, caplog):
        """The SDK rejects a cross-origin redirect from its headers alone; a
        slow body must not delay that, even on a JSON-RPC request."""
        import httpx2

        stream = self._counting_stream([b"y" * 100] * 8)
        request = httpx2.Request(
            "POST", "https://example.test/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        response = httpx2.Response(
            307, request=request, stream=stream,
            headers={"content-type": "application/json", "location": "https://elsewhere.test/mcp"},
        )
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await MCPClientManager._log_http_response("myServer")(response)

        assert type(stream).served == 0
        assert "https://elsewhere.test/mcp" in caplog.text
        assert "307" in caplog.text

    async def test_jsonrpc_notification_error_body_stays_bounded(self):
        """A notification has no id, so the SDK never parses its reply: a
        genuinely status-only POST."""
        import httpx2

        stream = self._counting_stream([b"z" * 300] * 50)
        request = httpx2.Request(
            "POST", "https://example.test/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        response = httpx2.Response(400, request=request, stream=stream, headers={"content-type": "application/json"})
        await MCPClientManager._log_http_response("myServer")(response)
        assert type(stream).served <= 2

    async def test_read_failure_falls_back_to_placeholder(self, caplog):
        """A body that errors on read (closed stream, decode failure, ...)
        must still produce a usable warning, not raise out of the hook."""
        request = httpx.Request("GET", "https://example.test/mcp")
        response = httpx.Response(500, request=request)
        response.aiter_bytes = MagicMock(side_effect=RuntimeError("stream closed"))
        hook = MCPClientManager._log_http_response("myServer")
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await hook(response)

        assert "<body unavailable>" in caplog.text
        assert "500" in caplog.text


class TestCreateConnectionWiresDiagnosticHooks:
    """_create_connection is the only place that can attach these hooks —
    verify the http transport branch actually does it, end to end through a
    real httpx.AsyncClient (not just that the standalone hooks work)."""

    async def test_http_transport_attaches_working_hooks_to_its_client(self, caplog):
        mgr = _make_manager()
        captured: dict = {}

        def handler(request):
            return httpx.Response(
                401, content=b'{"error": "bad key"}',
                headers={"content-type": "application/json"},
            )

        @asynccontextmanager
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            captured["client"] = client
            yield client

        @asynccontextmanager
        async def fake_streamable_http_client(url, http_client=None):
            yield MagicMock(), MagicMock()

        with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
             patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
             patch("mcp.client.Client", _fake_client()):
            async with mgr._open_session(
                {"transport": "http", "url": "http://example.com/mcp", "name": "srv"}
            ):
                pass

        client = captured["client"]
        assert len(client.event_hooks["request"]) == 1
        assert len(client.event_hooks["response"]) == 1

        # The wiring is only useful if the hooks actually fire on real use.
        with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
            await client.get("http://example.com/mcp")
        assert "srv" in caplog.text
        assert "401" in caplog.text
        assert "bad key" in caplog.text


class TestCreateConnectionOauthLastErrorClearing:
    """A successful handshake only proves a *used, matching* stored
    credential still works — some OAuth-configured MCP endpoints allow an
    unauthenticated `initialize`, so a bare successful connection must not
    by itself erase a recorded `needs_relogin` (fingerprint_mismatch or
    refresh_rejected) when no valid/matching token was actually on hand."""

    @staticmethod
    @asynccontextmanager
    async def _fake_streamable_http_client(url, http_client=None):
        yield MagicMock(), MagicMock()

    async def _run_connection(self, mgr, server_config):
        from contextlib import asynccontextmanager as _acm

        @_acm
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            yield httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))

        with patch("mcp.client.streamable_http.streamable_http_client", self._fake_streamable_http_client), \
             patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
             patch("mcp.client.Client", _fake_client()):
            conn = await mgr._create_connection(server_config)
            await conn.close()

    async def test_successful_handshake_with_no_valid_token_does_not_clear_last_error(self, tmp_path):
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        server_config = {
            "transport": "http", "url": "https://example.com/mcp", "name": "oauth-srv",
            "auth": {"type": "oauth2"},
        }
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            # A fingerprint mismatch recorded on a prior load (config changed) —
            # no valid token is on hand for *this* connection attempt.
            await FileTokenStorage("oauth-srv").set_last_error("fingerprint_mismatch")

            mgr = _make_manager()
            await self._run_connection(mgr, server_config)

            last_error = await FileTokenStorage("oauth-srv").get_last_error()

        assert last_error is not None
        assert last_error["code"] == "fingerprint_mismatch"

    async def test_successful_handshake_with_a_valid_matching_token_and_no_prior_error_stays_clear(self, tmp_path):
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        server_config = {
            "transport": "http", "url": "https://example.com/mcp", "name": "oauth-srv",
            "auth": {"type": "oauth2"},
        }
        fingerprint = compute_fingerprint("https://example.com/mcp", None, [], 8765)
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            storage = FileTokenStorage("oauth-srv", fingerprint=fingerprint)
            await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))

            mgr = _make_manager()
            await self._run_connection(mgr, server_config)

            last_error = await FileTokenStorage("oauth-srv").get_last_error()

        assert last_error is None

    async def test_successful_handshake_does_not_clear_refresh_rejected_without_proof(self, tmp_path):
        # A bare 200 from the endpoint, with no 401 ever seen and the access
        # token unchanged, is not proof the credential was actually
        # (re-)validated — some OAuth-configured MCP endpoints accept
        # initialize/tools-list unauthenticated regardless of what's sent.
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        server_config = {
            "transport": "http", "url": "https://example.com/mcp", "name": "oauth-srv",
            "auth": {"type": "oauth2"},
        }
        fingerprint = compute_fingerprint("https://example.com/mcp", None, [], 8765)
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            storage = FileTokenStorage("oauth-srv", fingerprint=fingerprint)
            await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))
            await storage.set_last_error("refresh_rejected")

            mgr = _make_manager()
            await self._run_connection(mgr, server_config)

            last_error = await FileTokenStorage("oauth-srv").get_last_error()

        assert last_error is not None
        assert last_error["code"] == "refresh_rejected"

    async def test_a_401_from_the_token_endpoint_does_not_count_as_proof(self, tmp_path):
        # OAuthClientProvider.async_auth_flow yields its token-refresh
        # request through this same httpx client — a failed refresh (401
        # from the *token* endpoint, not the MCP resource endpoint) must not
        # be mistaken for the resource server having challenged and then
        # accepted our credential. Otherwise a failed refresh followed by an
        # endpoint that allows anonymous `initialize` would wrongly clear a
        # recorded refresh_rejected.
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        resource_url = "https://example.com/mcp"
        server_config = {"transport": "http", "url": resource_url, "name": "oauth-srv", "auth": {"type": "oauth2"}}
        fingerprint = compute_fingerprint(resource_url, None, [], 8765)

        def handler(request):
            if str(request.url).rstrip("/") != resource_url:
                return httpx.Response(401, content=b'{"error": "invalid_grant"}')
            return httpx.Response(200)

        from contextlib import asynccontextmanager as _acm

        @_acm
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            yield httpx.AsyncClient(transport=httpx.MockTransport(handler))

        @_acm
        async def fake_streamable_http_client(url, http_client=None):
            # Simulate the SDK's own failed-refresh round trip to the token
            # endpoint, over the same (already-hooked) http_client, before
            # the resource-server session is ever established.
            await http_client.get("https://example.com/token")
            yield MagicMock(), MagicMock()

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            storage = FileTokenStorage("oauth-srv", fingerprint=fingerprint)
            await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))
            await storage.set_last_error("refresh_rejected")

            mgr = _make_manager()
            with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
                 patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
                 patch("mcp.client.Client", _fake_client()):
                conn = await mgr._create_connection(server_config)
                await conn.close()

            last_error = await FileTokenStorage("oauth-srv").get_last_error()

        assert last_error is not None
        assert last_error["code"] == "refresh_rejected"

    async def test_a_401_from_the_resource_endpoint_does_count_as_proof(self, tmp_path):
        # Sanity check for the URL filter itself: a 401 from the *resource*
        # endpoint (the MCP server itself) still counts.
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        resource_url = "https://example.com/mcp"
        server_config = {"transport": "http", "url": resource_url, "name": "oauth-srv", "auth": {"type": "oauth2"}}
        fingerprint = compute_fingerprint(resource_url, None, [], 8765)

        def handler(request):
            return httpx.Response(401 if str(request.url).rstrip("/") == resource_url else 200)

        from contextlib import asynccontextmanager as _acm

        @_acm
        async def fake_create_mcp_http_client(headers=None, **kwargs):
            yield httpx.AsyncClient(transport=httpx.MockTransport(handler))

        @_acm
        async def fake_streamable_http_client(url, http_client=None):
            await http_client.get(resource_url)
            yield MagicMock(), MagicMock()

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            storage = FileTokenStorage("oauth-srv", fingerprint=fingerprint)
            await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))
            await storage.set_last_error("refresh_rejected")

            mgr = _make_manager()
            with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
                 patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
                 patch("mcp.client.Client", _fake_client()):
                conn = await mgr._create_connection(server_config)
                await conn.close()

            last_error = await FileTokenStorage("oauth-srv").get_last_error()

        assert last_error is None

    async def test_failed_refresh_that_clears_tokens_does_not_count_as_proof(self, tmp_path):
        # On a failed refresh, the SDK calls context.clear_tokens(), which
        # also changes the access token (from a real value to None). That
        # change must not be mistaken for a successful refresh — only a new,
        # *present* token counts as proof — or a failed refresh followed by
        # an endpoint that accepts anonymous `initialize` would wrongly
        # clear a recorded refresh_rejected.
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        resource_url = "https://example.com/mcp"
        server_config = {"transport": "http", "url": resource_url, "name": "oauth-srv", "auth": {"type": "oauth2"}}
        fingerprint = compute_fingerprint(resource_url, None, [], 8765)

        def handler(request):
            # Resource endpoint accepts anonymously; only the token endpoint
            # rejects (simulating the refresh failure).
            if str(request.url).rstrip("/") != resource_url:
                return httpx.Response(401, content=b'{"error": "invalid_grant"}')
            return httpx.Response(200)

        from contextlib import asynccontextmanager as _acm

        @_acm
        async def fake_create_mcp_http_client(headers=None, auth=None, **kwargs):
            # Simulate the SDK's own failed-refresh round trip clearing the
            # provider's tokens, the same way a real 401 from the token
            # endpoint would via OAuthContext.clear_tokens().
            if auth is not None:
                auth.context.clear_tokens()
            yield httpx.AsyncClient(transport=httpx.MockTransport(handler))

        @_acm
        async def fake_streamable_http_client(url, http_client=None):
            await http_client.get("https://example.com/token")
            yield MagicMock(), MagicMock()

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            storage = FileTokenStorage("oauth-srv", fingerprint=fingerprint)
            await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))
            await storage.set_last_error("refresh_rejected")

            mgr = _make_manager()
            with patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
                 patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
                 patch("mcp.client.Client", _fake_client()):
                conn = await mgr._create_connection(server_config)
                await conn.close()

            last_error = await FileTokenStorage("oauth-srv").get_last_error()

        assert last_error is not None
        assert last_error["code"] == "refresh_rejected"


class TestShouldClearOauthLastError:
    """Unit tests for the pure decision helper
    MCPClientManager._should_clear_oauth_last_error — see its docstring for
    exactly what counts as proof for refresh_rejected specifically."""

    def test_no_previous_error_always_clears(self):
        assert MCPClientManager._should_clear_oauth_last_error(
            None, observed_401=False, token_was_refreshed=False,
        ) is True

    def test_fingerprint_mismatch_always_clears_without_needing_proof(self):
        assert MCPClientManager._should_clear_oauth_last_error(
            {"code": "fingerprint_mismatch", "at": 1.0}, observed_401=False, token_was_refreshed=False,
        ) is True

    def test_refresh_rejected_without_any_proof_does_not_clear(self):
        assert MCPClientManager._should_clear_oauth_last_error(
            {"code": "refresh_rejected", "at": 1.0}, observed_401=False, token_was_refreshed=False,
        ) is False

    def test_refresh_rejected_with_observed_401_clears(self):
        assert MCPClientManager._should_clear_oauth_last_error(
            {"code": "refresh_rejected", "at": 1.0}, observed_401=True, token_was_refreshed=False,
        ) is True

    def test_refresh_rejected_with_token_refresh_clears(self):
        assert MCPClientManager._should_clear_oauth_last_error(
            {"code": "refresh_rejected", "at": 1.0}, observed_401=False, token_was_refreshed=True,
        ) is True
