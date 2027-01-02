"""
OpenAI-compatible base class for providers that implement OpenAI-compatible APIs.

This module provides a unified base class for all providers that offer OpenAI-compatible
APIs (Groq, Mistral, DeepSeek, Fireworks, Perplexity, Together, OpenRouter, xAI).

These providers use the same API structure as OpenAI but with different:
- Base URLs
- API key environment variables
- Model names
- Some minor parameter variations
"""

from typing import Any
from urllib.parse import urlparse
import asyncio
from openai import AsyncOpenAI
import httpx
import logging

from ..base import ProviderAIService, ServiceType, verify_connection_via
from ..connection import RetryHandler
from ..errors import ErrorCategory, log_and_raise_sanitized



logger = logging.getLogger(__name__)
class OpenAICompatibleBaseService(ProviderAIService):
    """
    Base class for all OpenAI-compatible services.

    This class consolidates:
    - API key resolution and validation (provider-specific)
    - AsyncOpenAI client initialization pointing to provider's API
    - Base URL configuration (provider-specific)
    - Connection verification
    - Common error handling patterns

    Providers using this base class:
    - Groq
    - Mistral
    - DeepSeek
    - Fireworks
    - Perplexity
    - Together
    - OpenRouter
    - xAI (Grok)
    """

    # Default base URLs for known providers
    # These can be overridden in configuration
    DEFAULT_BASE_URLS = {
        "groq": "https://api.groq.com/openai/v1",
        "mistral": "https://api.mistral.ai/v1",
        "deepseek": "https://api.deepseek.com/v1",
        "fireworks": "https://api.fireworks.ai/inference/v1",
        "perplexity": "https://api.perplexity.ai",
        "together": "https://api.together.xyz/v1",
        "openrouter": "https://openrouter.ai/api/v1",
        "xai": "https://api.x.ai/v1",
        "cohere": "https://api.cohere.ai/compatibility/v1",
        "cerebras": "https://api.cerebras.ai/v1",
        "deepinfra": "https://api.deepinfra.com/v1/openai",
        "lmstudio": "http://localhost:1234/v1",
        "sglang": "http://localhost:30000/v1",
        "moonshot": "https://api.moonshot.cn/v1",
        "minimax": "https://api.minimax.chat/v1",
        "nearai": "https://cloud-api.near.ai/v1",
        "nebius": "https://api.studio.nebius.ai/v1",
        "venice": "https://api.venice.ai/api/v1",
        "scaleway": "https://api.scaleway.ai/v1",
        "fugu": "https://api.sakana.ai/v1",
        "cheaperinference": "https://api.cheaperinference.com/v1",
        "atlascloud": "https://api.atlascloud.ai/v1",
        "martllm": "https://api.martllm.com/v1",
    }

    # Default API key environment variable names
    API_KEY_ENV_VARS = {
        "groq": "GROQ_API_KEY",
        "mistral": "MISTRAL_API_KEY",
        "deepseek": "DEEPSEEK_API_KEY",
        "fireworks": "FIREWORKS_API_KEY",
        "perplexity": "PERPLEXITY_API_KEY",
        "together": "TOGETHER_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
        "xai": "XAI_API_KEY",
        "cohere": "COHERE_API_KEY",
        "cerebras": "CEREBRAS_API_KEY",
        "deepinfra": "DEEPINFRA_API_KEY",
        "lmstudio": "LMSTUDIO_API_KEY",
        "sglang": "SGLANG_API_KEY",
        "moonshot": "MOONSHOT_API_KEY",
        "minimax": "MINIMAX_API_KEY",
        "nearai": "NEARAI_API_KEY",
        "nebius": "NEBIUS_API_KEY",
        "venice": "VENICE_API_KEY",
        "scaleway": "SCALEWAY_API_KEY",
        "fugu": "FUGU_API_KEY",
        "cheaperinference": "CHEAPERINFERENCE_API_KEY",
        "atlascloud": "ATLASCLOUD_API_KEY",
        "martllm": "MARTLLM_API_KEY",
    }

    def __init__(
        self,
        config: dict[str, Any],
        service_type: ServiceType,
        provider_name: str
    ):
        """
        Initialize the OpenAI-compatible base service.

        Args:
            config: Configuration dictionary
            service_type: Type of AI service
            provider_name: Name of the provider (groq, mistral, etc.)
        """
        super().__init__(config, service_type, provider_name)
        self._setup_openai_compatible_config()

    def _reset_connection_state(self) -> None:
        """Reset verification state for a new or rebuilt client lifecycle."""
        self.connection_verified = False
        self._verification_attempted = False
        self._verification_inflight = False

    def _default_base_url(self) -> str:
        """Return the provider's own endpoint, used when the configuration sets none."""
        return self.DEFAULT_BASE_URLS.get(
            self.provider_name,
            f"https://api.{self.provider_name}.com/v1"
        )

    def _resolve_api_key(self, env_var_name: str, config_key: str = 'api_key') -> str | None:
        """
        Resolve the API key, preferring the configured one on a custom endpoint.

        The environment variable holds the key of the provider's own endpoint, so a
        key configured next to another base URL must not be replaced by it. That
        includes a key that is set but empty, which is what the config loader makes
        of a ${VAR_NAME} whose variable is missing. Only an absent or null key falls
        back to the environment variable.
        """
        default_base_url = self._default_base_url()
        if self._get_base_url(default_base_url).rstrip('/') != default_base_url.rstrip('/'):
            configured_key = self._configured_api_key(config_key)
            if configured_key:
                return configured_key
            if self._extract_provider_config().get(config_key) is not None:
                logger.warning(
                    "%s has a custom endpoint and its configured %s is empty; not sending %s there. "
                    "Check the variable it refers to, or remove %s to use %s.",
                    self.provider_name, config_key, env_var_name, config_key, env_var_name,
                )
                return None
        return super()._resolve_api_key(env_var_name, config_key)

    def _setup_openai_compatible_config(self) -> None:
        """
        Set up OpenAI-compatible configuration.

        This method:
        1. Resolves the API key from environment or config (provider-specific)
        2. Sets the base URL (provider-specific with default)
        3. Gets the model configuration
        4. Initializes the AsyncOpenAI client pointing to the provider's API
        """
        # Resolve API key using provider-specific environment variable
        api_key_env_var = self.API_KEY_ENV_VARS.get(
            self.provider_name,
            f"{self.provider_name.upper()}_API_KEY"
        )
        self.api_key = self._resolve_api_key(api_key_env_var)

        if not self.api_key:
            raise ValueError(
                f"{self.provider_name.title()} API key is required. "
                f"Set {api_key_env_var} environment variable or provide in configuration. "
                "With a custom endpoint, a configured api_key must not be empty."
            )

        # Get base URL with provider-specific default
        self.base_url = self._get_base_url(self._default_base_url())

        # Get model
        self.model = self._get_model()

        # Get endpoint (optional, some providers may use this)
        self.endpoint = self._get_endpoint("/chat/completions")  # Default for inference

        # Initialize AsyncOpenAI client with optimized httpx settings for streaming.
        # HTTP/2 is optional in httpx and may not be installed in lightweight
        # local deployments, so retain a working HTTP/1.1 client in that case.
        try:
            import h2  # noqa: F401
            http2_enabled = True
        except ImportError:
            http2_enabled = False
            logger.debug("HTTP/2 support is unavailable; using HTTP/1.1 for %s", self.provider_name)
        http_client = httpx.AsyncClient(
            http2=http2_enabled,
            limits=httpx.Limits(
                max_keepalive_connections=20,
                max_connections=100,
                keepalive_expiry=300.0  # Keep connections alive for 5 minutes
            ),
            timeout=httpx.Timeout(60.0, connect=5.0)
        )

        client_kwargs: dict[str, Any] = {
            "api_key": self.api_key,
            "base_url": self.base_url,
            "http_client": http_client,
        }
        if (urlparse(self.base_url).hostname or "").lower() == "api.perplexity.ai":
            client_kwargs["default_headers"] = {"X-Pplx-Integration": "orbit"}

        self.client = AsyncOpenAI(**client_kwargs)

        self._reset_connection_state()

        # Setup retry handler
        retry_config = self._get_retry_config()
        self.retry_handler = RetryHandler(
            max_retries=retry_config['max_retries'],
            initial_wait_ms=retry_config['initial_wait_ms'],
            max_wait_ms=retry_config['max_wait_ms'],
            exponential_base=retry_config['exponential_base'],
            enabled=retry_config['enabled']
        )

        logger.debug(
            f"Configured {self.provider_name.title()} service with model: {self.model}"
        )

    async def initialize(self) -> bool:
        """
        Initialize the OpenAI-compatible service.

        Returns:
            True if initialization was successful, False otherwise
        """
        try:
            if self.client is None:
                logger.warning(
                    "%s client is missing during initialization; rebuilding client",
                    self.provider_name.title(),
                )
                self._setup_openai_compatible_config()
                self.initialized = False

            if self.initialized:
                return True

            self.initialized = True

            if not self._verification_attempted:
                self._verification_attempted = True
                self._verification_inflight = True
                try:
                    asyncio.create_task(self._run_connection_verification())
                except RuntimeError:
                    await self._run_connection_verification()
            else:
                logger.debug(
                    "Skipping %s verification; already attempted during this lifecycle",
                    self.provider_name,
                )

            suffix = (
                "" if self.connection_verified
                else " (verification running asynchronously)" if self._verification_inflight
                else " (verification skipped or failed)"
            )
            logger.debug(
                f"Initialized {self.provider_name.title()} "
                f"{self.service_type.value} service with model {self.model}{suffix}"
            )
            return True
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(
                f"Failed to initialize {self.provider_name.title()} service: {e!s}"
            )
            return False

    async def verify_connection(self) -> bool:
        """
        Verify connection to the OpenAI-compatible provider.

        Note: Not all providers support the /models endpoint, so we use a simple
        test request if listing models fails.

        Returns:
            True if the connection is working, False otherwise
        """
        async def _probe() -> bool:
            # Check if client is initialized
            if not self.client:
                logger.error(
                    f"{self.provider_name.title()} client is not initialized. Cannot verify connection."
                )
                return False

            # Try to list models (some providers support this)
            try:
                await self.client.models.list()
                logger.debug(
                    f"{self.provider_name.title()} connection verified successfully"
                )
                return True
            except Exception:  # noqa: BLE001 - provider boundary fallback
                # If models endpoint doesn't work, try a minimal test request
                logger.debug(
                    f"{self.provider_name.title()} models endpoint not available, "
                    f"trying test request"
                )

                # Make a minimal test request
                response = await self.client.chat.completions.create(
                    model=self.model,
                    messages=[{"role": "user", "content": "test"}],
                    max_tokens=1,
                    temperature=0
                )

                if response and response.choices:
                    logger.debug(
                        f"{self.provider_name.title()} connection verified via test request"
                    )
                    return True

                return False

        return await verify_connection_via(logger, _probe, provider=self.provider_name.title())

    async def _run_connection_verification(self) -> None:
        """Run connection verification without blocking the caller."""
        try:
            self.connection_verified = await self.verify_connection()
            if self.connection_verified:
                logger.debug(
                    "%s verification completed successfully (async)",
                    self.provider_name.title(),
                )
            else:
                logger.debug(
                    "%s verification completed with negative result (async)",
                    self.provider_name.title(),
                )
        except Exception as verify_error:  # noqa: BLE001 - provider boundary fallback
            self.connection_verified = False
            logger.warning(
                "%s verification raised an exception; continuing without health check: %s",
                self.provider_name.title(),
                str(verify_error),
            )
        finally:
            self._verification_inflight = False

    async def close(self) -> None:
        """
        Close the OpenAI-compatible service and release resources.
        """
        if self.client:
            await self.client.close()
            self.client = None

        self.initialized = False
        self._reset_connection_state()
        logger.debug(f"Closed {self.provider_name.title()} service")

    def _get_max_tokens(self, default: int = 2000) -> int:
        """
        Get max_tokens configuration.

        Args:
            default: Default value if not configured

        Returns:
            Maximum number of tokens
        """
        provider_config = self._extract_provider_config()
        return provider_config.get('max_tokens', default)

    def _get_temperature(self, default: float = 0.7) -> float:
        """
        Get temperature configuration.

        Args:
            default: Default value if not configured

        Returns:
            Temperature value
        """
        provider_config = self._extract_provider_config()
        return provider_config.get('temperature', default)

    def _get_top_p(self, default: float = 1.0) -> float:
        """
        Get top_p configuration.

        Args:
            default: Default value if not configured

        Returns:
            Top P value
        """
        provider_config = self._extract_provider_config()
        return provider_config.get('top_p', default)

    def _supports_reasoning_effort(self) -> bool:
        """
        Return whether the current model supports the reasoning_effort parameter.

        Default True: most OpenAI-compatible providers host a wide range of
        models under one API with no reliable way to tell reasoning-capable
        ones apart generically, so it's the caller's responsibility to only
        set this for a reasoning-capable model (e.g. gpt-oss, DeepSeek-R1,
        Qwen3 thinking variants). Providers whose models do need gating by
        name (OpenAI, Mistral, xAI) override this with their own prefix table.
        """
        return True

    def _resolve_reasoning_effort(self, kwargs: dict[str, Any]) -> Any:
        """
        Resolve the reasoning effort level for the current request, popping it
        out of ``kwargs`` so it never leaks into the raw chat.completions params.

        Accepts either the native ``reasoning_effort`` kwarg or the
        provider-agnostic ``effort`` override (shared with allowed_models
        overrides), falling back to the same keys in inference.yaml. Returns
        None when ``_supports_reasoning_effort()`` says the current model
        doesn't support it.
        """
        if not self._supports_reasoning_effort():
            kwargs.pop("reasoning_effort", None)
            kwargs.pop("effort", None)
            return None

        reasoning_effort = kwargs.pop("reasoning_effort", None)
        if reasoning_effort is None:
            reasoning_effort = kwargs.pop("effort", None)
        if reasoning_effort is None:
            provider_config = self._extract_provider_config()
            reasoning_effort = provider_config.get("reasoning_effort") or provider_config.get("effort")
        return reasoning_effort

    @staticmethod
    def _build_messages(prompt: str, kwargs: dict[str, Any]) -> list[dict[str, Any]]:
        """
        Pop 'messages' from kwargs if present, else derive it from prompt.

        Return type is list[dict[str, Any]], not list[dict[str, str]]: an
        explicit 'messages' kwarg passed by a caller may carry non-string
        content (e.g. multimodal content-block lists), so the value type
        must not be narrowed to str.
        """
        messages = kwargs.pop('messages', None)
        if messages is not None:
            return messages

        if "\nUser:" in prompt and "Assistant:" in prompt:
            parts = prompt.split("\nUser:", 1)
            if len(parts) == 2:
                system_part = parts[0].strip()
                user_part = parts[1].replace("Assistant:", "").strip()
                return [
                    {"role": "system", "content": system_part},
                    {"role": "user", "content": user_part},
                ]

        return [{"role": "user", "content": prompt}]

    def _get_batch_size(self, default: int = 10) -> int:
        """
        Get batch size configuration.

        Args:
            default: Default value if not configured

        Returns:
            Batch size
        """
        provider_config = self._extract_provider_config()
        return provider_config.get('batch_size', default)

    def _handle_openai_compatible_error(
        self,
        error: Exception,
        operation: str = "operation"
    ) -> None:
        """
        Handle OpenAI-compatible API errors with appropriate logging.

        Args:
            error: The exception that occurred
            operation: Description of the operation that failed
        """
        # This base serves many providers (groq, mistral, azure_openai, xai, ...),
        # so the fallback branches below must name the provider explicitly —
        # the generic UNEXPECTED default message doesn't mention one at all.
        message = None
        try:
            from openai import (
                APIError,
                APIConnectionError,
                RateLimitError,
                AuthenticationError
            )

            if isinstance(error, AuthenticationError):
                category = ErrorCategory.AUTH
            elif isinstance(error, RateLimitError):
                category = ErrorCategory.RATE_LIMIT
            elif isinstance(error, APIConnectionError):
                category = ErrorCategory.CONNECTION
            elif isinstance(error, APIError):
                category = ErrorCategory.API
            else:
                category = ErrorCategory.UNEXPECTED
                message = "Unexpected error during {operation} with {provider}: {error}"
        except ImportError:
            # If openai exceptions aren't available, fall back to a generic log
            category = ErrorCategory.UNEXPECTED
            message = "Error during {operation} with {provider}: {error}"

        log_and_raise_sanitized(
            logger, error, provider=self.provider_name, operation=operation,
            category=category, message=message,
        )
