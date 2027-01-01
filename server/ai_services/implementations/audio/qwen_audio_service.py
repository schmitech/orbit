"""
Qwen Cloud (Alibaba) audio service implementation.

Provides speech-to-text (qwen-audio-4-asr) and text-to-speech
(qwen-audio-4-tts) through Qwen Cloud's HTTP API.

API Documentation:
    https://docs.qwencloud.com/api-reference/speech-recognition/qwen-audio-asr/http-api
    https://docs.qwencloud.com/api-reference/speech-synthesis/qwen-audio-tts/http-api
"""

import base64
import os
from typing import Any

import httpx

from ...connection import RetryHandler
from ...errors import raise_sanitized
from ...providers.usage_reporting import UsageReportingMixin
from ...services import AudioService

# Audio container -> MIME type used in the base64 data URI.
_MIME_TYPES = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "opus": "audio/opus",
    "ogg": "audio/ogg",
    "flac": "audio/flac",
    "aac": "audio/aac",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "webm": "audio/webm",
}

_MIME_TYPE_FORMATS = {
    "audio/wav": "wav",
    "audio/wave": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/opus": "opus",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
    "audio/aac": "aac",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/webm": "webm",
}

_SPEECH_FORMATS = {"mp3", "wav", "pcm", "opus"}

# Qwen rejects request bodies over 10 MB when audio is sent as base64.
_MAX_BASE64_BYTES = 10 * 1024 * 1024


