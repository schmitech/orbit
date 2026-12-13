"""
Regression tests for GHSA-3rf4-wv64-52j3: the realtime voice WebSocket must
validate the API key even when the adapter is named in the URL path, must
authorize the client-supplied session_id for that key, must deny rejected
handshakes properly, and /voice/status must not be readable anonymously.

All WebSocket cases go through the real ASGI route (Starlette TestClient), so
the socket's accept state is enforced exactly as in production.
"""

from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from routes import voice_routes
from starlette.testclient import WebSocketDenialResponse

VOICE_ADAPTER = "open-ai-real-time-voice-chat"
TEXT_ADAPTER = "default-text-adapter"
VALID_KEY = "orbit_valid_key"


def _adapter_configs(voice_requires_key=False, voice_caps=None):
    return {
        VOICE_ADAPTER: {
            "type": "openai_realtime",
            "enabled": True,
            "capabilities": {
                "supports_realtime_audio": True,
                "requires_api_key_validation": voice_requires_key,
                **(voice_caps or {}),
            },
        },
        TEXT_ADAPTER: {"type": "passthrough", "enabled": True, "capabilities": {}},
    }


class FakeApiKeyService:
    """Mirrors ApiKeyService: an empty key resolves to the first enabled
    adapter (here a text adapter) only under allow_default; else 401."""

    def __init__(self, config):
        self.config = config

    async def validate_api_key(self, api_key, adapter_manager=None, **_):
        if api_key == VALID_KEY:
            return True, VOICE_ADAPTER, None
        if not api_key and self.config.get("api_keys", {}).get("allow_default", False):
            return True, TEXT_ADAPTER, None
        return False, None, None

    async def get_adapter_for_api_key(self, api_key, adapter_manager=None, **_):
        ok, name, prompt = await self.validate_api_key(api_key)
        if not ok:
            raise HTTPException(status_code=401, detail="Invalid or missing API key")
        return name, prompt


class FakeHandler:
    """Stands in for the upstream realtime handler: accepts, says ready, closes."""

    instances: ClassVar[list] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        FakeHandler.instances.append(self)

    async def run(self):
        ws = self.kwargs["websocket"]
        await ws.accept()
        await ws.send_json({"type": "ready", "adapter": self.kwargs["adapter_name"]})
        await ws.close()

    async def cleanup(self):
        pass


@pytest.fixture(autouse=True)
def fake_handler(monkeypatch):
    from services.chat_handlers import openai_realtime_websocket_handler as mod

    FakeHandler.instances = []
    monkeypatch.setattr(mod, "OpenAIRealtimeWebSocketHandler", FakeHandler)
    return FakeHandler


def _client(api_keys=None, with_service=True, voice_requires_key=False, authorize=None, voice_caps=None,
            configs=None):
    config = {"sound": {"enabled": False}, "api_keys": api_keys or {}}
    configs = configs or _adapter_configs(voice_requires_key, voice_caps)
    adapter_manager = MagicMock()
    adapter_manager.get_adapter_config.side_effect = configs.get
    adapter_manager.get_all_adapter_names.return_value = list(configs)

    app = FastAPI()
    app.include_router(voice_routes.router)
    app.state.config = config
    app.state.paused = False
    app.state.adapter_manager = adapter_manager
    app.state.api_key_service = FakeApiKeyService(config) if with_service else None
    app.state.chat_service = SimpleNamespace(
        context_builder=SimpleNamespace(adapter_manager=adapter_manager),
        authorize_session_access=authorize or AsyncMock(),
    )
    return TestClient(app), app


def _connect_ok(client, url):
    with client.websocket_connect(url) as ws:
        return ws.receive_json()


def _connect_denied(client, url):
    with pytest.raises(WebSocketDenialResponse) as exc, client.websocket_connect(url):
        pass
    return exc.value


URL = f"/ws/voice/{VOICE_ADAPTER}?session_id=victim-session-123"


# --- authentication ---------------------------------------------------------

def test_path_adapter_without_api_key_is_denied():
    client, app = _client()

    denial = _connect_denied(client, URL)

    assert denial.status_code == 401
    assert denial.json()["message"] == "Invalid or missing API key"
    assert FakeHandler.instances == []
    app.state.chat_service.authorize_session_access.assert_not_awaited()


def test_path_adapter_with_invalid_api_key_is_denied():
    client, _ = _client()

    assert _connect_denied(client, URL + "&api_key=made-up").status_code == 401
    assert FakeHandler.instances == []


def test_missing_api_key_service_fails_closed_when_keys_enabled():
    client, _ = _client(with_service=False)

    assert _connect_denied(client, URL).status_code == 503
    assert FakeHandler.instances == []


def test_valid_key_and_owned_session_connects():
    client, app = _client()

    msg = _connect_ok(client, f"/ws/voice/{VOICE_ADAPTER}?session_id=own&api_key={VALID_KEY}")

    assert msg == {"type": "ready", "adapter": VOICE_ADAPTER}
    app.state.chat_service.authorize_session_access.assert_awaited_once_with(
        session_id="own", api_key=VALID_KEY
    )
    assert FakeHandler.instances[0].kwargs["api_key"] == VALID_KEY


