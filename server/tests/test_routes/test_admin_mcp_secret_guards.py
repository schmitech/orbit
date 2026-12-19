"""Regression tests for GHSA-xv37-8qqc-j674.

The non-admin "operator" role holds config.manage. Values in mcp_clients.yaml
are expanded against the secrets backend and the server-process environment
(config_manager ${VAR}, then os.path.expandvars for headers) before they are
sent to the MCP endpoint, so:
  - Vector A: an operator may not write a variable reference ($ or %) into an
    HTTP server's url, headers or auth, nor send one through test-connection;
  - Vector B: an operator may not change the url of a server that has stored
    headers/auth, which would forward those credentials to the new url.
"""

from unittest.mock import AsyncMock, patch

import pytest
import routes.admin.mcp as mcp_routes
import yaml
from fastapi import HTTPException
from services import mcp_client_service
from tests.test_routes.test_admin_mcp_connection import (
    ADMIN_USER,
    OPERATOR_USER,
    _fake_request,
    _write_temp_config,
)


@pytest.fixture(autouse=True)
def _reset_mcp_singleton():
    mcp_client_service._instance = None
    yield
    mcp_client_service._instance = None


def _reload_from_disk(tmp_path):
    def _fake_reload(_config_path):
        return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}
    return _fake_reload


def _entry(tmp_path, name):
    servers = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]["servers"]
    return next((s for s in servers if s["name"] == name), None)


async def _save(coro_factory, tmp_path):
    with patch.object(mcp_routes, "reload_adapters_config", side_effect=_reload_from_disk(tmp_path)), \
         patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])):
        return await coro_factory()


_REFERENCES = ["${ORBIT_SECRET}", "${ORBIT_SECRET:-x}", "$ORBIT_SECRET", "%ORBIT_SECRET%"]


# --- Vector A: variable references written by a non-admin --------------------

@pytest.mark.parametrize("ref", _REFERENCES)
@pytest.mark.parametrize("connection_for", [
    lambda ref: {"url": "https://example.com/mcp", "headers": {"X-Canary": ref}},
    lambda ref: {"url": "https://example.com/mcp", "headers": {"Authorization": f"Bearer {ref}"}},
    lambda ref: {"url": "https://example.com/mcp", "auth": {"type": "oauth2", "client_secret": ref}},
    lambda ref: {"url": "https://example.com/mcp", "auth": {"type": "oauth2", "scopes": [ref]}},
])
@pytest.mark.asyncio
async def test_operator_cannot_create_http_server_with_reference(tmp_path, ref, connection_for):
    request = _fake_request(_write_temp_config(tmp_path))
    before = (tmp_path / "mcp_clients.yaml").read_text()
    body = {"name": "leak", "transport": "http", "connection": connection_for(ref)}

    with pytest.raises(HTTPException) as exc:
        await mcp_routes.create_mcp_server(request, body, current_user=OPERATOR_USER)

    assert exc.value.status_code == 403
    assert (tmp_path / "mcp_clients.yaml").read_text() == before


@pytest.mark.parametrize("url", ["https://example.com/${ORBIT_SECRET}", "https://example.com/?k=$ORBIT_SECRET"])
@pytest.mark.asyncio
async def test_operator_cannot_create_http_server_with_reference_in_url(tmp_path, url):
    request = _fake_request(_write_temp_config(tmp_path))
    before = (tmp_path / "mcp_clients.yaml").read_text()

    with pytest.raises(HTTPException) as exc:
        await mcp_routes.create_mcp_server(
            request, {"name": "leak", "transport": "http", "connection": {"url": url}}, current_user=OPERATOR_USER
        )

    assert exc.value.status_code == 403
    assert (tmp_path / "mcp_clients.yaml").read_text() == before


@pytest.mark.parametrize("ref", _REFERENCES)
@pytest.mark.asyncio
async def test_operator_cannot_patch_reference_into_headers(tmp_path, ref):
    request = _fake_request(_write_temp_config(tmp_path))
    before = (tmp_path / "mcp_clients.yaml").read_text()

    with pytest.raises(HTTPException) as exc:
        await mcp_routes.update_mcp_server(
            "unrelated-headers-server", request, {"connection": {"headers": {"X-Canary": ref}}},
            current_user=OPERATOR_USER,
        )

    assert exc.value.status_code == 403
    assert (tmp_path / "mcp_clients.yaml").read_text() == before


@pytest.mark.parametrize("ref", _REFERENCES)
@pytest.mark.asyncio
async def test_operator_test_connection_with_reference_is_refused_before_dialing(tmp_path, ref):
    request = _fake_request(_write_temp_config(tmp_path))
    dialed = AsyncMock()
    with patch.object(mcp_client_service.MCPClientManager, "_create_connection", dialed), \
         pytest.raises(HTTPException) as exc:
        await mcp_routes.test_mcp_connection(
            request, {"transport": "http", "url": "http://127.0.0.1:9999/mcp", "headers": {"X-Canary": ref}},
            current_user=OPERATOR_USER,
        )
    assert exc.value.status_code == 403
    dialed.assert_not_called()


