"""
Integration tests for the real /mcp mount (fastmcp), not the docs-test dummy.

These exercise the actual mount + lifespan wiring end-to-end so a regression
like the one fixed here (wrong mount path, un-chained lifespan leaving the
StreamableHTTPSessionManager task group uninitialized) fails loudly instead
of only surfacing at runtime against a real deployment.
"""

import json
import socket
import sys
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

SCRIPT_DIR = Path(__file__).parent.absolute()
SERVER_DIR = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SERVER_DIR))

from inference_server import InferenceServer


class _DummyStaticFiles:
    def __init__(self, *args, **kwargs):
        pass

    async def __call__(self, scope, receive, send):
        return None


def _add_stub_chat_route(app: FastAPI) -> None:
    """Stand-in for the real routes (RouteConfigurator is patched out below).

    Gives FastMCP.from_fastapi a deterministic tool to reflect, so tests can
    assert a specific tool is listed and returns a known result.
    """

    @app.post("/v1/chat", operation_id="chat")
    async def chat(message: str) -> dict:
        return {"reply": f"echo: {message}"}


def _build_server(config: dict | None = None) -> InferenceServer:
    mock_logger = Mock()
    mock_thread_pool_manager = Mock()

    with patch("inference_server.load_config", return_value=config or {}), \
         patch("inference_server.LoggingConfigurator.setup_initial_logging", return_value=mock_logger), \
         patch("inference_server.LoggingConfigurator.setup_full_logging", return_value=mock_logger), \
         patch("inference_server.ConfigResolver"), \
         patch("inference_server.ServiceFactory"), \
         patch("inference_server.RouteConfigurator") as mock_route_configurator, \
         patch("inference_server.ConfigurationSummaryLogger"), \
         patch("inference_server.DatasourceFactory"), \
         patch("inference_server.ThreadPoolManager", return_value=mock_thread_pool_manager), \
         patch("inference_server.setup_aiohttp_session_tracking"), \
         patch("inference_server.StaticFiles", _DummyStaticFiles):
        mock_route_configurator.return_value.configure_routes.side_effect = _add_stub_chat_route
        server = InferenceServer(config_path="test-config.yaml")

    # Assigned as instance attributes (rather than patched on the class) so the
    # mocks stay in effect once the `with` block above exits and the app's
    # lifespan actually runs them from inside TestClient's context manager.
    server._initialize_services = AsyncMock()
    server._shutdown_services = AsyncMock()
    return server


# /mcp only accepts loopback callers by default, so the in-process client
# must present a loopback peer address (TestClient defaults to "testclient").
_LOOPBACK_PEER = ("127.0.0.1", 50000)
_REMOTE_PEER = ("203.0.113.7", 50000)


@pytest.fixture
def mcp_client():
    server = _build_server()
    with TestClient(server.app, client=_LOOPBACK_PEER) as client:
        yield client


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def live_mcp_url():
    """Serve the real app over HTTP so the SDK client can hold SSE streams open.

    An in-process ASGI transport buffers whole responses, which would hang the
    handshake-era client's standalone GET stream.
    """
    server = _build_server()
    port = _free_port()
    uv_server = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=uv_server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not uv_server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    uv_server.should_exit = True
    thread.join(timeout=10)


async def _connect_list_and_call(url: str, mode: str) -> tuple[str, list[str], str, list[str]]:
    """Return (protocol_version, tool names, chat result text, JSON-RPC methods sent)."""
    sent: list[str] = []

    async def record(request):
        try:
            sent.append(json.loads(request.content or b"{}").get("method", ""))
        except ValueError:
            sent.append("")

    async with (
        httpx2.AsyncClient(event_hooks={"request": [record]}) as http,
        Client(streamable_http_client(url, http_client=http), mode=mode) as client,
    ):
        tools = await client.list_tools()
        result = await client.call_tool("chat", {"message": "hi"})
        assert not result.is_error
        return client.protocol_version, [t.name for t in tools.tools], result.content[0].text, sent


def _modern_discover_body():
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "server/discover",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    }


_MODERN_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2026-07-28",
    "Mcp-Method": "server/discover",
}


def _initialize_body():
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }


class TestMCPMount:
    def test_initialize_succeeds_at_mcp(self, mcp_client):
        """The mount path + chained lifespan must serve a real MCP handshake at /mcp."""
        response = mcp_client.post(
            "/mcp",
            json=_initialize_body(),
            headers={
                "Accept": "application/json, text/event-stream",
                "Host": "localhost",
            },
        )

        assert response.status_code == 200
        assert "mcp-session-id" in response.headers


