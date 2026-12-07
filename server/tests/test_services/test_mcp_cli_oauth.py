#!/usr/bin/env python3
"""Unit tests for the CLI's OAuth login helpers (bin/orbit/commands/mcp.py).

Exercises the exact gap flagged in review: presetting
OAuthClientProvider.context.client_info from a preregistered client_id is
not enough by itself — the SDK's own lazy _initialize() (run on the first
authenticated request) unconditionally overwrites it from storage unless the
provider is also marked pre-initialized. These tests drive a provider
through its first request via async_auth_flow to prove the static
client_info survives that guard, and that _load_server_config expands
${VAR} references in auth.client_id/client_secret the same way
MCPClientManager._expand_headers does for headers.
"""

import asyncio
import os
import sys

import pytest

server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(server_dir)
repo_root = os.path.dirname(server_dir)
sys.path.append(repo_root)

from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import OAuthClientMetadata
from services.mcp_oauth_token_storage import FileTokenStorage

import bin.orbit.commands.mcp as mcp_cli


def _make_provider(tmp_path, server_name="google-drive", url="https://drivemcp.googleapis.com/mcp/v1"):
    metadata = OAuthClientMetadata(
        redirect_uris=["http://127.0.0.1:8765/callback"],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        client_name="ORBIT",
    )
    storage = FileTokenStorage(server_name, state_dir=tmp_path)
    provider = OAuthClientProvider(
        server_url=url,
        client_metadata=metadata,
        storage=storage,
        redirect_handler=None,
        callback_handler=None,
    )
    return provider, storage


class TestPrimeStaticClient:
    @pytest.mark.asyncio
    async def test_sets_client_info_and_marks_initialized(self, tmp_path):
        provider, storage = _make_provider(tmp_path)

        await mcp_cli._prime_static_client(
            provider, storage, "preregistered-id", "shh",
            ["http://127.0.0.1:8765/callback"], None,
        )

        assert provider.context.client_info.client_id == "preregistered-id"
        assert provider.context.client_info.client_secret == "shh"
        assert provider._initialized is True

    @pytest.mark.asyncio
    async def test_client_info_survives_sdks_lazy_initialize_on_first_request(self, tmp_path):
        # The regression this guards against: without provider._initialized
        # being set, async_auth_flow's own `if not self._initialized: await
        # self._initialize()` guard fires on the first request and
        # overwrites context.client_info with `await
        # storage.get_client_info()` — None here, since nothing was ever
        # dynamically registered — which would silently discard the static
        # client_id and send the flow toward dynamic registration instead.
        provider, storage = _make_provider(tmp_path)
        assert await storage.get_client_info() is None  # nothing stored yet

        await mcp_cli._prime_static_client(
            provider, storage, "preregistered-id", None,
            ["http://127.0.0.1:8765/callback"], None,
        )

        import httpx2

        request = httpx2.Request("GET", provider.context.server_url)
        flow = provider.async_auth_flow(request)
        sent_request = await flow.__anext__()  # drive the flow to its first yielded request

        assert provider.context.client_info.client_id == "preregistered-id"
        assert provider._initialized is True
        # The first yielded request must be the caller's own GET, not a
        # dynamic client registration POST — proof _initialize() (and thus
        # registration) never ran.
        assert sent_request.method == "GET"

        await flow.aclose()

    @pytest.mark.asyncio
    async def test_loads_existing_tokens_alongside_static_client_info(self, tmp_path):
        from mcp.shared.auth import OAuthToken

        provider, storage = _make_provider(tmp_path)
        await storage.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=3600))

        await mcp_cli._prime_static_client(
            provider, storage, "preregistered-id", None,
            ["http://127.0.0.1:8765/callback"], None,
        )

        assert provider.context.current_tokens.access_token == "a"


