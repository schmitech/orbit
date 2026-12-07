"""
End-to-end protocol negotiation for MCPClientManager (roadmap:
docs/roadmap/complete/mcp-2026-07-28-protocol-migration.md, Phase 2).

Real servers, no mocks of the MCP SDK:
  - HTTP: mcp_http_test_server's fastmcp app on uvicorn (a free port), in
    three `server/discover` modes: accept (2026-07-28 capable), reject
    (handshake-only, compliant) and ignore (handshake-only, never answers).
  - stdio: mcp_stdio_legacy_server.py, a handshake-only subprocess, in the
    reject and ignore modes.

Covers gate 2a (OAuth refresh on the new connection path), gate 2b
(fallback timing under the real discovery_timeout, and the `protocol:
legacy` override) and gate 2c (x-mcp-header tool calls on a fresh
connection that never listed tools).
"""

import json
import logging
import os
import socket
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
import uvicorn

server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(server_dir)
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from mcp_http_test_server import TEST_SERVER_INSTRUCTIONS, _build_app
from services.mcp_client_service import MCPClientManager

_LOGGER_NAME = "services.mcp_client_service"
_STDIO_SERVER = str(Path(__file__).with_name("mcp_stdio_legacy_server.py"))
# The real default (MCPClientManager._OVERRIDABLE["discovery_timeout"]).
_DISCOVERY_TIMEOUT = MCPClientManager._OVERRIDABLE["discovery_timeout"][1]
# "Well inside" the budget for a server that answers or rejects the probe.
_FAST_CONNECT_SECONDS = 3.0


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _LiveServer:
    def __init__(self, app, port=None):
        self.port = port or _free_port()
        self._server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=self.port, log_level="warning", timeout_graceful_shutdown=2,
        ))
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self):
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self._server.should_exit = True
        self._thread.join(timeout=10)


@pytest.fixture
def http_mcp_server():
    """Factory: start the test server in a given discover mode; returns
    (url, request_log)."""
    servers = []

    def start(discover="accept", app=None, request_log=None):
        log = request_log if request_log is not None else []
        if app is None:
            app, _ = _build_app(discover=discover, request_log=log)
        live = _LiveServer(app).__enter__()
        servers.append(live)
        return f"http://127.0.0.1:{live.port}/mcp", log

    yield start
    for live in servers:
        live.__exit__(None, None, None)


def _http_manager(url, **settings):
    return MCPClientManager({"servers": [{"name": "srv", "transport": "http", "url": url, **settings}]})


def _stdio_manager(discover_mode, **settings):
    return MCPClientManager({"servers": [{
        "name": "srv", "transport": "stdio", "command": sys.executable,
        "args": [_STDIO_SERVER, discover_mode], **settings,
    }]})


async def _discover(mgr):
    started = time.monotonic()
    tools = await mgr.get_all_tools()
    return [t["function"]["name"] for t in tools], time.monotonic() - started


def _rpc_methods(log):
    return [entry["method"] for entry in log if entry["method"]]


# ---------------------------------------------------------------------------
# Negotiated version against modern and handshake-only servers
# ---------------------------------------------------------------------------

class TestNegotiation:
    async def test_modern_server_negotiates_2026_07_28(self, http_mcp_server):
        url, log = http_mcp_server("accept")
        mgr = _http_manager(url)
        try:
            names, _ = await _discover(mgr)
            assert "srv__echo" in names
            assert mgr.server_protocol_version("srv") == "2026-07-28"
            assert mgr.server_instructions("srv") == TEST_SERVER_INSTRUCTIONS
            assert await mgr.call_tool("srv__echo", {"message": "hi"}) == "hi"
        finally:
            await mgr.aclose()
        methods = _rpc_methods(log)
        assert methods[0] == "server/discover"
        assert "initialize" not in methods
        assert all(e["headers"].get("mcp-protocol-version") == "2026-07-28" for e in log if e["method"])

    async def test_http_server_rejecting_probe_falls_back_fast(self, http_mcp_server):
        """Gate 2b (1), HTTP: auto + a probe-rejecting server → 2025-11-25, well inside the budget."""
        url, log = http_mcp_server("reject")
        mgr = _http_manager(url)
        try:
            names, elapsed = await _discover(mgr)
            assert "srv__echo" in names
            assert elapsed < _FAST_CONNECT_SECONDS
            assert mgr.server_protocol_version("srv") == "2025-11-25"
            assert mgr.server_instructions("srv") == TEST_SERVER_INSTRUCTIONS
            assert await mgr.call_tool("srv__echo", {"message": "hi"}) == "hi"
        finally:
            await mgr.aclose()
        assert _rpc_methods(log)[:2] == ["server/discover", "initialize"]

    async def test_stdio_server_rejecting_probe_falls_back_fast(self):
        """Gate 2b (1), stdio."""
        mgr = _stdio_manager("reject")
        try:
            names, elapsed = await _discover(mgr)
            assert names == ["srv__echo"]
            assert elapsed < _FAST_CONNECT_SECONDS
            assert mgr.server_protocol_version("srv") == "2025-11-25"
            assert await mgr.call_tool("srv__echo", {"message": "hi"}) == "hi"
        finally:
            await mgr.aclose()