class TestMCPProtocolVersions:
    """/mcp serves both the handshake era and 2026-07-28, chosen per request."""

    @pytest.mark.asyncio
    async def test_handshake_client_negotiates_2025_11_25(self, live_mcp_url):
        version, tools, text, sent = await _connect_list_and_call(live_mcp_url, mode="legacy")

        assert version == "2025-11-25"
        assert sent[0] == "initialize"
        assert "chat" in tools
        assert "echo: hi" in text

    @pytest.mark.asyncio
    async def test_modern_client_negotiates_2026_07_28(self, live_mcp_url):
        version, tools, text, sent = await _connect_list_and_call(live_mcp_url, mode="auto")

        assert version == "2026-07-28"
        assert sent[0] == "server/discover"
        assert "initialize" not in sent
        assert "chat" in tools
        assert "echo: hi" in text


class TestMCPHostValidation:
    def test_rejects_non_localhost_host_header(self, mcp_client):
        response = mcp_client.post(
            "/mcp",
            json=_initialize_body(),
            headers={
                "Accept": "application/json, text/event-stream",
                "Host": "evil.example.com",
            },
        )

        assert response.status_code == 400

    def test_rejects_non_localhost_origin_header(self, mcp_client):
        response = mcp_client.post(
            "/mcp",
            json=_initialize_body(),
            headers={
                "Accept": "application/json, text/event-stream",
                "Origin": "https://evil.example.com",
            },
        )

        assert response.status_code == 400

    def test_allows_localhost_host_header(self, mcp_client):
        response = mcp_client.post(
            "/mcp",
            json=_initialize_body(),
            headers={
                "Accept": "application/json, text/event-stream",
                "Host": "127.0.0.1:3000",
            },
        )

        assert response.status_code == 200

    def test_rejects_non_localhost_host_header_modern(self, mcp_client):
        """2026-07-28 requests take a separate SDK path; the host check must still apply."""
        response = mcp_client.post(
            "/mcp",
            json=_modern_discover_body(),
            headers={**_MODERN_HEADERS, "Host": "evil.example.com"},
        )

        assert response.status_code == 400

    def test_rejects_non_localhost_origin_header_modern(self, mcp_client):
        response = mcp_client.post(
            "/mcp",
            json=_modern_discover_body(),
            headers={**_MODERN_HEADERS, "Origin": "https://evil.example.com"},
        )

        assert response.status_code == 400

    def test_allows_localhost_host_header_modern(self, mcp_client):
        response = mcp_client.post(
            "/mcp",
            json=_modern_discover_body(),
            headers={**_MODERN_HEADERS, "Host": "127.0.0.1:3000"},
        )

        assert response.status_code == 200


