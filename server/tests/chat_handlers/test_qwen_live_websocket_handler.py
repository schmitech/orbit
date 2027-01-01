"""
Tests for QwenLiveWebSocketHandler, run over a real WebSocket against a local
stand-in for Qwen Live that follows its documented events.
"""

import asyncio
import base64
import json
import os
import sys
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer
from fastapi import WebSocketDisconnect
from starlette.websockets import WebSocketState

_server_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, _server_dir)

from services.chat_handlers.qwen_live_websocket_handler import QwenLiveWebSocketHandler
from services.pricing_service import PricingService

AUDIO = base64.b64encode(b"\x00\x00" * 240).decode()


class FakeQwen:
    """Accepts one session, records client events and plays back what the test sends."""

    def __init__(self, reject=None):
        self.reject = reject
        self.received = []
        self.request = None
        self.ws = None

    async def handle(self, request):
        self.request = request
        self.ws = web.WebSocketResponse()
        await self.ws.prepare(request)
        await self.ws.send_json({"type": "session.created"})
        async for msg in self.ws:
            if msg.type != WSMsgType.TEXT:
                break
            event = json.loads(msg.data)
            self.received.append(event)
            if event["type"] == "session.update":
                await self.ws.send_json(
                    {"type": "error", "error": {"message": self.reject}} if self.reject
                    else {"type": "session.updated"}
                )
            elif event["type"] == "session.close":
                await self.ws.send_json(
                    {"type": "session.closed", "reason": "close_requested", "usage": {"active_seconds": 20}}
                )
        return self.ws

    async def say(self, text, start_ms, audio=False):
        await self.ws.send_json({
            "type": "session.output_transcript.delta", "delta": text, "start_ms": start_ms, "end_ms": start_ms + 100,
        })
        if audio:
            await self.ws.send_json({
                "type": "session.output_audio.delta", "delta": AUDIO, "start_ms": start_ms, "end_ms": start_ms + 100,
            })

    async def hear(self, text, start_ms):
        await self.ws.send_json({
            "type": "session.input_transcript.delta", "delta": text, "start_ms": start_ms, "end_ms": start_ms,
        })


class FakeClient:
    """The ORBIT side of the connection."""

    client_state = WebSocketState.CONNECTED

    def __init__(self):
        self.sent = []
        self.incoming = asyncio.Queue()

    async def accept(self):
        pass

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def receive_text(self):
        message = await self.incoming.get()
        if message is None:
            raise WebSocketDisconnect()
        return json.dumps(message)

    def of(self, message_type):
        return [m for m in self.sent if m["type"] == message_type]


async def until(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.005)


@asynccontextmanager
async def session(qwen=None, adapter=None, **services):
    """A connected session; leaving the block hangs up and cleans up."""
    qwen = qwen or FakeQwen()
    app = web.Application()
    app.router.add_get("/live", qwen.handle)
    async with TestServer(app) as server:
        client = FakeClient()
        handler = QwenLiveWebSocketHandler(
            websocket=client,
            adapter_name="qwen-live-voice-chat",
            adapter_config={"config": {
                "realtime_url": str(server.make_url("/live")), "turn_end_silence_ms": 150, **(adapter or {}),
            }},
            config={"stt_providers": {"qwen": {"api_key": "test-key"}}},
            session_id="session-1",
            **services,
        )
        task = asyncio.create_task(handler.run())
        try:
            await until(lambda: client.sent)
            yield qwen, client
        finally:
            await client.incoming.put(None)
            await asyncio.wait_for(task, 3)
            await handler.cleanup()


@pytest.fixture(autouse=True)
def no_env_key(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)


def _history():
    history = AsyncMock()
    history.add_conversation_turn.return_value = ("user-id", "assistant-id")
    return history


def _turns(history):
    return [
        (c.kwargs["user_message"], c.kwargs["assistant_response"])
        for c in history.add_conversation_turn.await_args_list
    ]


