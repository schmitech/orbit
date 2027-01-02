"""
Base classes for all AI services.

This module provides the foundational abstract classes that all AI services
inherit from, enabling a unified architecture across embeddings, inference,
moderation, reranking, vision, and audio services.
"""

from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Optional, TypeVar, Generic
import logging
import sys
from enum import Enum

# Ensure module has consistent identity regardless of import path
sys.modules.setdefault('ai_services.base', sys.modules[__name__])
sys.modules.setdefault('server.ai_services.base', sys.modules[__name__])

T = TypeVar('T')


async def verify_connection_via(
    logger: logging.Logger,
    probe: Callable[[], Awaitable[bool]],
    *,
    provider: str,
) -> bool:
    """
    Run a provider's connection probe inside the common try/log/return-bool
    shell that most `verify_connection` implementations re-derive by hand.

    `probe` does the actual provider-specific check — listing models, a
    minimal completion request, validating config, falling back between
    multiple strategies, whatever that provider needs — and returns its own
    bool, including any of its own debug/error logging for expected negative
    results. This function only owns the exception boundary: on any
    exception from `probe`, log it at ERROR and return False rather than
    letting it propagate.
    """
    try:
        return await probe()
    except Exception as e:  # noqa: BLE001 - provider boundary fallback
        logger.error(f"{provider} connection verification failed: {e!s}")
        return False


class ServiceType(Enum):
    """Enumeration of supported AI service types."""
    EMBEDDING = "embedding"
    INFERENCE = "inference"
    MODERATION = "moderation"
    RERANKING = "reranking"
    VISION = "vision"
    OCR = "ocr"
    AUDIO = "audio"
    SPEECH_TO_SPEECH = "speech_to_speech"
    IMAGE_GENERATION = "image_generation"
    VIDEO_GENERATION = "video_generation"
    DECISION = "decision"


class AIService(ABC, Generic[T]):
    """
    Base class for all AI services.

    This class provides the common interface and lifecycle management
    for all AI services in the Orbit system.

    Attributes:
        config: Configuration dictionary for the service
        service_type: Type of AI service (embedding, inference, etc.)
        logger: Logger instance for this service
        initialized: Whether the service has been initialized
    """

    def __init__(self, config: dict[str, Any], service_type: ServiceType):
        """
        Initialize the AI service.

        Args:
            config: Configuration dictionary for the service
            service_type: Type of AI service
        """
        self.config = config
        self.service_type = service_type
        self.logger = logging.getLogger(f"{__name__}.{self.__class__.__name__}")
        self.initialized = False

    @abstractmethod
    async def initialize(self) -> bool:
        """
        Initialize the service and establish any necessary connections.

        Returns:
            True if initialization was successful, False otherwise
        """
        pass

    @abstractmethod
    async def close(self) -> None:
        """
        Close the service and release any resources.

        This should clean up connections, sessions, and any other
        resources held by the service.
        """
        pass

    @abstractmethod
    async def verify_connection(self) -> bool:
        """
        Verify the connection to the service.

        Returns:
            True if the connection is working, False otherwise
        """
        pass


