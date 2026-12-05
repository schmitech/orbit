"""
Atlas Cloud image generation service.

Atlas Cloud serves image models as asynchronous prediction jobs (not the
OpenAI images endpoint); see ``providers/atlascloud_media.py``. Model ids are
listed at https://api.atlascloud.ai/api/v1/models (type ``Image``).
"""

import asyncio
import logging
import time
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

from ...connection import RetryHandler
from ...providers.atlascloud_media import (
    DEFAULT_API_BASE,
    DEFAULT_POLL_INTERVAL_SECONDS,
    RETRYABLE_ERRORS,
    AtlasCloudMediaClient,
)
from ...services import ImageGenerationService

logger = logging.getLogger(__name__)

_URL_IMAGE_FORMATS = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg", "webp": "webp", "gif": "gif"}


class AtlasCloudImageService(ImageGenerationService):
    """Atlas Cloud image generation via the async prediction API."""

    DEFAULT_IMAGE_MODEL = "openai/gpt-image-2.5-sunburst/text-to-image"

    def __init__(self, config: dict[str, Any]):
        super().__init__(config, "atlascloud")
        provider_config = self._extract_provider_config()

        self.api_key = self._resolve_api_key("ATLASCLOUD_API_KEY")
        if not self.api_key:
            raise ValueError(
                "Atlas Cloud API key is required. "
                "Set ATLASCLOUD_API_KEY environment variable or provide in configuration."
            )

        self.api_base = provider_config.get("api_base") or DEFAULT_API_BASE
        self.model = provider_config.get("model", self.DEFAULT_IMAGE_MODEL)
        self.size = provider_config.get("size")
        self.aspect_ratio = provider_config.get("aspect_ratio")
        self.quality = provider_config.get("quality")
        # Input fields differ per model (see each model's schema); anything here
        # is forwarded as-is, but only when the configured default model is used.
        self.extra_params = provider_config.get("params") or {}
        self.poll_interval = provider_config.get("poll_interval_seconds", DEFAULT_POLL_INTERVAL_SECONDS)

        timeout_config = self._get_timeout_config(default_connect=15000)
        self._timeout_seconds = timeout_config["total"] / 1000
        self._connect_timeout_seconds = timeout_config["connect"] / 1000
        retry_config = self._get_retry_config()
        self.retry_handler = RetryHandler(
            max_retries=retry_config["max_retries"],
            initial_wait_ms=retry_config["initial_wait_ms"],
            max_wait_ms=retry_config["max_wait_ms"],
            exponential_base=retry_config["exponential_base"],
            enabled=retry_config["enabled"],
            retry_on=RETRYABLE_ERRORS,
        )
        self.client: AtlasCloudMediaClient | None = None
        self._init_lock = asyncio.Lock()

    async def initialize(self) -> bool:
        async with self._init_lock:
            if self.initialized:
                return True

            try:
                self.client = AtlasCloudMediaClient(
                    self.api_key,
                    self.api_base,
                    self._timeout_seconds,
                    self.poll_interval,
                    connect_timeout_seconds=self._connect_timeout_seconds,
                )
                self.initialized = True
                logger.debug(f"Initialized Atlas Cloud image generation service with model {self.model}")
                return True
            except Exception as e:  # noqa: BLE001 - provider boundary fallback
                logger.error(f"Failed to initialize Atlas Cloud image generation service: {e}")
                return False

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()
        self.client = None
        self.initialized = False

    async def verify_connection(self) -> bool:
        if not self.initialized:
            if not await self.initialize():
                return False

        try:
            models = await self.client.list_models()
            return any(m.get("model") == self.model for m in models)
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"Atlas Cloud image generation connection verification failed: {e}")
            return False

    async def generate_image(self, prompt: str, **kwargs) -> dict[str, Any]:
        if not self.initialized:
            if not await self.initialize():
                raise ValueError("Failed to initialize Atlas Cloud image generation service")

        overrides = dict(kwargs)
        model = overrides.pop("model", None) or self.model
        deadline = time.monotonic() + self._timeout_seconds

        # Provider-level ``params`` are model-specific, so they only apply to the
        # configured default model. Remaining kwargs (e.g. extra keys on an
        # allowed_image_models entry) are forwarded as request fields.
        body = {
            **(self.extra_params if model == self.model else {}),
            "size": self.size,
            "aspect_ratio": self.aspect_ratio,
            "quality": self.quality,
            **overrides,
            "model": model,
            "prompt": prompt,
        }
        body = {k: v for k, v in body.items() if v is not None}

        try:
            prediction_id = await asyncio.wait_for(
                self.client.submit("generateImage", body),
                timeout=max(deadline - time.monotonic(), 0),
            )
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            raise ValueError(f"Atlas Cloud image submission failed: {e}") from e

        async def _finish() -> dict[str, Any]:
            outputs = await self.client.wait_for_outputs(prediction_id, deadline)
            image_bytes, content_type = await self.client.download(outputs[0])
            return {
                "image_bytes": image_bytes,
                "format": _image_format(content_type, outputs[0]),
                "revised_prompt": None,
                "usage": None,
            }

        # Retries (polling/download) act on the same prediction id, so they
        # never resubmit a chargeable job.
        return await asyncio.wait_for(
            self.retry_handler.execute_with_retry(
                _finish,
                error_message="Atlas Cloud image generation failed",
            ),
            timeout=max(deadline - time.monotonic(), 0),
        )


def _image_format(content_type: str | None, url: str) -> str:
    """Image format from the Content-Type, else the URL's extension, else png."""
    if content_type and content_type.startswith("image/"):
        return content_type.split("/", 1)[1].split(";", 1)[0]
    suffix = PurePosixPath(urlparse(url).path).suffix.lstrip(".").lower()
    return _URL_IMAGE_FORMATS.get(suffix, "png")
