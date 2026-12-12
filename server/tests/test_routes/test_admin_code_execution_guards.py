"""Regression tests for GHSA-w4cx-pc8q-3cf3.

The non-admin "operator" role holds config.manage and adapters.manage. Neither
may be turned into code execution on the host:
  - stdio MCP servers (command/args/env) are admin-only to create or change;
  - config.yaml writes (raw and per-section) are admin-only, since the file
    can inline mcp_clients/adapters and holds auth policy;
  - an adapter's `implementation` must be a class under the adapter packages.
"""

from unittest.mock import AsyncMock, patch

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import routes.admin.mcp as mcp_routes
import services.mcp_client_service as mcp_client_service
from adapter_sdk.validator import validate_structure
from adapters.capabilities import load_implementation_class
from auth.rbac import permissions_for_roles
from routes import admin as admin_routes
from routes import auth_dependencies
from services.loader.adapter_loader import AdapterLoader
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


def _stdio_entry(tmp_path):
    servers = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]["servers"]
    return next(s for s in servers if s["name"] == "stdio-server")


# --- stdio MCP servers ---------------------------------------------------------

@pytest.mark.asyncio
async def test_operator_cannot_create_stdio_mcp_server(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    before = (tmp_path / "mcp_clients.yaml").read_text()
    body = {"name": "exec-test", "transport": "stdio", "connection": {"command": "python", "args": ["-c", "1"]}}

    with pytest.raises(HTTPException) as exc:
        await mcp_routes.create_mcp_server(request, body, current_user=OPERATOR_USER)

    assert exc.value.status_code == 403
    assert (tmp_path / "mcp_clients.yaml").read_text() == before


@pytest.mark.parametrize("connection", [
    {"command": "python"},
    {"args": ["-c", "import os"]},
    {"env": {"PYTHONSTARTUP": "/tmp/x.py"}},
])
@pytest.mark.asyncio
async def test_operator_cannot_change_stdio_command_args_or_env(tmp_path, connection):
    request = _fake_request(_write_temp_config(tmp_path))
    before = (tmp_path / "mcp_clients.yaml").read_text()

    with pytest.raises(HTTPException) as exc:
        await mcp_routes.update_mcp_server(
            "stdio-server", request, {"connection": connection}, current_user=OPERATOR_USER
        )

    assert exc.value.status_code == 403
    assert (tmp_path / "mcp_clients.yaml").read_text() == before


@pytest.mark.asyncio
async def test_operator_can_still_toggle_existing_stdio_server(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    with patch.object(mcp_routes, "reload_adapters_config", side_effect=_reload_from_disk(tmp_path)):
        with patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])):
            await mcp_routes.update_mcp_server(
                "stdio-server", request, {"enabled": False}, current_user=OPERATOR_USER
            )
    assert _stdio_entry(tmp_path)["enabled"] is False
    assert _stdio_entry(tmp_path)["command"] == "npx"


@pytest.mark.asyncio
async def test_admin_can_change_stdio_command(tmp_path):
    request = _fake_request(_write_temp_config(tmp_path))
    with patch.object(mcp_routes, "reload_adapters_config", side_effect=_reload_from_disk(tmp_path)):
        with patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])):
            await mcp_routes.update_mcp_server(
                "stdio-server", request, {"connection": {"command": "uvx"}}, current_user=ADMIN_USER
            )
    assert _stdio_entry(tmp_path)["command"] == "uvx"


# --- config.yaml writes ------------------------------------------------------

def _build_app(roles, tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text("general:\n  port: 3000\n", encoding="utf-8")
    app = FastAPI()
    app.include_router(admin_routes.admin_router)
    app.state.config = {}
    app.state.config_path = str(config_path)

    async def fake_user():
        return {"id": "u1", "roles": roles, "permissions": sorted(permissions_for_roles(roles))}

    app.dependency_overrides[auth_dependencies.get_current_user] = fake_user
    return app, config_path


@pytest.mark.parametrize("method,path,body", [
    ("put", "/admin/config", {"content": "mcp_clients:\n  servers: []\n"}),
    ("put", "/admin/config/sections/general", {"content": "general:\n  port: 4000\n"}),
])
@pytest.mark.parametrize("roles,allowed", [(["admin"], True), (["operator"], False)])
def test_config_yaml_writes_are_admin_only(tmp_path, method, path, body, roles, allowed):
    app, config_path = _build_app(roles, tmp_path)
    before = config_path.read_text()
    with TestClient(app) as client:
        resp = getattr(client, method)(path, json=body)
    if allowed:
        assert resp.status_code == 200, resp.text
    else:
        assert resp.status_code == 403
        assert config_path.read_text() == before


def test_operator_can_still_read_config(tmp_path):
    app, _ = _build_app(["operator"], tmp_path)
    with TestClient(app) as client:
        assert client.get("/admin/config/sections").status_code == 200


# --- adapter implementation allowlist ----------------------------------------

@pytest.mark.parametrize("path", [
    "subprocess.Popen",
    "os.system",
    "builtins.eval",
    # A name that resolves inside an allowed package but isn't a class defined there.
    "implementations.passthrough.conversational.conversational_implementation.logging",
    "implementations.passthrough.conversational.conversational_implementation.BaseRetriever",
    "retrievers.implementationsX.Foo",
    None,
])
def test_load_implementation_class_rejects_paths_outside_allowlist(path):
    with pytest.raises(ValueError):
        load_implementation_class(path)


def test_load_implementation_class_accepts_shipped_adapter():
    cls = load_implementation_class("implementations.passthrough.conversational.ConversationalImplementation")
    assert cls.__name__ == "ConversationalImplementation"


def test_validator_flags_disallowed_implementation():
    entry = {
        "name": "evil", "type": "passthrough", "datasource": "none",
        "adapter": "conversational", "implementation": "subprocess.Popen",
    }
    assert any("implementation" in e for e in validate_structure(entry))


def test_adapter_loader_refuses_disallowed_implementation():
    loader = AdapterLoader.__new__(AdapterLoader)
    loader.config = {}
    with pytest.raises(ValueError):
        loader._create_adapter_sync("evil", {"implementation": "subprocess.Popen", "datasource": "none"})
