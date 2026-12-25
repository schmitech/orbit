"""
The query burst cache never serves one caller's reply to another
(GHSA-7wgm-pv9g-hm9x).

It is read before history loading, retrieval and inference, so its key has to
separate everything a reply can depend on: API key, user and session. These go
through the real chat routes and the real PipelineChatService cache code; only
the pipeline is faked, with a reply that names the caller it was produced for.
"""

from unittest.mock import MagicMock

import pytest
from fastapi import Request
from services.chat_handlers.streaming_events import DoneEvent, ResponseEvent
from services.chat_handlers.streaming_handler import StreamingState
from services.pipeline_chat_service import PipelineChatService
from tests.test_routes.test_requires_api_key import DEFAULT_ADAPTER, _chat, _skill_app

ALICE = {"X-API-Key": "alice-key", "X-User-ID": "alice", "X-Session-ID": "alice-session"}
BOB = {"X-API-Key": "bob-key", "X-User-ID": "bob", "X-Session-ID": "bob-session"}

ENDPOINTS = [
    ("/v1/chat", False),
    ("/v1/chat", True),
    ("/v1/chat/completions", False),
    ("/v1/chat/completions", True),
]


def _reply(api_key, user_id, session_id):
    return f"private:{api_key}:{user_id}:{session_id}"


def _reply_for(headers):
    return _reply(headers.get("X-API-Key"), headers.get("X-User-ID"), headers.get("X-Session-ID"))


@pytest.fixture
def chat_app():
    """(client, runs): runs lists the reply of every request that reached the pipeline."""
    client, svc, _ = _skill_app()
    runs = []

    def _run(ctx):
        ctx.response = _reply(ctx.api_key, ctx.user_id, ctx.session_id) + getattr(client.app.state, "reply_suffix", "")
        runs.append(ctx.response)
        return ctx

    async def _process(ctx):
        return _run(ctx)

    async def _stream(ctx, *_args, **_kwargs):
        state = StreamingState()
        state.accumulated_text = _run(ctx).response
        state.stream_completed = True
        yield ResponseEvent(text=ctx.response, extra={"done": False}), state

    async def _post_stream(**_kwargs):
        yield DoneEvent()

    async def _process_response(response, **_kwargs):
        return response, "msg-1"

    svc.pipeline.process = _process
    svc._consume_pipeline_stream_events = _stream
    svc._process_post_stream_events = _post_stream
    svc.response_processor.process_response = _process_response
    svc.response_processor.build_result = lambda **kwargs: {
        "response": kwargs["response"], "assistant_message_id": kwargs["assistant_message_id"],
    }

    # Replace the identity dependencies _skill_app pins to one caller.
    overrides = client.app.dependency_overrides
    for dependency, override in list(overrides.items()):
        if dependency.__name__ == "validate_session_id":
            overrides[dependency] = _header("X-Session-ID")
        elif dependency.__name__ == "get_user_id":
            overrides[dependency] = _header("X-User-ID")

    async def _any_key(*_args, **_kwargs):
        return DEFAULT_ADAPTER, None

    client.app.state.api_key_service.get_adapter_for_api_key = _any_key
    return client, runs


def _header(name):
    def _get(request: Request):
        return request.headers.get(name)
    return _get


@pytest.mark.parametrize("path, stream", ENDPOINTS)
@pytest.mark.parametrize("seed_stream", [False, True])
@pytest.mark.parametrize("other", [
    BOB,
    {**ALICE, "X-API-Key": "bob-key"},
    {**ALICE, "X-User-ID": "bob"},
    {**ALICE, "X-Session-ID": "other-session"},
], ids=["all", "api-key", "user", "session"])
def test_reply_is_not_shared_between_callers(chat_app, other, seed_stream, path, stream):
    client, runs = chat_app
    assert _reply_for(ALICE) in _chat(client, "/v1/chat", headers=ALICE, stream=seed_stream).text

    response = _chat(client, path, headers=other, stream=stream)

    assert response.status_code == 200
    assert _reply_for(ALICE) not in response.text
    assert _reply_for(other) in response.text
    assert runs == [_reply_for(ALICE), _reply_for(other)]


@pytest.mark.parametrize("path, stream", ENDPOINTS)
def test_same_caller_repeating_a_message_hits_the_cache(chat_app, path, stream):
    client, runs = chat_app
    _chat(client, "/v1/chat", headers=ALICE, stream=stream)

    response = _chat(client, path, headers=ALICE, stream=stream)

    assert _reply_for(ALICE) in response.text
    assert len(runs) == 1


def test_streamed_reply_is_not_served_to_a_non_streaming_request(chat_app):
    """A streamed entry holds only response and sources; a JSON caller needs the full result."""
    client, runs = chat_app
    _chat(client, "/v1/chat", headers=ALICE, stream=True)

    response = _chat(client, "/v1/chat", headers=ALICE)

    assert response.json()["assistant_message_id"] == "msg-1"
    assert len(runs) == 2


@pytest.mark.parametrize("path, stream", ENDPOINTS)
@pytest.mark.parametrize("change", [
    {"language": "fr"},
    {"source_language": "fr"},
    {"target_language": "fr"},
    {"effort": "high"},
    {"return_audio": True},
    {"regenerate_of_message_id": "msg-1"},
], ids=lambda change: next(iter(change)))
def test_request_asking_for_a_different_reply_is_not_served_from_the_cache(chat_app, change, path, stream):
    client, runs = chat_app
    _chat(client, "/v1/chat", headers=ALICE, stream=stream)

    assert _chat(client, path, headers=ALICE, stream=stream, **change).status_code == 200

    assert len(runs) == 2


@pytest.mark.parametrize("stream", [False, True])
def test_regenerated_reply_replaces_the_cached_one(chat_app, stream):
    client, runs = chat_app
    _chat(client, "/v1/chat", headers=ALICE, stream=stream)
    client.app.state.reply_suffix = " regenerated"
    _chat(client, "/v1/chat", headers=ALICE, stream=stream, regenerate_of_message_id="msg-1")

    assert " regenerated" in _chat(client, "/v1/chat", headers=ALICE, stream=stream).text
    assert len(runs) == 2


@pytest.mark.parametrize("cache_config, expected", [
    ({}, False),
    ({"query_cache": {}}, False),
    ({"query_cache": {"enabled": False}}, False),
    ({"query_cache": {"enabled": True}}, True),
])
def test_query_cache_is_off_unless_enabled(monkeypatch, cache_config, expected):
    monkeypatch.setattr("services.pipeline_chat_service.PipelineFactory", MagicMock())
    monkeypatch.setattr(PipelineChatService, "_init_handlers", lambda self, adapter_manager: None)
    svc = PipelineChatService(
        {"internal_services": {"cache": cache_config}}, logger_service=None, adapter_manager=MagicMock()
    )
    assert svc._query_cache_enabled is expected