# ---------------------------------------------------------------------------
# Gate 2b: a server that silently ignores the probe
# ---------------------------------------------------------------------------

class TestSilentProbe:
    async def test_http_legacy_mode_connects(self, http_mcp_server):
        """Gate 2b (2), HTTP: protocol: legacy skips the probe entirely."""
        url, log = http_mcp_server("ignore")
        mgr = _http_manager(url, protocol="legacy")
        try:
            names, elapsed = await _discover(mgr)
            assert "srv__echo" in names
            assert elapsed < _DISCOVERY_TIMEOUT
            assert mgr.server_protocol_version("srv") == "2025-11-25"
            assert await mgr.call_tool("srv__echo", {"message": "hi"}) == "hi"
        finally:
            await mgr.aclose()
        assert "server/discover" not in _rpc_methods(log)

    async def test_stdio_legacy_mode_connects(self):
        """Gate 2b (2), stdio."""
        mgr = _stdio_manager("ignore", protocol="legacy")
        try:
            names, elapsed = await _discover(mgr)
            assert names == ["srv__echo"]
            assert elapsed < _DISCOVERY_TIMEOUT
            assert mgr.server_protocol_version("srv") == "2025-11-25"
        finally:
            await mgr.aclose()

    async def test_http_auto_mode_fails_within_budget_and_suggests_legacy(self, http_mcp_server, caplog):
        """Gate 2b (3), HTTP: pins the known limitation — the SDK waits 10s
        for the probe, longer than discovery_timeout — and the log hint."""
        url, _ = http_mcp_server("ignore")
        mgr = _http_manager(url)
        try:
            with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
                names, elapsed = await _discover(mgr)
            assert names == []
            assert not mgr.is_reachable("srv")
            assert elapsed < _DISCOVERY_TIMEOUT + 2
        finally:
            await mgr.aclose()
        assert "'srv'" in caplog.text
        assert "protocol: legacy" in caplog.text

    async def test_stdio_auto_mode_fails_within_budget_and_suggests_legacy(self, caplog):
        """Gate 2b (3), stdio."""
        mgr = _stdio_manager("ignore")
        try:
            with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
                names, elapsed = await _discover(mgr)
            assert names == []
            assert elapsed < _DISCOVERY_TIMEOUT + 2
        finally:
            await mgr.aclose()
        assert "'srv'" in caplog.text
        assert "protocol: legacy" in caplog.text

    async def test_timeout_hint_is_omitted_in_legacy_mode(self, caplog):
        # A legacy-mode timeout has some other cause; don't suggest the
        # setting that is already applied.
        mgr = _stdio_manager("ignore", protocol="legacy", discovery_timeout=1)
        with (
            patch.object(MCPClientManager, "_list_tools_on_server", side_effect=TimeoutError),
            caplog.at_level(logging.WARNING, logger=_LOGGER_NAME),
        ):
            await mgr.get_all_tools()
        assert "timed out" in caplog.text
        assert "protocol: legacy" not in caplog.text


# ---------------------------------------------------------------------------
# Gate 2c: x-mcp-header tool called on a connection that never listed tools
# ---------------------------------------------------------------------------

class TestHeaderMirroringOnFreshConnection:
    async def test_call_on_fresh_connection_recovers_from_header_mismatch(self, http_mcp_server):
        url, log = http_mcp_server("accept")
        # pool_size 0: discovery and the call each get their own connection,
        # so the calling connection never ran tools/list itself.
        mgr = _http_manager(url, pool_size=0)
        try:
            names, _ = await _discover(mgr)
            assert "srv__route" in names
            del log[:]
            result = await mgr.call_tool("srv__route", {"region": "eu", "message": "hi"})
        finally:
            await mgr.aclose()

        assert result == "eu:hi"
        calls = [(e["method"], e["headers"].get("mcp-param-region")) for e in log if e["method"]]
        # Fresh connection: probe, the call without the header (rejected with
        # HEADER_MISMATCH), the SDK's re-list, then the resent call with it.
        assert calls == [
            ("server/discover", None),
            ("tools/call", None),
            ("tools/list", None),
            ("tools/call", "eu"),
        ]

    async def test_pooled_connection_that_listed_tools_sends_header_first_time(self, http_mcp_server):
        url, log = http_mcp_server("accept")
        mgr = _http_manager(url, pool_size=1)
        try:
            await _discover(mgr)
            del log[:]
            result = await mgr.call_tool("srv__route", {"region": "eu", "message": "hi"})
        finally:
            await mgr.aclose()
        assert result == "eu:hi"
        calls = [(e["method"], e["headers"].get("mcp-param-region")) for e in log if e["method"]]
        assert calls == [("tools/call", "eu")]