class TestLoginChecksFingerprintBeforeLoadingCredentials:
    """If the server's url/client_id/scopes/redirect_port changed since the
    last login, `mcp login` must invalidate the old token file before the
    SDK (or _prime_static_client) can read it — otherwise a bearer token
    minted for the previous configuration could be sent to the new endpoint
    instead of starting a fresh authorization flow."""

    @pytest.mark.asyncio
    async def test_mismatched_token_is_cleared_before_the_session_is_built(self, tmp_path, monkeypatch):
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock, MagicMock, patch

        from mcp.shared.auth import OAuthToken

        from services.mcp_oauth_token_storage import compute_fingerprint

        server_name = "google-drive"
        url = "https://drivemcp.googleapis.com/mcp/v1"
        old_fingerprint = compute_fingerprint(url, None, [], 8765)
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            await FileTokenStorage(server_name, fingerprint=old_fingerprint).set_tokens(
                OAuthToken(access_token="stale", refresh_token="stale-r", expires_in=3600)
            )

            captured = {}

            @asynccontextmanager
            async def fake_create_mcp_http_client(headers=None, auth=None, **kwargs):
                # The provider's context must already have no stale token by
                # the time the HTTP client (and thus any real request) is
                # built — this is the earliest point the SDK could leak it.
                captured["current_tokens"] = auth.context.current_tokens
                yield MagicMock()

            @asynccontextmanager
            async def fake_streamable_http_client(url, http_client=None):
                yield MagicMock(), MagicMock()

            @asynccontextmanager
            async def fake_client(transport, **kwargs):
                async with transport:
                    client = MagicMock()
                    client.list_tools = AsyncMock(return_value=MagicMock(tools=[]))
                    yield client

            cmd = mcp_cli.MCPLoginCommand(__import__(
                "bin.orbit.utils.output", fromlist=["OutputFormatter"]
            ).OutputFormatter())

            with patch("mcp.shared._httpx_utils.create_mcp_http_client", fake_create_mcp_http_client), \
                 patch("mcp.client.streamable_http.streamable_http_client", fake_streamable_http_client), \
                 patch("mcp.client.Client", fake_client), \
                 pytest.raises(RuntimeError, match="No token was issued"):
                # A different client_id than old_fingerprint used — simulates
                # the config having changed since the stale token was stored.
                await cmd._login(server_name, url, [], 8765, client_id="new-client-id", client_secret=None)

        assert captured["current_tokens"] is None


