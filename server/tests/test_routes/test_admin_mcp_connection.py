"""
Unit tests for editable connection fields on MCP servers in routes/admin/mcp.py:
_validate_mcp_connection (url/headers for http; command/args/env for stdio),
the _patch_yaml_scalars/_patch_yaml_map/
_patch_yaml_list line-patchers, and the update_mcp_server endpoint end-to-end
against a real mcp_clients.yaml on disk.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from fastapi import HTTPException

import routes.admin.mcp as admin_routes
import services.mcp_client_service as mcp_client_service


@pytest.fixture(autouse=True)
def _reset_mcp_singleton():
    mcp_client_service._instance = None
    yield
    mcp_client_service._instance = None


MCP_YAML = """mcp_clients:
  enabled: true
  tool_timeout: 30

  servers:
    - name: "http-server"
      transport: "http"
      url: "http://127.0.0.1:9999/mcp"
      headers:
        Authorization: "Bearer ${MCP_TOKEN}"
      enabled: true

    - name: "headers-server"
      transport: "http"
      url: "https://example.com/headers-mcp"
      headers:
        Authorization: "Bearer ${OTHER_TOKEN}"
      enabled: true

    - name: "unrelated-headers-server"
      transport: "http"
      url: "https://example.com/mcp"
      headers:
        X-API-Key: "${SOME_API_KEY}"
        X-Tenant: "acme"
      enabled: true

    - name: "stdio-server"
      transport: "stdio"
      command: "npx"
      args: ["-y", "some-package"]
      enabled: true
