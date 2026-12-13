"""
capabilities.requires_api_key (docs/roadmap/complete/session-ownership-keyless-lanes.md §3):
an adapter with the flag is never served through the keyless
api_keys.allow_default lane; the flag has no effect with api_keys.enabled: false.

The HTTP check is in the get_api_key dependency built by RouteConfigurator, which
guards /v1/chat, /v1/chat/completions, /v1/chat/stop, /v1/autocomplete,
/api/threads and /api/feedback; this exercises that real dependency. The voice
WebSocket is covered in test_voice_routes_auth.py.
"""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from adapters.capabilities import AdapterCapabilities, adapter_requires_api_key
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from routes.routes_configurator import RouteConfigurator

VALID_KEY = "orbit_valid_key"
KEYED_ADAPTER = "keyed-adapter"
DEFAULT_ADAPTER = "default-adapter"


class FakeApiKeyService:
    """Like ApiKeyService: an empty key resolves to the first enabled adapter under
    allow_default (also when keys are disabled); otherwise 401."""

    def __init__(self, config):
        self.config = config

    async def get_adapter_for_api_key(self, api_key, adapter_manager=None, **_):
        if api_key == VALID_KEY:
            return DEFAULT_ADAPTER, None
        if not api_key and self.config.get("api_keys", {}).get("allow_default", False):
            return DEFAULT_ADAPTER, None
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


def _client(api_keys, requires_api_key=True, with_service=True):
    config = {"api_keys": {"header_name": "X-API-Key", **api_keys}, "auth": {}}
    configs = {DEFAULT_ADAPTER: {"type": "passthrough", "capabilities": {"requires_api_key": requires_api_key}}}

    app = FastAPI()
    app.state.config = config
    app.state.api_key_service = FakeApiKeyService(config) if with_service else None
    app.state.adapter_manager = type("AM", (), {"get_adapter_config": lambda self, name: configs.get(name)})()
    get_api_key = RouteConfigurator({}, logging.getLogger(__name__))._create_api_key_validator()

    @app.post("/v1/chat")
    async def probe(request: Request):
        adapter_name, _ = await get_api_key(request)
        return {"adapter": adapter_name}

    return TestClient(app)


def test_keyless_request_refused_under_allow_default():
    response = _client({"allow_default": True}).post("/v1/chat")
    assert response.status_code == 401
    assert response.json()["detail"] == "API key required for this adapter"


def test_keyed_request_accepted_under_allow_default():
    response = _client({"allow_default": True}).post("/v1/chat", headers={"X-API-Key": VALID_KEY})
    assert response.status_code == 200


def test_keyless_request_still_served_without_the_flag():
    response = _client({"allow_default": True}, requires_api_key=False).post("/v1/chat")
    assert response.status_code == 200


@pytest.mark.parametrize("with_service", [True, False])
def test_flag_has_no_effect_with_keys_disabled(with_service):
    # allow_default is what lets an initialized ApiKeyService serve a keyless
    # request when keys are disabled; without the service the request is served
    # with the "default" lane directly.
    client = _client({"enabled": False, "allow_default": True}, with_service=with_service)
    assert client.post("/v1/chat").status_code == 200


# --- parsing -----------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [(True, True), ("true", True), (False, False), (None, False)])
def test_from_config_parses_requires_api_key(value, expected):
    caps = {} if value is None else {"requires_api_key": value}
    config = {"type": "passthrough", "capabilities": caps}
    assert AdapterCapabilities.from_config(config).requires_api_key is expected
    assert adapter_requires_api_key(config) is expected


def test_requires_api_key_is_independent_of_requires_api_key_validation():
    only_new = AdapterCapabilities.from_config({"capabilities": {"requires_api_key": True}})
    only_old = AdapterCapabilities.from_config({"capabilities": {"requires_api_key_validation": True}})
    assert (only_new.requires_api_key, only_new.requires_api_key_validation) == (True, False)
    assert (only_old.requires_api_key, only_old.requires_api_key_validation) == (False, True)
    # The retriever kwarg still follows requires_api_key_validation only.
    context = SimpleNamespace(file_ids=None, api_key="k", session_id=None)
    assert "api_key" not in only_new.build_retriever_kwargs(context)
    assert only_old.build_retriever_kwargs(context)["api_key"] == "k"


# --- Skill routing: the adapter a skill routes to is checked too -----------------
#
# Under allow_default a keyless request resolves to the (unprotected) default
# adapter and passes get_api_key; a skill can then route it to an adapter that
# sets requires_api_key. These go through the real chat/autocomplete routes, the
# real get_api_key, and PipelineChatService.process_chat with the real
# RequestContextBuilder.build_context.

SKILL = "protected-skill"
SKILL_ADAPTER = "protected-skill-adapter"


def _skill_configs():
    return {
        DEFAULT_ADAPTER: {
            "type": "passthrough",
            "capabilities": {"available_skills": [SKILL], "auto_routable_skills": [SKILL]},
        },
        SKILL_ADAPTER: {"type": "passthrough", "capabilities": {"requires_api_key": True}},
    }


