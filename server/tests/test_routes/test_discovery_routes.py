"""
Tests for GET /admin/adapters/{adapter_name}/models, especially the ?skill=
param: a skill with no LLM/media-provider of its own (e.g. Fetch) must report
the CALLING adapter's own model list, not a sanitized single-default-model
name for the skill's own (LLM-less) adapter — matching how build_context()
resolves the model override for such skills at request time.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.admin import admin_router
from routes.discovery_routes import discovery_router


class FakeAdapterManager:
    def __init__(self, configs, skill_map):
        self._configs = configs
        self._skill_map = skill_map

    def get_adapter_config(self, name):
        return self._configs.get(name)

    def get_skill_adapter(self, skill):
        return self._skill_map.get(skill)

    def get_all_skills(self):
        return [
            {
                'name': skill_name,
                'description': f'{skill_name} description',
                'adapter_name': adapter_name,
                'enabled': True,
            }
            for skill_name, adapter_name in self._skill_map.items()
        ]


def _make_app(adapter_manager, config=None):
    app = FastAPI()
    app.include_router(discovery_router)
    app.state.adapter_manager = adapter_manager
    app.state.config = config or {}
    return TestClient(app)


def test_adapter_skill_discovery_does_not_collide_with_admin_tool_skills():
    """The full app mounts admin first, where /admin/skills is Tool Skill CRUD."""
    manager = FakeAdapterManager({}, {'Image': 'image-generator'})
    app = FastAPI()
    app.include_router(admin_router)
    app.include_router(discovery_router)
    app.state.adapter_manager = manager

    response = TestClient(app).get('/admin/adapter-skills')

    assert response.status_code == 200
    assert response.json() == {
        'skills': [{
            'name': 'Image',
            'description': 'Image description',
            'adapter_name': 'image-generator',
            'enabled': True,
        }]
    }


CALLER_CFG = {
    'type': 'multimodal',
    'inference_provider': 'ollama_cloud',
    'model': 'gpt-oss:120b',
    'capabilities': {'available_skills': ['Fetch', 'Image']},
    'allowed_models': [
        {'name': 'gpt-oss:120b', 'provider': 'ollama_cloud', 'model': 'gpt-oss:120b-cloud'},
        {'name': 'claude', 'provider': 'anthropic', 'model': 'claude-sonnet-4-5'},
    ],
}

FETCH_CFG = {
    'type': 'fetch',
    # No inference_provider/model — Fetch has no LLM of its own.
    'capabilities': {'available_skills': []},
}

IMAGE_CFG = {
    'type': 'image_generation',
    'image_provider': 'gemini',
    'allowed_image_models': [
        {'name': 'imagen', 'provider': 'gemini', 'model': 'imagen-4'},
    ],
    'capabilities': {'available_skills': []},
}


class TestSkillParamNoOwnLLM:
    def test_fetch_skill_reports_callers_allowed_models(self):
        """Fetch has no model of its own — must fall back to the caller's
        allowed_models, not a sanitized single-default-model name."""
        manager = FakeAdapterManager(
            {'simple-chat-with-files': CALLER_CFG, 'fetch': FETCH_CFG},
            {'Fetch': 'fetch'},
        )
        client = _make_app(manager)

        resp = client.get(
            "/admin/adapters/simple-chat-with-files/models",
            params={"skill": "Fetch"},
            headers={"X-API-Key": "irrelevant"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["has_restrictions"] is True
        names = [m["name"] for m in body["models"]]
        assert names == ["gpt-oss:120b", "claude"]
        # The critical regression check: no sanitized/mangled name variant present.
        assert "gpt-oss-120b" not in names


class TestSkillParamOwnLLMOrMedia:
    def test_image_skill_reports_its_own_allowed_image_models(self):
        """A skill with its own media provider (image_generation) reports ITS
        own list, not the caller's."""
        manager = FakeAdapterManager(
            {'simple-chat-with-files': CALLER_CFG, 'image-generator': IMAGE_CFG},
            {'Image': 'image-generator'},
        )
        client = _make_app(manager)

        resp = client.get(
            "/admin/adapters/simple-chat-with-files/models",
            params={"skill": "Image"},
            headers={"X-API-Key": "irrelevant"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["adapter_name"] == "image-generator"
        assert [m["name"] for m in body["models"]] == ["imagen"]

    def test_unknown_skill_returns_404(self):
        manager = FakeAdapterManager({'simple-chat-with-files': CALLER_CFG}, {})
        client = _make_app(manager)

        resp = client.get(
            "/admin/adapters/simple-chat-with-files/models",
            params={"skill": "NotARealSkill"},
            headers={"X-API-Key": "irrelevant"},
        )

        assert resp.status_code == 404


# --- DELETE /admin/conversations/{id}: revoked keys must not delete files ---

def _delete_conversation(validate_api_key):
    files = SimpleNamespace(
        get_generated_file_ids_for_session=AsyncMock(return_value=["gen-1"]),
        delete_file=AsyncMock(return_value=True),
    )
    history = SimpleNamespace(
        ensure_available=lambda: None,
        clear_conversation_history=AsyncMock(return_value={"success": True, "deleted_count": 2}),
    )
    app = FastAPI()
    app.include_router(discovery_router)
    app.state.file_processing_service = files
    app.state.chat_history_service = history
    app.state.api_key_service = SimpleNamespace(validate_api_key=validate_api_key)
    app.state.config = {}
    response = TestClient(app).delete(
        "/admin/conversations/sess-1",
        params={"file_ids": "file-1"},
        headers={"X-API-Key": "some-key"},
    )
    return response, files, history


@pytest.mark.parametrize("validate_api_key", [
    AsyncMock(return_value=(False, None, None)),
    AsyncMock(side_effect=RuntimeError("boom")),
], ids=["invalid-key", "validation-error"])
def test_delete_conversation_rejects_invalid_key_before_deleting(validate_api_key):
    response, files, history = _delete_conversation(validate_api_key)

    assert response.status_code == 401
    files.get_generated_file_ids_for_session.assert_not_awaited()
    files.delete_file.assert_not_awaited()
    history.clear_conversation_history.assert_not_awaited()


def test_delete_conversation_allowed_for_valid_key():
    response, files, history = _delete_conversation(AsyncMock(return_value=(True, "files", None)))

    assert response.status_code == 200
    assert response.json()["deleted_files"] == 2
    assert response.json()["deleted_messages"] == 2
    assert [c.args for c in files.delete_file.await_args_list] == [("file-1", "some-key"), ("gen-1", "some-key")]
    history.clear_conversation_history.assert_awaited_once()


# --- Conversation deletes: caller identity and login requirement ---

USER = {"id": "u1", "email": "alice@example.com"}
DELETE_PATHS = ["/admin/conversations/sess-1?file_ids=file-1", "/admin/chat-history/sess-1"]


def _identity_client(global_strict=False, adapter_override=None):
    async def validate_token(token):
        return (True, USER) if token == "good-token" else (False, None)

    capabilities = {} if adapter_override is None else {"requires_authenticated_user": adapter_override}
    files = SimpleNamespace(
        get_generated_file_ids_for_session=AsyncMock(return_value=[]),
        delete_file=AsyncMock(return_value=True),
    )
    history = SimpleNamespace(
        ensure_available=lambda: None,
        clear_conversation_history=AsyncMock(
            return_value={"success": True, "deleted_count": 2, "timestamp": "2026-01-01T00:00:00"}
        ),
    )
    app = FastAPI()
    app.include_router(discovery_router)
    app.state.config = {
        "auth": {"require_authenticated_user": global_strict},
        "adapters": [{"name": "chat", "adapter": "conversational"}],
    }
    app.state.auth_service = SimpleNamespace(validate_token=validate_token)
    app.state.adapter_manager = FakeAdapterManager({"chat": {"capabilities": capabilities}}, {})
    app.state.api_key_service = SimpleNamespace(validate_api_key=AsyncMock(return_value=(True, "chat", None)))
    app.state.file_processing_service = files
    app.state.chat_history_service = history
    return TestClient(app), files, history


@pytest.mark.parametrize("path", DELETE_PATHS)
@pytest.mark.parametrize("global_strict,adapter_override,token,expected", [
    (True, None, None, 401),
    (True, None, "bad-token", 401),
    (True, None, "good-token", 200),
    (True, False, None, 200),   # public adapter opts out of global strict mode
    (False, True, None, 401),   # sensitive adapter opts in
    (False, None, None, 200),
])
def test_conversation_deletes_apply_login_requirement(path, global_strict, adapter_override, token, expected):
    client, files, history = _identity_client(global_strict, adapter_override)
    headers = {"X-API-Key": "some-key"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    response = client.delete(path, headers=headers)

    assert response.status_code == expected
    if expected == 401:
        files.delete_file.assert_not_awaited()
        history.clear_conversation_history.assert_not_awaited()


@pytest.mark.parametrize("path", DELETE_PATHS)
def test_conversation_deletes_pass_caller_identity(path):
    client, files, history = _identity_client()

    response = client.delete(path, headers={"X-API-Key": "some-key", "Authorization": "Bearer good-token"})

    assert response.status_code == 200
    calls = history.clear_conversation_history.await_args_list + files.delete_file.await_args_list
    assert calls
    for call in calls:
        assert call.kwargs["current_user_id"] == USER["id"]
        assert call.kwargs["current_user_email"] == USER["email"]


@pytest.mark.parametrize("outcome", [
    {"return_value": {"success": False, "error": "secret db detail", "deleted_count": 0}},
    {"return_value": {"success": False, "error": "", "deleted_count": 0}},  # e.g. str(TimeoutError())
    {"side_effect": RuntimeError("secret db detail")},
    {"side_effect": TimeoutError()},
], ids=["failure-result", "failure-without-message", "exception", "exception-without-message"])
def test_delete_conversation_reports_failed_history_cleanup(outcome):
    client, files, history = _identity_client()
    history.clear_conversation_history = AsyncMock(**outcome)

    response = client.delete(DELETE_PATHS[0], headers={"X-API-Key": "some-key"})

    assert response.status_code == 500
    assert response.json()["detail"] == "Failed to clear conversation history (1 file(s) deleted)"
    files.delete_file.assert_awaited_once()


def _discover(cfg):
    client = _make_app(FakeAdapterManager({"chat": cfg}, {}))
    return client.get("/admin/adapters/chat/models", headers={"X-API-Key": "k"}).json()


def _models(cfg):
    return _discover(cfg)["models"]


def test_models_advertise_allowed_efforts():
    auto, listed, plain = _models({
        "effort": "low",
        "allowed_models": [
            {"name": "a", "provider": "p", "model": "m", "allowed_efforts": ["low", "high"]},
            {"name": "b", "provider": "p", "model": "m2", "effort": "low"},
        ],
        "capabilities": {"auto_model_selection": {"enabled": True}},
    })
    assert listed["allowed_efforts"] == ["low", "high"]
    assert listed["effort"] == "low"
    assert "allowed_efforts" not in auto
    assert plain == {"name": "b", "provider": "p", "model": "m2"}


def test_default_model_advertises_allowed_efforts():
    [model] = _models({
        "inference_provider": "p", "model": "m", "effort": "low", "allowed_efforts": ["low", "high"],
    })
    assert (model["allowed_efforts"], model["effort"]) == (["low", "high"], "low")


def test_restricted_adapter_advertises_default_model_efforts_at_top_level():
    body = _discover({
        "effort": "low", "allowed_efforts": ["low", "high"],
        "allowed_models": [{"name": "a", "provider": "p", "model": "m"}],
    })
    assert (body["allowed_efforts"], body["effort"]) == (["low", "high"], "low")
    assert "allowed_efforts" not in body["models"][0]
