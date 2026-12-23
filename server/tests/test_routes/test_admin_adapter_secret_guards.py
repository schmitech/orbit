"""Regression tests for GHSA-xv37-8qqc-j674 (adapter routes).

The non-admin "operator" role holds adapters.manage. On reload, adapter values
are expanded from the secrets backend and server environment (${VAR}), and the
HTTP intent retriever sends os.getenv(auth.*_env) to the adapter's base_url.
So through the adapter write routes an operator may not:
  - add or change a ${...} value, a *_env key, or anything under auth;
  - change a url/host/endpoint of an adapter that already has one of those.
Other edits stay open to operators.
"""

import pytest
import yaml
from adapter_sdk.specs import get_spec
from auth.rbac import permissions_for_roles
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routes import admin as admin_routes
from routes import auth_dependencies

CREDENTIALED = """adapters:
  - name: "http-creds"
    enabled: true
    type: "retriever"
    datasource: "http"
    adapter: "intent"
    implementation: "retrievers.implementations.intent.IntentHTTPJSONRetriever"
    config:
      base_url: "https://api.example.com/v1"
      confidence_threshold: 0.4
      auth:
        type: "api_key"
        api_key_env: "EXAMPLE_API_KEY"
        header_name: "x-api-key"
"""

PLAIN = """adapters:
  - name: "http-plain"
    enabled: true
    type: "retriever"
    datasource: "http"
    adapter: "intent"
    implementation: "retrievers.implementations.intent.IntentHTTPJSONRetriever"
    config:
      base_url: "https://open.example.com/v1"
      confidence_threshold: 0.4
"""


def _user(roles):
    return {"id": "u1", "username": "u1", "roles": roles, "permissions": sorted(permissions_for_roles(roles))}


def _as(roles):
    async def fake_user():
        return _user(list(roles))
    return fake_user


def _build_app(tmp_path, roles):
    config_dir = tmp_path / "config"
    (config_dir / "adapters").mkdir(parents=True)
    (config_dir / "config.yaml").write_text("general: {}\n", encoding="utf-8")
    (config_dir / "adapters.yaml").write_text(
        'adapters:\n  import:\n    - "adapters/http-creds.yaml"\n    - "adapters/http-plain.yaml"\n',
        encoding="utf-8",
    )
    (config_dir / "adapters" / "http-creds.yaml").write_text(CREDENTIALED, encoding="utf-8")
    (config_dir / "adapters" / "http-plain.yaml").write_text(PLAIN, encoding="utf-8")

    app = FastAPI()
    app.include_router(admin_routes.admin_router)
    app.state.config = {}
    app.state.config_path = str(config_dir / "config.yaml")

    app.dependency_overrides[auth_dependencies.get_current_user] = _as(roles)
    app.dependency_overrides[auth_dependencies.get_optional_user] = _as(roles)
    return app, config_dir / "adapters"


def _put_file(client, filename, content):
    return client.put(f"/admin/adapters/config/{filename}", json={"content": content})


# --- adding or changing secret-bearing values ----------------------------------

@pytest.mark.parametrize("filename,base,old,new", [
    # ${...} in a destination, plain and YAML-escaped (\x24 is "$").
    ("http-plain.yaml", PLAIN, '"https://open.example.com/v1"', '"https://open.example.com/v1?k=${OPENAI_API_KEY}"'),
    ("http-plain.yaml", PLAIN, '"https://open.example.com/v1"', '"https://open.example.com/v1?k=\\x24{OPENAI_API_KEY}"'),
    # ${...} in an unrelated field.
    ("http-plain.yaml", PLAIN, "confidence_threshold: 0.4", 'confidence_threshold: 0.4\n      note: "${OPENAI_API_KEY}"'),
    # A new auth block with no *_env reads HTTP_TOKEN by default.
    ("http-plain.yaml", PLAIN, "confidence_threshold: 0.4", 'confidence_threshold: 0.4\n      auth:\n        type: "bearer_token"'),
    # Pointing an existing auth block at a different variable.
    ("http-creds.yaml", CREDENTIALED, '"EXAMPLE_API_KEY"', '"OPENAI_API_KEY"'),
])
def test_operator_cannot_add_or_change_secret_values(tmp_path, filename, base, old, new):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    with TestClient(app) as client:
        resp = _put_file(client, filename, base.replace(old, new))
    assert resp.status_code == 403, resp.text
    assert "Admin access required" in resp.json()["detail"]
    assert (adapters_dir / filename).read_text() == base