@pytest.mark.asyncio
async def test_connects_and_forwards_resampled_audio():
    async with session() as (qwen, client):
        assert client.sent[0]["type"] == "connected"
        assert client.sent[0]["mode"] == "qwen_live"
        assert qwen.request.query["model"] == "qwen-audio-4-live"
        assert qwen.request.headers["Authorization"] == "Bearer test-key"
        config = qwen.received[0]["session"]
        assert config["delegation"] == {"type": "none"}
        assert config["voice"] == "zhixia"
        assert "You are a helpful assistant." in config["instructions"]
        assert "tools" not in config

        await client.incoming.put({"type": "audio_chunk", "data": AUDIO, "format": "pcm"})
        await until(lambda: len(qwen.received) == 2)
        assert qwen.received[1]["type"] == "session.input_audio.append"
        assert len(base64.b64decode(qwen.received[1]["audio"])) == 320  # 240 samples -> 160
        assert all(event["event_id"] for event in qwen.received)


@pytest.mark.asyncio
async def test_reply_is_done_after_silence():
    history = _history()
    async with session(chat_history_service=history) as (qwen, client):
        await qwen.hear("What time ", 100)
        await qwen.hear("is it?", 300)
        await qwen.say("It is ", 900, audio=True)
        await qwen.say("noon.", 1000, audio=True)
        await until(lambda: client.of("done"))

        # One transcription per turn, once it is complete.
        assert [m["type"] for m in client.sent[-2:]] == ["transcription", "done"]
        assert [m["text"] for m in client.of("transcription")] == ["What time is it?"]
        assert [m["chunk_index"] for m in client.of("audio_chunk")] == [0, 1]
        assert client.of("done") == [{
            "type": "done", "session_id": "session-1",
            "user_message_id": "user-id", "assistant_message_id": "assistant-id",
        }]
    assert _turns(history) == [("What time is it?", "It is noon.")]


@pytest.mark.asyncio
async def test_speech_over_a_reply_belongs_to_the_next_turn():
    history = _history()
    async with session(chat_history_service=history) as (qwen, client):
        await qwen.hear("Tell me a story", 100)
        await qwen.say("Once upon", 900)
        await qwen.hear(" please", 400)  # late transcript of the first question
        await qwen.hear("Stop", 1000)
        await until(lambda: len(client.of("done")) == 1)
        await qwen.say("Okay.", 3000)
        await until(lambda: len(client.of("done")) == 2)
        # The client gets the same words as history, without duplicates.
        assert [m["text"] for m in client.of("transcription")] == ["Tell me a story please", "Stop"]
    assert _turns(history) == [("Tell me a story please", "Once upon"), ("Stop", "Okay.")]


@pytest.mark.asyncio
async def test_quick_answer_to_speech_over_a_reply_is_a_new_turn():
    """The second reply starts well within the end-of-reply silence."""
    history = _history()
    async with session(adapter={"turn_end_silence_ms": 1000}, chat_history_service=history) as (qwen, client):
        await qwen.hear("Tell me a story", 100)
        await qwen.say("Once upon", 900, audio=True)
        await qwen.hear("Stop, what time ", 950)
        await qwen.say(" a", 1000, audio=True)  # still the first reply
        await qwen.say("Noon.", 1600, audio=True)
        await qwen.hear("is it?", 1200)  # late end of the second question
        await until(lambda: len(client.of("done")) == 1)
        assert client.of("audio_chunk")[-1]["chunk_index"] == 0
        await until(lambda: len(client.of("done")) == 2)
        assert [m["text"] for m in client.of("transcription")] == ["Tell me a story", "Stop, what time is it?"]
    assert _turns(history) == [("Tell me a story", "Once upon a"), ("Stop, what time is it?", "Noon.")]


@pytest.mark.asyncio
async def test_brief_remark_does_not_split_a_continuous_reply():
    history = _history()
    async with session(chat_history_service=history) as (qwen, client):
        await qwen.hear("Tell me a story", 100)
        await qwen.say("Once upon", 900)
        await qwen.hear("Mm-hm", 950)
        await qwen.say(" a time", 1000)
        await qwen.say(" there was", 1100)
        await until(lambda: client.of("done"))
    assert _turns(history) == [("Tell me a story", "Once upon a time there was")]