# --- permitted keyless lanes ------------------------------------------------

@pytest.mark.parametrize("with_service", [True, False])
def test_keys_disabled_allows_keyless_named_adapter(with_service):
    """Full-mode startup always creates the key service, so api_keys.enabled
    must be honoured whether or not it exists."""
    client, _ = _client(api_keys={"enabled": False}, with_service=with_service)

    assert _connect_ok(client, URL) == {"type": "ready", "adapter": VOICE_ADAPTER}


def test_allow_default_keeps_the_requested_voice_adapter():
    """The key service's default adapter (text-only here) must not replace the
    adapter named in the URL for a permitted keyless connection."""
    client, _ = _client(api_keys={"allow_default": True})

    assert _connect_ok(client, URL) == {"type": "ready", "adapter": VOICE_ADAPTER}


def test_requires_api_key_validation_closes_allow_default_lane():
    client, _ = _client(api_keys={"allow_default": True}, voice_requires_key=True)

    denial = _connect_denied(client, URL)

    assert denial.status_code == 401
    assert denial.json()["message"] == "API key required for this adapter"
    assert FakeHandler.instances == []


# --- capabilities.requires_api_key (§3) and the deprecated alias ---------------

REQUIRES_KEY = {"requires_api_key": True}


def test_requires_api_key_refuses_keyless_under_allow_default():
    client, _ = _client(api_keys={"allow_default": True}, voice_caps=REQUIRES_KEY)

    denial = _connect_denied(client, URL)

    assert denial.status_code == 401
    assert denial.json()["message"] == "API key required for this adapter"
    assert FakeHandler.instances == []


@pytest.mark.parametrize("with_service", [True, False])
def test_requires_api_key_has_no_effect_with_keys_disabled(with_service):
    client, _ = _client(api_keys={"enabled": False}, with_service=with_service, voice_caps=REQUIRES_KEY)

    assert _connect_ok(client, URL) == {"type": "ready", "adapter": VOICE_ADAPTER}


@pytest.mark.parametrize("api_keys", [{"allow_default": True}, {"enabled": False}])
def test_requires_api_key_accepts_keyed_callers(api_keys):
    client, _ = _client(api_keys=api_keys, voice_caps=REQUIRES_KEY)

    assert _connect_ok(client, URL + f"&api_key={VALID_KEY}") == {"type": "ready", "adapter": VOICE_ADAPTER}


@pytest.mark.parametrize("with_service", [True, False])
def test_deprecated_alias_still_refuses_keyless_with_keys_disabled(with_service):
    """requires_api_key_validation: true keeps its old voice meaning for one
    release: keyless refused in both modes (see the allow_default case above)."""
    client, _ = _client(api_keys={"enabled": False}, with_service=with_service, voice_requires_key=True)

    assert _connect_denied(client, URL).status_code == 401
    assert FakeHandler.instances == []


def test_deprecated_alias_is_warned_at_startup(caplog):
    from services.service_factory import ServiceFactory

    configs = {
        **_adapter_configs(voice_requires_key=True),
        "new-style-voice": {"type": "gemini_live", "capabilities": {"requires_api_key": True}},
        "file-retriever": {"type": "retriever", "capabilities": {"requires_api_key_validation": True}},
    }
    manager = MagicMock()
    manager.get_adapter_config.side_effect = configs.get

    with caplog.at_level("WARNING", logger="services.service_factory"):
        ServiceFactory._warn_deprecated_voice_key_alias(manager, list(configs))

    warned = [r.getMessage() for r in caplog.records if "deprecated" in r.getMessage()]
    assert len(warned) == 1
    assert f"'{VOICE_ADAPTER}'" in warned[0]


def test_auto_route_without_key_is_denied_even_under_allow_default():
    client, _ = _client(api_keys={"allow_default": True})

    assert _connect_denied(client, "/ws/voice").status_code == 401


# --- session authorization --------------------------------------------------

def test_foreign_session_is_denied_before_handler_runs():
    authorize = AsyncMock(side_effect=HTTPException(status_code=403, detail="Access denied"))
    client, _ = _client(authorize=authorize)

    denial = _connect_denied(client, URL + f"&api_key={VALID_KEY}")

    assert denial.status_code == 403
    authorize.assert_awaited_once_with(session_id="victim-session-123", api_key=VALID_KEY)
    assert FakeHandler.instances == []


class _OwnedSessionHistory:
    """Session ownership as ChatHistoryService decides it: only VALID_KEY owns
    victim-session-123, and keyless callers (api_key None) own nothing here."""

    def __init__(self):
        self.calls = []
        self.writes = []

    async def authorize_session(self, session_id, api_key):
        self.calls.append((session_id, api_key))
        return api_key == VALID_KEY

    async def add_conversation_turn(self, **kwargs):
        self.writes.append(kwargs)


def _real_session_gate(history):
    from services.pipeline_chat_service import PipelineChatService

    service = object.__new__(PipelineChatService)
    service.chat_history_service = history
    service.conversation_handler = None
    service.pipeline = None
    return service.authorize_session_access


