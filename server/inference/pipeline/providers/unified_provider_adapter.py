"""
Unified Provider Adapter

This adapter bridges the new unified AI services architecture with the
existing pipeline LLMProvider interface, allowing the pipeline to use
the new services without breaking changes.
"""

from typing import Any, Optional
from collections.abc import AsyncGenerator
from .llm_provider import LLMProvider

# Import the new unified architecture
from server.ai_services import AIServiceFactory, ServiceType, register_all_services
from server.ai_services.base import AIService


class UnifiedProviderAdapter(LLMProvider):
    """
    Adapter that wraps new unified AI services to provide the LLMProvider interface.

    This allows the pipeline to use the new architecture transparently.
    """

    def __init__(self, config: dict[str, Any], provider_name: str):
        """
        Initialize the adapter with a provider from the new architecture.

        Args:
            config: Application configuration
            provider_name: Name of the provider (e.g., 'openai', 'anthropic', 'ollama')
        """
        self.config = config
        self.provider_name = provider_name
        self.service: Optional[AIService] = None

        # Ensure all services are registered
        # Note: If already registered by ServiceFactory, this will be a no-op
        register_all_services(config)

    async def initialize(self, clock_service: Optional[Any] = None) -> None:
        """Initialize the underlying AI service."""
        # The factory caches one service per provider name, whatever the config, so its
        # cache would answer every model/effort override with the first one created.
        # ProviderCacheManager already reuses this adapter per model and overrides.
        self.service = AIServiceFactory.create_service(
            ServiceType.INFERENCE,
            self.provider_name,
            self.config,
            use_cache=False,
        )

        # Initialize the service
        await self.service.initialize()

    async def generate(self, prompt: str, **kwargs) -> str:
        """
        Generate response using the new AI service.

        Args:
            prompt: The input prompt
            **kwargs: Additional generation parameters

        Returns:
            Generated response text
        """
        if not self.service:
            raise RuntimeError("Provider not initialized. Call initialize() first.")

        return await self.service.generate(prompt, **kwargs)

    async def generate_stream(self, prompt: str, **kwargs) -> AsyncGenerator[str, None]:
        """
        Generate streaming response using the new AI service.

        Args:
            prompt: The input prompt
            **kwargs: Additional generation parameters

        Yields:
            Response chunks as they are generated
        """
        if not self.service:
            raise RuntimeError("Provider not initialized. Call initialize() first.")

        async for chunk in self.service.generate_stream(prompt, **kwargs):
            yield chunk

    async def generate_tracked(
        self,
        prompt: str,
        usage_sink: Optional[dict[str, Any]] = None,
        cache_prefix_len: Optional[int] = None,
        **kwargs,
    ) -> str:
        """Same as generate(), filling usage_sink/applying cache breakpoints when the service supports them."""
        if not self.service:
            raise RuntimeError("Provider not initialized. Call initialize() first.")
        return await self.service.generate_tracked(
            prompt, usage_sink=usage_sink, cache_prefix_len=cache_prefix_len, **kwargs
        )

    async def generate_stream_tracked(
        self,
        prompt: str,
        usage_sink: Optional[dict[str, Any]] = None,
        cache_prefix_len: Optional[int] = None,
        **kwargs,
    ) -> AsyncGenerator[str, None]:
        """Streaming counterpart of generate_tracked()."""
        if not self.service:
            raise RuntimeError("Provider not initialized. Call initialize() first.")
        async for chunk in self.service.generate_stream_tracked(
            prompt, usage_sink=usage_sink, cache_prefix_len=cache_prefix_len, **kwargs
        ):
            yield chunk

    async def generate_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        **kwargs,
    ):
        """Delegate tool-calling generation to the underlying inference service."""
        if not self.service:
            raise RuntimeError("Provider not initialized. Call initialize() first.")
        return await self.service.generate_with_tools(messages, tools, **kwargs)

    async def generate_with_tools_tracked(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        usage_sink: Optional[dict[str, Any]] = None,
        cache_prefix_len: Optional[int] = None,
        **kwargs,
    ):
        """Same as generate_with_tools(), filling usage_sink/applying cache breakpoints when the service supports them."""
        if not self.service:
            raise RuntimeError("Provider not initialized. Call initialize() first.")
        return await self.service.generate_with_tools_tracked(
            messages, tools, usage_sink=usage_sink, cache_prefix_len=cache_prefix_len, **kwargs
        )

    async def close(self) -> None:
        """Clean up resources."""
        if self.service:
            await self.service.close()

    async def validate_config(self) -> bool:
        """
        Validate provider configuration.

        Returns:
            True if configuration is valid
        """
        try:
            # Check if service can be created
            if not self.service:
                test_service = AIServiceFactory.create_service(
                    ServiceType.INFERENCE,
                    self.provider_name,
                    self.config
                )
                return test_service is not None
            return True
        except Exception:  # noqa: BLE001 - pluggable AI-service factory boundary; config validation must degrade to False rather than crash
            return False


def create_unified_provider(provider_name: str, config: dict[str, Any]) -> LLMProvider:
    """
    Factory function to create a provider using the new unified architecture.

    Args:
        provider_name: Name of the provider
        config: Application configuration

    Returns:
        LLMProvider instance wrapping the new architecture

    Example:
        >>> provider = create_unified_provider('openai', config)
        >>> await provider.initialize()
        >>> response = await provider.generate("Hello, how are you?")
    """
    return UnifiedProviderAdapter(config, provider_name)