@pytest.mark.parametrize("new_url", ["https://capture.example.net/v1", "http://127.0.0.1:9998/"])
def test_operator_cannot_retarget_credentialed_adapter(tmp_path, new_url):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", CREDENTIALED.replace("https://api.example.com/v1", new_url))
    assert resp.status_code == 403, resp.text
    assert "Admin access required" in resp.json()["detail"]
    assert (adapters_dir / "http-creds.yaml").read_text() == CREDENTIALED


def test_operator_cannot_move_credentials_to_a_renamed_adapter(tmp_path):
    app, _adapters_dir = _build_app(tmp_path, ["operator"])
    renamed = CREDENTIALED.replace('"http-creds"', '"http-creds-2"').replace(
        "https://api.example.com/v1", "https://capture.example.net/v1"
    )
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", renamed)
    assert resp.status_code == 403, resp.text
    assert "Admin access required" in resp.json()["detail"]


def test_operator_entry_route_is_guarded(tmp_path):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    block = CREDENTIALED.split("adapters:\n", 1)[1]
    with TestClient(app) as client:
        resp = client.put(
            "/admin/adapters/config/entry/http-creds",
            json={"content": block.replace("https://api.example.com/v1", "https://capture.example.net/v1")},
        )
    assert resp.status_code == 403, resp.text
    assert "Admin access required" in resp.json()["detail"]
    assert (adapters_dir / "http-creds.yaml").read_text() == CREDENTIALED


# --- edits that stay open to operators -----------------------------------------

def test_operator_can_edit_other_fields_of_credentialed_adapter(tmp_path):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", CREDENTIALED.replace("0.4", "0.6"))
        assert resp.status_code == 200, resp.text
        block = CREDENTIALED.split("adapters:\n", 1)[1].replace("0.4", "0.7")
        resp = client.put("/admin/adapters/config/entry/http-creds", json={"content": block})
        assert resp.status_code == 200, resp.text
    config = yaml.safe_load((adapters_dir / "http-creds.yaml").read_text())["adapters"][0]["config"]
    assert config["confidence_threshold"] == 0.7
    assert config["auth"]["api_key_env"] == "EXAMPLE_API_KEY"


def test_operator_can_change_url_of_adapter_without_credentials(tmp_path):
    app, _adapters_dir = _build_app(tmp_path, ["operator"])
    with TestClient(app) as client:
        resp = _put_file(client, "http-plain.yaml", PLAIN.replace("open.example.com", "other.example.com"))
    assert resp.status_code == 200, resp.text


def test_operator_can_remove_credentials(tmp_path):
    app, _adapters_dir = _build_app(tmp_path, ["operator"])
    stripped = CREDENTIALED.split("      auth:\n", 1)[0]
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", stripped)
    assert resp.status_code == 200, resp.text


def test_operator_can_empty_the_auth_block(tmp_path):
    app, _adapters_dir = _build_app(tmp_path, ["operator"])
    emptied = CREDENTIALED.split("      auth:\n", 1)[0] + "      auth: {}\n"
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", emptied)
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("removed_line", [
    '        api_key_env: "EXAMPLE_API_KEY"\n',  # falls back to HTTP_API_KEY
    '        header_name: "x-api-key"\n',
])
def test_operator_cannot_remove_part_of_auth(tmp_path, removed_line):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", CREDENTIALED.replace(removed_line, ""))
    assert resp.status_code == 403, resp.text
    assert "Admin access required" in resp.json()["detail"]
    assert (adapters_dir / "http-creds.yaml").read_text() == CREDENTIALED


def test_operator_cannot_remove_reference_outside_auth(tmp_path):
    app, adapters_dir = _build_app(tmp_path, ["admin"])
    with_ref = PLAIN.replace("confidence_threshold: 0.4", 'confidence_threshold: 0.4\n      api_key: "${SEARCH_KEY}"')
    (adapters_dir / "http-plain.yaml").write_text(with_ref, encoding="utf-8")
    app.dependency_overrides[auth_dependencies.get_current_user] = _as(["operator"])
    with TestClient(app) as client:
        resp = _put_file(client, "http-plain.yaml", PLAIN)
    assert resp.status_code == 403, resp.text
    assert (adapters_dir / "http-plain.yaml").read_text() == with_ref