class ProviderAIService(AIService[T]):
    """
    Base class for provider-specific AI services.

    This class extends AIService with provider-specific functionality
    such as API key management, base URL configuration, and client initialization.

    Attributes:
        provider_name: Name of the provider (e.g., 'openai', 'anthropic')
        api_key: API key for the provider
        base_url: Base URL for API requests
        model: Model identifier
        endpoint: API endpoint path
        client: Client instance for API communication
    """

    def __init__(
        self,
        config: dict[str, Any],
        service_type: ServiceType,
        provider_name: str
    ):
        """
        Initialize the provider-specific AI service.

        Args:
            config: Configuration dictionary for the service
            service_type: Type of AI service
            provider_name: Name of the provider
        """
        super().__init__(config, service_type)
        self.provider_name = provider_name
        self.api_key: Optional[str] = None
        self.base_url: Optional[str] = None
        self.model: Optional[str] = None
        self.endpoint: Optional[str] = None
        self.client: Optional[Any] = None
        self._provider_config_cache: Optional[dict[str, Any]] = None

    def _extract_provider_config(self) -> dict[str, Any]:
        """
        Extract provider-specific configuration from the config dictionary.

        This method looks for configuration in the following locations:
        1. For AUDIO services (split TTS/STT config from tts.yaml and stt.yaml):
           a. config['tts_providers'][provider_name]
           b. config['stt_providers'][provider_name]
           - Configs are merged with TTS taking precedence over STT
        2. For other services:
           a. config[service_type.value + 's'][provider_name] (plural form, e.g., 'embeddings')
           b. config[service_type.value][provider_name] (singular form, e.g., 'inference')
           c. config[provider_name] (fallback)

        Returns:
            Provider-specific configuration dictionary
        """
        if self._provider_config_cache is not None:
            return self._provider_config_cache
        self._provider_config_cache = self._compute_provider_config()
        return self._provider_config_cache

    def _compute_provider_config(self) -> dict[str, Any]:
        # Some service types' config section name doesn't match the naive
        # plural of their ServiceType.value (e.g. reranking -> 'rerankers',
        # not 'rerankings'); such services set config_section_key to point
        # directly at their real top-level config key.
        config_section_key = getattr(self, 'config_section_key', None)
        if config_section_key:
            provider_config = self.config.get(config_section_key, {}).get(self.provider_name, {})
            if provider_config:
                return provider_config

        # Try plural form first (e.g., 'embeddings', 'moderators')
        service_key_plural = self.service_type.value + 's'
        service_config_plural = self.config.get(service_key_plural, {})
        provider_config = service_config_plural.get(self.provider_name, {})

        # Try singular form if plural didn't work (e.g., 'inference')
        if not provider_config:
            service_config = self.config.get(self.service_type.value, {})
            provider_config = service_config.get(self.provider_name, {})

        # Fallback to top-level provider config
        if not provider_config:
            provider_config = self.config.get(self.provider_name, {})

        return provider_config

    def _resolve_api_key(self, env_var_name: str, config_key: str = 'api_key') -> Optional[str]:
        """
        Resolve API key from environment variable or configuration.

        The resolution order is:
        1. Environment variable (if set)
        2. Config value (if present and not a template)
        3. Resolve template if config contains ${VAR_NAME}

        Args:
            env_var_name: Name of the environment variable to check
            config_key: Key in the config dictionary (default: 'api_key')

        Returns:
            Resolved API key or None if not found
        """
        import os

        # First try environment variable
        api_key = os.environ.get(env_var_name)
        if api_key:
            return api_key

        return self._configured_api_key(config_key)

    def _configured_api_key(self, config_key: str = 'api_key') -> str | None:
        """Return the API key set in the provider's configuration, resolving a ${VAR_NAME} template."""
        import os

        provider_config = self._extract_provider_config()
        config_value = provider_config.get(config_key)

        if not config_value:
            return None

        # If it's a template like ${ENV_VAR}, resolve it
        if isinstance(config_value, str) and config_value.startswith('${') and config_value.endswith('}'):
            env_var = config_value[2:-1]  # Remove ${ and }
            return os.environ.get(env_var)

        return config_value

    def _get_base_url(self, default_url: str) -> str:
        """
        Get base URL from configuration or use default.

        Args:
            default_url: Default URL to use if not configured

        Returns:
            Base URL for API requests
        """
        provider_config = self._extract_provider_config()
        # Accept both keys: most providers use 'base_url', but some config
        # sections (e.g. rerankers.yaml's openai/anthropic entries) use
        # 'api_base' to match the reranking services that read it directly.
        return provider_config.get('base_url') or provider_config.get('api_base') or default_url

    def _get_model(self, default_model: Optional[str] = None) -> Optional[str]:
        """
        Get model identifier from configuration.

        Args:
            default_model: Default model to use if not configured

        Returns:
            Model identifier
        """
        provider_config = self._extract_provider_config()
        return provider_config.get('model', default_model)

    def _get_endpoint(self, default_endpoint: str) -> str:
        """
        Get API endpoint from configuration or use default.

        This supports configurable endpoints for easy API version updates.

        Args:
            default_endpoint: Default endpoint to use if not configured

        Returns:
            API endpoint path
        """
        provider_config = self._extract_provider_config()

        # Check for endpoint in configuration
        endpoint = provider_config.get('endpoint')
        if endpoint:
            return endpoint

        # Check for endpoints dictionary (for multiple endpoints)
        endpoints = provider_config.get('endpoints', {})
        if endpoints and self.service_type:
            # Try to get service-specific endpoint
            service_endpoint = endpoints.get(self.service_type.value)
            if service_endpoint:
                return service_endpoint

        # Use default endpoint
        return default_endpoint

    def _get_timeout_config(
        self,
        default_connect: int = 10000,
        default_total: int = 60000,
        default_warmup: int = 45000,
    ) -> dict[str, int]:
        """
        Get timeout configuration from provider config.

        Args:
            default_connect: Default connect timeout (ms) if not configured.
            default_total: Default total timeout (ms) if not configured.
            default_warmup: Default warmup timeout (ms) if not configured.

        Returns:
            Dictionary with timeout settings (connect, total, warmup)
        """
        provider_config = self._extract_provider_config()
        timeout_config = provider_config.get('timeout', {})

        return {
            'connect': timeout_config.get('connect', default_connect),
            'total': timeout_config.get('total', default_total),
            'warmup': timeout_config.get('warmup', default_warmup)
        }

    def _get_retry_config(self, default_enabled: bool = False) -> dict[str, Any]:
        """
        Get retry configuration from provider config.

        Args:
            default_enabled: Default for 'enabled' if not configured.

        Returns:
            Dictionary with retry settings
        """
        provider_config = self._extract_provider_config()
        retry_config = provider_config.get('retry', {})

        return {
            'enabled': retry_config.get('enabled', default_enabled),
            'max_retries': retry_config.get('max_retries', 3),
            'initial_wait_ms': retry_config.get('initial_wait_ms', 1000),
            'max_wait_ms': retry_config.get('max_wait_ms', 30000),
            'exponential_base': retry_config.get('exponential_base', 2)
        }