class QwenAudioService(UsageReportingMixin, AudioService):
    """Qwen Cloud audio service for speech-to-text and text-to-speech."""

    # API keys are region-specific, so api_base must match the key's region.
    DEFAULT_API_BASE = "https://ap-southeast-1.maas.qwencloudapi.com/api/v1"
    STT_ENDPOINT = "/services/aigc/multimodal-generation/generation"
    TTS_ENDPOINT = "/services/audio/tts/SpeechSynthesizer"

    DEFAULT_STT_MODEL = "qwen-audio-4-asr"
    DEFAULT_TTS_MODEL = "qwen-audio-4-tts"
    DEFAULT_TTS_VOICE = "longanhuan_v4"
    DEFAULT_TTS_FORMAT = "mp3"
    DEFAULT_TTS_SAMPLE_RATE = 24000

    def __init__(self, config: dict[str, Any]):
        super().__init__(config, "qwen")

        provider_config = self._extract_provider_config()

        self.api_key = self._resolve_api_key("DASHSCOPE_API_KEY")
        if not self.api_key:
            raise ValueError(
                "Qwen API key is required. Set DASHSCOPE_API_KEY environment variable "
                "or provide it in stt_providers.qwen.api_key or tts_providers.qwen.api_key."
            )

        self.base_url = (provider_config.get("api_base") or self.DEFAULT_API_BASE).rstrip("/")

        self.stt_model = provider_config.get("stt_model") or self.DEFAULT_STT_MODEL
        self.model = self.stt_model
        self.stt_language = provider_config.get("stt_language")

        self.tts_model = provider_config.get("tts_model") or self.DEFAULT_TTS_MODEL
        self.tts_voice = provider_config.get("tts_voice") or self.DEFAULT_TTS_VOICE
        self.tts_format = provider_config.get("tts_format") or self.DEFAULT_TTS_FORMAT
        self.tts_sample_rate = provider_config.get("tts_sample_rate") or self.DEFAULT_TTS_SAMPLE_RATE
        self.tts_language = provider_config.get("tts_language")
        self.tts_speed = provider_config.get("tts_speed")
        self.tts_instructions = provider_config.get("tts_instructions")

        timeout_config = self._get_timeout_config()
        self.timeout = httpx.Timeout(
            timeout_config["total"] / 1000,
            connect=timeout_config["connect"] / 1000,
        )

        retry_config = self._get_retry_config()
        self.retry_handler = RetryHandler(
            max_retries=retry_config["max_retries"],
            initial_wait_ms=retry_config["initial_wait_ms"],
            max_wait_ms=retry_config["max_wait_ms"],
            exponential_base=retry_config["exponential_base"],
            enabled=retry_config["enabled"],
        )
        self.client: httpx.AsyncClient | None = None

    async def initialize(self) -> bool:
        if self.initialized:
            return True

        # The API key is sent per request in _post_json, not as a client default:
        # this client also downloads speech from a storage URL on another host.
        self.client = httpx.AsyncClient(timeout=self.timeout)
        self.initialized = True
        self.logger.debug("Initialized Qwen audio service")
        return True

    async def close(self) -> None:
        if self.client:
            await self.client.aclose()
            self.client = None
        self.initialized = False

    async def verify_connection(self) -> bool:
        if not self.api_key or len(self.api_key) < 10:
            self.logger.error("Invalid Qwen API key")
            return False
        return True

    async def speech_to_text(
        self,
        audio: str | bytes,
        language: str | None = None,
        usage_sink: dict[str, Any] | None = None,
        **kwargs,
    ) -> str:
        """Transcribe up to 5 minutes of audio, given as a file path or bytes."""
        await self.initialize()

        audio_format = self._resolve_audio_format(
            audio,
            kwargs.get("audio_format") or kwargs.get("format"),
            kwargs.get("filename"),
            kwargs.get("mime_type"),
        )
        encoded = base64.b64encode(self._prepare_audio(audio)).decode()
        if len(encoded) > _MAX_BASE64_BYTES:
            raise ValueError("Audio is too large for Qwen speech-to-text (about 7.5 MB maximum).")

        parameters: dict[str, Any] = {"format": audio_format}
        lang = language or self.stt_language
        if lang:
            # Qwen takes bare language codes ("en"), not locales ("en-US").
            parameters["language_hints"] = [lang.lower().replace("_", "-").split("-", 1)[0]]

        payload = {
            "model": kwargs.get("model") or self.stt_model,
            "input": {
                "messages": [{
                    "role": "user",
                    "content": [{
                        "type": "input_audio",
                        "input_audio": {"data": f"data:{_MIME_TYPES[audio_format]};base64,{encoded}"},
                    }],
                }],
            },
            "parameters": parameters,
        }

        try:
            result = await self.retry_handler.execute_with_retry(
                lambda: self._post_json(self.STT_ENDPOINT, payload),
                error_message="Qwen speech-to-text failed",
            )
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            self.logger.error(f"Qwen speech-to-text failed: {e}")
            raise_sanitized(e, provider="qwen", operation="speech-to-text")

        self._report_media_usage(usage_sink, "audio_seconds", (result.get("usage") or {}).get("duration"))
        return result.get("text") or ""

    async def transcribe(
        self,
        audio: str | bytes,
        language: str | None = None,
        usage_sink: dict[str, Any] | None = None,
        **kwargs,
    ) -> str:
        return await self.speech_to_text(audio, language, usage_sink=usage_sink, **kwargs)

    async def text_to_speech(
        self,
        text: str,
        voice: str | None = None,
        format: str | None = None,
        **kwargs,
    ) -> bytes:
        await self.initialize()

        tts_format = (format or self.tts_format).lower()
        if tts_format not in _SPEECH_FORMATS:
            raise ValueError(
                f"Unsupported Qwen TTS format '{tts_format}'. Supported formats: {sorted(_SPEECH_FORMATS)}."
            )

        speech_input = {
            "text": text,
            "voice": voice or self.tts_voice,
            "format": tts_format,
            "sample_rate": self.tts_sample_rate,
            "rate": kwargs.get("speed") or self.tts_speed,
            "instruction": kwargs.get("instructions") or self.tts_instructions,
            "language_hints": [self.tts_language] if self.tts_language else None,
        }
        payload = {
            "model": kwargs.get("model") or self.tts_model,
            "input": {k: v for k, v in speech_input.items() if v is not None},
        }

        try:
            result = await self.retry_handler.execute_with_retry(
                lambda: self._post_json(self.TTS_ENDPOINT, payload),
                error_message="Qwen text-to-speech failed",
            )
            audio_url = result["output"]["audio"]["url"]
            # Retried separately so a failed download doesn't pay for synthesis again.
            return await self.retry_handler.execute_with_retry(
                lambda: self._download(audio_url),
                error_message="Qwen speech download failed",
            )
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            self.logger.error(f"Qwen text-to-speech failed: {e}")
            raise_sanitized(e, provider="qwen", operation="text-to-speech")

    async def translate(
        self,
        audio: str | bytes,
        source_language: str | None = None,
        target_language: str = "en",
        **kwargs,
    ) -> str:
        raise NotImplementedError(
            "Qwen audio transcription does not support translation. "
            "Use another provider for audio translation."
        )

    async def _post_json(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = await self.client.post(
            f"{self.base_url}{endpoint}",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=payload,
        )
        response.raise_for_status()
        return response.json()

    async def _download(self, url: str) -> bytes:
        response = await self.client.get(url)
        response.raise_for_status()
        return response.content

    def _resolve_audio_format(
        self,
        audio: str | bytes,
        audio_format: str | None,
        filename: str | None,
        mime_type: str | None,
    ) -> str:
        """Find the audio container from an explicit format, the file name or the MIME type."""
        if not audio_format:
            filename = filename or (audio if isinstance(audio, str) else "")
            extension = os.path.splitext(filename)[1].lstrip(".").lower()
            if extension in _MIME_TYPES:
                audio_format = extension
            elif mime_type:
                audio_format = _MIME_TYPE_FORMATS.get(mime_type.lower().split(";", 1)[0].strip())

        audio_format = (audio_format or "").lower()
        if audio_format not in _MIME_TYPES:
            raise ValueError(
                "Could not determine a supported audio format for Qwen speech-to-text. "
                f"Pass a filename, mime_type or audio_format for one of: {sorted(_MIME_TYPES)}."
            )
        return audio_format