@pytest.mark.asyncio
async def test_turns_finish_without_a_history_service():
    async with session() as (qwen, client):
        await qwen.hear("One", 100)
        await qwen.say("First", 200)
        await until(lambda: len(client.of("done")) == 1)
        await qwen.hear("Two", 2000)
        await qwen.say("Second", 2200)
        await until(lambda: len(client.of("done")) == 2)
        assert [m["text"] for m in client.of("transcription")] == ["One", "Two"]


@pytest.mark.asyncio
async def test_interrupt_drops_the_rest_of_the_reply():
    history = _history()
    async with session(chat_history_service=history) as (qwen, client):
        await qwen.hear("Tell me a story", 100)
        await qwen.say("Once", 900)
        await until(lambda: client.of("assistant_transcript_delta"))
        await client.incoming.put({"type": "interrupt"})
        await until(lambda: client.of("interrupted"))
        await qwen.say(" upon", 1000, audio=True)
        await qwen.hear("What is two plus two?", 1500)
        await qwen.say("Four.", 2000)
        await until(lambda: client.of("done"))

        assert [m["delta"] for m in client.of("assistant_transcript_delta")] == ["Once", "Four."]
        assert client.of("audio_chunk") == []
    assert _turns(history) == [("What is two plus two?", "Four.")]


@pytest.mark.asyncio
async def test_interrupt_after_the_next_question_keeps_its_answer():
    history = _history()
    async with session(adapter={"turn_end_silence_ms": 1000}, chat_history_service=history) as (qwen, client):
        await qwen.hear("Tell me a story", 100)
        await qwen.say("Once", 900)
        await qwen.hear("What is two plus two?", 950)
        # Qwen handles events in order, so this error shows the question has arrived.
        await qwen.ws.send_json({"type": "error", "error": {"message": "marker"}})
        await until(lambda: client.of("error"))
        await client.incoming.put({"type": "interrupt"})
        await until(lambda: client.of("interrupted"))
        await qwen.say(" upon", 1000, audio=True)
        await qwen.say("Four.", 1500)
        await until(lambda: client.of("done"))

        assert [m["delta"] for m in client.of("assistant_transcript_delta")] == ["Once", "Four."]
        assert client.of("audio_chunk") == []
        assert [m["text"] for m in client.of("transcription")] == ["Tell me a story", "What is two plus two?"]
    assert _turns(history) == [("What is two plus two?", "Four.")]


@pytest.mark.asyncio
async def test_question_after_interrupting_a_lookup_is_answered():
    started, release = asyncio.Event(), asyncio.Event()

    async def lookup(query, api_key=None, **kwargs):
        started.set()
        await release.wait()
        return [{"answer": "Ten dollars"}]

    manager = AsyncMock()
    manager.get_adapter.return_value = MagicMock(get_relevant_context=lookup)
    history = _history()
    async with session(
        adapter={"grounding_adapter": "qa-sql"}, adapter_manager=manager, chat_history_service=history,
    ) as (qwen, client):
        await qwen.hear("What are the fees?", 100)
        await qwen.ws.send_json({"type": "session.event", "event": {"type": "response.output_item.done", "item": {
            "type": "function_call", "name": "lookup_answer", "call_id": "call-1", "arguments": "{}",
        }}})
        await started.wait()
        await client.incoming.put({"type": "interrupt"})
        await until(lambda: client.of("interrupted"))
        release.set()
        await qwen.hear("Never mind, hello", 1500)
        await qwen.say("Hello!", 2000)
        await until(lambda: client.of("done"))
    assert _turns(history) == [("Never mind, hello", "Hello!")]


@pytest.mark.asyncio
async def test_interrupted_reply_ends_with_silence():
    async with session() as (qwen, client):
        await qwen.say("Once", 900)
        await until(lambda: client.of("assistant_transcript_delta"))
        await client.incoming.put({"type": "interrupt"})
        await until(lambda: client.of("interrupted"))
        await asyncio.sleep(0.25)
        assert client.of("done") == []
        await qwen.say("Hello again", 5000)
        await until(lambda: client.of("done"))


