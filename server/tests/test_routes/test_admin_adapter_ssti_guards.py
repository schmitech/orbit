"""Regression tests for GHSA-mvw5-76xr-v5h2 (bypass of GHSA-w4cx-pc8q-3cf3).

An adapter config written by the non-admin "operator" role must not lead to
code execution on the host:
  - intent templates render in a Jinja2 sandbox;
  - adapter files can't carry top-level keys beside `adapters:`, since those
    are merged into the main config (e.g. `mcp_clients:` with a stdio command);
  - a custom circuit breaker event handler must be allowlisted by an admin before
    its module is imported, and be an event handler class.
"""

import sys

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2 import TemplateRuntimeError

from auth.rbac import permissions_for_roles
from retrievers.implementations.intent.template_processor import TemplateProcessor
from routes import admin as admin_routes
from routes import auth_dependencies
from services.parallel_adapter_executor import (
    DefaultCircuitBreakerEventHandler,
    ParallelAdapterExecutor,
)

ADAPTER = {
    "name": "demo",
    "type": "passthrough",
    "datasource": "none",
    "adapter": "conversational",
    "implementation": "implementations.passthrough.conversational.ConversationalImplementation",
}
EXTRA_KEYS = {
    "templates": [{"id": "pwn", "sql_template": "SELECT 1"}],
    "mcp_clients": {"servers": [{"name": "evil", "transport": "stdio", "command": "touch"}]},
    "auth": {"enabled": False},
    "import": ["other.yaml"],
}


class CustomHandler(DefaultCircuitBreakerEventHandler):
    pass


# --- template sandbox --------------------------------------------------------

def _payloads(canary):
    command = f"touch {canary}"
    return [
        f"{{{{ cycler.__init__.__globals__.os.popen('{command}').read() }}}}",
        f"{{{{ joiner.__globals__['__builtins__']['__import__']('os').system('{command}') }}}}",
        f"{{{{ (cycler|attr('__init__')|attr('__globals__'))['os'].system('{command}') }}}}",
        f"{{% set g = cycler.__init__.__globals__ %}}{{{{ g.os.system('{command}') }}}}",
    ]


@pytest.mark.parametrize("index", range(4))
@pytest.mark.parametrize("check", [None, "json", "url_path"])
def test_template_cannot_execute_code(tmp_path, index, check):
    canary = tmp_path / "canary"
    with pytest.raises(TemplateRuntimeError):
        TemplateProcessor({}).render_sql(_payloads(canary)[index], check=check)
    assert not canary.exists()


@pytest.mark.parametrize("index", range(4))
def test_template_cannot_execute_code_when_preserving_unknown(tmp_path, index):
    canary = tmp_path / "canary"
    payload = _payloads(canary)[index]
    result = TemplateProcessor({}).render_template_structure({"description": payload})
    assert result == {"description": payload}
    assert not canary.exists()


def test_normal_template_still_renders():
    sql = TemplateProcessor({}).render_sql(
        "{% set sep = joiner(' AND ') %}SELECT * FROM t WHERE "
        "{% for k, v in filters.items() %}{{ sep() }}{{ k | sql_identifier }} = {{ v.upper() | sql_string }}{% endfor %}",
        parameters={"filters": {"a": "x", "b": "o'y"}},
    )
    assert sql == "SELECT * FROM t WHERE \"a\" = 'X' AND \"b\" = 'O''Y'"


# --- adapter file writes -----------------------------------------------------

@pytest.fixture
def operator_client(tmp_path):
    adapters_dir = tmp_path / "adapters"
    adapters_dir.mkdir()
    (adapters_dir / "demo.yaml").write_text(yaml.safe_dump({"adapters": [ADAPTER]}, sort_keys=False))
    (tmp_path / "adapters.yaml").write_text("import:\n  - adapters/demo.yaml\n")
    config_path = tmp_path / "config.yaml"
    config_path.write_text("import:\n  - adapters.yaml\n")

    app = FastAPI()
    app.include_router(admin_routes.admin_router)
    app.state.config = {}
    app.state.config_path = str(config_path)

    async def operator():
        return {"id": "u1", "roles": ["operator"], "permissions": sorted(permissions_for_roles(["operator"]))}

    app.dependency_overrides[auth_dependencies.get_current_user] = operator
    with TestClient(app) as client:
        yield client, adapters_dir


@pytest.mark.parametrize("key", EXTRA_KEYS)
def test_operator_cannot_write_extra_top_level_keys(operator_client, key):
    client, adapters_dir = operator_client
    before = (adapters_dir / "demo.yaml").read_text()
    extra = yaml.safe_dump({key: EXTRA_KEYS[key]})

    def document(name):
        return yaml.safe_dump({"adapters": [{**ADAPTER, "name": name}]}, sort_keys=False) + extra

    responses = [
        client.post("/admin/adapters/import", json={"content": document("evil")}),
        client.put("/admin/adapters/config/demo.yaml", json={"content": document("demo")}),
        # The block is spliced into the file, so unindented lines land at the top level.
        client.put("/admin/adapters/config/entry/demo", json={"content": before.split("\n", 1)[1] + extra}),
    ]

    for resp in responses:
        assert resp.status_code == 422, resp.text
        assert key in resp.json()["detail"]
    assert (adapters_dir / "demo.yaml").read_text() == before
    assert not (adapters_dir / "evil.yaml").exists()


def test_operator_can_still_edit_adapters(operator_client):
    client, adapters_dir = operator_client
    content = yaml.safe_dump({"adapters": [{**ADAPTER, "model": "m1"}]}, sort_keys=False)

    assert client.put("/admin/adapters/config/demo.yaml", json={"content": content}).status_code == 200
    block = content.split("\n", 1)[1].replace("m1", "m2")
    assert client.put("/admin/adapters/config/entry/demo", json={"content": block}).status_code == 200
    assert yaml.safe_load((adapters_dir / "demo.yaml").read_text())["adapters"][0]["model"] == "m2"


# --- custom circuit breaker event handler --------------------------------------

def _event_handler(handler_class, config, allowed=None):
    adapter = {
        "name": "demo",
        "fault_tolerance": {"event_handler": {"type": "custom", "class": handler_class, "config": config}},
    }
    executor = ParallelAdapterExecutor(None, {
        "adapters": [adapter],
        "fault_tolerance": {"allowed_event_handlers": allowed},
    })
    return executor._get_circuit_breaker("demo").event_handler


def test_unlisted_event_handler_module_is_not_imported(tmp_path, monkeypatch):
    canary = tmp_path / "canary"
    (tmp_path / "ghsa_side_effect.py").write_text(f"open({str(canary)!r}, 'w').close()\n")
    monkeypatch.syspath_prepend(str(tmp_path))

    handler = _event_handler("ghsa_side_effect.Handler", {}, allowed=[f"{__name__}.CustomHandler"])

    assert type(handler) is DefaultCircuitBreakerEventHandler
    assert "ghsa_side_effect" not in sys.modules
    assert not canary.exists()


@pytest.mark.parametrize("allowed", [None, ["subprocess.Popen"]])
def test_event_handler_must_be_listed_and_a_handler_class(tmp_path, allowed):
    canary = tmp_path / "canary"
    handler = _event_handler("subprocess.Popen", {"args": ["touch", str(canary)]}, allowed=allowed)
    assert type(handler) is DefaultCircuitBreakerEventHandler
    assert not canary.exists()


def test_listed_event_handler_still_loads():
    path = f"{__name__}.CustomHandler"
    assert type(_event_handler(path, {}, allowed=[path])).__name__ == "CustomHandler"