"""


ADMIN_USER = {"id": "admin", "roles": ["admin"], "permissions": ["*"]}
OPERATOR_USER = {"id": "operator", "roles": ["operator"]}


def _write_temp_config(tmp_path: Path) -> Path:
    config_path = tmp_path / "config.yaml"
    config_path.write_text("import:\n  - mcp_clients.yaml\n", encoding="utf-8")
    (tmp_path / "mcp_clients.yaml").write_text(MCP_YAML, encoding="utf-8")
    return config_path


def _fake_request(config_path: Path, config=None):
    state = SimpleNamespace(config=config if config is not None else {}, config_path=str(config_path))
    return SimpleNamespace(app=SimpleNamespace(state=state))


class TestGlobalLoopBudgets:
    async def test_budgets_round_trip_and_clear_without_server_overrides(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)
        with patch.object(admin_routes, "_reload_mcp_clients", new=AsyncMock(return_value={})):
            for settings in (
                {"max_total_tokens": 50000, "max_duration_seconds": 1.5},
                {"max_total_tokens": 2147483647, "max_duration_seconds": 86400},
                {"max_total_tokens": 0, "max_duration_seconds": 0},
                {"max_total_tokens": None, "max_duration_seconds": None},
            ):
                await admin_routes.update_mcp_defaults(request, {"settings": settings})
                data = await admin_routes.list_mcp_servers(request)
                assert {spec["key"] for spec in data["global_settings"]} == set(settings)
                assert not set(settings) & {spec["key"] for spec in data["settings"]}
                for spec in data["global_settings"]:
                    assert spec["max"] == admin_routes._MCP_SETTING_BOUNDS[spec["key"]][1]
                    assert spec["max_length"] <= 16
                for key, value in settings.items():
                    assert data["defaults"][key] == value
                    assert all(key not in server["overrides"] for server in data["servers"])
                    assert all(key not in server["effective"] for server in data["servers"])

    @pytest.mark.parametrize("settings", [
        {"max_total_tokens": -1}, {"max_total_tokens": 1.5},
        {"max_total_tokens": True}, {"max_total_tokens": "100"},
        {"max_duration_seconds": -1}, {"max_duration_seconds": float("inf")},
        {"max_duration_seconds": float("nan")}, {"max_duration_seconds": False},
        {"max_total_tokens": 2147483648}, {"max_total_tokens": 10 ** 100},
        {"max_duration_seconds": 86400.1}, {"max_duration_seconds": 1e100},
    ])
    async def test_invalid_budget_does_not_write(self, tmp_path, settings):
        request = _fake_request(_write_temp_config(tmp_path))
        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_defaults(request, {"settings": settings})
        assert exc.value.status_code == 422
        assert (tmp_path / "mcp_clients.yaml").read_text() == MCP_YAML

    @pytest.mark.parametrize("key", ["max_total_tokens", "max_duration_seconds"])
    async def test_budget_cannot_be_overridden_per_server(self, tmp_path, key):
        request = _fake_request(_write_temp_config(tmp_path))
        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server("http-server", request, {"settings": {key: 10}})
        assert exc.value.status_code == 422


class TestValidateMcpConnection:
    async def test_empty_connection_is_a_noop(self):
        await admin_routes._validate_mcp_connection({"transport": "stdio"}, {})

    async def test_rejects_url_field_for_stdio(self):
        # url/headers are http-only; stdio has its own command/args/env keys.
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"url": "http://x"})
        assert exc.value.status_code == 422
        assert "url" in exc.value.detail

    async def test_rejects_unknown_transport(self):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "grpc"}, {"url": "http://x"})
        assert exc.value.status_code == 422
        assert "grpc" in exc.value.detail

    async def test_rejects_command_field_for_http(self):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"command": "npx"})
        assert exc.value.status_code == 422
        assert "command" in exc.value.detail

    async def test_rejects_empty_url(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"url": "   "})

    @pytest.mark.parametrize(
        "url",
        [
            "example.com/mcp",
            "ftp://example.com/mcp",
            "file:///etc/passwd",
            "https://",
            "https://example.com/mcp#fragment",
            "https://example.com/mcp path",
            "https://example.com:99999/mcp",
        ],
    )
    async def test_rejects_malformed_or_unsupported_urls(self, url):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"url": url})
        assert exc.value.status_code == 422

    async def test_rejects_url_over_maximum_length(self):
        url = "https://example.com/" + "x" * admin_routes._MCP_CONNECTION_URL_MAX_LENGTH
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"url": url})
        assert exc.value.status_code == 422
        assert "2048" in exc.value.detail

    async def test_rejects_legacy_token_field(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"token": "abc"})

    async def test_rejects_non_dict_connection(self):
        for bad in ("url", 1, ["url"], True):
            with pytest.raises(HTTPException) as exc:
                await admin_routes._validate_mcp_connection({"transport": "http"}, bad)
            assert exc.value.status_code == 422

    async def test_falsy_non_dict_connection_is_a_noop(self):
        # Falsy values (None, {}, "", 0) short-circuit before the type check —
        # only a truthy non-dict is a client error.
        await admin_routes._validate_mcp_connection({"transport": "stdio"}, None)
        await admin_routes._validate_mcp_connection({"transport": "stdio"}, "")
        await admin_routes._validate_mcp_connection({"transport": "stdio"}, 0)


class TestValidateMcpConnectionStdio:
    async def test_accepts_command_args_env(self):
        await admin_routes._validate_mcp_connection(
            {"transport": "stdio"},
            {"command": "uvx", "args": ["mcp-atlassian"], "env": {"JIRA_URL": "https://x"}},
        )

    async def test_rejects_empty_command(self):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"command": "   "})
        assert exc.value.status_code == 422

    async def test_rejects_non_string_command(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"command": 123})

    async def test_rejects_command_over_maximum_length(self):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection(
                {"transport": "stdio"}, {"command": "x" * (admin_routes._MCP_CONNECTION_COMMAND_MAX_LENGTH + 1)}
            )
        assert exc.value.status_code == 422

    async def test_rejects_command_with_control_characters(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"command": "npx\n-y"})

    async def test_null_args_is_allowed(self):
        await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"args": None})

    async def test_empty_args_list_is_allowed(self):
        await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"args": []})

    async def test_rejects_non_list_args(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"args": "not-a-list"})

    async def test_rejects_non_string_args_entry(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"args": ["-y", 5]})

    async def test_rejects_too_many_args(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "stdio"}, {"args": ["x"] * (admin_routes._MCP_CONNECTION_ARGS_MAX_COUNT + 1)}
            )

    async def test_rejects_arg_over_maximum_length(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "stdio"}, {"args": ["x" * (admin_routes._MCP_CONNECTION_ARG_MAX_LENGTH + 1)]}
            )

    async def test_null_env_is_allowed(self):
        await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"env": None})

    async def test_empty_env_map_is_allowed(self):
        await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"env": {}})

    async def test_rejects_non_dict_env(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"env": ["FOO=bar"]})

    @pytest.mark.parametrize("bad_key", ["", "1FOO", "FOO-BAR", "FOO BAR", "foo.bar"])
    async def test_rejects_invalid_env_key(self, bad_key):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"env": {bad_key: "x"}})
        assert exc.value.status_code == 422

    async def test_rejects_non_string_env_value(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"env": {"FOO": 1}})

    async def test_rejects_too_many_env_entries(self):
        env = {f"VAR_{i}": "x" for i in range(admin_routes._MCP_CONNECTION_ENV_MAX_ENTRIES + 1)}
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"env": env})


class TestValidateMcpConnectionHeaders:
    async def test_rejects_headers_for_stdio(self):
        # MCPClientManager._open_session never reads headers in its stdio
        # branch (only http via _expand_headers) — persisting a header
        # edit for a stdio server would be a silent no-op, so it's rejected.
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "stdio"}, {"headers": {"X-Trace": "abc"}})
        assert exc.value.status_code == 422

    async def test_accepts_headers_for_http(self):
        await admin_routes._validate_mcp_connection({"transport": "http"}, {"headers": {"X-Trace": "abc"}})

    async def test_null_headers_is_allowed(self):
        await admin_routes._validate_mcp_connection({"transport": "http"}, {"headers": None})

    async def test_rejects_non_dict_headers(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"headers": "Authorization: x"})

    async def test_rejects_non_string_header_value(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"headers": {"X-Trace": 1}})

    async def test_rejects_header_key_with_colon(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"headers": {"X-Trace:": "abc"}})

    @pytest.mark.parametrize(
        "bad_key",
        [
            "X #evil",  # unquoted " #" mid-key turns the rest of the line into a YAML comment
            "#evil",  # a leading '#' after only whitespace makes the whole line a comment
            "X\"evil",  # an unescaped quote unbalances the line
            "X Y",  # header names never contain whitespace
            "",
        ],
    )
    async def test_rejects_yaml_unsafe_or_malformed_header_key(self, bad_key):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"headers": {bad_key: "value"}})
        assert exc.value.status_code == 422

    async def test_rejects_header_key_over_maximum_length(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http"},
                {"headers": {"X" * (admin_routes._MCP_CONNECTION_HEADER_KEY_MAX_LENGTH + 1): "value"}},
            )

    async def test_accepts_header_key_with_underscore(self):
        await admin_routes._validate_mcp_connection(
            {"transport": "http"}, {"headers": {"CMIT_MCP_TOKEN": "value"}}
        )

    async def test_rejects_header_value_over_maximum_length(self):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection(
                {"transport": "http"},
                {"headers": {"X-Trace": "x" * (admin_routes._MCP_CONNECTION_HEADER_VALUE_MAX_LENGTH + 1)}},
            )
        assert exc.value.status_code == 422

    async def test_accepts_header_value_at_maximum_length(self):
        await admin_routes._validate_mcp_connection(
            {"transport": "http"},
            {"headers": {"X-Trace": "x" * admin_routes._MCP_CONNECTION_HEADER_VALUE_MAX_LENGTH}},
        )

    async def test_rejects_too_many_headers(self):
        headers = {f"X-H{i}": "x" for i in range(admin_routes._MCP_CONNECTION_HEADER_MAX_ENTRIES + 1)}
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"headers": headers})


class TestValidateMcpConnectionAuth:
    async def test_accepts_oauth2_auth_for_http(self):
        await admin_routes._validate_mcp_connection(
            {"transport": "http"}, {"auth": {"type": "oauth2", "scopes": ["a", "b"]}}
        )

    async def test_rejects_auth_for_stdio(self):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection(
                {"transport": "stdio"}, {"auth": {"type": "oauth2"}}
            )
        assert exc.value.status_code == 422

    async def test_null_auth_is_allowed(self):
        await admin_routes._validate_mcp_connection({"transport": "http"}, {"auth": None})

    async def test_rejects_non_dict_auth(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"auth": "oauth2"})

    async def test_rejects_unsupported_auth_type(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"auth": {"type": "basic"}})

    async def test_rejects_missing_auth_type(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection({"transport": "http"}, {"auth": {"scopes": ["a"]}})

    async def test_rejects_unknown_auth_field(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http"}, {"auth": {"type": "oauth2", "bogus": "x"}}
            )

    async def test_rejects_non_list_scopes(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http"}, {"auth": {"type": "oauth2", "scopes": "a b"}}
            )

    async def test_rejects_non_string_scope_entry(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http"}, {"auth": {"type": "oauth2", "scopes": [1]}}
            )

    async def test_rejects_empty_client_id(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http"}, {"auth": {"type": "oauth2", "client_id": ""}}
            )

    async def test_accepts_client_id_and_secret(self):
        await admin_routes._validate_mcp_connection(
            {"transport": "http"},
            {"auth": {"type": "oauth2", "client_id": "abc", "client_secret": "def"}},
        )

    async def test_rejects_out_of_range_redirect_port(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http"}, {"auth": {"type": "oauth2", "redirect_port": 70000}}
            )

    async def test_rejects_bool_redirect_port(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http"}, {"auth": {"type": "oauth2", "redirect_port": True}}
            )

    async def test_accepts_valid_redirect_port(self):
        await admin_routes._validate_mcp_connection(
            {"transport": "http"}, {"auth": {"type": "oauth2", "redirect_port": 8765}}
        )


class TestValidateMcpConnectionMutualExclusion:
    async def test_rejects_auth_and_headers_in_same_payload(self):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._validate_mcp_connection(
                {"transport": "http"},
                {"headers": {"Authorization": "Bearer x"}, "auth": {"type": "oauth2"}},
            )
        assert exc.value.status_code == 422

    async def test_rejects_new_auth_when_entry_already_has_headers(self):
        # entry reflects the on-disk state before this update is applied —
        # an update sending only `auth` must still be rejected if `headers`
        # would still be present afterward.
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http", "headers": {"Authorization": "Bearer x"}},
                {"auth": {"type": "oauth2"}},
            )

    async def test_rejects_new_headers_when_entry_already_has_auth(self):
        with pytest.raises(HTTPException):
            await admin_routes._validate_mcp_connection(
                {"transport": "http", "auth": {"type": "oauth2"}},
                {"headers": {"Authorization": "Bearer x"}},
            )

    async def test_clearing_headers_while_setting_auth_is_allowed(self):
        await admin_routes._validate_mcp_connection(
            {"transport": "http", "headers": {"Authorization": "Bearer x"}},
            {"headers": {}, "auth": {"type": "oauth2"}},
        )


class TestValidateMcpSettings:
    def test_rejects_non_dict_settings(self):
        overridable = admin_routes._mcp_overridable()
        for bad in ("tool_timeout", 1, ["tool_timeout"], True):
            with pytest.raises(HTTPException) as exc:
                admin_routes._validate_mcp_settings(bad, overridable)
            assert exc.value.status_code == 422

    def test_falsy_non_dict_settings_is_a_noop(self):
        overridable = admin_routes._mcp_overridable()
        admin_routes._validate_mcp_settings(None, overridable)
        admin_routes._validate_mcp_settings("", overridable)
        admin_routes._validate_mcp_settings(0, overridable)


class TestPatchYamlScalarsQuoting:
    def test_string_value_is_quoted(self):
        lines = ["    url: \"http://old/mcp\""]
        result = admin_routes._patch_yaml_scalars(lines, 0, 1, {"url": "http://new:9999/mcp"}, "    ")
        assert result == ['    url: "http://new:9999/mcp"']

    def test_int_value_is_not_quoted(self):
        lines = ["    tool_timeout: 30"]
        result = admin_routes._patch_yaml_scalars(lines, 0, 1, {"tool_timeout": 60}, "    ")
        assert result == ["    tool_timeout: 60"]

    def test_none_deletes_string_line(self):
        lines = ["    token: \"abc\"", "    other: 1"]
        result = admin_routes._patch_yaml_scalars(lines, 0, 2, {"token": None}, "    ")
        assert result == ["    other: 1"]


class TestPatchYamlMap:
    def _block(self, lines):
        """Full block used by these tests: header + a nested env: map."""
        return lines, 0, len(lines)

    def test_creates_block_when_absent(self):
        lines, start, end = self._block(["  - name: \"x\"", "    command: \"npx\""])
        result = admin_routes._patch_yaml_map(lines, start, end, "env", {"FOO": "bar"}, "    ")
        assert result == [
            '  - name: "x"',
            '    command: "npx"',
            "    env:",
            '      FOO: "bar"',
        ]

    def test_empty_target_map_on_absent_block_is_a_noop(self):
        lines, start, end = self._block(["  - name: \"x\"", "    command: \"npx\""])
        result = admin_routes._patch_yaml_map(lines, start, end, "env", {}, "    ")
        assert result == ["  - name: \"x\"", "    command: \"npx\""]

    def test_updates_existing_subkey(self):
        lines, start, end = self._block(
            ["  - name: \"x\"", "    env:", '      FOO: "old"']
        )
        result = admin_routes._patch_yaml_map(lines, start, end, "env", {"FOO": "new"}, "    ")
        assert result == ["  - name: \"x\"", "    env:", '      FOO: "new"']

    def test_adds_new_subkey_to_existing_block(self):
        lines, start, end = self._block(
            ["  - name: \"x\"", "    env:", '      FOO: "bar"']
        )
        result = admin_routes._patch_yaml_map(lines, start, end, "env", {"FOO": "bar", "BAZ": "qux"}, "    ")
        assert result == [
            "  - name: \"x\"",
            "    env:",
            '      FOO: "bar"',
            '      BAZ: "qux"',
        ]

    def test_removes_subkey_not_in_target_map(self):
        lines, start, end = self._block(
            ["  - name: \"x\"", "    env:", '      FOO: "bar"', '      BAZ: "qux"']
        )
        result = admin_routes._patch_yaml_map(lines, start, end, "env", {"FOO": "bar"}, "    ")
        assert result == ["  - name: \"x\"", "    env:", '      FOO: "bar"']

    def test_empty_target_map_removes_block_header_too(self):
        lines, start, end = self._block(
            ["  - name: \"x\"", "    env:", '      FOO: "bar"', "    enabled: true"]
        )
        result = admin_routes._patch_yaml_map(lines, start, end, "env", {}, "    ")
        assert result == ["  - name: \"x\"", "    enabled: true"]

    def test_does_not_disturb_trailing_comment_catalogue(self):
        lines, start, end = self._block(
            [
                "  - name: \"x\"",
                "    env:",
                '      FOO: "bar"',
                "",
                "  # - name: \"commented-out\"",
                "  #   env:",
                "  #     BAZ: qux",
            ]
        )
        result = admin_routes._patch_yaml_map(lines, start, end, "env", {}, "    ")
        assert result == [
            "  - name: \"x\"",
            "",
            "  # - name: \"commented-out\"",
            "  #   env:",
            "  #     BAZ: qux",
        ]

    def test_values_are_json_quoted(self):
        lines, start, end = self._block(["  - name: \"x\"", "    command: \"npx\""])
        result = admin_routes._patch_yaml_map(
            lines, start, end, "headers", {"Authorization": 'Bearer "weird" value'}, "    "
        )
        assert result[-1] == '      Authorization: "Bearer \\"weird\\" value"'

    def test_documents_why_map_keys_must_be_pre_validated(self):
        # _patch_yaml_map only quotes values, not keys (see _MCP_HEADER_KEY_RE's
        # docstring) — an unsafe key reaching this function corrupts the YAML
        # rather than raising. Callers (_validate_mcp_headers/_validate_mcp_env)
        # are the enforcement point; this test documents the failure mode they
        # exist to prevent, not a behavior to preserve.
        lines, start, end = self._block(["  - name: \"x\"", "    command: \"npx\""])
        result = admin_routes._patch_yaml_map(lines, start, end, "headers", {"X #evil": "value"}, "    ")
        reparsed = yaml.safe_load("\n".join(["mcp_clients:", "  servers:"] + ["  " + line for line in result]))
        server = reparsed["mcp_clients"]["servers"][0]
        assert server.get("headers") != {"X #evil": "value"}


class TestPatchYamlAuth:
    def _block(self, lines):
        return lines, 0, len(lines)

    def test_creates_block_when_absent(self):
        lines, start, end = self._block(["  - name: \"x\"", "    url: \"http://x/mcp\""])
        result = admin_routes._patch_yaml_auth(
            lines, start, end, {"type": "oauth2", "scopes": ["a", "b"]}, "    "
        )
        assert result == [
            '  - name: "x"',
            '    url: "http://x/mcp"',
            "    auth:",
            '      type: "oauth2"',
            '      scopes: ["a", "b"]',
        ]

    def test_none_on_absent_block_is_a_noop(self):
        lines, start, end = self._block(["  - name: \"x\"", "    url: \"http://x/mcp\""])
        result = admin_routes._patch_yaml_auth(lines, start, end, None, "    ")
        assert result == ["  - name: \"x\"", "    url: \"http://x/mcp\""]

    def test_replaces_existing_block(self):
        lines, start, end = self._block(
            ["  - name: \"x\"", "    auth:", '      type: "oauth2"', '      scopes: ["old"]', "    enabled: true"]
        )
        result = admin_routes._patch_yaml_auth(
            lines, start, end, {"type": "oauth2", "scopes": ["new"], "redirect_port": 9000}, "    "
        )
        assert result == [
            '  - name: "x"',
            "    auth:",
            '      type: "oauth2"',
            '      scopes: ["new"]',
            "      redirect_port: 9000",
            "    enabled: true",
        ]

    def test_none_removes_existing_block(self):
        lines, start, end = self._block(
            ["  - name: \"x\"", "    auth:", '      type: "oauth2"', "    enabled: true"]
        )
        result = admin_routes._patch_yaml_auth(lines, start, end, None, "    ")
        assert result == ["  - name: \"x\"", "    enabled: true"]

    def test_round_trips_through_yaml_parser(self):
        lines, start, end = self._block(["  - name: \"x\"", "    url: \"http://x/mcp\""])
        result = admin_routes._patch_yaml_auth(
            lines, start, end,
            {"type": "oauth2", "scopes": ["a", "b"], "client_id": "cid", "redirect_port": 8765},
            "    ",
        )
        reparsed = yaml.safe_load("\n".join(["mcp_clients:", "  servers:"] + ["  " + line for line in result]))
        server = reparsed["mcp_clients"]["servers"][0]
        assert server["auth"] == {
            "type": "oauth2",
            "scopes": ["a", "b"],
            "client_id": "cid",
            "redirect_port": 8765,
        }


class TestPatchYamlList:
    def test_creates_line_when_absent(self):
        lines = ["  - name: \"x\"", "    command: \"npx\""]
        result = admin_routes._patch_yaml_list(lines, 0, 2, "args", ["-y", "pkg"], "    ")
        assert result == ['  - name: "x"', '    command: "npx"', '    args: ["-y", "pkg"]']

    def test_replaces_existing_line(self):
        lines = ["  - name: \"x\"", '    args: ["-y", "old"]']
        result = admin_routes._patch_yaml_list(lines, 0, 2, "args", ["-y", "new"], "    ")
        assert result == ['  - name: "x"', '    args: ["-y", "new"]']

    def test_replaces_a_block_style_list_without_leaving_items_behind(self):
        lines = ["  - name: \"x\"", "    args:", "      - -y", "      - old", "    enabled: true"]
        result = admin_routes._patch_yaml_list(lines, 0, 5, "args", ["-y", "new"], "    ")
        assert result == ['  - name: "x"', '    args: ["-y", "new"]', "    enabled: true"]
        assert yaml.safe_load("\n".join(result))[0]["args"] == ["-y", "new"]

    def test_empty_list_is_written_explicitly(self):
        lines = ["  - name: \"x\"", '    args: ["-y", "old"]']
        result = admin_routes._patch_yaml_list(lines, 0, 2, "args", [], "    ")
        assert result == ['  - name: "x"', "    args: []"]

    def test_none_deletes_the_line(self):
        lines = ["  - name: \"x\"", '    args: ["-y", "old"]', "    enabled: true"]
        result = admin_routes._patch_yaml_list(lines, 0, 3, "args", None, "    ")
        assert result == ["  - name: \"x\"", "    enabled: true"]

    def test_unicode_args_round_trip_through_yaml(self):
        lines = ["  - name: \"x\""]
        result = admin_routes._patch_yaml_list(lines, 0, 1, "args", ["café", "北京"], "    ")
        parsed = yaml.safe_load("\n".join(result) + "\n")
        assert parsed[0]["name"] == "x"
        assert parsed[0]["args"] == ["café", "北京"]


class TestListMcpServersConnectionField:
    @pytest.mark.asyncio
    async def test_exposes_cached_tools_without_redialing(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        config = {"mcp_clients": yaml.safe_load(MCP_YAML)["mcp_clients"]}
        request = _fake_request(config_path, config=config)
        manager = mcp_client_service.get_mcp_client_manager(config)
        manager._tools_cache["http-server"] = [{
            "function": {
                "name": "http-server__lookup",
                "description": "Look up a record.",
                "parameters": {
                    "properties": {"id": {"type": "string", "description": "Record ID"}},
                    "required": ["id"],
                },
            },
        }]

        result = await admin_routes.list_mcp_servers(request)

        status = next(s for s in result["servers"] if s["name"] == "http-server")["status"]
        assert status["tool_count"] == 1
        assert status["tools"] == [{
            "name": "http-server__lookup",
            "description": "Look up a record.",
            "parameters": [{"name": "id", "type": "string", "required": True, "description": "Record ID"}],
            "annotations": None,
        }]

    @pytest.mark.asyncio
    async def test_http_server_exposes_connection(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        result = await admin_routes.list_mcp_servers(request)

        by_name = {s["name"]: s for s in result["servers"]}
        assert by_name["http-server"]["connection"] == {
            "url": "http://127.0.0.1:9999/mcp",
            "headers": {"Authorization": "Bearer ${MCP_TOKEN}"},
            "auth": None,
        }
        assert by_name["headers-server"]["connection"]["headers"] == {"Authorization": "Bearer ${OTHER_TOKEN}"}

    @pytest.mark.asyncio
    async def test_stdio_server_exposes_command_args_env(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        result = await admin_routes.list_mcp_servers(request)

        by_name = {s["name"]: s for s in result["servers"]}
        assert by_name["stdio-server"]["connection"] == {
            "command": "npx",
            "args": ["-y", "some-package"],
            "env": {},
        }


class TestUpdateMcpServerConnection:
    @pytest.mark.asyncio
    async def test_updates_url_and_headers_on_disk(self, tmp_path):
        # The real config loader requires a fully valid config.yaml (auth
        # secrets, etc.) that isn't the point of this test — stub the reload
        # step to just re-parse mcp_clients.yaml from disk, so the assertion
        # focuses on what update_mcp_server actually wrote.
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(
                mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
            ):
                result = await admin_routes.update_mcp_server(
                    "http-server",
                    request,
                    {"connection": {"url": "http://localhost:8080/mcp", "headers": {"Authorization": "Bearer ${NEW_TOKEN}"}}},
                    current_user=ADMIN_USER,
                )

        assert result["reload_error"] is None
        written = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())
        entry = next(s for s in written["mcp_clients"]["servers"] if s["name"] == "http-server")
        assert entry["url"] == "http://localhost:8080/mcp"
        assert entry["headers"] == {"Authorization": "Bearer ${NEW_TOKEN}"}

    @pytest.mark.asyncio
    async def test_rejects_http_only_field_for_stdio_server(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server(
                "stdio-server", request, {"connection": {"url": "http://x"}}
            )
        assert exc.value.status_code == 422

    @pytest.mark.asyncio
    async def test_updates_command_args_env_for_stdio_server(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(
                mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
            ):
                result = await admin_routes.update_mcp_server(
                    "stdio-server",
                    request,
                    {
                        "connection": {
                            "command": "uvx",
                            "args": ["mcp-atlassian"],
                            "env": {"JIRA_URL": "https://x", "JIRA_TOKEN": "${JIRA_TOKEN}"},
                        }
                    },
                    current_user=ADMIN_USER,
                )

        assert result["reload_error"] is None
        written = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())
        entry = next(s for s in written["mcp_clients"]["servers"] if s["name"] == "stdio-server")
        assert entry["command"] == "uvx"
        assert entry["args"] == ["mcp-atlassian"]
        assert entry["env"] == {"JIRA_URL": "https://x", "JIRA_TOKEN": "${JIRA_TOKEN}"}
        # Unrelated servers and the surrounding structure are untouched.
        assert any(s["name"] == "http-server" for s in written["mcp_clients"]["servers"])

    @pytest.mark.asyncio
    async def test_removing_all_env_entries_drops_the_env_block(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(
                mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
            ):
                await admin_routes.update_mcp_server(
                    "stdio-server", request, {"connection": {"env": {"FOO": "bar"}}},
                    current_user=ADMIN_USER,
                )
                result = await admin_routes.update_mcp_server(
                    "stdio-server", request, {"connection": {"env": {}}},
                    current_user=ADMIN_USER,
                )

        assert result["reload_error"] is None
        written_text = (tmp_path / "mcp_clients.yaml").read_text()
        entry = next(
            s for s in yaml.safe_load(written_text)["mcp_clients"]["servers"] if s["name"] == "stdio-server"
        )
        assert "env" not in entry
        assert "env:" not in written_text

    @pytest.mark.asyncio
    async def test_updates_headers_for_http_transport(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(
                mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
            ):
                result = await admin_routes.update_mcp_server(
                    "unrelated-headers-server", request, {"connection": {"headers": {"X-Trace": "abc"}}}
                )

        assert result["reload_error"] is None
        written = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())
        entry = next(s for s in written["mcp_clients"]["servers"] if s["name"] == "unrelated-headers-server")
        assert entry["headers"] == {"X-Trace": "abc"}

    @pytest.mark.asyncio
    async def test_sets_auth_for_http_transport(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(
                mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
            ):
                result = await admin_routes.update_mcp_server(
                    "unrelated-headers-server",
                    request,
                    {"connection": {"headers": {}, "auth": {"type": "oauth2", "scopes": ["a", "b"]}}},
                )

        assert result["reload_error"] is None
        written = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())
        entry = next(s for s in written["mcp_clients"]["servers"] if s["name"] == "unrelated-headers-server")
        assert "headers" not in entry
        assert entry["auth"] == {"type": "oauth2", "scopes": ["a", "b"]}

    @pytest.mark.asyncio
    async def test_rejects_auth_when_entry_still_has_headers(self, tmp_path):
        # "http-server" already has `headers:` on disk (see MCP_YAML) — setting
        # `auth` without also clearing `headers` in the same call must be
        # rejected, matching MCPClientManager._build_oauth_provider's
        # server-side mutual-exclusion check.
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server(
                "http-server", request, {"connection": {"auth": {"type": "oauth2"}}}
            )
        assert exc.value.status_code == 422

    @pytest.mark.asyncio
    async def test_removing_auth_drops_the_auth_block(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(
                mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
            ):
                await admin_routes.update_mcp_server(
                    "unrelated-headers-server",
                    request,
                    {"connection": {"headers": {}, "auth": {"type": "oauth2"}}},
                )
                result = await admin_routes.update_mcp_server(
                    "unrelated-headers-server", request, {"connection": {"auth": None}}
                )

        assert result["reload_error"] is None
        written_text = (tmp_path / "mcp_clients.yaml").read_text()
        entry = next(
            s for s in yaml.safe_load(written_text)["mcp_clients"]["servers"]
            if s["name"] == "unrelated-headers-server"
        )
        assert "auth" not in entry
        assert "auth:" not in written_text

    @pytest.mark.asyncio
    async def test_rejects_headers_edit_for_stdio_server(self, tmp_path):
        # headers is never read by the stdio branch of MCPClientManager._open_session —
        # persisting one would be a silent no-op, so the route rejects it.
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server(
                "stdio-server", request, {"connection": {"headers": {"X-Trace": "abc"}}}
            )
        assert exc.value.status_code == 422

    @pytest.mark.asyncio
    async def test_rejects_legacy_token_edit(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server(
                "headers-server", request, {"connection": {"token": "should-fail"}}
            )
        assert exc.value.status_code == 422

    @pytest.mark.asyncio
    async def test_unknown_server_returns_404(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server(
                "does-not-exist", request, {"connection": {"url": "http://x"}}
            )
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.asyncio
    async def test_non_dict_connection_body_returns_422_not_500(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server("http-server", request, {"connection": "http://x"})
        assert exc.value.status_code == 422

    @pytest.mark.asyncio
    async def test_non_dict_settings_body_returns_422_not_500(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server("http-server", request, {"settings": "tool_timeout"})
        assert exc.value.status_code == 422


class TestCreateMcpServer:
    @staticmethod
    def _reload_from_disk(tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}
        return _fake_reload

    @pytest.mark.asyncio
    async def test_creates_enabled_http_server_and_applies_it(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)
        with patch.object(admin_routes, "reload_adapters_config", side_effect=self._reload_from_disk(tmp_path)):
            with patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])):
                result = await admin_routes.create_mcp_server(
                    request, {"name": "new-http", "transport": "http", "connection": {
                        "url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${TOKEN}", "X-Api-Key": "${KEY}"},
                    }},
                    current_user=ADMIN_USER,
                )
        assert result["reload_error"] is None
        entry = next(s for s in yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]["servers"] if s["name"] == "new-http")
        assert entry == {"name": "new-http", "transport": "http", "url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ${TOKEN}", "X-Api-Key": "${KEY}"}, "enabled": True}

    @pytest.mark.asyncio
    async def test_creates_stdio_server_with_args_and_env(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)
        with patch.object(admin_routes, "reload_adapters_config", side_effect=self._reload_from_disk(tmp_path)):
            with patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])):
                await admin_routes.create_mcp_server(
                    request, {"name": "new-stdio", "transport": "stdio", "connection": {
                        "command": "uvx", "args": ["my-server"], "env": {"TOKEN": "${TOKEN}"},
                    }},
                    current_user=ADMIN_USER,
                )
        entry = next(s for s in yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]["servers"] if s["name"] == "new-stdio")
        assert entry["command"] == "uvx"
        assert entry["args"] == ["my-server"]
        assert entry["env"] == {"TOKEN": "${TOKEN}"}
        assert entry["enabled"] is True

    def test_inserts_before_a_commented_catalogue_when_no_server_is_active(self):
        lines = ["mcp_clients:", "  servers:", "    # - name: \"example\"", "    #   transport: \"stdio\""]
        result = admin_routes._insert_mcp_server(lines, {
            "name": "new-stdio", "transport": "stdio", "command": "uvx", "enabled": True,
        })
        parsed = yaml.safe_load("\n".join(result))
        assert parsed["mcp_clients"]["servers"] == [{
            "name": "new-stdio", "transport": "stdio", "command": "uvx", "enabled": True,
        }]
        assert result[-2:] == ["    # - name: \"example\"", "    #   transport: \"stdio\""]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body, status", [
        ({"name": "Bad Name", "transport": "http", "connection": {"url": "https://example.com/mcp"}}, 422),
        ({"name": "http-server", "transport": "http", "connection": {"url": "https://example.com/mcp"}}, 409),
        ({"name": "missing-url", "transport": "http", "connection": {}}, 422),
        ({"name": "unsupported", "transport": "sse", "connection": {"url": "https://example.com/sse"}}, 422),
    ])
    async def test_rejects_invalid_create_payload(self, tmp_path, body, status):
        config_path = _write_temp_config(tmp_path)
        with pytest.raises(HTTPException) as exc:
            await admin_routes.create_mcp_server(_fake_request(config_path), body)
        assert exc.value.status_code == status


class TestDeleteMcpServer:
    @staticmethod
    def _reload_from_disk(tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}
        return _fake_reload

    @pytest.mark.asyncio
    async def test_removes_server_and_preserves_neighbors_and_comments(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        mcp_path = tmp_path / "mcp_clients.yaml"
        mcp_path.write_text(MCP_YAML.replace(
            '    - name: "headers-server"',
            '    # Catalogue notes remain after removal.\n    - name: "headers-server"',
        ), encoding="utf-8")
        request = _fake_request(config_path)

        with patch.object(admin_routes, "reload_adapters_config", side_effect=self._reload_from_disk(tmp_path)):
            with patch.object(
                mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
            ):
                result = await admin_routes.delete_mcp_server("headers-server", request)

        assert result["reload_error"] is None
        written_text = mcp_path.read_text()
        written = yaml.safe_load(written_text)["mcp_clients"]["servers"]
        assert {server["name"] for server in written} == {
            "http-server", "unrelated-headers-server", "stdio-server",
        }
        assert "Catalogue notes remain after removal." in written_text
        assert 'url: "https://example.com/headers-mcp"' not in written_text

    def test_removal_does_not_leave_same_indent_yaml_lines_behind(self):
        lines = [
            '    - name: "remove-me"',
            '    transport: "http"',
            '    url: "https://example.com/mcp"',
            '    # Keep this catalogue note.',
            '    - name: "keep-me"',
            '      transport: "stdio"',
        ]

        result = admin_routes._remove_mcp_server(lines, "remove-me")

        assert result == [
            '    # Keep this catalogue note.',
            '    - name: "keep-me"',
            '      transport: "stdio"',
        ]

    @pytest.mark.asyncio
    async def test_unknown_server_returns_404(self, tmp_path):
        with pytest.raises(HTTPException) as exc:
            await admin_routes.delete_mcp_server("does-not-exist", _fake_request(_write_temp_config(tmp_path)))
        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_persists_removal_when_reload_fails(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)
        with patch.object(admin_routes, "_reload_mcp_clients", side_effect=RuntimeError("reload unavailable")):
            result = await admin_routes.delete_mcp_server("stdio-server", request)

        assert result["reload_error"] == "reload unavailable"
        written = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())
        assert all(server["name"] != "stdio-server" for server in written["mcp_clients"]["servers"])


OAUTH_MCP_YAML = """mcp_clients:
  enabled: true
  tool_timeout: 30

  servers:
    - name: "oauth-server"
      transport: "http"
      url: "https://example.com/oauth-mcp"
      auth:
        type: "oauth2"
        scopes: ["read"]
        client_id: "cid"
        client_secret: "shh"
      enabled: true