@pytest.mark.asyncio
async def test_grounded_answer_is_one_turn():
    async def lookup(query, api_key=None, **kwargs):
        await asyncio.sleep(0.25)  # longer than the end-of-reply silence
        return [{"answer": f"Answer to {query}"}]

    manager = AsyncMock()
    manager.get_adapter.return_value = MagicMock(get_relevant_context=lookup)
    history = _history()
    call = {"type": "session.event", "event": {"type": "response.output_item.done", "item": {
        "type": "function_call", "name": "lookup_answer", "call_id": "call-1", "arguments": '{"query": "fees"}',
    }}}
    adapter = {"grounding_adapter": "qa-sql"}
    async with session(adapter=adapter, adapter_manager=manager, chat_history_service=history) as (qwen, client):
        assert qwen.received[0]["session"]["tools"][0]["name"] == "lookup_answer"
        await qwen.hear("What are the fees?", 100)
        await qwen.say("Let me check. ", 900)
        await qwen.ws.send_json(call)
        await qwen.ws.send_json(call)  # a repeated call runs once
        await until(lambda: len(qwen.received) == 2)
        await asyncio.sleep(0.25)
        assert client.of("done") == []
        await qwen.say("Ten dollars.", 3000)
        await until(lambda: client.of("done"))
        results = [e for e in qwen.received if e["type"] == "session.item.create"]
    assert [r["item"] for r in results] == [
        {"type": "function_call_output", "call_id": "call-1", "output": "Answer to fees"},
    ]
    assert _turns(history) == [("What are the fees?", "Let me check. Ten dollars.")]


@pytest.mark.asyncio
async def test_hang_up_saves_the_last_turn_and_final_cost():
    with open(os.path.join(_server_dir, "..", "config", "pricing.yaml")) as f:
        pricing = PricingService(yaml.safe_load(f))
    audit = AsyncMock(chat_events_enabled=True)
    history = _history()
    async with session(chat_history_service=history, audit_service=audit, pricing_service=pricing) as (qwen, client):
        # Running totals: the last one counts, not the sum.
        await qwen.ws.send_json({"type": "session.usage.updated", "usage": {"active_seconds": 5}})
        await qwen.ws.send_json({"type": "session.usage.updated", "usage": {"active_seconds": 10}})
        await qwen.hear("Bye", 100)
        await qwen.say("Goodbye!", 900)
        await until(lambda: client.of("assistant_transcript_delta"))

    assert _turns(history) == [("Bye", "Goodbye!")]
    audit.log_conversation.assert_awaited_once()
    logged = audit.log_conversation.await_args.kwargs
    assert (logged["provider"], logged["model"]) == ("qwen", "qwen-audio-4-live")
    assert logged["usage"]["usage_unit"] == "audio_seconds"
    assert logged["usage"]["usage_quantity"] == 20
    assert logged["usage"]["cost_usd"] == pytest.approx(20 * 0.00065)


@pytest.mark.asyncio
async def test_session_ended_by_qwen_is_reported():
    async with session() as (qwen, client):
        await qwen.ws.send_json({"type": "session.closed", "reason": "expired"})
        await until(lambda: client.of("error"))
        assert "expired" in client.of("error")[0]["message"]


@pytest.mark.asyncio
async def test_rejected_session_is_reported():
    async with session(FakeQwen(reject="Unknown voice")) as (_, client):
        assert [m["type"] for m in client.sent] == ["error"]
        assert "Unknown voice" in client.sent[0]["message"]


@pytest.mark.asyncio
async def test_missing_api_key():
    client = FakeClient()
    handler = QwenLiveWebSocketHandler(
        websocket=client, adapter_name="a", adapter_config={"config": {}},
        config={"stt_providers": {"qwen": {"api_key": "${DASHSCOPE_API_KEY}"}}},
    )
    await handler.run()
    await handler.cleanup()
    assert "DASHSCOPE_API_KEY" in client.sent[0]["message"]