class TestLoadServerConfigExpandsAuthEnvVars:
    def _write_config(self, tmp_path):
        config_path = tmp_path / "mcp_clients.yaml"
        config_path.write_text(
            """mcp_clients:
  enabled: true
  servers:
    - name: "google-drive"
      transport: "http"
      url: "https://drivemcp.googleapis.com/mcp/v1"
      auth:
        type: "oauth2"
        client_id: "${TEST_ORBIT_OAUTH_CLIENT_ID}"
        client_secret: "${TEST_ORBIT_OAUTH_CLIENT_SECRET}"
      enabled: false
""",
            encoding="utf-8",
        )
        return config_path

    def test_execute_expands_client_id_and_secret_env_vars(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TEST_ORBIT_OAUTH_CLIENT_ID", "real-client-id")
        monkeypatch.setenv("TEST_ORBIT_OAUTH_CLIENT_SECRET", "real-client-secret")
        config_path = self._write_config(tmp_path)

        captured = {}

        async def fake_login(self, server_name, url, scopes, port, client_id=None, client_secret=None, listener=None,
                             protocol="auto"):
            captured["client_id"] = client_id
            captured["client_secret"] = client_secret

        monkeypatch.setattr(mcp_cli.MCPLoginCommand, "_login", fake_login)

        from bin.orbit.utils.output import OutputFormatter

        cmd = mcp_cli.MCPLoginCommand(OutputFormatter())
        args = type("Args", (), {"server_name": "google-drive", "config": str(config_path), "port": None})()
        result = cmd.execute(args)

        assert result == 0
        assert captured["client_id"] == "real-client-id"
        assert captured["client_secret"] == "real-client-secret"

    def test_execute_leaves_unset_var_as_literal_text(self, tmp_path, monkeypatch):
        monkeypatch.delenv("TEST_ORBIT_OAUTH_CLIENT_ID", raising=False)
        monkeypatch.delenv("TEST_ORBIT_OAUTH_CLIENT_SECRET", raising=False)
        config_path = self._write_config(tmp_path)

        captured = {}

        async def fake_login(self, server_name, url, scopes, port, client_id=None, client_secret=None, listener=None,
                             protocol="auto"):
            captured["client_id"] = client_id

        monkeypatch.setattr(mcp_cli.MCPLoginCommand, "_login", fake_login)

        from bin.orbit.utils.output import OutputFormatter

        cmd = mcp_cli.MCPLoginCommand(OutputFormatter())
        args = type("Args", (), {"server_name": "google-drive", "config": str(config_path), "port": None})()
        cmd.execute(args)

        # os.path.expandvars leaves an unset ${VAR} as the literal text
        # rather than silently substituting an empty string — matching
        # MCPClientManager._expand_headers's semantics.
        assert captured["client_id"] == "${TEST_ORBIT_OAUTH_CLIENT_ID}"


# ---------------------------------------------------------------------------
# `protocol` (auto | legacy): the CLI negotiates exactly as the server does
# ---------------------------------------------------------------------------

class TestResolveProtocol:
    def _write(self, tmp_path, block_protocol=None, server_protocol=None):
        lines = ["mcp_clients:", "  enabled: true"]
        if block_protocol is not None:
            lines.append(f"  protocol: {block_protocol}")
        lines += ["  servers:", '    - name: "srv"', '      transport: "http"', '      url: "http://127.0.0.1:9/mcp"']
        if server_protocol is not None:
            lines.append(f"      protocol: {server_protocol}")
        path = tmp_path / "mcp_clients.yaml"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    def _resolve(self, path):
        return mcp_cli._resolve_protocol(path, mcp_cli._load_server_config(path, "srv"))

    def test_defaults_to_auto(self, tmp_path):
        assert self._resolve(self._write(tmp_path)) == "auto"

    def test_server_entry_wins(self, tmp_path):
        assert self._resolve(self._write(tmp_path, block_protocol="auto", server_protocol="legacy")) == "legacy"

    def test_mcp_clients_default_applies(self, tmp_path):
        assert self._resolve(self._write(tmp_path, block_protocol="legacy")) == "legacy"

    def test_invalid_server_value_falls_back_to_the_default(self, tmp_path):
        # Same fallback as MCPClientManager.setting(): one level down, not
        # straight to the hardcoded default.
        assert self._resolve(self._write(tmp_path, block_protocol="legacy", server_protocol="modern")) == "legacy"

    def test_execute_passes_the_resolved_protocol_to_login(self, tmp_path, monkeypatch):
        path = tmp_path / "mcp_clients.yaml"
        path.write_text(
            """mcp_clients:
  protocol: legacy
  servers:
    - name: "srv"
      transport: "http"
      url: "http://127.0.0.1:9/mcp"
      auth:
        type: "oauth2"
""",
            encoding="utf-8",
        )
        captured = {}

        async def fake_login(self, *args, protocol="auto", **kwargs):
            captured["protocol"] = protocol

        monkeypatch.setattr(mcp_cli.MCPLoginCommand, "_login", fake_login)
        monkeypatch.setattr(mcp_cli, "_bind_loopback_listener", lambda port: TestLoginClosesListener._Listener())
        from bin.orbit.utils.output import OutputFormatter

        args = type("Args", (), {"server_name": "srv", "config": str(path), "port": None})()
        assert mcp_cli.MCPLoginCommand(OutputFormatter()).execute(args) == 0
        assert captured["protocol"] == "legacy"


# ---------------------------------------------------------------------------
# End-to-end login: a real OAuth authorization-code flow against a fake
# authorization server in front of mcp_http_test_server
# ---------------------------------------------------------------------------

_ACCESS_TOKEN = "cli-access"


def _authorization_server(mcp_app, origin_ref, token_requests):
    """ASGI app: RFC 8414 metadata + /token on the resource's own origin
    (no protected-resource metadata, the SDK's legacy no-PRM path); every
    other request goes to `mcp_app`, which requires Bearer cli-access."""
    import json

    async def respond(send, status, payload):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": json.dumps(payload).encode()})

    async def app(scope, receive, send):
        if scope["type"] != "http":
            await mcp_app(scope, receive, send)
            return
        path = scope["path"]
        origin = origin_ref["origin"]
        if path.startswith("/.well-known/oauth-authorization-server"):
            await respond(send, 200, {
                "issuer": origin,
                "authorization_endpoint": f"{origin}/authorize",
                "token_endpoint": f"{origin}/token",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
            })
            return
        if path.startswith("/.well-known/"):
            await respond(send, 404, {"error": "not_found"})
            return
        if path == "/token":
            body = b""
            while True:
                message = await receive()
                body += message.get("body", b"")
                if not message.get("more_body"):
                    break
            token_requests.append(body.decode())
            await respond(send, 200, {
                "access_token": _ACCESS_TOKEN, "token_type": "Bearer",
                "expires_in": 3600, "refresh_token": "cli-refresh",
            })
            return
        await mcp_app(scope, receive, send)

    return app


class TestLoginEndToEnd:
    async def _login(self, tmp_path, monkeypatch, discover, protocol):
        import time
        from unittest.mock import patch
        from urllib.parse import parse_qs, urlparse

        sys.path.append(os.path.dirname(os.path.abspath(__file__)))
        from mcp_http_test_server import _build_app
        from test_mcp_protocol_negotiation import _free_port, _LiveServer

        from bin.orbit.utils.output import OutputFormatter

        request_log: list = []
        token_requests: list = []
        mcp_app, _ = _build_app(required_token=_ACCESS_TOKEN, discover=discover, request_log=request_log)
        port = _free_port()
        origin_ref = {"origin": f"http://127.0.0.1:{port}"}
        url = f"{origin_ref['origin']}/mcp"

        # Stand in for the browser: capture the authorize URL, then hand the
        # loopback callback a code and the state the SDK generated.
        authorize = {}
        monkeypatch.setattr(mcp_cli.webbrowser, "open", lambda u: authorize.setdefault("url", u) or True)

        def fake_wait_for_callback(listener, *_args):
            result = mcp_cli._CallbackResult()
            result.code = "auth-code"
            result.state = parse_qs(urlparse(authorize["url"]).query)["state"][0]
            return result

        monkeypatch.setattr(mcp_cli, "_wait_for_callback", fake_wait_for_callback)

        cmd = mcp_cli.MCPLoginCommand(OutputFormatter())
        redirect_port = _free_port()
        listener = mcp_cli._bind_loopback_listener(redirect_port)
        try:
            with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path), \
                 _LiveServer(_authorization_server(mcp_app, origin_ref, token_requests), port=port):
                started = time.monotonic()
                await cmd._login(
                    "srv", url, [], redirect_port, client_id="orbit-cli-test", listener=listener, protocol=protocol,
                )
                elapsed = time.monotonic() - started
                tokens = await FileTokenStorage("srv").get_tokens()
        finally:
            listener.server_close()

        methods = [entry["method"] for entry in request_log if entry["method"]]
        return tokens, methods, token_requests, elapsed

    @pytest.mark.asyncio
    async def test_legacy_login_against_a_server_that_ignores_the_probe(self, tmp_path, monkeypatch):
        tokens, methods, token_requests, elapsed = await self._login(tmp_path, monkeypatch, "ignore", "legacy")

        assert tokens.access_token == _ACCESS_TOKEN
        assert len(token_requests) == 1 and "grant_type=authorization_code" in token_requests[0]
        # Never probed, so never waited on the probe.
        assert "server/discover" not in methods
        assert methods[0] == "initialize"
        assert elapsed < 5

    @pytest.mark.asyncio
    async def test_auto_login_negotiates_2026_07_28(self, tmp_path, monkeypatch):
        tokens, methods, token_requests, _ = await self._login(tmp_path, monkeypatch, "accept", "auto")

        assert tokens.access_token == _ACCESS_TOKEN
        assert len(token_requests) == 1
        assert methods[0] == "server/discover"
        assert "initialize" not in methods
        assert "tools/call" in methods


