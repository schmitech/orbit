"""Tests for the require_configured_embedding option of SQL intent retrievers."""

import os
import sys
from unittest.mock import AsyncMock, Mock, patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))

from embeddings.base import EmbeddingServiceFactory
from retrievers.implementations.intent.intent_sqlite_retriever import IntentSQLiteRetriever

FACTORY = "embeddings.base.EmbeddingServiceFactory.create_embedding_service"


def make_client(model, *, starts=True, error=None, vector=(0.1, 0.2)):
    """An embedding client whose initialize() succeeds, returns False, or raises."""
    client = Mock(model=model, initialized=False)
    client.embed_query = AsyncMock(return_value=list(vector))

    async def initialize():
        if error:
            raise error
        client.initialized = starts
        return starts

    client.initialize = AsyncMock(side_effect=initialize)
    return client


def make_retriever(provider="openai", provider_config=None, **adapter_config):
    retriever = IntentSQLiteRetriever(
        config={
            "datasources": {"sqlite": {"database": ":memory:"}},
            "embedding": {"provider": provider},
            "embeddings": {
                "ollama": {"model": "nomic-embed-text"},
                provider: provider_config or {"model": "configured-model"},
            },
            "adapter_config": {"store_name": "chroma", **adapter_config},
        },
        domain_adapter=Mock(),
    )
    # Isolate initialize() from everything except the embedding client.
    retriever._ensure_datasource_initialized = AsyncMock()
    retriever._initialize_inference_client = AsyncMock()
    retriever._initialize_vector_store = AsyncMock()
    retriever._load_templates = AsyncMock()
    retriever._rebuild_domain_components = Mock()
    return retriever


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "configured",
    [
        make_client("configured-model", error=ConnectionError("down")),
        make_client("configured-model", starts=False),
        make_client("other-model"),
        make_client("configured-model", vector=()),
    ],
    ids=["raises", "returns-false", "model-mismatch", "empty-embedding"],
)
async def test_strict_mode_fails_before_indexing(configured):
    retriever = make_retriever(require_configured_embedding=True)

    with (
        patch(FACTORY, return_value=configured) as create,
        pytest.raises(RuntimeError, match="require_configured_embedding"),
    ):
        await retriever.initialize()

    assert [call.args[1] for call in create.call_args_list] == ["openai"]
    retriever._initialize_vector_store.assert_not_awaited()
    retriever._load_templates.assert_not_awaited()


@pytest.mark.asyncio
async def test_strict_mode_accepts_configured_embedding():
    retriever = make_retriever(require_configured_embedding=True)
    client = make_client("configured-model")

    with patch(FACTORY, return_value=client):
        await retriever.initialize()

    assert retriever.embedding_client is client
    retriever._load_templates.assert_awaited_once()


@pytest.mark.asyncio
async def test_default_still_falls_back_to_ollama():
    retriever = make_retriever()
    broken = make_client("configured-model", error=ConnectionError("down"))
    fallback = make_client("nomic-embed-text")

    with patch(FACTORY, side_effect=[broken, fallback]):
        await retriever.initialize()

    assert retriever.embedding_client is fallback
    assert retriever._embedding_provider == "ollama"
    retriever._load_templates.assert_awaited_once()


@pytest.fixture
def factory():
    """The real embedding factory, with its client cache isolated per test."""
    with patch.dict(EmbeddingServiceFactory._instances, clear=True):
        yield EmbeddingServiceFactory


def assert_nothing_indexed(retriever):
    retriever._initialize_vector_store.assert_not_awaited()
    retriever._load_templates.assert_not_awaited()


@pytest.mark.asyncio
async def test_strict_mode_rejects_client_that_initializes_but_cannot_embed(factory):
    """OpenRouter's initialize() makes no request, so a bad key only fails on use."""
    config = {"api_key": "invalid", "model": "openai/text-embedding-3-small"}
    retriever = make_retriever("openrouter", config, require_configured_embedding=True)
    service = factory.create_embedding_service(retriever.config, "openrouter")
    await service.initialize()
    assert service.initialized
    service.client = Mock()
    service.client.embeddings.create = AsyncMock(side_effect=PermissionError("401 invalid key"))

    with pytest.raises(RuntimeError, match="401 invalid key"):
        await retriever.initialize()

    service.client.embeddings.create.assert_awaited_once()
    assert_nothing_indexed(retriever)


def azure_config(**deployment):
    return {"endpoint": "https://example.test/openai/v1", "api_key": "key", **deployment}


async def cache_azure_client(factory, **deployment):
    """Cache a working Azure client for the given deployment."""
    service = factory.create_embedding_service({"embeddings": {"azure": azure_config(**deployment)}}, "azure")
    await service.initialize()
    service.client = Mock()
    service.client.embeddings.create = AsyncMock(return_value=Mock(data=[Mock(embedding=[0.1])], usage=None))
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["deployment_name", "deployment"])
async def test_strict_mode_rejects_client_for_another_azure_deployment(factory, key):
    stale = await cache_azure_client(factory, **{key: "old-deployment"})
    retriever = make_retriever("azure", azure_config(**{key: "new-deployment"}), require_configured_embedding=True)

    with (
        patch(FACTORY, return_value=stale),
        pytest.raises(RuntimeError, match="old-deployment.*new-deployment"),
    ):
        await retriever.initialize()

    assert_nothing_indexed(retriever)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["deployment_name", "deployment"])
async def test_strict_mode_accepts_configured_azure_deployment(factory, key):
    cached = await cache_azure_client(factory, **{key: "embed-prod"})
    retriever = make_retriever("azure", azure_config(**{key: "embed-prod"}), require_configured_embedding=True)

    await retriever.initialize()

    assert retriever.embedding_client is cached
    retriever._load_templates.assert_awaited_once()


@pytest.mark.asyncio
async def test_strict_mode_requires_an_explicit_model(factory):
    await cache_azure_client(factory, deployment_name="old-deployment")
    retriever = make_retriever("azure", azure_config(), require_configured_embedding=True)

    with pytest.raises(RuntimeError, match="no embedding model"):
        await retriever.initialize()

    assert_nothing_indexed(retriever)


@pytest.mark.asyncio
async def test_default_mode_does_not_probe():
    retriever = make_retriever()
    client = make_client("configured-model")

    with patch(FACTORY, return_value=client):
        await retriever.initialize()

    client.embed_query.assert_not_awaited()
