"""Embedding client caches must never reuse a client built from a different provider config."""

import os
import sys
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

from embeddings.base import EmbeddingServiceFactory
from services.cache.embedding_cache_manager import EmbeddingCacheManager


@pytest.fixture(autouse=True)
def isolated_factory_cache():
    with patch.dict(EmbeddingServiceFactory._instances, clear=True):
        yield


def azure(endpoint="https://one.test/openai/v1", **deployment):
    return {"embeddings": {"azure": {"endpoint": endpoint, "api_key": "key", **deployment}}}


def create(config):
    return EmbeddingServiceFactory.create_embedding_service(config, "azure")


@pytest.mark.parametrize("key", ["deployment_name", "deployment"])
def test_azure_deployments_get_separate_clients(key):
    first = create(azure(**{key: "embed-a"}))
    second = create(azure(**{key: "embed-b"}))

    assert (first.deployment, second.deployment) == ("embed-a", "embed-b")


def test_azure_endpoints_get_separate_clients():
    first = create(azure(deployment_name="embed"))
    second = create(azure("https://two.test/openai/v1", deployment_name="embed"))

    assert first.endpoint != second.endpoint


def test_same_azure_config_shares_one_client():
    assert create(azure(deployment_name="embed")) is create(azure(deployment_name="embed"))


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["deployment_name", "deployment"])
async def test_cache_manager_returns_new_client_after_deployment_change(key):
    manager = EmbeddingCacheManager(azure(**{key: "embed-a"}))
    first = await manager.create_service("azure")
    manager.config = azure(**{key: "embed-b"})
    second = await manager.create_service("azure")

    assert (first.deployment, second.deployment) == ("embed-a", "embed-b")


@pytest.mark.asyncio
async def test_cache_manager_returns_new_client_after_endpoint_only_change():
    manager = EmbeddingCacheManager(azure("https://one.test/openai/v1", deployment_name="embed"))
    first = await manager.create_service("azure")
    manager.config = azure("https://two.test/openai/v1", deployment_name="embed")
    second = await manager.create_service("azure")

    assert (first.endpoint, second.endpoint) == ("https://one.test/openai/v1", "https://two.test/openai/v1")
    assert str(second.client.base_url).startswith("https://two.test/")


@pytest.mark.asyncio
async def test_cache_manager_reuses_client_when_config_is_unchanged():
    manager = EmbeddingCacheManager(azure(deployment_name="embed"))

    assert await manager.create_service("azure") is await manager.create_service("azure")


# (provider, config, changed setting, how the client exposes it)
CONFIG_CHANGES = [
    # Voyage reads only api_base, even when base_url is also set.
    (
        "voyage",
        {"base_url": "https://ignored.test", "api_base": "https://one.test", "model": "voyage-3"},
        {"api_base": "https://two.test"},
        lambda client: client.api_base,
    ),
    # Jina appends endpoint to base_url for each request.
    (
        "jina",
        {"base_url": "https://api.test", "endpoint": "/v1/embed", "model": "jina-embeddings-v3"},
        {"endpoint": "/v2/embed"},
        lambda client: client.base_url + client.endpoint,
    ),
    (
        "voyage",
        {"model": "voyage-3", "dimensions": 1024},
        {"dimensions": 512},
        lambda client: client.dimensions,
    ),
    (
        "voyage",
        {"model": "voyage-3"},
        {"api_key": "rotated"},
        lambda client: client.api_key,
    ),
]
CHANGE_IDS = ["voyage-api_base", "jina-endpoint", "dimensions", "api_key"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "before", "change", "read"), CONFIG_CHANGES, ids=CHANGE_IDS)
async def test_any_config_change_returns_a_client_with_the_new_setting(provider, before, change, read):
    old_config = {"embeddings": {provider: {"api_key": "original", **before}}}
    new_config = {"embeddings": {provider: {"api_key": "original", **before, **change}}}

    factory_old = EmbeddingServiceFactory.create_embedding_service(old_config, provider)
    factory_new = EmbeddingServiceFactory.create_embedding_service(new_config, provider)
    assert read(factory_old) != read(factory_new)

    manager = EmbeddingCacheManager(old_config)
    manager._initialize_service = AsyncMock()  # Jina's initialize() makes a request
    managed_old = await manager.create_service(provider)
    manager.config = new_config
    managed_new = await manager.create_service(provider)
    assert read(managed_old) == read(factory_old)
    assert read(managed_new) == read(factory_new)


def test_keys_ignore_setting_order_and_never_contain_secrets():
    first = {"embeddings": {"voyage": {"api_key": "top-secret", "model": "voyage-3"}}}
    reordered = {"embeddings": {"voyage": {"model": "voyage-3", "api_key": "top-secret"}}}

    for build in (
        lambda config: EmbeddingServiceFactory._create_cache_key("voyage", config),
        lambda config: EmbeddingCacheManager(config).build_cache_key("voyage"),
    ):
        assert build(first) == build(reordered)
        assert build(first).startswith("voyage:voyage-3:")
        assert "top-secret" not in build(first)


def test_factory_key_keeps_provider_prefix_without_config():
    """Cache clearing finds a provider's clients by the '<provider>:' prefix."""
    assert EmbeddingServiceFactory._create_cache_key("ollama", {}).startswith("ollama:")