class TestMCPClientIpRestriction:
    """GHSA-4jqg-h6hg-7wgv: Host is client-controlled, so the source IP must be checked too."""

    def _post(self, client, headers=None):
        return client.post(
            "/mcp",
            json=_initialize_body(),
            headers={"Accept": "application/json, text/event-stream", "Host": "localhost", **(headers or {})},
        )

    def test_rejects_remote_client_spoofing_localhost_host(self):
        server = _build_server()
        with TestClient(server.app, client=_REMOTE_PEER) as client:
            response = self._post(client)

        assert response.status_code == 403

    def test_rejects_remote_client_spoofing_forwarded_for_without_trusted_proxy(self):
        server = _build_server()
        with TestClient(server.app, client=_REMOTE_PEER) as client:
            response = self._post(client, {"X-Forwarded-For": "127.0.0.1"})

        assert response.status_code == 403

    def test_rejects_remote_client_spoofing_localhost_host_modern(self):
        server = _build_server()
        with TestClient(server.app, client=_REMOTE_PEER) as client:
            response = client.post(
                "/mcp",
                json=_modern_discover_body(),
                headers={**_MODERN_HEADERS, "Host": "localhost"},
            )

        assert response.status_code == 403

    def test_allows_remote_client_in_configured_network(self):
        server = _build_server({"security": {"mcp": {"allowed_client_networks": ["203.0.113.0/24"]}}})
        with TestClient(server.app, client=_REMOTE_PEER) as client:
            response = self._post(client)

        assert response.status_code == 200

    def test_trusted_proxy_forwarded_remote_client_is_rejected(self):
        server = _build_server({"security": {"rate_limiting": {
            "trust_proxy_headers": True, "trusted_proxies": ["127.0.0.1/32"],
        }}})
        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            response = self._post(client, {"X-Forwarded-For": "198.51.100.9"})

        assert response.status_code == 403

    def test_trusted_proxy_appended_chain_does_not_trust_caller_entry(self):
        """An append-style proxy (nginx $proxy_add_x_forwarded_for) keeps the caller's own value leftmost."""
        server = _build_server({"security": {"rate_limiting": {
            "trust_proxy_headers": True, "trusted_proxies": ["127.0.0.1/32"],
        }}})
        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            response = self._post(client, {"X-Forwarded-For": "127.0.0.1, 198.51.100.9"})

        assert response.status_code == 403

    def test_trusted_proxy_all_trusted_chain_is_rejected(self):
        server = _build_server({"security": {"rate_limiting": {
            "trust_proxy_headers": True, "trusted_proxies": ["127.0.0.1/32"],
        }}})
        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            response = self._post(client, {"X-Forwarded-For": "127.0.0.1"})

        assert response.status_code == 403

    @pytest.mark.parametrize("header", ["X-Forwarded-For", "X-Real-IP", "Forwarded"])
    def test_loopback_proxy_without_proxy_trust_is_rejected(self, header):
        """A same-host reverse proxy makes remote callers look like loopback (docs/server.md nginx example)."""
        server = _build_server()
        value = "for=198.51.100.9" if header == "Forwarded" else "198.51.100.9"
        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            response = self._post(client, {header: value})

        assert response.status_code == 403

    def test_forwarding_headers_from_untrusted_proxy_are_rejected(self):
        server = _build_server({"security": {"rate_limiting": {
            "trust_proxy_headers": True, "trusted_proxies": ["10.0.0.0/8"],
        }}})
        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            response = self._post(client, {"X-Forwarded-For": "198.51.100.9"})

        assert response.status_code == 403

    @pytest.mark.parametrize("headers", [
        {"Forwarded": "for=198.51.100.9"},
        {"X-Forwarded-For": ""},
        {"X-Forwarded-For": "localhost"},
        {"X-Forwarded-For": "::ffff:127.evil"},
        {"X-Real-IP": "localhost"},
    ])
    def test_trusted_proxy_without_usable_client_address_is_rejected(self, headers):
        server = _build_server({"security": {"rate_limiting": {
            "trust_proxy_headers": True, "trusted_proxies": ["127.0.0.1/32"],
        }}})
        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            response = self._post(client, headers)

        assert response.status_code == 403

    def test_repeated_forwarded_for_fields_use_trusted_end(self):
        server = _build_server({"security": {
            "rate_limiting": {"trust_proxy_headers": True, "trusted_proxies": ["127.0.0.1/32"]},
            "mcp": {"allowed_client_networks": ["203.0.113.0/24"]},
        }})
        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            response = client.post(
                "/mcp",
                json=_initialize_body(),
                headers=[
                    ("Accept", "application/json, text/event-stream"),
                    ("Host", "localhost"),
                    ("X-Forwarded-For", "203.0.113.5"),  # caller-supplied, inside allowed network
                    ("X-Forwarded-For", "198.51.100.9"),  # appended by the trusted proxy
                ],
            )

        assert response.status_code == 403

    def test_mapped_ipv6_proxy_hop_does_not_authorize_remote_client(self):
        server = _build_server({"security": {"rate_limiting": {
            "trust_proxy_headers": True, "trusted_proxies": ["127.0.0.1/32"],
        }}})
        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            response = self._post(client, {"X-Forwarded-For": "198.51.100.9, ::ffff:127.0.0.1"})

        assert response.status_code == 403

    def test_mapped_ipv6_client_matches_ipv4_allowed_network(self):
        server = _build_server({"security": {"mcp": {"allowed_client_networks": ["203.0.113.0/24"]}}})
        with TestClient(server.app, client=("::ffff:203.0.113.7", 50000)) as client:
            response = self._post(client)

        assert response.status_code == 200

    def test_mapped_cidr_trusted_proxy_hop_does_not_authorize_remote_client(self):
        server = _build_server({"security": {"rate_limiting": {
            "trust_proxy_headers": True, "trusted_proxies": ["10.0.0.1/32", "::ffff:127.0.0.0/104"],
        }}})
        # The loopback hop is trusted only through the mapped CIDR.
        with TestClient(server.app, client=("10.0.0.1", 50000)) as client:
            response = self._post(client, {"X-Forwarded-For": "198.51.100.9, ::ffff:127.0.0.1"})

        assert response.status_code == 403

    def test_hex_mapped_client_matches_ipv4_allowed_network(self):
        server = _build_server({"security": {"mcp": {"allowed_client_networks": ["203.0.113.0/24"]}}})
        with TestClient(server.app, client=("::ffff:cb00:7107", 50000)) as client:  # 203.0.113.7
            response = self._post(client)

        assert response.status_code == 200

    def test_non_mcp_paths_are_not_restricted(self):
        server = _build_server()
        with TestClient(server.app, client=_REMOTE_PEER) as client:
            response = client.post("/v1/chat", params={"message": "hi"})

        assert response.status_code == 200


class TestMCPMountDisabledByAuth:
    def test_require_authenticated_user_unmounts_mcp_for_both_eras(self):
        server = _build_server({"auth": {"require_authenticated_user": True}})
        assert server.mcp_app is None

        with TestClient(server.app, client=_LOOPBACK_PEER) as client:
            handshake = client.post(
                "/mcp",
                json=_initialize_body(),
                headers={"Accept": "application/json, text/event-stream", "Host": "localhost"},
            )
            modern = client.post(
                "/mcp",
                json=_modern_discover_body(),
                headers={**_MODERN_HEADERS, "Host": "localhost"},
            )

        assert handshake.status_code == 404
        assert modern.status_code == 404
