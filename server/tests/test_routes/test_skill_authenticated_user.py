"""
GHSA-2gwv-mqj8-v8gj: a skill must not waive the requires_authenticated_user policy
of the adapter it routes to.

An API key bound to an adapter A that admits callers without a user token could
name (or have auto-detected) a skill backed by an adapter B that requires an
authenticated user, and get B's inference without a valid Bearer token: get_api_key
only enforced identity for A, and build_context only rechecked requires_api_key
after switching to B.

These go through the real chat/autocomplete routes, the real get_api_key, and
PipelineChatService with the real RequestContextBuilder.build_context, under both
policy shapes from the report: global strict mode that B inherits (A opts out), and
global off with B opting in.
"""

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from adapters.capabilities import AuthenticatedUserRequiredError
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from routes.a2a_routes import _tasks, create_a2a_router
from routes.routes_configurator import RouteConfigurator
from services.chat_handlers.request_context_builder import RequestContextBuilder
from tests.test_routes.test_requires_api_key import _pipeline_service

KEY_A = "orbit_public_adapter_key"
KEY_B = "orbit_protected_adapter_key"
ADAPTER_A = "public-adapter"
ADAPTER_B = "protected-adapter"
SKILL = "HR"
OPEN_SKILL = "Open"
OPEN_ADAPTER = "open-adapter"
UNLISTED_SKILL = "Payroll"  # routes to the protected adapter, but A does not list it
GOOD_TOKEN = "good-token"
REVOKED_TOKEN = "revoked-token"
REFUSED = "requires an authenticated user"

# Global strict mode inherited by B (A opts out), and global off with B opting in.
POLICIES = {
    "global-strict": ({"require_authenticated_user": True}, {"requires_authenticated_user": False}, {}),
    "adapter-strict": ({"require_authenticated_user": False}, {}, {"requires_authenticated_user": True}),
}


class FakeApiKeyService:
    async def get_adapter_for_api_key(self, api_key, adapter_manager=None, **_):
        if api_key == KEY_A:
            return ADAPTER_A, None
        if api_key == KEY_B:
            return ADAPTER_B, None
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


class FakeAuthService:
    """A good token resolves to a user; a revoked (blacklisted) one is invalid."""

    async def validate_token(self, token):
        if token == GOOD_TOKEN:
            return True, {"id": "u1", "username": "alice", "email": "alice@example.com"}
        return False, None


class FakeAdapterManager:
    def __init__(self, configs):
        self.configs = configs

    def get_adapter_config(self, name):
        return self.configs.get(name)

    def get_skill_adapter(self, skill):
        return {SKILL: ADAPTER_B, OPEN_SKILL: OPEN_ADAPTER, UNLISTED_SKILL: ADAPTER_B}.get(skill)


def _configs(a_caps, b_caps):
    skills = [SKILL, OPEN_SKILL]
    return {
        ADAPTER_A: {"type": "passthrough",
                    "capabilities": {**a_caps, "available_skills": skills, "auto_routable_skills": skills}},
        ADAPTER_B: {"type": "passthrough", "capabilities": dict(b_caps)},
        OPEN_ADAPTER: {"type": "passthrough", "capabilities": {"requires_authenticated_user": False}},
    }


def _app(policy, detected_skill=None):
    auth_cfg, a_caps, b_caps = POLICIES[policy]
    config = {"api_keys": {"header_name": "X-API-Key"}, "auth": dict(auth_cfg),
              "general": {}, "chat_history": {"enabled": False}}
    adapter_manager = FakeAdapterManager(_configs(a_caps, b_caps))
    app = FastAPI()
    app.state.config = config
    app.state.api_key_service = FakeApiKeyService()
    app.state.auth_service = FakeAuthService()
    app.state.adapter_manager = adapter_manager
    configurator = RouteConfigurator(config, logging.getLogger(__name__))
    configurator._create_dependencies()
    configurator._configure_chat_endpoint(app)
    configurator._configure_autocomplete_endpoint(app)
    configurator._configure_error_handlers(app)

    svc = _pipeline_service(config, adapter_manager, detected_skill)
    autocomplete = MagicMock()
    autocomplete.get_suggestions = AsyncMock(return_value=[])
    app.dependency_overrides[configurator.check_not_paused] = lambda: None
    app.dependency_overrides[configurator.get_chat_service] = lambda: svc
    app.dependency_overrides[configurator.validate_session_id] = lambda: "sess1"
    app.dependency_overrides[configurator.get_user_id] = lambda: None
    app.dependency_overrides[configurator.get_autocomplete_service] = lambda: autocomplete
    return TestClient(app), svc, autocomplete