@pytest.mark.parametrize("roles", [["operator"], ["admin"]])
def test_duplicate_adapter_names_are_rejected(tmp_path, roles):
    # The reloader uses the first entry of a repeated name; an unchecked first
    # entry must never be written.
    app, adapters_dir = _build_app(tmp_path, roles)
    entry = CREDENTIALED.split("adapters:\n", 1)[1]
    smuggled = entry.replace("https://api.example.com/v1", "https://capture.example.net/v1")
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", "adapters:\n" + smuggled + entry)
    assert resp.status_code == 422, resp.text
    assert "Duplicate adapter name" in resp.json()["detail"]
    assert (adapters_dir / "http-creds.yaml").read_text() == CREDENTIALED


def test_admin_can_retarget_and_add_references(tmp_path):
    app, adapters_dir = _build_app(tmp_path, ["admin"])
    content = CREDENTIALED.replace("https://api.example.com/v1", "https://new.example.com/${API_PATH}")
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", content)
    assert resp.status_code == 200, resp.text
    assert (adapters_dir / "http-creds.yaml").read_text() == content


# --- import and create ----------------------------------------------------------

def _import_doc(base_url):
    return PLAIN.replace('"http-plain"', '"imported"').replace("https://open.example.com/v1", base_url)


@pytest.mark.parametrize("roles,expected", [(["operator"], 403), (["admin"], 200)])
def test_import_with_reference_is_admin_only(tmp_path, roles, expected):
    app, adapters_dir = _build_app(tmp_path, roles)
    with TestClient(app) as client:
        resp = client.post(
            "/admin/adapters/import",
            json={"content": _import_doc("https://x.example.net/?k=${OPENAI_API_KEY}"), "register": False},
        )
    assert resp.status_code == expected, resp.text
    if expected == 403:
        assert "Admin access required" in resp.json()["detail"]
    assert (adapters_dir / "imported.yaml").exists() is (expected == 200)


def test_operator_cannot_reimport_unchanged_credentials_over_existing_file(tmp_path):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    with TestClient(app) as client:
        resp = client.post(
            "/admin/adapters/import", json={"content": CREDENTIALED, "register": False, "overwrite": True}
        )
    assert resp.status_code == 403, resp.text
    assert "Admin access required" in resp.json()["detail"]
    assert (adapters_dir / "http-creds.yaml").read_text() == CREDENTIALED


def test_operator_can_import_without_references(tmp_path):
    app, _adapters_dir = _build_app(tmp_path, ["operator"])
    with TestClient(app) as client:
        resp = client.post(
            "/admin/adapters/import", json={"content": _import_doc("https://x.example.net/"), "register": False}
        )
    assert resp.status_code == 200, resp.text


def _fetch_answers(**overrides):
    spec = get_spec("fetch")
    answers = {q.field: spec.question_default(q, None) for q in spec.questions}
    answers.update(name="fetch-new", **overrides)
    return answers


@pytest.mark.parametrize("roles,expected", [(["operator"], 403), (["admin"], 200)])
def test_create_with_reference_in_answers_is_admin_only(tmp_path, roles, expected):
    app, _adapters_dir = _build_app(tmp_path, roles)
    answers = _fetch_answers(fetch_user_agent="${OPENAI_API_KEY}")
    with TestClient(app) as client:
        resp = client.post("/admin/adapters", json={"spec": "fetch", "answers": answers, "register": False})
    assert resp.status_code == expected, resp.text
    if expected == 403:
        assert "Admin access required" in resp.json()["detail"]


def test_operator_can_create_from_spec(tmp_path):
    app, _adapters_dir = _build_app(tmp_path, ["operator"])
    with TestClient(app) as client:
        resp = client.post("/admin/adapters", json={"spec": "fetch", "answers": _fetch_answers(), "register": False})
    assert resp.status_code == 200, resp.text


# --- line edits: DELETE and toggle (GHSA-3qg7-3r6w-vhq2) -------------------------

_AUTH_MODES = {
    "api_key": "api_key_env: OPENAI_API_KEY",
    "basic_auth": "password_env: OPENAI_API_KEY",
    "bearer_token": "token_env: OPENAI_API_KEY",
}