class FakeAdapterManager:
    def __init__(self, configs):
        self.configs = configs

    def get_adapter_config(self, name):
        return self.configs.get(name)

    def get_skill_adapter(self, skill):
        return SKILL_ADAPTER if skill == SKILL else None


def _pipeline_service(config, adapter_manager, detected_skill=None):
    from services.chat_handlers.request_context_builder import RequestContextBuilder
    from services.pipeline_chat_service import PipelineChatService

    svc = PipelineChatService.__new__(PipelineChatService)
    svc._query_cache_enabled = True
    svc.cache_service = None
    svc._memory_cache = {}
    svc._query_cache_ttl = 60
    svc._query_cache_max_memory = 100
    svc.initialize = AsyncMock()
    svc.authorize_session_access = AsyncMock()
    svc.response_processor = MagicMock()
    svc.response_processor.log_request_details = AsyncMock()
    svc.response_processor.process_response = AsyncMock(return_value=("skill reply", "msg-1"))
    svc.response_processor.build_result = MagicMock(return_value={"response": "skill reply"})
    svc.context_builder = RequestContextBuilder(config, adapter_manager)
    svc.context_builder.resolve_runtime_model_override = MagicMock(return_value=(None, None, None))
    svc.context_builder.get_inference_provider = MagicMock(return_value=None)
    svc.conversation_handler = MagicMock()
    svc.conversation_handler.get_context = AsyncMock(return_value=[])
    svc._maybe_detect_skill = AsyncMock(
        side_effect=lambda skill, *a, **k: (skill, False) if skill else (detected_skill, bool(detected_skill))
    )
    for name in ("_audit_usage_only_request", "_audit_embedding_usage", "_audit_reranking_usage",
                 "_persist_generated_image", "_persist_generated_video", "_persist_generated_document",
                 "_persist_generated_audio"):
        setattr(svc, name, AsyncMock())
    svc._maybe_generate_full_audio = AsyncMock(return_value=(None, None))
    svc._determine_inference_backend = MagicMock(return_value="b")
    svc._determine_inference_model = MagicMock(return_value="m")
    svc.pipeline = MagicMock()
    svc.pipeline.process = AsyncMock(
        side_effect=lambda ctx: (setattr(ctx, "response", "skill reply"), ctx)[1]
    )
    return svc


def _skill_app(detected_skill=None):
    config = {"api_keys": {"header_name": "X-API-Key", "allow_default": True}, "auth": {},
              "general": {}, "chat_history": {"enabled": False}}
    adapter_manager = FakeAdapterManager(_skill_configs())
    app = FastAPI()
    app.state.config = config
    app.state.api_key_service = FakeApiKeyService(config)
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


def _chat(client, path, headers=None, **body):
    return client.post(path, headers=headers or {},
                       json={"messages": [{"role": "user", "content": "draw a cat"}], **body})


@pytest.mark.parametrize("path", ["/v1/chat", "/v1/chat/completions"])
def test_explicit_skill_to_protected_adapter_refused_for_keyless(path):
    client, svc, _ = _skill_app()
    response = _chat(client, path, skill=SKILL)
    assert response.status_code == 401
    assert response.json()["detail"] == "API key required for this adapter"
    svc.pipeline.process.assert_not_awaited()


def test_auto_detected_skill_to_protected_adapter_refused_for_keyless():
    client, svc, _ = _skill_app(detected_skill=SKILL)
    response = _chat(client, "/v1/chat")
    assert response.status_code == 401
    svc.pipeline.process.assert_not_awaited()


def test_streamed_skill_to_protected_adapter_ends_with_the_error():
    client, svc, _ = _skill_app(detected_skill=SKILL)
    response = _chat(client, "/v1/chat", stream=True)
    assert "API key required for this adapter" in response.text
    assert "skill reply" not in response.text
    svc.pipeline.process.assert_not_awaited()


def test_keyed_caller_reaches_the_protected_skill():
    client, svc, _ = _skill_app(detected_skill=SKILL)
    response = _chat(client, "/v1/chat", headers={"X-API-Key": VALID_KEY})
    assert response.status_code == 200
    svc.pipeline.process.assert_awaited_once()
    assert svc.pipeline.process.await_args.args[0].adapter_name == SKILL_ADAPTER


def test_keyless_request_never_served_a_keyed_skill_reply_from_the_cache():
    """The query cache is read before skill routing; a keyed caller's cached skill
    reply must not reach a keyless caller sending the same message."""
    client, svc, _ = _skill_app(detected_skill=SKILL)
    assert _chat(client, "/v1/chat", headers={"X-API-Key": VALID_KEY}).status_code == 200
    assert svc._memory_cache  # the keyed reply was cached

    response = _chat(client, "/v1/chat")
    assert response.status_code == 401
    assert "skill reply" not in response.text


def test_autocomplete_for_protected_skill_refused_for_keyless():
    client, _svc, autocomplete = _skill_app()
    response = client.get("/v1/autocomplete", params={"q": "dra", "skill": SKILL})
    assert response.status_code == 401
    autocomplete.get_suggestions.assert_not_awaited()

    keyed = client.get("/v1/autocomplete", params={"q": "dra", "skill": SKILL}, headers={"X-API-Key": VALID_KEY})
    assert keyed.status_code == 200