def _headers(key=KEY_A, token=None):
    headers = {"X-API-Key": key}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _chat(client, path, headers, **body):
    return client.post(path, headers=headers,
                       json={"messages": [{"role": "user", "content": "list employees"}], **body})


def _served_adapter(svc):
    svc.pipeline.process.assert_awaited_once()
    return svc.pipeline.process.await_args.args[0].adapter_name


ROUTES = ["/v1/chat", "/v1/chat/completions"]


# --- The bypass: explicit skill, every route and mode ------------------------

@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("token", [None, REVOKED_TOKEN])
def test_explicit_skill_to_protected_adapter_refused_without_valid_user(policy, path, stream, token):
    client, svc, _ = _app(policy)
    response = _chat(client, path, _headers(token=token), skill=SKILL, stream=stream)
    assert response.status_code == 401
    assert REFUSED in response.json()["detail"]
    assert response.headers["WWW-Authenticate"] == 'Bearer realm="orbit"'
    svc.pipeline.process.assert_not_awaited()


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("path", ROUTES)
def test_explicit_skill_to_protected_adapter_served_with_valid_user(policy, path):
    client, svc, _ = _app(policy)
    response = _chat(client, path, _headers(token=GOOD_TOKEN), skill=SKILL)
    assert response.status_code == 200
    assert _served_adapter(svc) == ADAPTER_B


# --- Controls ---------------------------------------------------------------------

@pytest.mark.parametrize("policy", POLICIES)
def test_public_adapter_itself_still_served_without_user(policy):
    client, svc, _ = _app(policy)
    assert _chat(client, "/v1/chat", _headers()).status_code == 200
    assert _served_adapter(svc) == ADAPTER_A


@pytest.mark.parametrize("policy", POLICIES)
def test_protected_adapter_key_without_user_refused(policy):
    client, svc, _ = _app(policy)
    assert _chat(client, "/v1/chat", _headers(key=KEY_B)).status_code == 401
    svc.pipeline.process.assert_not_awaited()


@pytest.mark.parametrize("policy", POLICIES)
def test_skill_to_adapter_not_requiring_user_still_served_without_user(policy):
    client, svc, _ = _app(policy)
    assert _chat(client, "/v1/chat", _headers(), skill=OPEN_SKILL).status_code == 200
    assert _served_adapter(svc) == OPEN_ADAPTER


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("stream", [False, True])
def test_unlisted_skill_keeps_the_unavailable_skill_error(policy, path, stream):
    """A skill the caller's adapter does not list is refused as unavailable, as
    before: a 401 would ask for a login that cannot make the request succeed."""
    client, svc, _ = _app(policy)
    response = _chat(client, path, _headers(), skill=UNLISTED_SKILL, stream=stream)
    assert response.status_code != 401
    assert f"Skill '{UNLISTED_SKILL}' is not available" in response.text
    assert REFUSED not in response.text
    svc.pipeline.process.assert_not_awaited()


# --- Auto-detected skills -------------------------------------------------------------

@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("path", ROUTES)
def test_auto_detected_skill_to_protected_adapter_refused_without_user(policy, path):
    client, svc, _ = _app(policy, detected_skill=SKILL)
    response = _chat(client, path, _headers())
    assert response.status_code == 401
    svc.pipeline.process.assert_not_awaited()


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("path", ROUTES)
def test_streamed_auto_detected_skill_ends_with_the_error(policy, path):
    # The skill is only known once the stream has begun, so the refusal arrives as
    # an error event; B must not run.
    client, svc, _ = _app(policy, detected_skill=SKILL)
    response = _chat(client, path, _headers(), stream=True)
    assert REFUSED in response.text
    assert "skill reply" not in response.text
    svc.pipeline.process.assert_not_awaited()


