"""Tests for the Qwen Cloud audio service, run against a mocked HTTP transport."""

import base64
import json
import os
import sys

import httpx
import pytest

server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(server_dir)

from ai_services.errors import ProviderServiceError
from ai_services.factory import AIServiceFactory
from ai_services.implementations.audio.qwen_audio_service import QwenAudioService
from ai_services.registry import register_audio_services

API_BASE = "https://ap-southeast-1.maas.qwencloudapi.com/api/v1"
AUDIO_URL = "https://storage.example.com/speech.mp3"


def _service(handler, **overrides):
    provider = {"enabled": True, "api_key": "test-key", "retry": {"enabled": False}, **overrides}
    service = QwenAudioService({"stt_providers": {"qwen": provider}, "tts_providers": {"qwen": provider}})
    service.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service.initialized = True
    return service


@pytest.fixture(autouse=True)
def no_env_key(monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)


def _transcript_handler(requests):
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"text": "Hello", "usage": {"duration": 4}})
    return handler


def _speech_handler(requests, download_statuses=(200,)):
    statuses = iter(download_statuses)

    def handler(request):
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"output": {"audio": {"url": AUDIO_URL, "data": ""}}})
        return httpx.Response(next(statuses), content=b"mp3-bytes")
    return handler


def test_registration(monkeypatch):
    monkeypatch.setattr(AIServiceFactory, "_service_registry", {})
    register_audio_services({
        "stt": {"enabled": True},
        "stt_providers": {"qwen": {"enabled": True}},
    })
    assert "qwen" in AIServiceFactory.list_available_services().get("audio", [])


def test_missing_api_key():
    with pytest.raises(ValueError, match="DASHSCOPE_API_KEY"):
        QwenAudioService({"stt_providers": {"qwen": {"enabled": True}}})


@pytest.mark.asyncio
async def test_transcribe_request_and_usage():
    requests, usage = [], {}
    service = _service(_transcript_handler(requests))

    text = await service.transcribe(
        b"audio", language="en-US", filename="voice.MP3", mime_type="audio/mpeg", usage_sink=usage,
    )

    assert text == "Hello"
    assert str(requests[0].url) == f"{API_BASE}/services/aigc/multimodal-generation/generation"
    assert requests[0].headers["Authorization"] == "Bearer test-key"
    encoded = base64.b64encode(b"audio").decode()
    assert json.loads(requests[0].content) == {
        "model": "qwen-audio-4-asr",
        "input": {"messages": [{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": f"data:audio/mpeg;base64,{encoded}"}},
        ]}]},
        "parameters": {"format": "mp3", "language_hints": ["en"]},
    }
    assert usage["usage_unit"] == "audio_seconds"
    assert usage["usage_quantity"] == 4
    assert usage["model"] == "qwen-audio-4-asr"


@pytest.mark.asyncio
async def test_transcribe_file_path_auto_detects_language(tmp_path):
    requests = []
    path = tmp_path / "voice.wav"
    path.write_bytes(b"audio")

    await _service(_transcript_handler(requests)).speech_to_text(str(path))

    assert json.loads(requests[0].content)["parameters"] == {"format": "wav"}


@pytest.mark.asyncio
async def test_transcribe_format_from_mime_type():
    requests = []
    await _service(_transcript_handler(requests)).speech_to_text(b"audio", mime_type="audio/webm;codecs=opus")
    assert json.loads(requests[0].content)["parameters"]["format"] == "webm"


@pytest.mark.asyncio
@pytest.mark.parametrize("audio, kwargs, message", [
    (b"audio", {}, "audio format"),
    (b"audio", {"filename": "notes.txt"}, "audio format"),
    (b"0" * (8 * 1024 * 1024), {"filename": "long.wav"}, "too large"),
])
async def test_transcribe_rejects_unusable_audio_without_a_request(audio, kwargs, message):
    requests = []
    with pytest.raises(ValueError, match=message):
        await _service(_transcript_handler(requests)).speech_to_text(audio, **kwargs)
    assert requests == []


@pytest.mark.asyncio
async def test_speech_request_and_download():
    requests = []
    service = _service(_speech_handler(requests), tts_language="en")

    audio = await service.text_to_speech("Hi", voice="Ethan_v4", format="wav", speed=1.2, usage_sink={})

    assert audio == b"mp3-bytes"
    post, download = requests
    assert str(post.url) == f"{API_BASE}/services/audio/tts/SpeechSynthesizer"
    assert json.loads(post.content) == {
        "model": "qwen-audio-4-tts",
        "input": {
            "text": "Hi", "voice": "Ethan_v4", "format": "wav", "sample_rate": 24000,
            "rate": 1.2, "language_hints": ["en"],
        },
    }
    assert str(download.url) == AUDIO_URL
    # The storage host must never receive the API key.
    assert "Authorization" not in download.headers


@pytest.mark.asyncio
async def test_failed_download_does_not_repeat_synthesis():
    requests = []
    service = _service(
        _speech_handler(requests, download_statuses=(503, 200)),
        retry={"enabled": True, "max_retries": 1, "initial_wait_ms": 1},
    )

    assert await service.text_to_speech("Hi") == b"mp3-bytes"
    assert [r.method for r in requests] == ["POST", "GET", "GET"]


@pytest.mark.asyncio
async def test_unsupported_speech_format():
    with pytest.raises(ValueError, match="Unsupported Qwen TTS format"):
        await _service(_speech_handler([])).text_to_speech("Hi", format="flac")


@pytest.mark.asyncio
async def test_provider_errors_are_sanitized():
    service = _service(lambda request: httpx.Response(401, json={"message": "secret detail"}))
    with pytest.raises(ProviderServiceError) as error:
        await service.speech_to_text(b"audio", filename="voice.wav")
    assert "secret detail" not in str(error.value)
    with pytest.raises(ProviderServiceError):
        await service.text_to_speech("Hi")
