"""
OpenRouter inference service implementation using the native OpenRouter SDK.

This implementation uses the official OpenRouter Python SDK for improved
type safety, auto-generated model support, and native async capabilities.

SDK Documentation: https://openrouter.ai/docs/sdks/python/overview
"""

import logging
from collections.abc import AsyncGenerator
from typing import Any

from openrouter import OpenRouter

from ...errors import raise_sanitized
from ...providers.usage_reporting import UsageReportingMixin
from ...services import InferenceService

logger = logging.getLogger(__name__)


class OpenRouterInferenceService(UsageReportingMixin, InferenceService):
    """
    OpenRouter inference service using the native OpenRouter SDK.

    OpenRouter is a unified gateway to 300+ LLM providers with a single API.
    This implementation uses the official SDK for better type safety and
    automatic updates when new models are available.
    """

    def __init__(self, config: dict[str, Any]):
        """Initialize the OpenRouter inference service."""
        # Initialize InferenceService (which extends ProviderAIService)
        super().__init__(config, "openrouter")

        # Get inference-specific configuration
        self.temperature = self._get_temperature(default=0.7)
        self.max_tokens = self._get_max_tokens(default=2048)
        self.top_p = self._get_top_p(default=1.0)

        # Resolve API key
        self.api_key = self._resolve_api_key("OPENROUTER_API_KEY")
        if not self.api_key:
            raise ValueError(
                "OpenRouter API key is required. "
                "Set OPENROUTER_API_KEY environment variable or provide in configuration."
            )

        # Get model from config
        self.model = self._get_model()
        if not self.model:
            raise ValueError("OpenRouter model must be specified in configuration.")

        # Client will be initialized in initialize()
        self.client: OpenRouter | None = None

        logger.debug(f"Configured OpenRouter service with model: {self.model}")

    async def initialize(self) -> bool:
        """Initialize the OpenRouter service."""
        try:
            if self.initialized:
                return True

            # Create OpenRouter client
            self.client = OpenRouter(api_key=self.api_key)

            self.initialized = True
            logger.debug(f"Initialized OpenRouter inference service with model {self.model}")
            return True

        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"Failed to initialize OpenRouter service: {e!s}")
            return False

    async def verify_connection(self) -> bool:
        """Verify connection to OpenRouter."""
        try:
            if not self.client:
                logger.error("OpenRouter client is not initialized.")
                return False

            # Make a minimal test request
            response = await self.client.chat.send_async(
                model=self.model,
                messages=[{"role": "user", "content": "test"}],
                max_tokens=1,
                temperature=0
            )

            if response and response.choices:
                logger.debug("OpenRouter connection verified successfully")
                return True

            return False

        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"OpenRouter connection verification failed: {e!s}")
            return False

    async def close(self) -> None:
        """Close the OpenRouter service and release resources."""
        if self.client:
            # OpenRouter client cleanup if needed
            self.client = None

        self.initialized = False
        logger.debug("Closed OpenRouter service")

    def _prepare_params(self, prompt: str, kwargs: dict) -> dict:
        """Extract and clean parameters for OpenRouter API request."""
        # Pop pipeline internal parameters that shouldn't leak to OpenRouter API
        kwargs.pop('cache_prefix_len', None)

        web_search = kwargs.pop('web_search', False)
        if web_search and 'plugins' not in kwargs:
            kwargs['plugins'] = [{'id': 'web'}]

        messages = kwargs.pop('messages', None) or []
        clean_messages = []
        for msg in messages:
            if isinstance(msg, dict):
                role = msg.get("role", "user")
                content = msg.get("content", "")
                if content is None:
                    content = ""
                elif not isinstance(content, (str, list, dict)):
                    content = str(content)
                # Some upstream providers (e.g. Google AI Studio) reject empty
                # message parts with a generic 400 INVALID_ARGUMENT, so drop them.
                if isinstance(content, list):
                    content = [
                        part for part in content
                        if not (
                            isinstance(part, dict)
                            and part.get("type") == "text"
                            and not (part.get("text") or "").strip()
                        )
                    ]
                if not content or (isinstance(content, str) and not content.strip()):
                    logger.debug(f"Dropping empty '{role}' message before OpenRouter request")
                    continue
                clean_messages.append({"role": role, "content": content})
        if not clean_messages:
            if not prompt or not prompt.strip():
                raise ValueError("OpenRouter request has no non-empty messages or prompt to send.")
            clean_messages = [{"role": "user", "content": prompt}]
        messages = clean_messages

        params = {
            "model": self.model,
            "messages": messages,
            "temperature": kwargs.pop('temperature', self.temperature),
            "max_tokens": kwargs.pop('max_tokens', self.max_tokens),
            "top_p": kwargs.pop('top_p', self.top_p),
        }
        params.update(kwargs)
        return params

    async def generate(self, prompt: str, **kwargs) -> str:
        """Generate response using OpenRouter."""
        usage_sink = self._take_usage_sink(kwargs)
        if not self.initialized:
            await self.initialize()

        params = None
        try:
            params = self._prepare_params(prompt, kwargs)
            response = await self.client.chat.send_async(**params)

            usage = getattr(response, "usage", None)
            if usage is not None:
                self._report_usage(
                    usage_sink,
                    getattr(usage, "prompt_tokens", None),
                    getattr(usage, "completion_tokens", None),
                )

            content = response.choices[0].message.content
            if content:
                # Filter out specific model artifacts
                content = content.replace("<|begin_of_box|>", "").replace("<|end_of_box|>", "")

            return content

        except Exception as e:
            self._handle_error(e, "text generation", params)
            raise

    async def generate_stream(self, prompt: str, **kwargs) -> AsyncGenerator[str, None]:
        """Generate streaming response using OpenRouter."""
        usage_sink = self._take_usage_sink(kwargs)
        if not self.initialized:
            await self.initialize()

        params = None
        try:
            params = self._prepare_params(prompt, kwargs)
            params['stream'] = True
            stream = await self.client.chat.send_async(**params)

            async for event in stream:
                # OpenRouter delivers mid-stream failures as a normal SSE data
                # chunk carrying an `error` field (the HTTP response already
                # started with 200), not as a raised exception - so it must be
                # checked explicitly on every chunk.
                error = getattr(event, "error", None)
                if error is not None:
                    raise RuntimeError(f"OpenRouter stream error {error.code}: {error.message}")

                if event.choices and event.choices[0].delta.content:
                    yield event.choices[0].delta.content

                usage = getattr(event, "usage", None)
                if usage is not None:
                    self._report_usage(
                        usage_sink,
                        getattr(usage, "prompt_tokens", None),
                        getattr(usage, "completion_tokens", None),
                    )

        except Exception as e:  # noqa: BLE001 - normalize provider failures
            self._handle_error(e, "streaming generation", params)

    @staticmethod
    def _summarize_request(params: dict | None) -> str:
        """Describe a request's shape for logs without including message content."""
        if not params:
            return "unavailable"
        messages = []
        for msg in params.get("messages", []):
            content = msg.get("content")
            if isinstance(content, str):
                shape = f"str[{len(content)}]"
            elif isinstance(content, list):
                part_types = [p.get("type", "?") if isinstance(p, dict) else type(p).__name__ for p in content]
                shape = f"list{part_types}"
            else:
                shape = type(content).__name__
            messages.append(f"{msg.get('role')}:{shape}")
        extra = sorted(k for k in params if k not in ("model", "messages", "temperature", "max_tokens", "top_p"))
        return (
            f"model={params.get('model')} max_tokens={params.get('max_tokens')} "
            f"temperature={params.get('temperature')} top_p={params.get('top_p')} "
            f"messages=[{', '.join(messages)}] extra_params={extra}"
        )

    def _handle_error(self, error: Exception, operation: str, params: dict | None = None) -> None:
        """Handle OpenRouter API errors with appropriate logging."""
        details = ""
        body = getattr(error, "body", None)
        if not body and hasattr(error, "raw_response"):
            raw_resp = error.raw_response
            try:
                body = getattr(raw_resp, "text", None)
            except Exception:  # noqa: BLE001 - provider boundary fallback
                body = None
        if body:
            details = f" - Raw response: {body}"
        logger.error(f"OpenRouter error during {operation}: {error!s}{details}")
        logger.error(f"OpenRouter failed request shape: {self._summarize_request(params)}")
        raise_sanitized(error, provider="openrouter", operation=operation)
