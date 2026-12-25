"""
Provider Cache Manager for managing inference provider instances.

Provides thread-safe caching and lifecycle management for inference providers.
"""

import copy
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from services.provider_metadata import get_provider_context_window_info

from .service_cache_manager import ServiceCacheManager

logger = logging.getLogger(__name__)


class ProviderCacheManager(ServiceCacheManager):
    """
    Manages inference provider cache with thread-safe access.

    Responsibilities:
    - Cache provider instances with model-specific keys
    - Handle provider creation with model overrides
    - Provide thread-safe provider access
    - Manage provider lifecycle
    """

    service_label = "inference provider"

    def __init__(self, config: dict[str, Any], thread_pool: Optional[ThreadPoolExecutor] = None):
        """
        Initialize the provider cache manager.

        Args:
            config: Application configuration
            thread_pool: Optional thread pool for async operations
        """
        super().__init__(config, thread_pool)

    def build_cache_key(
        self,
        provider_name: str,
        model_override: Optional[str] = None,
        param_overrides: Optional[dict[str, Any]] = None,
    ) -> str:
        """
        Build cache key for a provider with optional model/parameter overrides.

        Args:
            provider_name: Name of the provider
            model_override: Optional model name override
            param_overrides: Optional dict of generation parameter overrides
                (e.g. temperature, max_tokens, context_window)

        Returns:
            Cache key string
        """
        key = provider_name
        if model_override:
            key += f":{model_override}"
        if param_overrides:
            suffix = ",".join(f"{k}={param_overrides[k]}" for k in sorted(param_overrides))
            key += f":{suffix}"
        return key

    async def remove_by_prefix(self, prefix: str) -> list[str]:
        """
        Remove all providers with keys matching the given prefix.

        Args:
            prefix: Prefix to match (e.g., provider name)

        Returns:
            List of removed cache keys
        """
        return await self._remove_matching(
            lambda key: key == prefix or key.startswith(f"{prefix}:")
        )

    async def create_provider(
        self,
        provider_name: str,
        model_override: Optional[str] = None,
        adapter_name: Optional[str] = None,
        param_overrides: Optional[dict[str, Any]] = None,
    ) -> Any:
        """
        Create and cache a new provider instance.

        Args:
            provider_name: Name of the provider to create
            model_override: Optional model name override
            adapter_name: Optional adapter name for context
            param_overrides: Optional dict of generation parameter overrides
                (e.g. temperature, max_tokens, context_window) sourced from the
                adapter config, applied on top of inference.yaml defaults

        Returns:
            The created provider instance
        """
        cache_key = self.build_cache_key(provider_name, model_override, param_overrides)
        return await self._create_cached_service(
            cache_key,
            provider_name,
            adapter_name,
            model_override=model_override,
            param_overrides=param_overrides,
        )

    async def _create_instance(
        self,
        provider_name: str,
        adapter_name: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        model_override = kwargs.get('model_override')
        param_overrides = kwargs.get('param_overrides')
        config_for_provider = copy.deepcopy(self.config)

        if model_override:
            self._apply_model_override(config_for_provider, provider_name, model_override)
        else:
            logger.debug(f"Loading inference provider '{provider_name}' with default model")

        if param_overrides:
            self._apply_param_overrides(config_for_provider, provider_name, param_overrides)

        try:
            from server.inference.pipeline.providers import UnifiedProviderFactory as ProviderFactory
        except ImportError:
            from inference.pipeline.providers import UnifiedProviderFactory as ProviderFactory

        return ProviderFactory.create_provider_by_name(provider_name, config_for_provider)

    def _apply_model_override(
        self,
        config_for_provider: dict[str, Any],
        provider_name: str,
        model_override: str,
    ) -> None:
        if 'inference' not in config_for_provider:
            config_for_provider['inference'] = {}
        if provider_name not in config_for_provider['inference']:
            config_for_provider['inference'][provider_name] = {}

        if provider_name == 'ollama':
            ollama_presets = config_for_provider.get('ollama_presets', {})
            if model_override in ollama_presets:
                preset = ollama_presets[model_override]
                inference_section = config_for_provider['inference'][provider_name]
                enabled = inference_section.get('enabled', True)

                for key, value in preset.items():
                    inference_section[key] = value
                inference_section['enabled'] = enabled

                logger.debug(
                    f"Loading Ollama with preset '{model_override}' (model: {preset.get('model', 'unknown')})"
                )
                return

            config_for_provider['inference'][provider_name]['model'] = model_override
            logger.debug(f"Loading Ollama with model override: {model_override}")
            return

        if provider_name == 'azure':
            # Azure AI Foundry deployments are bound one-to-one to their own
            # endpoint/deployment/api_key, so a "model" override for azure must
            # resolve to a full azure_presets entry (like ollama above) rather
            # than just setting a 'model' key azure_base.py never reads.
            azure_presets = config_for_provider.get('azure_presets', {})
            if model_override in azure_presets:
                preset = azure_presets[model_override]
                inference_section = config_for_provider['inference'][provider_name]
                enabled = inference_section.get('enabled', True)

                # Replace rather than merge: a stale field from the previous
                # deployment (e.g. deployment_name, which AzureBaseService
                # prefers over deployment) would otherwise survive the switch
                # and silently point requests at the wrong deployment.
                config_for_provider['inference'][provider_name] = dict(preset)
                inference_section = config_for_provider['inference'][provider_name]
                inference_section['enabled'] = enabled

                logger.debug(
                    f"Loading Azure with preset '{model_override}' (deployment: {preset.get('deployment', 'unknown')})"
                )
                return

            logger.warning(
                f"Azure model override '{model_override}' is not a preset in azure_presets; "
                "ignoring (Azure requires a full endpoint/deployment/api_key preset, not a bare model name)"
            )
            return

        config_for_provider['inference'][provider_name]['model'] = model_override
        logger.debug(f"Loading inference provider '{provider_name}' with model override: {model_override}")

    def _apply_param_overrides(
        self,
        config_for_provider: dict[str, Any],
        provider_name: str,
        param_overrides: dict[str, Any],
    ) -> None:
        """
        Apply adapter-level generation parameter overrides (temperature, max_tokens,
        context_window) on top of the provider's inference.yaml defaults.

        Providers read these via ProviderAIService._extract_provider_config(), so writing
        them into config['inference'][provider_name] is sufficient for most providers —
        no per-provider plumbing needed. Providers with a native option name (most
        providers read the generic 'context_window'/'max_tokens' keys directly, but
        local inference backends use their own native option name instead — see
        provider_metadata.get_provider_context_window_info) also get that key set
        directly, since otherwise it's silently shadowed by whatever inference.yaml
        already set (e.g. ollama_cloud hardcodes num_predict/num_ctx).
        """
        if 'inference' not in config_for_provider:
            config_for_provider['inference'] = {}
        if provider_name not in config_for_provider['inference']:
            config_for_provider['inference'][provider_name] = {}

        inference_section = config_for_provider['inference'][provider_name]
        provider_info = get_provider_context_window_info(provider_name)
        for key, value in param_overrides.items():
            if value is None:
                continue
            inference_section[key] = value

            if key == 'effort':
                # Providers prefer their native option over the generic 'effort', so a
                # provider-wide default in inference.yaml would silently shadow it.
                for native_key in ('think', 'reasoning_effort', 'thinking_level'):
                    inference_section.pop(native_key, None)

            alias = None
            if key == 'context_window' and provider_info.context_window_param != 'context_window':
                alias = provider_info.context_window_param
            elif key == 'max_tokens' and provider_info.max_tokens_param != 'max_tokens':
                alias = provider_info.max_tokens_param
            if alias:
                inference_section[alias] = value

        logger.debug(
            f"Applied adapter parameter overrides for provider '{provider_name}': {param_overrides}"
        )
