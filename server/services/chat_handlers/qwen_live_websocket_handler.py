"""
Qwen Live (qwen-audio-4-live) WebSocket bridge.

Proxies ORBIT voice clients (same JSON protocol as openai_realtime) to Qwen
Cloud's full-duplex speech-to-speech WebSocket API. See:
https://docs.qwencloud.com/api-reference/qwen-audio-live/websocket-access
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
import uuid
from typing import Any

import aiohttp
from fastapi import WebSocketDisconnect

from services.chat_handlers.base_realtime_websocket_handler import (
    BaseRealtimeWebSocketHandler,
    resample_pcm16,
)
from services.chat_handlers.realtime_grounding import (
    build_tool_schema,
    execute_grounding_lookup,
)

logger = logging.getLogger(__name__)

# API keys are region-specific, so the host must match the key's region.
DEFAULT_LIVE_URL = "wss://ap-southeast-1.maas.qwencloudapi.com/api-ws/v1/live"
DEFAULT_LIVE_MODEL = "qwen-audio-4-live"

# ORBIT clients send 24kHz PCM16; Qwen takes 16kHz and answers in 24kHz.
CLIENT_INPUT_SAMPLE_RATE = 24000
QWEN_INPUT_SAMPLE_RATE = 16000
QWEN_OUTPUT_SAMPLE_RATE = 24000

# A gap in the output at least this long, after the user spoke, separates two
# replies. Chunks of one continuous reply follow each other without a gap.
REPLY_GAP_MS = 100

# How long cleanup waits for the session's final usage.
CLOSE_TIMEOUT_SECONDS = 2


def _resolve_qwen_api_key(config: dict[str, Any]) -> str | None:
    key = os.environ.get("DASHSCOPE_API_KEY")
    if key:
        return key
    for section in ("stt_providers", "tts_providers"):
        raw = ((config.get(section) or {}).get("qwen") or {}).get("api_key")
        if raw and not str(raw).startswith("${"):
            return str(raw)
    return None


class QwenLiveWebSocketHandler(BaseRealtimeWebSocketHandler):
    """
    Bridges ORBIT /ws/voice clients to Qwen Live.

    The client protocol is identical to OpenAIRealtimeWebSocketHandler.

    Qwen Live is full duplex and sends no event when a reply starts, ends or is
    interrupted, and has no event to cancel one. So the bridge works out turns:
    - a reply ends when no output has arrived for turn_end_silence_ms, or when
      output resumes after a gap in which the user spoke
    - user speech that starts after the reply did belongs to the next turn
    - a client "interrupt" drops the rest of the current reply here

    Transcripts of the user can arrive after the reply has started, and clients
    show every "transcription" as a new message. So it is sent once, when the
    turn ends.
    """

    provider_label = "Qwen Live"

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)

        cfg = self.adapter_config.get("config") or {}
        self._realtime_model = cfg.get("realtime_model", DEFAULT_LIVE_MODEL)
        self._voice = cfg.get("realtime_voice", "zhixia")
        self._live_url = cfg.get("realtime_url", DEFAULT_LIVE_URL)
        self._turn_end_silence = int(cfg.get("turn_end_silence_ms", 1500)) / 1000
        self._connection_timeout = float(cfg.get("connection_timeout_seconds", 60))

        self._http_session: aiohttp.ClientSession | None = None
        self._qwen_ws: aiohttp.ClientWebSocketResponse | None = None
        self._qwen_task: asyncio.Task | None = None
        self._handled_call_ids: set[str] = set()

        # Current turn. Times in *_ms are on Qwen's session timeline.
        self._turn_open = False
        self._reply_start_ms: float | None = None
        self._reply_end_ms: float = 0
        self._last_speech_ms: float = 0
        # When the reply counts as finished (time.monotonic), None while there is
        # no output yet or a lookup is running.
        self._turn_deadline: float | None = None
        self._next_user_message = ""
        self._discarding_reply = False
        self._chunk_index = 0

    async def _build_session_update(self) -> dict[str, Any]:
        session: dict[str, Any] = {
            "voice": self._voice,
            "modalities": ["text", "audio"],
            "instructions": await self._resolve_realtime_instructions(),
            # "none": no background agent. Function tools still work.
            "delegation": {"type": "none"},
        }
        if self._grounding:
            session["tools"] = [build_tool_schema(self._grounding)]
        return {"type": "session.update", "session": session}

    async def _send_qwen(self, event: dict[str, Any]) -> None:
        assert self._qwen_ws is not None
        await self._qwen_ws.send_str(json.dumps({**event, "event_id": f"evt_{uuid.uuid4().hex}"}))

    async def _connect_qwen(self) -> bool:
        api_key = _resolve_qwen_api_key(self.config)
        if not api_key:
            await self._send_client({
                "type": "error",
                "message": "DASHSCOPE_API_KEY is not set (or stt_providers.qwen.api_key)",
            })
            return False

        try:
            async with asyncio.timeout(self._connection_timeout):
                self._http_session = aiohttp.ClientSession()
                self._qwen_ws = await self._http_session.ws_connect(
                    self._live_url,
                    params={"model": self._realtime_model},
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                await self._send_qwen(await self._build_session_update())
                # Qwen only accepts audio once the session is configured.
                while True:
                    event = await self._qwen_ws.receive_json()
                    if event.get("type") == "session.updated":
                        return True
                    if event.get("type") == "error":
                        raise RuntimeError((event.get("error") or {}).get("message") or "session rejected")
        except Exception as e:
            logger.error("Qwen Live connect failed: %s", e, exc_info=True)
            await self._send_client({
                "type": "error", "message": f"Qwen Live connection failed: {e or type(e).__name__}",
            })
            return False

    async def _client_loop(self) -> None:
        while self.is_connected:
            try:
                data = await self.websocket.receive_text()
            except WebSocketDisconnect:
                self.is_connected = False
                break
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                await self._send_client({"type": "error", "message": "Invalid JSON"})
                continue

            mtype = message.get("type")
            if mtype == "ping":
                await self._send_client({"type": "pong"})
            elif mtype == "interrupt":
                await self._interrupt_reply()
                await self._send_client({"type": "interrupted", "reason": "user_request"})
            elif mtype == "audio_chunk":
                b64 = message.get("data")
                if not b64:
                    continue
                pcm16k = resample_pcm16(
                    base64.b64decode(b64), CLIENT_INPUT_SAMPLE_RATE, QWEN_INPUT_SAMPLE_RATE
                )
                await self._send_qwen({
                    "type": "session.input_audio.append",
                    "audio": base64.b64encode(pcm16k).decode("ascii"),
                })
            else:
                logger.debug("Unknown client message type: %s", mtype)

    async def _interrupt_reply(self) -> None:
        """Drop the rest of the current reply; Qwen has no event to cancel it."""
        if not self._turn_open or self._discarding_reply:
            return
        # Update state before the first await: Qwen events are handled concurrently.
        question = self._pending_user_message
        self._discard_pending_turn()
        self._discarding_reply = True
        if self._reply_start_ms is None:
            # Interrupted during a lookup: anything said from now on is a new question.
            self._reply_start_ms = self._last_speech_ms + 1
        await self._send_transcription(question)

    def _start_next_turn(self) -> None:
        """Clear the current turn, keeping what the user said over its reply."""
        self._discard_pending_turn()
        self._pending_user_message = self._next_user_message
        self._next_user_message = ""
        self._discarding_reply = False
        self._turn_open = False
        self._reply_start_ms = None
        self._turn_deadline = None
        self._chunk_index = 0

    async def _send_transcription(self, text: str) -> None:
        if text.strip():
            await self._send_client({"type": "transcription", "text": text})

    async def _finish_turn(self) -> None:
        if self._discarding_reply:
            self._start_next_turn()
            return
        # An interrupt from here on has no reply left to drop.
        self._turn_open = False
        await self._send_transcription(self._pending_user_message)
        user_message_id, assistant_message_id = await self._persist_turn()
        self._start_next_turn()
        await self._send_client({
            "type": "done",
            "session_id": self.orbit_session_id,
            "user_message_id": user_message_id,
            "assistant_message_id": assistant_message_id,
        })

    def _starts_new_reply(self, start_ms: float) -> bool:
        """Whether output answers what the user said over the current reply."""
        if not self._next_user_message.strip():
            return False
        if self._turn_deadline is None and not self._discarding_reply:
            return False  # the answer to a lookup, which still belongs to this turn
        return start_ms >= self._last_speech_ms and start_ms >= self._reply_end_ms + REPLY_GAP_MS

    async def _handle_output(self, event: dict[str, Any]) -> None:
        start_ms = event.get("start_ms") or 0
        if self._starts_new_reply(start_ms):
            await self._finish_turn()

        self._turn_open = True
        self._turn_deadline = time.monotonic() + self._turn_end_silence
        self._reply_end_ms = max(self._reply_end_ms, event.get("end_ms") or 0)
        delta = event.get("delta")
        if self._discarding_reply or not delta:
            return

        if self._reply_start_ms is None:
            self._reply_start_ms = start_ms
        if event["type"] == "session.output_audio.delta":
            await self._send_client({
                "type": "audio_chunk",
                "data": delta,
                "format": "pcm",
                "sample_rate": QWEN_OUTPUT_SAMPLE_RATE,
                "chunk_index": self._chunk_index,
            })
            self._chunk_index += 1
        else:
            self._pending_assistant_text += delta
            await self._send_client({"type": "assistant_transcript_delta", "delta": delta})

    def _handle_input_transcript(self, event: dict[str, Any]) -> None:
        delta = event.get("delta") or ""
        start_ms = event.get("start_ms") or 0
        self._last_speech_ms = max(self._last_speech_ms, start_ms)
        if self._reply_start_ms is not None and start_ms >= self._reply_start_ms:
            self._next_user_message += delta
        else:
            self._pending_user_message += delta

    async def _handle_function_call(self, item: dict[str, Any]) -> None:
        call_id = item.get("call_id")
        if not self._grounding or call_id in self._handled_call_ids:
            return
        if item.get("name") != self._grounding.tool_name:
            logger.debug("Ignoring unknown realtime tool call: %s", item.get("name"))
            return
        self._handled_call_ids.add(call_id)
        # The answer is still to come, however long the lookup takes.
        self._turn_open = True
        self._turn_deadline = None

        try:
            query = json.loads(item.get("arguments") or "{}").get("query", "")
        except json.JSONDecodeError:
            query = ""
        logger.debug(
            "Qwen Live: _handle_function_call invoking grounding_adapter='%s' query=%r",
            self._grounding.adapter_name, query,
        )
        embedding_usage: dict[str, Any] = {}
        try:
            result_text = await execute_grounding_lookup(
                self.adapter_manager, self._grounding, query,
                api_key=self.api_key, usage_sink=embedding_usage,
            )
        finally:
            self._accumulate_embedding_usage(embedding_usage)
        logger.debug("Qwen Live: grounding lookup result (%d chars): %r", len(result_text), result_text)

        # Qwen goes on to answer by itself; no response.create is needed.
        await self._send_qwen({
            "type": "session.item.create",
            "item": {"type": "function_call_output", "call_id": call_id, "output": result_text},
        })

    def _record_usage(self, event: dict[str, Any]) -> None:
        """Keep the latest usage: Qwen reports session totals, not increments."""
        seconds = (event.get("usage") or {}).get("active_seconds")
        if seconds is not None:
            self._set_realtime_media_usage("qwen", self._realtime_model, "audio_seconds", seconds)

    async def _map_qwen_event(self, event: dict[str, Any]) -> None:
        etype = event.get("type")
        if etype in ("session.output_audio.delta", "session.output_transcript.delta"):
            await self._handle_output(event)
        elif etype == "session.input_transcript.delta":
            self._handle_input_transcript(event)
        elif etype == "session.event":
            inner = event.get("event") or {}
            item = inner.get("item") or {}
            if inner.get("type") == "response.output_item.done" and item.get("type") == "function_call":
                await self._handle_function_call(item)
        elif etype == "session.usage.updated":
            self._record_usage(event)
        elif etype == "session.closed":
            self._record_usage(event)
            self.is_connected = False
            logger.info("Qwen Live: session closed (reason=%s)", event.get("reason"))
            await self._send_client({
                "type": "error", "message": f"Qwen Live session ended: {event.get('reason')}",
            })
        elif etype == "error":
            message = (event.get("error") or {}).get("message")
            logger.error("Qwen Live error: %s", event.get("error"))
            await self._send_client({"type": "error", "message": message or "Qwen Live error"})
        else:
            logger.debug("Qwen Live: %s", etype)

    async def _qwen_loop(self) -> None:
        assert self._qwen_ws is not None
        try:
            while self.is_connected:
                timeout = None
                if self._turn_deadline is not None:
                    timeout = max(0.001, self._turn_deadline - time.monotonic())
                try:
                    msg = await self._qwen_ws.receive(timeout=timeout)
                except TimeoutError:
                    msg = None
                if self._turn_deadline is not None and time.monotonic() >= self._turn_deadline:
                    await self._finish_turn()
                if msg is None:
                    continue
                if msg.type == aiohttp.WSMsgType.TEXT:
                    await self._map_qwen_event(json.loads(msg.data))
                elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                    break
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    logger.error("Qwen WS error: %s", self._qwen_ws.exception())
                    break
        except Exception as e:
            logger.error("Qwen receive loop error: %s", e, exc_info=True)
            await self._send_client({"type": "error", "message": str(e)})
        finally:
            self.is_connected = False
            if not self._discarding_reply:
                # The session ended mid-turn: still show what the user said.
                await self._send_transcription(self._pending_user_message)

    async def run(self) -> None:
        await self.websocket.accept()
        self.is_connected = True

        if not await self._connect_qwen():
            self.is_connected = False
            return

        await self._send_client({
            "type": "connected",
            "adapter": self.adapter_name,
            "session_id": self.orbit_session_id,
            "audio_format": "pcm",
            "sample_rate": QWEN_OUTPUT_SAMPLE_RATE,
            "mode": "qwen_live",
            "realtime_model": self._realtime_model,
        })

        self._client_task = asyncio.create_task(self._client_loop())
        self._qwen_task = asyncio.create_task(self._qwen_loop())
        await self._run_until_either(self._client_task, self._qwen_task)

    async def _close_qwen_session(self) -> None:
        """End the session and read its final usage; updates only come every 5 seconds."""
        if not self._qwen_ws or self._qwen_ws.closed:
            return
        try:
            async with asyncio.timeout(CLOSE_TIMEOUT_SECONDS):
                await self._send_qwen({"type": "session.close"})
                while True:
                    event = await self._qwen_ws.receive_json()
                    self._record_usage(event)
                    if event.get("type") == "session.closed":
                        return
        except Exception as e:  # noqa: BLE001 - best-effort; the last usage update still stands
            logger.debug("Qwen Live did not confirm session close: %s", e)

    async def cleanup(self) -> None:
        self.is_connected = False

        # A caller who hangs up right after the answer leaves a finished turn behind.
        if self._pending_assistant_text:
            await self._persist_turn()

        await self._close_qwen_session()
        await self._flush_realtime_usage()

        if self._http_session:
            try:
                await self._http_session.close()
            except Exception as e:  # noqa: BLE001 - best-effort http session cleanup
                logger.debug("Error closing aiohttp session: %s", e)
        self._qwen_ws = None
        self._http_session = None
        logger.debug("Qwen Live handler cleanup complete (adapter=%s)", self.adapter_name)
