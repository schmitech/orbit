"""Unit tests for the AssetFeed embedding and reranking services."""

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

SERVER_DIR = str(Path(__file__).resolve().parents[2])
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

from ai_services.implementations.embedding.assetfeed_embedding_service import AssetFeedEmbeddingService
from ai_services.implementations.reranking.assetfeed_reranking_service import AssetFeedRerankingService


def _mock_session(response_json, status=200):
    response = MagicMock()
    response.status = status
    response.json = AsyncMock(return_value=response_json)
    response.text = AsyncMock(return_value="error body")

    post_cm = MagicMock()
    post_cm.__aenter__ = AsyncMock(return_value=response)
    post_cm.__aexit__ = AsyncMock(return_value=False)

    session = MagicMock()
    session.post = MagicMock(return_value=post_cm)
    return session


def _embedding_service(**overrides):
    cfg = {"api_key": "test", "dimensions": 512, **overrides}
    service = AssetFeedEmbeddingService({"embeddings": {"assetfeed": cfg}})
    service.initialized = True
    return service


def _embeddings_response(payload):
    return {
        "data": [
            {"index": i, "embedding": [0.0] * payload["dimensions"]}
            for i in reversed(range(len(payload["input"])))
        ],
        "usage": {"total_tokens": 7},
    }


@pytest.mark.asyncio
async def test_embed_query_sends_query_type_and_dimensions():
    service = _embedding_service()
    service.session = _mock_session({"data": [{"index": 0, "embedding": [0.1] * 512}], "usage": {"total_tokens": 3}})

    usage_sink = {}
    result = await service.embed_query("hello", usage_sink=usage_sink)

    assert len(result) == 512
    url = service.session.post.call_args.args[0]
    payload = service.session.post.call_args.kwargs["json"]
    assert url == "https://api.assetfeed.com/api/v1/models/embeddings"
    assert payload["input_type"] == "query" and payload["dimensions"] == 512
    assert payload["model"] == "assetfeed/assetfeed-embed-v1"
    assert usage_sink["prompt_tokens"] == 3
    assert await service.get_dimensions() == 512


@pytest.mark.asyncio
async def test_embed_documents_batches_at_64():
    service = _embedding_service(batch_size=500)
    sizes = []

    def post(url, json, headers):
        sizes.append(len(json["input"]))
        assert json["input_type"] == "document"
        return _mock_session(_embeddings_response(json)).post()

    service.session = MagicMock()
    service.session.post = MagicMock(side_effect=post)

    result = await service.embed_documents(["x"] * 150)

    assert len(result) == 150
    assert sizes == [64, 64, 22]


def test_embedding_rejects_unsupported_dimensions():
    with pytest.raises(ValueError, match="dimensions"):
        _embedding_service(dimensions=768)


@pytest.mark.asyncio
async def test_embedding_error_mentions_status_hint():
    service = _embedding_service()
    service.session = _mock_session({}, status=402)
    with pytest.raises(ValueError, match="no credits"):
        await service.embed_query("hello")


@pytest.mark.asyncio
async def test_rerank_truncates_to_100_documents_and_clamps_top_n():
    service = AssetFeedRerankingService({"rerankers": {"assetfeed": {"api_key": "test"}}})
    service.initialized = True
    service.session = _mock_session({"results": [{"index": 1, "relevance_score": 0.9}]})

    docs = [f"doc {i}" for i in range(120)]
    results = await service.rerank("query", docs, top_n=500)

    url = service.session.post.call_args.args[0]
    payload = service.session.post.call_args.kwargs["json"]
    assert url == "https://api.assetfeed.com/api/v1/models/rerank"
    assert len(payload["documents"]) == 100 and payload["top_n"] == 100
    assert payload["model"] == "assetfeed/assetfeed-rerank-v1"
    assert results == [{"index": 1, "text": "doc 1", "score": 0.9}]


@pytest.mark.asyncio
async def test_rerank_error_mentions_status_hint():
    service = AssetFeedRerankingService({"rerankers": {"assetfeed": {"api_key": "test"}}})
    service.initialized = True
    service.session = _mock_session({}, status=429)
    with pytest.raises(ValueError, match="rate limit"):
        await service.rerank("query", ["doc"])