class TestResolveProtocolExpandsEnvVars:
    """`protocol` goes through the server's own ${VAR} / ${VAR:-default}
    expansion (config_manager._process_env_vars) before precedence is
    resolved — a literal placeholder would be invalid and fall back to auto,
    probing a server the operator configured to be dialed as legacy."""

    def _resolve(self, tmp_path, block_protocol=None, server_protocol=None):
        return TestResolveProtocol()._resolve(
            TestResolveProtocol()._write(tmp_path, block_protocol, server_protocol)
        )

    def test_server_entry_placeholder_is_expanded(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TEST_ORBIT_MCP_MODE", "legacy")
        assert self._resolve(tmp_path, server_protocol='"${TEST_ORBIT_MCP_MODE}"') == "legacy"

    def test_block_default_placeholder_is_expanded(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TEST_ORBIT_MCP_MODE", "legacy")
        assert self._resolve(tmp_path, block_protocol='"${TEST_ORBIT_MCP_MODE}"') == "legacy"

    def test_placeholder_default_applies_when_unset(self, tmp_path, monkeypatch):
        monkeypatch.delenv("TEST_ORBIT_MCP_MODE", raising=False)
        assert self._resolve(tmp_path, server_protocol='"${TEST_ORBIT_MCP_MODE:-legacy}"') == "legacy"


class TestLoginClosesListener:
    """The loopback listener is closed on every exit from `orbit mcp login`,
    not only on Ctrl-C — success (e.g. a token that was already valid, so no
    callback ever consumed it) and failure alike."""

    class _Listener:
        def __init__(self):
            self.closed = 0

        def server_close(self):
            self.closed += 1

    def _run(self, tmp_path, monkeypatch, fake_login):
        path = tmp_path / "mcp_clients.yaml"
        path.write_text(
            'mcp_clients:\n  servers:\n    - name: "srv"\n      transport: "http"\n'
            '      url: "http://127.0.0.1:9/mcp"\n      auth:\n        type: "oauth2"\n',
            encoding="utf-8",
        )
        listener = self._Listener()
        monkeypatch.setattr(mcp_cli, "_bind_loopback_listener", lambda port: listener)
        monkeypatch.setattr(mcp_cli.MCPLoginCommand, "_login", fake_login)
        from bin.orbit.utils.output import OutputFormatter

        args = type("Args", (), {"server_name": "srv", "config": str(path), "port": None})()
        return mcp_cli.MCPLoginCommand(OutputFormatter()).execute(args), listener

    def test_closed_after_success(self, tmp_path, monkeypatch):
        async def fake_login(self, *args, **kwargs):
            return None

        result, listener = self._run(tmp_path, monkeypatch, fake_login)
        assert result == 0
        assert listener.closed >= 1

    def test_closed_after_failure(self, tmp_path, monkeypatch):
        async def fake_login(self, *args, **kwargs):
            raise RuntimeError("boom")

        result, listener = self._run(tmp_path, monkeypatch, fake_login)
        assert result == 1
        assert listener.closed >= 1

    def test_closed_after_cancel(self, tmp_path, monkeypatch):
        async def fake_login(self, *args, **kwargs):
            raise KeyboardInterrupt

        result, listener = self._run(tmp_path, monkeypatch, fake_login)
        assert result == 130
        assert listener.closed >= 1


_SIGINT_SCRIPT = r'''
import asyncio, sys
sys.path.insert(0, sys.argv[1])
from bin.orbit.commands import mcp as mcp_cli
from bin.orbit.utils.output import OutputFormatter

async def fake_login(self, server_name, url, scopes, port, client_id, client_secret, listener, protocol="auto"):
    # The real blocking path: the callback wait parked in an executor worker.
    task = asyncio.ensure_future(mcp_cli._await_callback(listener, timeout=float(sys.argv[4])))
    await asyncio.sleep(0.3)  # let the worker start blocking
    print("WAITING", flush=True)
    await task

mcp_cli.MCPLoginCommand._login = fake_login
args = type("Args", (), {"server_name": "srv", "config": sys.argv[2], "port": int(sys.argv[3])})()
sys.exit(mcp_cli.MCPLoginCommand(OutputFormatter()).execute(args))
'''


def _stalled_peer(port: int, partial: bytes):
    """Connect to the callback listener and send `partial` (possibly nothing)
    without ever completing the request, then give the worker time to
    accept it and block reading it. The caller closes the socket."""
    import socket
    import time

    conn = socket.create_connection(("127.0.0.1", port))
    if partial:
        conn.sendall(partial)
    time.sleep(0.5)
    return conn


class TestLoginCtrlCWithBlockedCallbackWorker:
    """A real SIGINT while the callback worker is blocked: asyncio.run()
    joins its default executor before re-raising KeyboardInterrupt, so the
    worker itself must stop promptly — closing the socket afterwards (in
    execute's handler) is too late to help.

    Run both with no connection (worker waiting in accept) and with a peer
    that connected and sent an incomplete request (worker blocked reading
    that connection) — the second is the case a slice timeout on accept
    alone doesn't cover."""

    @pytest.mark.parametrize("peer", [None, b"", b"GET /callback?code="])
    def test_sigint_exits_promptly_and_frees_the_port(self, tmp_path, peer):
        import signal
        import subprocess
        import sys
        import time

        from tests.test_services.test_mcp_protocol_negotiation import _free_port

        port = _free_port()
        config = tmp_path / "mcp_clients.yaml"
        config.write_text(
            'mcp_clients:\n  servers:\n    - name: "srv"\n      transport: "http"\n'
            '      url: "http://127.0.0.1:9/mcp"\n      auth:\n        type: "oauth2"\n',
            encoding="utf-8",
        )
        project_root = str(mcp_cli._PROJECT_ROOT)
        callback_timeout = 30.0
        with subprocess.Popen(
            [sys.executable, "-c", _SIGINT_SCRIPT, project_root, str(config), str(port), str(callback_timeout)],
            cwd=project_root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ) as proc:
            try:
                assert proc.stdout.readline().strip() == "WAITING"
                if peer is not None:
                    conn = _stalled_peer(port, peer)
                started = time.monotonic()
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=10)
                elapsed = time.monotonic() - started
                output = proc.stdout.read()
            finally:
                if proc.poll() is None:
                    proc.kill()
                if peer is not None:
                    conn.close()

        assert proc.returncode == 130, output
        assert "Login cancelled." in output
        # Nothing else reaches the operator's terminal: no traceback from the
        # cut connection (handle_error) or from the worker thread.
        assert "Traceback" not in output and "Exception" not in output, output
        assert elapsed < 3, f"Ctrl-C took {elapsed:.1f}s — waited on the callback worker"
        # Released: the next `orbit mcp login` can bind it again. (A plain
        # bind could still fail on a cut connection's TIME_WAIT; the real
        # listener sets SO_REUSEADDR, so test with that.)
        mcp_cli._bind_loopback_listener(port).server_close()


class TestAwaitCallback:
    @pytest.mark.asyncio
    async def test_returns_the_redirect_params_and_closes_the_listener(self):
        import httpx
        from tests.test_services.test_mcp_protocol_negotiation import _free_port

        port = _free_port()
        listener = mcp_cli._bind_loopback_listener(port)
        waiting = asyncio.ensure_future(mcp_cli._await_callback(listener, timeout=10))
        async with httpx.AsyncClient() as http:
            await http.get(f"http://127.0.0.1:{port}/callback?code=abc&state=xyz&iss=https://as.example")
        result = await asyncio.wait_for(waiting, 5)

        assert (result.code, result.state, result.iss) == ("abc", "xyz", "https://as.example")
        assert listener.socket.fileno() == -1  # closed

    @pytest.mark.asyncio
    async def test_gives_up_after_the_timeout(self):
        from tests.test_services.test_mcp_protocol_negotiation import _free_port

        listener = mcp_cli._bind_loopback_listener(_free_port())
        result = await asyncio.wait_for(mcp_cli._await_callback(listener, timeout=0.3), 5)
        assert not result.received and result.code is None


class TestAwaitCallbackWithStalledConnection:
    """A peer that connects and never finishes its request must not hold the
    worker past cancellation or past the callback deadline."""

    async def _worker_finished(self, listener, within: float) -> bool:
        # The worker closes the listener as its last step.
        deadline = asyncio.get_running_loop().time() + within
        while asyncio.get_running_loop().time() < deadline:
            if listener.socket.fileno() == -1:
                return True
            await asyncio.sleep(0.05)
        return False

    @pytest.mark.parametrize("partial", [b"", b"GET /callback?code="])
    @pytest.mark.asyncio
    async def test_cancellation_stops_a_worker_reading_a_stalled_connection(self, partial):
        from tests.test_services.test_mcp_protocol_negotiation import _free_port

        port = _free_port()
        listener = mcp_cli._bind_loopback_listener(port)
        waiting = asyncio.ensure_future(mcp_cli._await_callback(listener, timeout=30))
        conn = await asyncio.to_thread(_stalled_peer, port, partial)
        try:
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            assert await self._worker_finished(listener, within=2)
        finally:
            conn.close()

    @pytest.mark.parametrize("partial", [b"", b"GET /callback?code="])
    @pytest.mark.asyncio
    async def test_deadline_applies_while_reading_a_stalled_connection(self, partial):
        from tests.test_services.test_mcp_protocol_negotiation import _free_port

        port = _free_port()
        listener = mcp_cli._bind_loopback_listener(port)
        waiting = asyncio.ensure_future(mcp_cli._await_callback(listener, timeout=1.0))
        conn = await asyncio.to_thread(_stalled_peer, port, partial)
        try:
            result = await asyncio.wait_for(waiting, 3)
            assert not result.received and result.code is None
            assert await self._worker_finished(listener, within=2)
        finally:
            conn.close()
