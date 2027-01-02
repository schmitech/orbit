"""
Tests for QdrantStore.

The Qdrant client is synchronous, so every call made from an ``async def`` store
method has to run off the event loop. Otherwise one slow network round trip
freezes every other request the server is handling.
"""

import asyncio
import sys
import threading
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


@pytest.fixture
def shared_client(monkeypatch):
    """One in-memory Qdrant that every store in the test connects to."""
    import qdrant_client

    client = qdrant_client.QdrantClient(":memory:")
    monkeypatch.setattr(qdrant_client, "QdrantClient", lambda **kwargs: client)
    return client


async def _connect_store(**connection_params):
    store = QdrantStore(StoreConfig(name="test", connection_params=connection_params))
    assert await store.connect()
    return store


def _pause(monkeypatch, target, name):
    """Make the first call to `target.name` wait in its thread, before it does its work."""
    original = getattr(target, name)
    started, release = threading.Event(), threading.Event()

    def paused(*args, **kwargs):
        if not started.is_set():
            started.set()
            release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, paused)
    return started, release


@pytest.mark.parametrize("uploader_params", [
    {"host": "localhost", "port": 6333},
    {"url": "http://localhost:6333"},
    {"host": "127.0.0.1", "port": "6333"},
])
@pytest.mark.asyncio
async def test_empty_collection_cleanup_does_not_erase_a_concurrent_upload(
    shared_client, monkeypatch, uploader_params
):
    """An upload that arrives between the empty check and the delete must survive.

    Two stores are used because stores pointing at the same server share its collections,
    however each one spells the server's address.
    """
    deleter = await _connect_store(host="localhost", port=6333)
    uploader = await _connect_store(**uploader_params)
    assert await deleter.create_collection("shared", 2)

    counted = asyncio.Event()
    get_info = deleter.get_collection_info

    async def slow_get_info(name):
        info = await get_info(name)
        counted.set()
        await asyncio.sleep(0.2)
        return info

    monkeypatch.setattr(deleter, "get_collection_info", slow_get_info)

    cleanup = asyncio.create_task(deleter.delete_collection_if_empty("shared"))
    await counted.wait()
    assert await uploader.add_vectors([[0.1, 0.2]], ["new"], collection_name="shared")
    assert await cleanup is True

    assert (await uploader.get_collection_info("shared")).get("count") == 1


@pytest.mark.asyncio
async def test_delete_collection_if_empty_keeps_a_collection_with_vectors(shared_client):
    store = await _connect_store()
    assert await store.add_vectors([[0.1, 0.2]], ["a"], collection_name="shared")

    assert await store.delete_collection_if_empty("shared") is False
    assert await store.collection_exists("shared")


@pytest.mark.parametrize("cancels", [1, 2])
@pytest.mark.asyncio
async def test_cancelled_upload_cannot_land_after_its_cleanup(shared_client, monkeypatch, cancels):
    """A cancelled write must finish before its caller can clean up after it."""
    store = await _connect_store()
    assert await store.create_collection("shared", 2)
    started, release = _pause(monkeypatch, shared_client, "upsert")

    upload = asyncio.create_task(store.add_vectors([[0.1, 0.2]], ["new"], collection_name="shared"))

    async def clean_up_after_upload():
        with pytest.raises(asyncio.CancelledError):
            await asyncio.shield(upload)
        assert await store.delete_vector("new", collection_name="shared")

    cleanup = asyncio.create_task(clean_up_after_upload())
    try:
        assert await asyncio.to_thread(started.wait, 5)
        for _ in range(cancels):
            upload.cancel()
            await asyncio.sleep(0.1)
    finally:
        release.set()
    await cleanup

    await asyncio.sleep(0.2)  # let any write that outlived the upload land
    assert (await store.get_collection_info("shared"))["count"] == 0