"""


def _write_oauth_config(tmp_path: Path) -> Path:
    config_path = tmp_path / "config.yaml"
    config_path.write_text("import:\n  - mcp_clients.yaml\n", encoding="utf-8")
    (tmp_path / "mcp_clients.yaml").write_text(OAUTH_MCP_YAML, encoding="utf-8")
    return config_path


class TestMcpAuthSecretContract:
    @pytest.mark.asyncio
    async def test_list_uses_managers_resolved_config_for_fingerprinting(self, tmp_path):
        # The live manager's _server_configs holds the already env/secrets-
        # expanded auth.client_id (built via reload_adapters_config) —
        # list_mcp_servers must use that, not a raw re-expansion of the YAML
        # entry, so a ${VAR:-default} or secrets-backed client_id agrees
        # with what the manager actually dialed with.
        config_path = _write_oauth_config(tmp_path)
        config = {"mcp_clients": yaml.safe_load(OAUTH_MCP_YAML)["mcp_clients"]}
        # Simulate the manager having resolved client_id differently than the
        # raw YAML (e.g. via a secrets backend) by overriding its live config.
        request = _fake_request(config_path, config=config)
        manager = mcp_client_service.get_mcp_client_manager(config)
        manager._server_configs["oauth-server"]["auth"] = {
            **manager._server_configs["oauth-server"]["auth"], "client_id": "resolved-from-manager",
        }

        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint
        from mcp.shared.auth import OAuthToken

        expected_fingerprint = compute_fingerprint(
            "https://example.com/oauth-mcp", "resolved-from-manager", ["read"], 8765,
        )
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path / "oauth_state"):
            await FileTokenStorage("oauth-server", fingerprint=expected_fingerprint).set_tokens(
                OAuthToken(access_token="a")
            )
            result = await admin_routes.list_mcp_servers(request)

        oauth = next(s for s in result["servers"] if s["name"] == "oauth-server")["oauth"]
        assert oauth == {"oauth_status": "ready", "last_error": None}

    @pytest.mark.asyncio
    async def test_list_redacts_client_secret(self, tmp_path):
        config_path = _write_oauth_config(tmp_path)
        request = _fake_request(config_path)

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path / "oauth_state"):
            result = await admin_routes.list_mcp_servers(request)

        auth = next(s for s in result["servers"] if s["name"] == "oauth-server")["connection"]["auth"]
        assert "client_secret" not in auth
        assert auth["client_secret_set"] is True

    @pytest.mark.asyncio
    async def test_create_response_redacts_client_secret(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)
        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])):
                result = await admin_routes.create_mcp_server(
                    request,
                    {
                        "name": "new-oauth",
                        "transport": "http",
                        "connection": {
                            "url": "https://example.com/mcp",
                            "auth": {"type": "oauth2", "scopes": ["read"], "client_secret": "shh"},
                        },
                    },
                )

        assert "client_secret" not in result["server"]["auth"]
        assert result["server"]["auth"]["client_secret_set"] is True

    @pytest.mark.asyncio
    async def test_update_omitting_client_secret_preserves_it(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_oauth_config(tmp_path)
        request = _fake_request(config_path)
        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])):
                result = await admin_routes.update_mcp_server(
                    "oauth-server",
                    request,
                    {"connection": {"auth": {"type": "oauth2", "scopes": ["read", "write"]}}},
                )

        assert result["reload_error"] is None
        written = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())
        entry = next(s for s in written["mcp_clients"]["servers"] if s["name"] == "oauth-server")
        assert entry["auth"]["client_secret"] == "shh"
        assert entry["auth"]["scopes"] == ["read", "write"]

    @pytest.mark.asyncio
    async def test_update_explicit_null_client_secret_removes_it(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_oauth_config(tmp_path)
        request = _fake_request(config_path)
        with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
            with patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])):
                result = await admin_routes.update_mcp_server(
                    "oauth-server",
                    request,
                    {"connection": {"auth": {"type": "oauth2", "scopes": ["read"], "client_secret": None}}},
                )

        assert result["reload_error"] is None
        written = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())
        entry = next(s for s in written["mcp_clients"]["servers"] if s["name"] == "oauth-server")
        assert "client_secret" not in entry["auth"]

    @pytest.mark.asyncio
    async def test_switching_away_from_oauth_deletes_token_file(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_oauth_config(tmp_path)
        request = _fake_request(config_path)
        state_dir = tmp_path / "oauth_state"

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", state_dir):
            from services.mcp_oauth_token_storage import FileTokenStorage
            from mcp.shared.auth import OAuthToken

            storage = FileTokenStorage("oauth-server")
            await storage.set_tokens(OAuthToken(access_token="a"))
            assert storage.path.exists()

            with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
                with patch.object(
                    mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
                ):
                    result = await admin_routes.update_mcp_server(
                        "oauth-server",
                        request,
                        {"connection": {"auth": None, "headers": {"Authorization": "Bearer x"}}},
                    )

        assert result["reload_error"] is None
        assert not storage.path.exists()

    @pytest.mark.asyncio
    async def test_deleting_server_deletes_its_token_file(self, tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}

        config_path = _write_oauth_config(tmp_path)
        request = _fake_request(config_path)
        state_dir = tmp_path / "oauth_state"

        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", state_dir):
            from services.mcp_oauth_token_storage import FileTokenStorage
            from mcp.shared.auth import OAuthToken

            storage = FileTokenStorage("oauth-server")
            await storage.set_tokens(OAuthToken(access_token="a"))
            assert storage.path.exists()

            with patch.object(admin_routes, "reload_adapters_config", side_effect=_fake_reload):
                with patch.object(
                    mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])
                ):
                    result = await admin_routes.delete_mcp_server("oauth-server", request)

        assert result["reload_error"] is None
        assert not storage.path.exists()


class TestComputeOauthStatus:
    @pytest.mark.asyncio
    async def test_not_logged_in_with_no_token_file(self, tmp_path):
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            result = await admin_routes._compute_oauth_status(
                {"name": "s", "url": "https://x.example/mcp", "auth": {"type": "oauth2"}}
            )
        assert result == {"oauth_status": "not_logged_in", "last_error": None}

    @pytest.mark.asyncio
    async def test_ready_with_a_valid_token(self, tmp_path):
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint
        from mcp.shared.auth import OAuthToken

        entry = {"name": "s", "url": "https://x.example/mcp", "auth": {"type": "oauth2"}}
        fp = compute_fingerprint(entry["url"], None, [], 8765)
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            await FileTokenStorage("s", fingerprint=fp).set_tokens(OAuthToken(access_token="a"))
            result = await admin_routes._compute_oauth_status(entry)
        assert result == {"oauth_status": "ready", "last_error": None}

    @pytest.mark.asyncio
    async def test_needs_relogin_when_last_error_recorded(self, tmp_path):
        from services.mcp_oauth_token_storage import FileTokenStorage

        entry = {"name": "s", "url": "https://x.example/mcp", "auth": {"type": "oauth2"}}
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            await FileTokenStorage("s").set_last_error("refresh_rejected")
            result = await admin_routes._compute_oauth_status(entry)
        assert result["oauth_status"] == "needs_relogin"
        assert result["last_error"]["code"] == "refresh_rejected"

    @pytest.mark.asyncio
    async def test_returns_none_for_non_oauth_server(self):
        assert await admin_routes._compute_oauth_status({"name": "s", "headers": {}}) is None

    @pytest.mark.asyncio
    async def test_literal_client_id_is_trustworthy_without_a_resolved_entry(self, tmp_path):
        # A client_id with no ${...} reference is exact straight from the raw
        # YAML entry — no live manager is needed to trust it, so invalidation
        # still runs normally here.
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint
        from mcp.shared.auth import OAuthToken

        entry = {
            "name": "s", "url": "https://x.example/mcp",
            "auth": {"type": "oauth2", "client_id": "literal-client-id"},
        }
        fingerprint = compute_fingerprint("https://x.example/mcp", "literal-client-id", [], 8765)
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            await FileTokenStorage("s", fingerprint=fingerprint).set_tokens(OAuthToken(access_token="a"))
            result = await admin_routes._compute_oauth_status(entry)

        assert result == {"oauth_status": "ready", "last_error": None}

    @pytest.mark.asyncio
    async def test_env_var_client_id_without_a_resolved_entry_defers_invalidation(self, tmp_path, monkeypatch):
        # No live manager yet to supply the real resolved client_id, and the
        # raw client_id references ${VAR:-default}/a secrets backend that a
        # plain substitution here could get wrong — guessing could compute
        # the wrong fingerprint and destructively clear a still-valid token.
        # This must defer invalidation entirely rather than risk that: the
        # stored token (minted under some other, unknown fingerprint) must
        # survive untouched, and no last_error may be written.
        from services.mcp_oauth_token_storage import FileTokenStorage
        from mcp.shared.auth import OAuthToken

        monkeypatch.setenv("MY_CLIENT_ID", "resolved-client-id")
        entry = {
            "name": "s", "url": "https://x.example/mcp",
            "auth": {"type": "oauth2", "client_id": "${MY_CLIENT_ID}"},
        }
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            # Written under a completely different (even bogus) fingerprint —
            # if invalidation ran here with a guessed fingerprint, this would
            # be destructively cleared.
            storage = FileTokenStorage("s", fingerprint="some-other-fingerprint")
            await storage.set_tokens(OAuthToken(access_token="a"))

            result = await admin_routes._compute_oauth_status(entry, resolved_entry=None)

            assert (await FileTokenStorage("s").get_tokens()) is not None
            assert await FileTokenStorage("s").get_last_error() is None

        assert result == {"oauth_status": "ready", "last_error": None}

    @pytest.mark.asyncio
    async def test_resolved_entry_client_id_wins_over_raw_expansion(self, tmp_path):
        # resolved_entry simulates manager._server_configs[name] — the config
        # MCPClientManager actually built from (via reload_adapters_config,
        # which also supports ${VAR:-default} and a secrets backend that
        # plain os.path.expandvars never resolves). When present, it must be
        # the source of truth for the fingerprint, not the raw YAML entry.
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint
        from mcp.shared.auth import OAuthToken

        entry = {
            "name": "s", "url": "https://x.example/mcp",
            "auth": {"type": "oauth2", "client_id": "${UNRESOLVABLE_VAR:-fallback-literal}"},
        }
        resolved_entry = {"auth": {"client_id": "secrets-backend-resolved-id"}}
        expected_fingerprint = compute_fingerprint("https://x.example/mcp", "secrets-backend-resolved-id", [], 8765)
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            await FileTokenStorage("s", fingerprint=expected_fingerprint).set_tokens(OAuthToken(access_token="a"))
            result = await admin_routes._compute_oauth_status(entry, resolved_entry)

        assert result == {"oauth_status": "ready", "last_error": None}

    @pytest.mark.asyncio
    async def test_unresolved_url_without_a_resolved_entry_defers_invalidation(self, tmp_path):
        # client_id is literal/absent (trustworthy on its own), but url
        # itself references ${...} with no resolved_entry to supply the real
        # value — every fingerprint field must be trustworthy, not just
        # client_id, or this would still disagree with the live manager.
        from services.mcp_oauth_token_storage import FileTokenStorage
        from mcp.shared.auth import OAuthToken

        entry = {"name": "s", "url": "${MCP_URL}", "auth": {"type": "oauth2"}}
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            storage = FileTokenStorage("s", fingerprint="some-other-fingerprint")
            await storage.set_tokens(OAuthToken(access_token="a"))

            result = await admin_routes._compute_oauth_status(entry, resolved_entry=None)

            assert (await FileTokenStorage("s").get_tokens()) is not None
            assert await FileTokenStorage("s").get_last_error() is None

        assert result == {"oauth_status": "ready", "last_error": None}

    @pytest.mark.asyncio
    async def test_unresolved_scopes_without_a_resolved_entry_defers_invalidation(self, tmp_path):
        from services.mcp_oauth_token_storage import FileTokenStorage
        from mcp.shared.auth import OAuthToken

        entry = {
            "name": "s", "url": "https://x.example/mcp",
            "auth": {"type": "oauth2", "scopes": ["${SCOPE_VAR}"]},
        }
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            storage = FileTokenStorage("s", fingerprint="some-other-fingerprint")
            await storage.set_tokens(OAuthToken(access_token="a"))

            result = await admin_routes._compute_oauth_status(entry, resolved_entry=None)

            assert (await FileTokenStorage("s").get_tokens()) is not None

        assert result == {"oauth_status": "ready", "last_error": None}

    @pytest.mark.asyncio
    async def test_unresolved_redirect_port_without_a_resolved_entry_defers_invalidation(self, tmp_path):
        from services.mcp_oauth_token_storage import FileTokenStorage
        from mcp.shared.auth import OAuthToken

        entry = {
            "name": "s", "url": "https://x.example/mcp",
            "auth": {"type": "oauth2", "redirect_port": "${REDIRECT_PORT_VAR}"},
        }
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            storage = FileTokenStorage("s", fingerprint="some-other-fingerprint")
            await storage.set_tokens(OAuthToken(access_token="a"))

            result = await admin_routes._compute_oauth_status(entry, resolved_entry=None)

            assert (await FileTokenStorage("s").get_tokens()) is not None

        assert result == {"oauth_status": "ready", "last_error": None}

    @pytest.mark.asyncio
    async def test_resolved_entry_url_wins_over_raw_unresolved_value(self, tmp_path):
        # resolved_entry must be consulted for url (not just client_id) when
        # present.
        from services.mcp_oauth_token_storage import FileTokenStorage, compute_fingerprint
        from mcp.shared.auth import OAuthToken

        entry = {"name": "s", "url": "${MCP_URL}", "auth": {"type": "oauth2"}}
        resolved_entry = {"url": "https://resolved.example/mcp"}
        expected_fingerprint = compute_fingerprint("https://resolved.example/mcp", None, [], 8765)
        with patch("services.mcp_oauth_token_storage.DEFAULT_STATE_DIR", tmp_path):
            await FileTokenStorage("s", fingerprint=expected_fingerprint).set_tokens(OAuthToken(access_token="a"))
            result = await admin_routes._compute_oauth_status(entry, resolved_entry)

        assert result == {"oauth_status": "ready", "last_error": None}


class TestSsrfDenylist:
    """The shared SSRF check (Phase 3): same denylist, same helper, applied to
    both the one-off probe (test_mcp_connection) and saved-config writes
    (create_mcp_server/update_mcp_server) — not just the probe alone."""

    def test_parse_ssrf_denylist_defaults_to_metadata_range_only(self):
        assert admin_routes._parse_ssrf_denylist(None) == admin_routes._DEFAULT_SSRF_DENYLIST
        assert admin_routes._parse_ssrf_denylist({}) == admin_routes._DEFAULT_SSRF_DENYLIST
        assert admin_routes._parse_ssrf_denylist({"security": {}}) == admin_routes._DEFAULT_SSRF_DENYLIST

    def test_parse_ssrf_denylist_reads_configured_ranges_additively(self):
        # Configuring additional ranges must not drop the default metadata
        # range — it is always included alongside whatever is configured.
        import ipaddress

        config = {"security": {"ssrf_denylist": ["10.0.0.0/8"]}}
        assert admin_routes._parse_ssrf_denylist(config) == [
            ipaddress.ip_network("169.254.0.0/16"),
            ipaddress.ip_network("10.0.0.0/8"),
        ]

    def test_parse_ssrf_denylist_ignores_invalid_entries_but_keeps_default(self):
        assert admin_routes._parse_ssrf_denylist(
            {"security": {"ssrf_denylist": ["not-a-network"]}}
        ) == admin_routes._DEFAULT_SSRF_DENYLIST

    async def test_reject_denylisted_host_blocks_metadata_literal_by_default(self):
        with pytest.raises(HTTPException) as exc:
            await admin_routes._reject_denylisted_host(
                "http://169.254.169.254/latest/meta-data/", admin_routes._DEFAULT_SSRF_DENYLIST
            )
        assert exc.value.status_code == 422

    async def test_reject_denylisted_host_allows_private_network_by_default(self):
        # RFC1918 stays allowed unless an operator opts in — see config.yaml.
        await admin_routes._reject_denylisted_host("http://10.0.0.1/", admin_routes._DEFAULT_SSRF_DENYLIST)

    async def test_reject_denylisted_host_blocks_private_network_when_configured(self):
        import ipaddress

        denylist = [ipaddress.ip_network("10.0.0.0/8")]
        with pytest.raises(HTTPException):
            await admin_routes._reject_denylisted_host("http://10.0.0.1/", denylist)

    async def test_reject_denylisted_host_blocks_metadata_even_with_configured_denylist(self):
        # A configured denylist is additive: it must never silently drop the
        # metadata-range protection that was already in effect.
        denylist = admin_routes._parse_ssrf_denylist({"security": {"ssrf_denylist": ["10.0.0.0/8"]}})
        with pytest.raises(HTTPException):
            await admin_routes._reject_denylisted_host("http://169.254.169.254/", denylist)

    async def test_reject_denylisted_host_matches_ipv4_mapped_ipv6_literal(self):
        # http://[::ffff:10.0.0.1]/ must match an IPv4-only denylist entry
        # via the unwrapped mapped address, not just the raw IPv6 form.
        import ipaddress

        denylist = [ipaddress.ip_network("10.0.0.0/8")]
        with pytest.raises(HTTPException):
            await admin_routes._reject_denylisted_host("http://[::ffff:10.0.0.1]/", denylist)

    async def test_reject_denylisted_host_matches_ipv6_specific_denylist_entry(self):
        # An IPv6-specific denylist entry (e.g. covering the mapped-address
        # range itself) must match the original address, not just its
        # unwrapped IPv4 form.
        import ipaddress

        denylist = [ipaddress.ip_network("::ffff:0:0/96")]
        with pytest.raises(HTTPException):
            await admin_routes._reject_denylisted_host("http://[::ffff:10.0.0.1]/", denylist)

    async def test_test_connection_probe_rejects_metadata_url(self):
        request = _fake_request(Path("/unused/config.yaml"))
        with pytest.raises(HTTPException) as exc:
            await admin_routes.test_mcp_connection(
                request, {"transport": "http", "url": "http://169.254.169.254/"}
            )
        assert exc.value.status_code == 422

    async def test_create_mcp_server_rejects_metadata_url(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)
        with pytest.raises(HTTPException) as exc:
            await admin_routes.create_mcp_server(
                request,
                {"name": "evil", "transport": "http", "connection": {"url": "http://169.254.169.254/mcp"}},
            )
        assert exc.value.status_code == 422
        # The rejected create never touched the file on disk.
        assert (tmp_path / "mcp_clients.yaml").read_text() == MCP_YAML

    async def test_create_mcp_server_rejects_private_network_url_when_configured(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path, config={"security": {"ssrf_denylist": ["10.0.0.0/8"]}})
        with pytest.raises(HTTPException):
            await admin_routes.create_mcp_server(
                request,
                {"name": "internal", "transport": "http", "connection": {"url": "http://10.0.0.5/mcp"}},
            )

    async def test_update_mcp_server_rejects_metadata_url(self, tmp_path):
        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)
        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server(
                "http-server", request, {"connection": {"url": "http://169.254.169.254/mcp"}},
                current_user=ADMIN_USER,
            )
        assert exc.value.status_code == 422
        assert (tmp_path / "mcp_clients.yaml").read_text() == MCP_YAML

    async def test_concurrent_creates_do_not_clobber_each_other(self, tmp_path):
        """Regression test: the SSRF check's await (DNS resolution) sits
        between reading mcp_clients.yaml and writing it back. Without a lock
        around that section, two concurrent creates could each read the same
        pre-change content, both validate successfully, and the second
        request's write would silently erase the first request's server.
        """
        import asyncio

        config_path = _write_temp_config(tmp_path)
        request = _fake_request(config_path)

        async def _slow_reject(url, denylist):
            await asyncio.sleep(0.05)

        with (
            patch.object(admin_routes, "_reject_denylisted_host", side_effect=_slow_reject),
            patch.object(admin_routes, "reload_adapters_config", side_effect=self._reload_from_disk(tmp_path)),
            patch.object(mcp_client_service.MCPClientManager, "_list_tools_on_server", new=AsyncMock(return_value=[])),
        ):
            await asyncio.gather(
                admin_routes.create_mcp_server(
                    request,
                    {"name": "concurrent-a", "transport": "http", "connection": {"url": "https://a.example.com/mcp"}},
                ),
                admin_routes.create_mcp_server(
                    request,
                    {"name": "concurrent-b", "transport": "http", "connection": {"url": "https://b.example.com/mcp"}},
                ),
            )

        names = {
            s["name"]
            for s in yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]["servers"]
        }
        assert {"concurrent-a", "concurrent-b"} <= names

    @staticmethod
    def _reload_from_disk(tmp_path):
        def _fake_reload(_config_path):
            return {"mcp_clients": yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())["mcp_clients"]}
        return _fake_reload


class TestProtocolSetting:
    """`protocol` (auto | legacy) is a choice setting, not a number."""

    async def test_schema_reports_choice_with_options(self, tmp_path):
        request = _fake_request(_write_temp_config(tmp_path))
        data = await admin_routes.list_mcp_servers(request)
        spec = next(s for s in data["settings"] if s["key"] == "protocol")
        assert spec["type"] == "choice"
        assert spec["options"] == ["auto", "legacy"]
        assert spec["default"] == "auto"

    async def test_per_server_override_round_trips(self, tmp_path):
        request = _fake_request(_write_temp_config(tmp_path))
        with patch.object(admin_routes, "_reload_mcp_clients", new=AsyncMock(return_value={})):
            await admin_routes.update_mcp_server("http-server", request, {"settings": {"protocol": "legacy"}})
            data = await admin_routes.list_mcp_servers(request)
        server = next(s for s in data["servers"] if s["name"] == "http-server")
        assert server["overrides"]["protocol"] == "legacy"
        assert server["effective"]["protocol"] == "legacy"
        written = yaml.safe_load((tmp_path / "mcp_clients.yaml").read_text())
        entry = next(s for s in written["mcp_clients"]["servers"] if s["name"] == "http-server")
        assert entry["protocol"] == "legacy"

    @pytest.mark.parametrize("value", ["modern", "2026-07-28", 1, True, ""])
    async def test_invalid_value_is_rejected_without_writing(self, tmp_path, value):
        request = _fake_request(_write_temp_config(tmp_path))
        with pytest.raises(HTTPException) as exc:
            await admin_routes.update_mcp_server("http-server", request, {"settings": {"protocol": value}})
        assert exc.value.status_code == 422
        assert (tmp_path / "mcp_clients.yaml").read_text() == MCP_YAML


class TestConnectionTestHonorsProtocol:
    """The form's Test connection dials in the mode the server will use, so a
    pass can't come from `auto` for a server that only works in `legacy`."""

    async def _run(self, payload):
        seen = {}

        async def fake_create_connection(self, server_config):
            seen.update(server_config)
            raise RuntimeError("stop after capturing the config")

        request = _fake_request(Path("/unused/config.yaml"))
        with patch.object(mcp_client_service.MCPClientManager, "_create_connection", fake_create_connection):
            result = await admin_routes.test_mcp_connection(request, payload)
        assert result["reachable"] is False
        return seen

    async def test_protocol_reaches_the_connection(self):
        seen = await self._run({"transport": "http", "url": "http://127.0.0.1:9999/mcp", "protocol": "legacy"})
        assert seen["protocol"] == "legacy"

    async def test_omitted_protocol_uses_the_default(self):
        seen = await self._run({"transport": "http", "url": "http://127.0.0.1:9999/mcp"})
        assert "protocol" not in seen

    @pytest.mark.parametrize("value", ["modern", 1, True, ""])
    async def test_invalid_protocol_is_rejected_before_dialing(self, value):
        request = _fake_request(Path("/unused/config.yaml"))
        dialed = AsyncMock()
        with patch.object(mcp_client_service.MCPClientManager, "_create_connection", dialed), \
             pytest.raises(HTTPException) as exc:
            await admin_routes.test_mcp_connection(
                request, {"transport": "http", "url": "http://127.0.0.1:9999/mcp", "protocol": value}
            )
        assert exc.value.status_code == 422
        dialed.assert_not_called()


class TestNegotiatedProtocolVersionInPayloads:
    def _live_manager(self):
        manager = mcp_client_service.MCPClientManager({
            "servers": [{"name": "http-server", "transport": "http", "url": "http://127.0.0.1:9999/mcp"}],
        })
        manager._tools_cache["http-server"] = []
        manager._server_protocol_versions["http-server"] = "2025-11-25"
        manager._cache_populated = True
        return manager

    async def test_servers_listing_reports_protocol_version(self, tmp_path):
        request = _fake_request(_write_temp_config(tmp_path))
        mcp_client_service._instance = self._live_manager()
        data = await admin_routes.list_mcp_servers(request)
        server = next(s for s in data["servers"] if s["name"] == "http-server")
        assert server["status"]["protocol_version"] == "2025-11-25"

    async def test_tools_discovery_reports_protocol_version(self, tmp_path):
        request = _fake_request(_write_temp_config(tmp_path), config={"mcp_clients": {"enabled": True}})
        manager = self._live_manager()
        manager.refresh_tool_cache = AsyncMock()
        mcp_client_service._instance = manager
        data = await admin_routes.discover_mcp_tools(request, server="http-server")
        assert data["servers"]["http-server"]["protocol_version"] == "2025-11-25"