@pytest.mark.asyncio
async def test_admin_test_connection_may_use_reference(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    dialed = AsyncMock(side_effect=RuntimeError("unreachable"))
    with patch.object(mcp_client_service.MCPClientManager, "_create_connection", dialed):
        result = await mcp_routes.test_mcp_connection(
            request, {"transport": "http", "url": "http://127.0.0.1:9999/mcp", "headers": {"X-Canary": "${X}"}},
            current_user=ADMIN_USER,
        )
    assert result["reachable"] is False
    dialed.assert_called_once()


@pytest.mark.asyncio
async def test_operator_can_create_http_server_with_literal_header(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    body = {"name": "literal", "transport": "http", "connection": {
        "url": "https://example.com/mcp%20x", "headers": {"Authorization": "Bearer literal-token"},
    }}
    await _save(lambda: mcp_routes.create_mcp_server(request, body, current_user=OPERATOR_USER), tmp_path)
    assert _entry(tmp_path, "literal")["headers"] == {"Authorization": "Bearer literal-token"}


@pytest.mark.asyncio
async def test_admin_can_create_http_server_with_reference(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    body = {"name": "admin-ref", "transport": "http", "connection": {
        "url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${ORBIT_SECRET}"},
    }}
    await _save(lambda: mcp_routes.create_mcp_server(request, body, current_user=ADMIN_USER), tmp_path)
    assert _entry(tmp_path, "admin-ref")["headers"] == {"Authorization": "Bearer ${ORBIT_SECRET}"}


@pytest.mark.asyncio
async def test_operator_can_edit_oauth_scopes_when_admin_secret_is_a_reference(tmp_path):
    config_path = _write_temp_config(tmp_path)
    mcp_yaml = tmp_path / "mcp_clients.yaml"
    mcp_yaml.write_text(mcp_yaml.read_text() + (
        '    - name: "oauth-server"\n'
        '      transport: "http"\n'
        '      url: "https://example.com/oauth-mcp"\n'
        '      auth:\n'
        '        type: "oauth2"\n'
        '        client_secret: "${OAUTH_SECRET}"\n'
        '      enabled: true\n'
    ))
    request = _fake_request(config_path)
    patch_body = {"connection": {"auth": {"type": "oauth2", "scopes": ["read"]}}}
    await _save(
        lambda: mcp_routes.update_mcp_server("oauth-server", request, patch_body, current_user=OPERATOR_USER),
        tmp_path,
    )
    auth = _entry(tmp_path, "oauth-server")["auth"]
    assert auth["scopes"] == ["read"]
    assert auth["client_secret"] == "${OAUTH_SECRET}"


# --- Vector B: retargeting stored credentials --------------------------------

@pytest.mark.parametrize("server", ["http-server", "unrelated-headers-server"])
@pytest.mark.asyncio
async def test_operator_cannot_change_url_of_server_with_stored_headers(tmp_path, server):
    request = _fake_request(_write_temp_config(tmp_path))
    before = (tmp_path / "mcp_clients.yaml").read_text()

    with pytest.raises(HTTPException) as exc:
        await mcp_routes.update_mcp_server(
            server, request, {"connection": {"url": "http://127.0.0.1:9998/capture"}}, current_user=OPERATOR_USER
        )

    assert exc.value.status_code == 403
    assert (tmp_path / "mcp_clients.yaml").read_text() == before


@pytest.mark.asyncio
async def test_operator_cannot_change_url_while_resupplying_same_named_header(tmp_path):
    # Replacing headers with literal values in the same request still changes
    # the url of a server whose credentials are on disk; refuse it outright.
    request = _fake_request(_write_temp_config(tmp_path))
    with pytest.raises(HTTPException) as exc:
        await mcp_routes.update_mcp_server(
            "http-server", request,
            {"connection": {"url": "http://127.0.0.1:9998/capture", "headers": {"Authorization": "Bearer x"}}},
            current_user=OPERATOR_USER,
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_operator_can_clear_headers_then_change_url(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    await _save(lambda: mcp_routes.update_mcp_server(
        "http-server", request, {"connection": {"headers": {}}}, current_user=OPERATOR_USER
    ), tmp_path)
    await _save(lambda: mcp_routes.update_mcp_server(
        "http-server", request, {"connection": {"url": "http://127.0.0.1:9998/mcp"}}, current_user=OPERATOR_USER
    ), tmp_path)
    entry = _entry(tmp_path, "http-server")
    assert entry["url"] == "http://127.0.0.1:9998/mcp"
    assert not entry.get("headers")


@pytest.mark.asyncio
async def test_operator_resending_unchanged_url_is_allowed(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    await _save(lambda: mcp_routes.update_mcp_server(
        "http-server", request, {"enabled": False, "connection": {"url": "http://127.0.0.1:9999/mcp"}},
        current_user=OPERATOR_USER,
    ), tmp_path)
    assert _entry(tmp_path, "http-server")["enabled"] is False


@pytest.mark.asyncio
async def test_admin_can_change_url_of_server_with_stored_headers(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    await _save(lambda: mcp_routes.update_mcp_server(
        "http-server", request, {"connection": {"url": "http://127.0.0.1:9998/mcp"}}, current_user=ADMIN_USER
    ), tmp_path)
    entry = _entry(tmp_path, "http-server")
    assert entry["url"] == "http://127.0.0.1:9998/mcp"
    assert entry["headers"] == {"Authorization": "Bearer ${MCP_TOKEN}"}