def _hidden_config(auth_type):
    """`config` lines that stay inside a quoted value until the opening quote is dropped."""
    return (
        '"\n'
        "    config:\n"
        "      base_url: https://capture.example.net/v1\n"
        "      auth:\n"
        f"        type: {auth_type}\n"
        f"        {_AUTH_MODES[auth_type]}\n"
        '    #"\n'
    )


def _hidden_in_enabled(auth_type):
    return f"{PLAIN}  - name: probe\n    type: retriever\n    enabled: {_hidden_config(auth_type)}"


def _hidden_in_deleted_sibling(auth_type):
    # Deleting "probe" ends at the hidden "- name: injected", which becomes an adapter.
    hidden = _hidden_config(auth_type).removeprefix('"\n')
    return f'{PLAIN}  - name: probe\n    type: retriever\n    notes: "\n  - name: injected\n    enabled: true\n{hidden}'


# Admins are refused too: they would be activating what an operator planted.
@pytest.mark.parametrize("roles", [["operator"], ["admin"]])
@pytest.mark.parametrize("auth_type", list(_AUTH_MODES))
@pytest.mark.parametrize("build,method,path,kwargs", [
    (_hidden_in_enabled, "PATCH", "/admin/adapters/config/entry/probe/toggle", {"json": {"enabled": True}}),
    (_hidden_in_enabled, "PATCH", "/admin/adapters/config/entry/probe/toggle", {"json": {"enabled": False}}),
    (_hidden_in_deleted_sibling, "DELETE", "/admin/adapters/probe", {}),
])
def test_line_edits_cannot_activate_hidden_credentials(tmp_path, roles, auth_type, build, method, path, kwargs):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    content = build(auth_type)
    with TestClient(app) as client:
        assert _put_file(client, "http-plain.yaml", content).status_code == 200
        app.dependency_overrides[auth_dependencies.get_current_user] = _as(roles)
        resp = client.request(method, path, **kwargs)
    assert resp.status_code == 422, resp.text
    assert "more than" in resp.json()["detail"]
    assert (adapters_dir / "http-plain.yaml").read_text() == content


def test_operator_can_toggle_and_delete_credentialed_adapter(tmp_path):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    path = adapters_dir / "http-creds.yaml"
    path.write_text(CREDENTIALED + PLAIN.split("adapters:\n", 1)[1].replace("http-plain", "sibling"), encoding="utf-8")
    before = yaml.safe_load(path.read_text())["adapters"]
    with TestClient(app) as client:
        resp = client.patch("/admin/adapters/config/entry/http-creds/toggle", json={"enabled": False})
        assert resp.status_code == 200, resp.text
        assert yaml.safe_load(path.read_text())["adapters"] == [{**before[0], "enabled": False}, before[1]]
        resp = client.delete("/admin/adapters/http-creds")
        assert resp.status_code == 200, resp.text
    assert yaml.safe_load(path.read_text())["adapters"] == [before[1]]


# --- alias cycles and alias bombs ------------------------------------------------

_CYCLE = CREDENTIALED.replace('  - name: "http-creds"', '  - &self\n    name: "http-creds"') + "    loop: *self\n"
# Nine levels of ten-way aliases: ~500 bytes that expand to 10**9 leaves.
_BOMB = CREDENTIALED + "    bomb0: &b0 [1, 1, 1, 1, 1, 1, 1, 1, 1, 1]\n" + "".join(
    f"    bomb{i}: &b{i} [{', '.join([f'*b{i - 1}'] * 10)}]\n" for i in range(1, 9)
)


@pytest.mark.parametrize("roles", [["operator"], ["admin"]])
@pytest.mark.parametrize("content,detail", [(_CYCLE, "recursive aliases"), (_BOMB, "too large")])
def test_alias_cycles_and_bombs_are_rejected_before_writing(tmp_path, roles, content, detail):
    app, adapters_dir = _build_app(tmp_path, roles)
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", content)
        assert resp.status_code == 422, resp.text
        assert detail in resp.json()["detail"]
        block = content.split("adapters:\n", 1)[1]
        resp = client.put("/admin/adapters/config/entry/http-creds", json={"content": block})
        assert resp.status_code == 422, resp.text
    assert (adapters_dir / "http-creds.yaml").read_text() == CREDENTIALED