@pytest.mark.asyncio
async def test_cancelled_delete_collection_does_not_erase_a_later_upload(shared_client, monkeypatch):
    deleter, uploader = await _connect_store(), await _connect_store()
    assert await deleter.create_collection("shared", 2)
    started, release = _pause(monkeypatch, shared_client, "delete_collection")

    cleanup = asyncio.create_task(deleter.delete_collection_if_empty("shared"))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        cleanup.cancel()
        upload = asyncio.create_task(uploader.add_vectors([[0.1, 0.2]], ["new"], collection_name="shared"))
        await asyncio.sleep(0.3)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await cleanup

    assert await upload
    await asyncio.sleep(0.2)  # let a delete that outlived its request land
    assert (await uploader.get_collection_info("shared")).get("count") == 1


def _add_point_from_an_earlier_run(client, vector_id, point_id=12345):
    """Store a point as older versions did: its ID came from hash(), which changes on every restart."""
    from qdrant_client.models import PointStruct

    payload = {"_original_id": vector_id, "text": "old"}
    client.upsert("shared", points=[PointStruct(id=point_id, vector=[0.1, 0.2], payload=payload)])


def _stored_texts(client):
    return sorted((p.payload["_original_id"], p.payload["text"]) for p in client.scroll("shared")[0])


def test_point_ids_are_the_same_in_every_process():
    """Fixed value: if it changes, vectors already stored can no longer be overwritten."""
    assert QdrantStore._point_id("chunk_1") == "481cddf3-2359-5e38-ba9d-3291f559dacb"


@pytest.mark.asyncio
async def test_delete_vector_removes_a_point_from_an_earlier_run(shared_client):
    store = await _connect_store()
    assert await store.create_collection("shared", 2)
    _add_point_from_an_earlier_run(shared_client, "a", 1)
    _add_point_from_an_earlier_run(shared_client, "b", 2)

    assert await store.delete_vector("a", collection_name="shared")

    assert _stored_texts(shared_client) == [("b", "old")]


@pytest.mark.parametrize("operation", ["add_vectors", "update_vector", "update_metadata_only"])
@pytest.mark.asyncio
async def test_rewriting_a_point_from_an_earlier_run_does_not_duplicate_it(shared_client, operation):
    store = await _connect_store()
    assert await store.create_collection("shared", 2)
    _add_point_from_an_earlier_run(shared_client, "a", 1)
    _add_point_from_an_earlier_run(shared_client, "b", 2)

    new = {"text": "new"}
    if operation == "add_vectors":
        assert await store.add_vectors([[0.3, 0.4]], ["a"], [new], collection_name="shared")
    elif operation == "update_vector":
        assert await store.update_vector("a", vector=[0.3, 0.4], metadata=new, collection_name="shared")
    else:
        assert await store.update_vector("a", metadata=new, collection_name="shared")

    assert _stored_texts(shared_client) == [("a", "new"), ("b", "old")]


@pytest.mark.asyncio
async def test_add_vectors_keeps_old_points_it_did_not_replace(shared_client):
    """An ID passed without a vector is not written, so its stored point must not be cleaned up."""
    store = await _connect_store()
    assert await store.create_collection("shared", 2)
    _add_point_from_an_earlier_run(shared_client, "a", 1)
    _add_point_from_an_earlier_run(shared_client, "b", 2)

    assert await store.add_vectors([[0.3, 0.4]], ["a", "b"], [{"text": "new"}], collection_name="shared")

    assert _stored_texts(shared_client) == [("a", "new"), ("b", "old")]


@pytest.mark.asyncio
async def test_delete_vector_creates_a_missing_index_and_retries(shared_client, monkeypatch):
    """Qdrant Cloud refuses to filter on a field with no index, which old collections may lack."""
    store = await _connect_store()
    assert await store.add_vectors([[0.1, 0.2]], ["a"], collection_name="shared")
    indexed = []
    delete = shared_client.delete

    def delete_needing_index(**kwargs):
        if not indexed:
            raise RuntimeError('Bad request: Index required but not found for "_original_id"')
        return delete(**kwargs)

    monkeypatch.setattr(shared_client, "delete", delete_needing_index)
    monkeypatch.setattr(shared_client, "create_payload_index", lambda **kwargs: indexed.append(kwargs["field_name"]))

    assert await store.delete_vector("a", collection_name="shared")
    assert indexed == ["_original_id"]
    assert (await store.get_collection_info("shared"))["count"] == 0