# ---------------------------------------------------------------------------
# Gate 2a: OAuth refresh through the new connection path
# ---------------------------------------------------------------------------

def _oauth_app(mcp_app, token_log, *, token_status=200):
    """ASGI app: POST /token refreshes (or rejects) tokens; every other
    request goes to `mcp_app`, which requires `Bearer fresh-access`."""

    async def app(scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/token":
            body = b""
            while True:
                message = await receive()
                body += message.get("body", b"")
                if not message.get("more_body"):
                    break
            token_log.append(body.decode())
            if token_status == 200:
                payload = json.dumps({
                    "access_token": "fresh-access", "token_type": "Bearer",
                    "expires_in": 3600, "refresh_token": "fresh-refresh",
                }).encode()
            else:
                payload = b'{"error": "invalid_grant"}'
            await send({"type": "http.response.start", "status": token_status,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": payload})
            return
        await mcp_app(scope, receive, send)

    return app


class TestOAuthOnNewConnectionPath:
    async def _seed_expired_token(self, tmp_path, url, previous_error=None):
        from mcp.shared.auth import OAuthToken
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint

        fingerprint = compute_fingerprint(url, "orbit-test", [], 8765)
        storage = FileTokenStorage("srv", fingerprint=fingerprint)
        await storage.set_tokens(OAuthToken(access_token="stale-access", refresh_token="stale-refresh", expires_in=-60))
        if previous_error:
            await storage.set_last_error(previous_error)
        return storage

    async def test_expired_token_is_refreshed_and_persisted(self, tmp_path):
        port = _free_port()
        token_log: list = []
        log: list = []
        mcp_app, _ = _build_app(required_token="fresh-access", request_log=log)
        url = f"http://127.0.0.1:{port}/mcp"

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            await self._seed_expired_token(tmp_path, url, previous_error="refresh_rejected")
            with _LiveServer(_oauth_app(mcp_app, token_log), port=port):
                mgr = _http_manager(url, auth={"type": "oauth2", "client_id": "orbit-test"})
                try:
                    names, _ = await _discover(mgr)
                    assert "srv__echo" in names
                    assert mgr.server_protocol_version("srv") == "2026-07-28"
                finally:
                    await mgr.aclose()

            from services.mcp_oauth_token_storage import FileTokenStorage
            stored = FileTokenStorage("srv")
            tokens = await stored.get_tokens()
            last_error = await stored.get_last_error()

        assert len(token_log) == 1 and "grant_type=refresh_token" in token_log[0]
        assert tokens.access_token == "fresh-access"
        assert tokens.refresh_token == "fresh-refresh"
        # A real refresh is proof the credential works again.
        assert last_error is None
        # The 2026-07-28 probe itself carried the refreshed token.
        assert log[0]["method"] == "server/discover"
        assert log[0]["headers"]["authorization"] == "Bearer fresh-access"

    async def test_token_endpoint_401_does_not_clear_refresh_rejected(self, tmp_path):
        # Resource endpoint accepts anonymous requests; only the token
        # endpoint rejects the refresh. The connection succeeds, but nothing
        # proves the credential works, so refresh_rejected must survive.
        port = _free_port()
        token_log: list = []
        mcp_app, _ = _build_app()
        url = f"http://127.0.0.1:{port}/mcp"

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            await self._seed_expired_token(tmp_path, url, previous_error="refresh_rejected")
            with _LiveServer(_oauth_app(mcp_app, token_log, token_status=401), port=port):
                mgr = _http_manager(url, auth={"type": "oauth2", "client_id": "orbit-test"})
                try:
                    names, _ = await _discover(mgr)
                    assert "srv__echo" in names
                finally:
                    await mgr.aclose()

            from services.mcp_oauth_token_storage import FileTokenStorage
            last_error = await FileTokenStorage("srv").get_last_error()

        assert len(token_log) == 1
        assert last_error is not None and last_error["code"] == "refresh_rejected"