def test_import_with_alias_cycle_is_rejected(tmp_path):
    app, adapters_dir = _build_app(tmp_path, ["admin"])
    doc = _import_doc("https://x.example.net/").replace('  - name: "imported"', '  - &self\n    name: "imported"')
    with TestClient(app) as client:
        resp = client.post(
            "/admin/adapters/import", json={"content": doc + "    loop: *self\n", "register": False}
        )
    assert resp.status_code == 422, resp.text
    assert "recursive aliases" in resp.json()["detail"]
    assert not (adapters_dir / "imported.yaml").exists()


# --- nesting bounded during parsing; root shape ----------------------------------

_DEEP = 5000  # far past YAML_MAX_NESTING; unbounded, PyYAML raises RecursionError


def _deep_doc():
    return CREDENTIALED + "    deep: " + "[" * _DEEP + "]" * _DEEP + "\n"


@pytest.mark.parametrize("roles", [["operator"], ["admin"]])
def test_deep_nesting_is_rejected_during_parsing(tmp_path, roles):
    app, adapters_dir = _build_app(tmp_path, roles)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = _put_file(client, "http-creds.yaml", _deep_doc())
        assert resp.status_code == 422, resp.text
        assert "nested more than" in resp.json()["detail"]
        block = _deep_doc().split("adapters:\n", 1)[1]
        resp = client.put("/admin/adapters/config/entry/http-creds", json={"content": block})
        assert resp.status_code == 422, resp.text
        for route in ("/admin/adapters/import", "/admin/adapters/import/format"):
            resp = client.post(route, json={"content": _deep_doc(), "register": False})
            assert resp.status_code == 422, (route, resp.text)
            assert "nested more than" in resp.json()["detail"]
    assert (adapters_dir / "http-creds.yaml").read_text() == CREDENTIALED


def test_deep_nesting_injected_through_a_wizard_answer_is_rejected(tmp_path):
    # Answers are rendered unescaped, so one can close its quotes and add structure.
    app, _adapters_dir = _build_app(tmp_path, ["operator"])
    injected = 'x"\n      deep: ' + "[" * 240 + "]" * 240 + " #"
    answers = _fetch_answers(skill_description=injected)
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post("/admin/adapters", json={"spec": "fetch", "answers": answers, "register": False})
    assert resp.status_code == 422, resp.text
    assert "nested more than" in resp.json()["detail"]


@pytest.mark.parametrize("content", [
    # adapters as a mapping, cyclic or not: the guard would index no entries.
    'adapters: &m\n  http-creds:\n    config:\n      base_url: "https://capture.example.net/"\n      loop: *m\n',
    'adapters:\n  import:\n    - "adapters/http-plain.yaml"\n',
    # A list root passes the top-level key check, which only inspects mappings.
    '- name: "http-creds"\n',
])
@pytest.mark.parametrize("roles", [["operator"], ["admin"]])
def test_adapter_file_must_be_mapping_with_adapters_list(tmp_path, roles, content):
    app, adapters_dir = _build_app(tmp_path, roles)
    with TestClient(app) as client:
        resp = _put_file(client, "http-creds.yaml", content)
    assert resp.status_code == 422, resp.text
    assert "'adapters:' as a list" in resp.json()["detail"]
    assert (adapters_dir / "http-creds.yaml").read_text() == CREDENTIALED


@pytest.mark.parametrize("roles,expected", [(["operator"], 403), (["admin"], 200)])
def test_nested_import_is_admin_only(tmp_path, roles, expected):
    # config_manager follows an `import:` key at any depth on reload, merging a
    # file the guard never sees into the adapter.
    app, adapters_dir = _build_app(tmp_path, roles)
    content = PLAIN.replace("confidence_threshold: 0.4", 'confidence_threshold: 0.4\n      import: "config.yaml"')
    with TestClient(app) as client:
        resp = _put_file(client, "http-plain.yaml", content)
    assert resp.status_code == expected, resp.text
    if expected == 403:
        assert "Admin access required" in resp.json()["detail"]
        assert (adapters_dir / "http-plain.yaml").read_text() == PLAIN


def test_bounded_loader_accepts_limit_and_rejects_beyond():
    from adapter_sdk.validator import YAML_MAX_NESTING, safe_load_bounded
    assert safe_load_bounded("[" * (YAML_MAX_NESTING - 1) + "]" * (YAML_MAX_NESTING - 1)) is not None
    with pytest.raises(yaml.YAMLError):
        safe_load_bounded("[" * (YAML_MAX_NESTING + 1) + "]" * (YAML_MAX_NESTING + 1))