def test_keyless_lane_cannot_open_a_keyed_session():
    """allow_default lets a keyless caller in, but not into a keyed session: the
    real route-level gate denies it before any handler runs or row is written."""
    history = _OwnedSessionHistory()
    client, _ = _client(api_keys={"allow_default": True}, authorize=_real_session_gate(history))

    denial = _connect_denied(client, URL)

    assert denial.status_code == 403
    assert history.calls == [("victim-session-123", None)]
    assert FakeHandler.instances == []
    assert history.writes == []


def test_keyless_lane_can_open_a_keyless_session():
    history = _OwnedSessionHistory()
    history.authorize_session = AsyncMock(return_value=True)
    client, _ = _client(api_keys={"allow_default": True}, authorize=_real_session_gate(history))

    assert _connect_ok(client, URL) == {"type": "ready", "adapter": VOICE_ADAPTER}
    history.authorize_session.assert_awaited_once_with("victim-session-123", None)


# --- handshake denial without the denial-response extension -----------------

@pytest.mark.asyncio
async def test_denial_falls_back_to_close_when_extension_unsupported():
    ws = MagicMock()
    ws.application_state = voice_routes.WebSocketState.CONNECTING
    ws.scope = {"extensions": {}}
    ws.close = AsyncMock()
    ws.send_json = AsyncMock()

    await voice_routes._send_voice_error(ws, 401, "Invalid or missing API key")

    ws.close.assert_awaited_once_with(code=1008, reason="Invalid or missing API key")
    ws.send_json.assert_not_awaited()


# --- /voice/status ----------------------------------------------------------

def test_voice_status_requires_api_key():
    client, _ = _client()

    assert client.get("/voice/status").status_code == 401
    assert client.get("/voice/status", headers={"X-API-Key": "made-up"}).status_code == 401


def test_voice_status_rejects_missing_key_under_allow_default():
    client, _ = _client(api_keys={"allow_default": True})

    assert client.get("/voice/status").status_code == 401


def test_voice_status_with_valid_api_key():
    client, _ = _client()

    resp = client.get("/voice/status", headers={"X-API-Key": VALID_KEY})

    assert resp.status_code == 200
    assert [a["name"] for a in resp.json()["adapters"]] == [VOICE_ADAPTER]


def test_voice_status_open_when_keys_disabled():
    client, _ = _client(api_keys={"enabled": False})

    assert client.get("/voice/status").status_code == 200


def test_voice_status_fails_closed_without_api_key_service():
    client, _ = _client(with_service=False)

    assert client.get("/voice/status", headers={"X-API-Key": VALID_KEY}).status_code == 503


# --- §2: the shipped realtime adapters refuse the keyless lane -----------------------

def _shipped_realtime_adapters():
    import glob
    from pathlib import Path

    import yaml
    from adapters.capabilities import REALTIME_STS_ADAPTER_TYPES

    config_dir = Path(__file__).resolve().parents[3] / "config" / "adapters"
    adapters = {}
    for path in sorted(glob.glob(str(config_dir / "*.yaml"))):
        for adapter in (yaml.safe_load(open(path)) or {}).get("adapters") or []:
            if adapter.get("type") in REALTIME_STS_ADAPTER_TYPES:
                adapters[adapter["name"]] = adapter
    return adapters


def test_every_shipped_realtime_adapter_sets_requires_api_key():
    from adapters.capabilities import adapter_requires_api_key, uses_deprecated_voice_key_alias

    adapters = _shipped_realtime_adapters()
    assert {"open-ai-real-time-voice-chat", "gemini-live-voice-chat", "open-ai-real-time-translation"} <= set(adapters)
    assert [n for n, a in adapters.items() if not adapter_requires_api_key(a)] == []
    assert [n for n, a in adapters.items() if uses_deprecated_voice_key_alias(a)] == []


def _shipped_voice_client(**kwargs):
    shipped = _shipped_realtime_adapters()[VOICE_ADAPTER]
    configs = {**_adapter_configs(), VOICE_ADAPTER: shipped}
    return _client(configs=configs, **kwargs)


def test_shipped_voice_adapter_refuses_keyless_under_allow_default():
    client, _ = _shipped_voice_client(api_keys={"allow_default": True})

    denial = _connect_denied(client, URL)

    assert denial.status_code == 401
    assert denial.json()["message"] == "API key required for this adapter"
    assert FakeHandler.instances == []  # no upstream session opened


@pytest.mark.parametrize("with_service", [True, False])
def test_shipped_voice_adapter_still_keyless_with_keys_disabled(with_service):
    client, _ = _shipped_voice_client(api_keys={"enabled": False}, with_service=with_service)

    assert _connect_ok(client, URL) == {"type": "ready", "adapter": VOICE_ADAPTER}


@pytest.mark.parametrize("api_keys", [{"allow_default": True}, {"enabled": False}])
def test_shipped_voice_adapter_accepts_keyed_callers(api_keys):
    client, _ = _shipped_voice_client(api_keys=api_keys)

    assert _connect_ok(client, URL + f"&api_key={VALID_KEY}") == {"type": "ready", "adapter": VOICE_ADAPTER}
