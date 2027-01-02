"""
Tests for QdrantStore.

The Qdrant client is synchronous, so every call made from an ``async def`` store
method has to run off the event loop. Otherwise one slow network round trip
freezes every other request the server is handling.
"""

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).parent.absolute()
SERVER_DIR = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SERVER_DIR))

from vector_stores.base.base_store import StoreConfig, StoreStatus
from vector_stores.implementations.qdrant_store import QdrantStore


class _SlowClient:
    """Qdrant client stand-in whose every call blocks its thread, like a slow network round trip."""

    DELAY = 0.2

    def __init__(self):
        self.calls = []

    def _block(self, name):
        self.calls.append(name)
        time.sleep(self.DELAY)

    def get_collections(self):
        self._block("get_collections")
        return SimpleNamespace(collections=[SimpleNamespace(name="docs")])

    def get_collection(self, *args, **kwargs):
        self._block("get_collection")
        vectors = SimpleNamespace(size=2, distance=SimpleNamespace(name="Cosine"))
        return SimpleNamespace(
            config=SimpleNamespace(params=SimpleNamespace(vectors=vectors)),
            points_count=1,
            status=SimpleNamespace(name="green"),
            optimizer_status=None,
        )

    def upsert(self, **kwargs):
        self._block("upsert")

    def set_payload(self, **kwargs):
        self._block("set_payload")

    def delete(self, **kwargs):
        self._block("delete")

    def delete_collection(self, *args, **kwargs):
        self._block("delete_collection")

    def create_collection(self, *args, **kwargs):
        self._block("create_collection")

    def create_payload_index(self, **kwargs):
        self._block("create_payload_index")

    def scroll(self, **kwargs):
        self._block("scroll")
        return ([], None)

    def query_points(self, **kwargs):
        self._block("query_points")
        return SimpleNamespace(points=[])


async def _ticks_while(operation):
    """Count how often the event loop runs while `operation` is awaited."""
    ticks = 0
    running = True

    async def ticker():
        nonlocal ticks
        while running:
            await asyncio.sleep(0.01)
            ticks += 1

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    try:
        await operation()
    finally:
        running = False
        await task
    return ticks


def _connected_store():
    store = QdrantStore(StoreConfig(name="test", connection_params={}))
    store._client = _SlowClient()
    store.status = StoreStatus.CONNECTED
    return store


@pytest.mark.parametrize("operation", [
    "add_vectors",
    "search_vectors",
    "get_vector",
    "update_vector",
    "update_metadata_only",
    "delete_vector",
    "list_collections",
    "collection_exists",
    "create_collection",
    "delete_collection",
    "clear_collection",
    "get_collection_info",
    "ensure_payload_index",
])
@pytest.mark.asyncio
async def test_qdrant_calls_do_not_block_the_event_loop(operation):
    """A slow Qdrant round trip must not freeze every other request on the server."""
    store = _connected_store()
    calls = {
        "add_vectors": lambda: store.add_vectors(vectors=[[0.1, 0.2]], ids=["a"], collection_name="docs"),
        "search_vectors": lambda: store.search_vectors(query_vector=[0.1, 0.2], collection_name="docs"),
        "get_vector": lambda: store.get_vector(vector_id="a", collection_name="docs"),
        "update_vector": lambda: store.update_vector(vector_id="a", vector=[0.1, 0.2], collection_name="docs"),
        "update_metadata_only": lambda: store.update_vector(vector_id="a", metadata={"k": "v"}, collection_name="docs"),
        "delete_vector": lambda: store.delete_vector(vector_id="a", collection_name="docs"),
        "list_collections": lambda: store.list_collections(),
        "collection_exists": lambda: store.collection_exists("docs"),
        "create_collection": lambda: store.create_collection("new_docs", dimension=2),
        "delete_collection": lambda: store.delete_collection("docs"),
        "clear_collection": lambda: store.clear_collection("docs"),
        "get_collection_info": lambda: store.get_collection_info("docs"),
        "ensure_payload_index": lambda: store.ensure_payload_index("docs", "file_id"),
    }
    ticks = await _ticks_while(calls[operation])

    assert store._client.calls, f"{operation} never reached the client"
    # Each operation blocks for at least 0.2 s. A free loop ticks every 10 ms; a blocked one ticks about once.
    assert ticks >= 8, f"{operation} blocked the event loop (ticks={ticks})"


@pytest.mark.asyncio
async def test_connect_does_not_block_the_event_loop(monkeypatch):
    """The connection probe is a network call too."""
    import qdrant_client

    monkeypatch.setattr(qdrant_client, "QdrantClient", lambda **kwargs: _SlowClient())
    store = QdrantStore(StoreConfig(name="test", connection_params={}))

    ticks = await _ticks_while(store.connect)

    assert store.status == StoreStatus.CONNECTED
    assert ticks >= 8, f"connect blocked the event loop (ticks={ticks})"


class _LegacyClient(_SlowClient):
    """A qdrant-client older than 1.16, which has `search()` but no `query_points()`."""

    query_points = property(lambda self: (_ for _ in ()).throw(AttributeError("query_points")))

    def search(self, **kwargs):
        self._block("search")
        return []


@pytest.mark.asyncio
async def test_search_falls_back_to_legacy_search_api():
    """Offloading must keep the pre-1.16 `search()` fallback working."""
    store = _connected_store()
    store._client = _LegacyClient()

    assert await store.search_vectors(query_vector=[0.1, 0.2], collection_name="docs") == []
    assert "search" in store._client.calls


@pytest.mark.asyncio
async def test_round_trip_against_an_in_memory_qdrant(monkeypatch):
    """The real client still works when its calls are made from worker threads."""
    import qdrant_client

    client = qdrant_client.QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_client, "QdrantClient", lambda **kwargs: client)
    store = QdrantStore(StoreConfig(name="test", connection_params={}))
    assert await store.connect()

    assert await store.create_collection("docs", dimension=2)
    assert await store.collection_exists("docs")
    assert "docs" in await store.list_collections()
    assert await store.add_vectors(
        vectors=[[1.0, 0.0], [0.0, 1.0]],
        ids=["a", "b"],
        metadata=[{"text": "first"}, {"text": "second"}],
        collection_name="docs",
    )

    results = await store.search_vectors(query_vector=[1.0, 0.0], limit=1, collection_name="docs")
    assert [r["id"] for r in results] == ["a"]

    assert await store.update_vector(vector_id="a", metadata={"text": "changed"}, collection_name="docs")
    assert (await store.get_vector(vector_id="a", collection_name="docs"))["metadata"]["text"] == "changed"

    assert (await store.get_collection_info("docs"))["count"] == 2
    assert await store.delete_vector(vector_id="a", collection_name="docs")
    assert await store.clear_collection("docs")
    assert (await store.get_collection_info("docs"))["count"] == 0
    assert await store.delete_collection("docs")
    assert not await store.collection_exists("docs")