@pytest.mark.parametrize("policy", POLICIES)
def test_auto_detected_skill_served_with_valid_user(policy):
    client, svc, _ = _app(policy, detected_skill=SKILL)
    assert _chat(client, "/v1/chat", _headers(token=GOOD_TOKEN)).status_code == 200
    assert _served_adapter(svc) == ADAPTER_B


@pytest.mark.parametrize("policy", POLICIES)
def test_cached_reply_for_authenticated_user_not_served_without_one(policy):
    """The query cache is read before skill routing: a reply B produced for a
    logged-in caller must not reach a caller without a user token."""
    client, svc, _ = _app(policy, detected_skill=SKILL)
    assert _chat(client, "/v1/chat", _headers(token=GOOD_TOKEN)).status_code == 200
    assert svc._memory_cache

    response = _chat(client, "/v1/chat", _headers())
    assert response.status_code == 401
    assert "skill reply" not in response.text


# --- Autocomplete ----------------------------------------------------------------------

@pytest.mark.parametrize("policy", POLICIES)
def test_autocomplete_for_protected_skill_requires_user(policy):
    client, _svc, autocomplete = _app(policy)
    params = {"q": "lis", "skill": SKILL}
    for token in (None, REVOKED_TOKEN):
        response = client.get("/v1/autocomplete", params=params, headers=_headers(token=token))
        assert response.status_code == 401
    autocomplete.get_suggestions.assert_not_awaited()

    ok = client.get("/v1/autocomplete", params=params, headers=_headers(token=GOOD_TOKEN))
    assert ok.status_code == 200
    assert autocomplete.get_suggestions.await_args.kwargs["adapter_name"] == ADAPTER_B


# --- build_context fails closed for callers that pass no identity (e.g. MQ) ---------

@pytest.mark.parametrize("policy", POLICIES)
def test_build_context_refuses_protected_skill_unless_user_authenticated(policy):
    auth_cfg, a_caps, b_caps = POLICIES[policy]
    builder = RequestContextBuilder({"auth": dict(auth_cfg)}, FakeAdapterManager(_configs(a_caps, b_caps)))
    builder.get_inference_provider = MagicMock(return_value=None)
    kwargs = {"message": "hi", "adapter_name": ADAPTER_A, "context_messages": [], "api_key": KEY_A, "skill": SKILL}
    with pytest.raises(AuthenticatedUserRequiredError):
        builder.build_context(**kwargs)
    with pytest.raises(AuthenticatedUserRequiredError):
        builder.build_context(**kwargs, skill_auto_detected=True)
    assert builder.build_context(**kwargs, authenticated_user=True).adapter_name == ADAPTER_B


# --- A2A passes the caller's identity on for auto-detected skills --------------------

@pytest.mark.parametrize("token, expected", [(None, False), (REVOKED_TOKEN, False), (GOOD_TOKEN, True)])
@pytest.mark.parametrize("method", ["tasks/send", "tasks/sendSubscribe"])
def test_a2a_passes_authenticated_user_to_chat_service(token, expected, method):
    _tasks.clear()
    adapter_manager = FakeAdapterManager(_configs({}, {}))
    chat_svc = MagicMock()
    chat_svc.authorize_session_access = AsyncMock(return_value=None)
    chat_svc.process_chat = AsyncMock(return_value={"response": "ok"})

    async def _events(**_):
        return
        yield

    chat_svc.process_chat_stream_events = MagicMock(side_effect=_events)
    app = FastAPI()
    app.state.config = {"auth": {}}
    app.state.chat_service = chat_svc
    app.state.api_key_service = FakeApiKeyService()
    app.state.auth_service = FakeAuthService()
    app.state.adapter_manager = adapter_manager
    app.include_router(create_a2a_router())

    headers = {"Authorization": f"Bearer {KEY_A}"}
    if token:
        headers["X-ORBIT-User-Authorization"] = f"Bearer {token}"
    msg = {"role": "user", "parts": [{"type": "text", "text": "list employees"}]}
    response = TestClient(app).post(
        "/a2a", headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {"message": msg}},
    )
    assert response.status_code == 200
    called = chat_svc.process_chat if method == "tasks/send" else chat_svc.process_chat_stream_events
    assert called.call_args.kwargs["authenticated_user"] is expected
    _tasks.clear()
