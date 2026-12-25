"""
Client-requested thinking effort: validation against allowed_efforts, and its path
from build_context() to the options a provider service actually sends.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ai_services.implementations.inference.gemini_inference_service import GeminiInferenceService
from ai_services.implementations.inference.ollama_cloud_inference_service import OllamaCloudInferenceService
from ai_services.implementations.inference.openai_inference_service import OpenAIInferenceService
from inference.pipeline.steps.llm_inference import LLMInferenceStep
from inference.pipeline.steps.mcp_agent import MCPAgentStep
from server.inference.pipeline.providers import unified_provider_adapter
from services.cache.provider_cache_manager import ProviderCacheManager
from services.chat_handlers.request_context_builder import RequestContextBuilder
from services.pipeline_chat_service import PipelineChatService

CONFIGS = {
    "chat": {
        "inference_provider": "openai",
        "model": "gpt-5.4-mini",
        "effort": "low",
        "allowed_efforts": ["low", "medium"],
        "allowed_models": [
            {"name": "claude", "provider": "anthropic", "model": "claude-sonnet-5",
             "effort": "low", "max_tokens": 100, "allowed_efforts": ["low", "high"]},
            {"name": "plain", "provider": "cohere", "model": "command"},
        ],
        "capabilities": {
            "available_skills": ["fetch", "search", "image"],
            "auto_model_selection": {"enabled": True},
        },
    },
    "no-list": {"inference_provider": "openai", "effort": "low"},
    "fetch": {},
    "search": {"inference_provider": "gemini", "allowed_efforts": ["minimal"]},
    "image": {"type": "image_generation", "allowed_efforts": ["low"]},
}


@pytest.fixture
def build():
    manager = MagicMock()
    manager.get_adapter_config.side_effect = CONFIGS.get
    manager.get_skill_adapter.side_effect = lambda skill: skill
    builder = RequestContextBuilder(config={}, adapter_manager=manager)

    def _build(effort, adapter="chat", **kwargs):
        return builder.build_context(
            message="hi", adapter_name=adapter, context_messages=[], requested_effort=effort, **kwargs
        ).runtime_param_overrides

    return _build


@pytest.mark.parametrize("effort", [None, "", "  "])
def test_omitted_effort_changes_nothing(build, effort):
    assert build(effort) is None
    assert build(effort, requested_model="claude") == {"effort": "low", "max_tokens": 100}


def test_request_beats_model_entry_effort(build):
    assert build("high", requested_model="claude") == {"effort": "high", "max_tokens": 100}


def test_adapter_list_covers_default_model(build):
    assert build("medium") == {"effort": "medium"}
    # OpenAI-compatible clients echo the adapter name as the model
    assert build("medium", requested_model="chat") == {"effort": "medium"}


def test_level_is_case_insensitive_and_normalized(build):
    assert build(" Medium ") == {"effort": "medium"}


def test_model_without_list_ignores_effort(build):
    assert build("high", adapter="no-list") is None


def test_model_entry_does_not_inherit_adapter_list(build):
    assert build("low", requested_model="plain") is None
    with pytest.raises(ValueError):
        build("medium", requested_model="claude")


@pytest.mark.parametrize("kwargs, label, levels", [
    ({}, "adapter 'chat'", ["low", "medium"]),
    ({"requested_model": "claude"}, "model 'claude'", ["low", "high"]),
])
def test_disallowed_level_is_rejected_with_valid_levels(build, kwargs, label, levels):
    with pytest.raises(ValueError) as exc:
        build("max", **kwargs)
    assert label in str(exc.value)
    assert str(levels) in str(exc.value)


def test_auto_applies_leniently_to_the_fallback_model(build):
    assert build("medium", requested_model="auto") == {"effort": "medium"}
    assert build("high", requested_model="auto") is None


def test_skill_without_own_llm_uses_calling_adapter(build):
    assert build("medium", skill="fetch") == {"effort": "medium"}


def test_skill_with_own_llm_uses_its_own_list(build):
    assert build("minimal", skill="search") == {"effort": "minimal"}
    with pytest.raises(ValueError):
        build("medium", skill="search")
    assert build("medium", skill="search", skill_auto_detected=True) is None


def test_media_adapter_ignores_effort(build):
    assert build("anything", skill="image") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("step_cls, method", [
    (LLMInferenceStep, "_resolve_llm_provider"),
    (MCPAgentStep, "_resolve_provider"),
])
@pytest.mark.parametrize("adapter_name, routing_adapter_name, expected", [
    ("chat", "chat", "chat"),
    ("fetch", "chat", "chat"),  # skill without its own LLM: the caller's model answers
    ("search", None, "search"),  # skill with its own LLM
])
async def test_steps_pass_effort_to_the_default_model(
    step_cls, method, adapter_name, routing_adapter_name, expected,
):
    manager = MagicMock()
    manager.get_overridden_provider = AsyncMock()
    container = MagicMock()
    container.has.return_value = True
    container.get.return_value = manager
    context = SimpleNamespace(
        adapter_name=adapter_name, model_routing_adapter_name=routing_adapter_name,
        inference_provider="openai", runtime_provider=None,
        runtime_model_name=None, runtime_param_overrides={"effort": "medium"},
    )

    await getattr(step_cls(container), method)(context)

    call = manager.get_overridden_provider.await_args
    assert call.args == ("openai", expected)
    assert call.kwargs == {"explicit_param_overrides": {"effort": "medium"}}


def test_reported_model_is_the_calling_adapters_for_a_skill_without_llm():
    service = MagicMock(config={"inference": {"openai": {"model": "provider-default"}}})
    service.context_builder.get_adapter_config.side_effect = CONFIGS.get
    context = SimpleNamespace(
        adapter_name="fetch", model_routing_adapter_name="chat",
        inference_provider="openai", runtime_model_name=None,
    )
    assert PipelineChatService._determine_inference_model(service, context) == "gpt-5.4-mini"


PROVIDERS = [
    ("ollama_cloud", "gpt-oss:120b", OllamaCloudInferenceService, "think", "_resolve_think"),
    ("openai", "gpt-5.4-mini", OpenAIInferenceService, "reasoning_effort", "_resolve_reasoning_effort"),
    ("gemini", "gemini-3.6-flash", GeminiInferenceService, "thinking_level", "_resolve_thinking_level"),
]


@pytest.mark.parametrize("provider, model, service_cls, native_key, resolver", PROVIDERS)
@pytest.mark.parametrize("overrides, expected", [({"effort": "high"}, "high"), ({"max_tokens": 10}, "low")])
def test_effort_beats_native_provider_default(provider, model, service_cls, native_key, resolver, overrides, expected):
    config = {"inference": {provider: {"model": model, "api_key": "k", native_key: "low"}}}
    ProviderCacheManager._apply_param_overrides(None, config, provider, overrides)

    assert getattr(service_cls(config), resolver)({}) == expected


@pytest.mark.asyncio
async def test_each_model_and_effort_gets_its_own_service(monkeypatch):
    """A provider's first service must not answer for its other models or efforts."""
    # Register just this service, without touching the process-wide registry
    monkeypatch.setattr(unified_provider_adapter, "register_all_services", lambda config: None)
    factory = unified_provider_adapter.AIServiceFactory
    key = (unified_provider_adapter.ServiceType.INFERENCE, "ollama_cloud")
    monkeypatch.setattr(factory, "_service_registry", {key: OllamaCloudInferenceService})
    monkeypatch.setattr(factory, "_service_cache", {})

    config = {"general": {}, "inference": {"ollama_cloud": {
        "enabled": True, "model": "default", "api_key": "k", "think": "low",
    }}}
    cache = ProviderCacheManager(config)

    seen = []
    with patch.object(OllamaCloudInferenceService, "initialize", AsyncMock(return_value=True)):
        for model, overrides in [("a", None), ("b", None), ("a", {"effort": "high"}), ("a", None)]:
            provider = await cache.create_provider("ollama_cloud", model, param_overrides=overrides)
            seen.append((provider.service.model, provider.service._resolve_think({})))

    assert seen == [("a", "low"), ("b", "low"), ("a", "high"), ("a", "low")]
