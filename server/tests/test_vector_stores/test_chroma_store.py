"""
Tests for ChromaStore metadata sanitization.

Regression coverage for: chunk metadata containing a dict-valued field
(e.g. HTMLProcessor's `meta_tags`, merged into every chunk's metadata)
caused ChromaDB's upsert() to reject the whole batch with
"Expected metadata value to be a str, int, float, bool, SparseVector,
list, or None, got {} which is a dict in upsert" — silently failing
indexing for the file (status still 'completed', but no collection_name).
"""

import asyncio
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).parent.absolute()
SERVER_DIR = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SERVER_DIR))

from vector_stores.base.base_store import StoreConfig
from vector_stores.implementations.chroma_store import ChromaStore, _sanitize_chroma_metadata


def test_sanitize_chroma_metadata_json_encodes_dict_values():
    metadata = {
        "file_id": "file_1",
        "chunk_index": 0,
        "meta_tags": {},
        "nested": {"a": 1},
        "tags": ["x", "y"],
        "count": 3,
        "ok": True,
        "missing": None,
    }

    sanitized = _sanitize_chroma_metadata(metadata)

    assert sanitized["file_id"] == "file_1"
    assert sanitized["chunk_index"] == 0
    assert sanitized["meta_tags"] == "{}"
    assert sanitized["nested"] == '{"a": 1}'
    # Non-dict values pass through unchanged (Chroma accepts lists natively).
    assert sanitized["tags"] == ["x", "y"]
    assert sanitized["count"] == 3
    assert sanitized["ok"] is True
    assert sanitized["missing"] is None


@pytest.mark.asyncio
async def test_add_vectors_with_empty_dict_metadata_value():
    """An empty-dict metadata field (the HTML meta_tags case) must not fail
    the whole upsert; previously it raised inside chromadb and add_vectors
    returned False."""
    store = ChromaStore(StoreConfig(name="test", connection_params={}))
    assert await store.connect()

    try:
        success = await store.add_vectors(
            vectors=[[0.1, 0.2, 0.3]],
            ids=["chunk_1"],
            metadata=[{"file_id": "file_1", "chunk_index": 0, "meta_tags": {}}],
            collection_name="test_collection",
            documents=["some chunk text"],
        )
        assert success is True

        results = await store.search_vectors(
            query_vector=[0.1, 0.2, 0.3],
            limit=1,
            collection_name="test_collection",
        )
        assert len(results) == 1
    finally:
        await store.disconnect()


@pytest.mark.asyncio
async def test_add_vectors_with_nested_dict_metadata_value():
    """A non-empty nested dict value must also be preserved, not dropped."""
    store = ChromaStore(StoreConfig(name="test", connection_params={}))
    assert await store.connect()

    try:
        success = await store.add_vectors(
            vectors=[[0.4, 0.5, 0.6]],
            ids=["chunk_2"],
            metadata=[{"file_id": "file_2", "props": {"version": "1.0"}}],
            collection_name="test_collection_2",
            documents=["other chunk text"],
        )
        assert success is True
    finally:
        await store.disconnect()


class _SlowCollection:
    """Collection stand-in whose every call blocks its thread, like a slow disk read."""

    name = "slow"
    DELAY = 0.3

    def __init__(self):
        self.metadata = {"hnsw:space": "cosine"}

    def _block(self):
        time.sleep(self.DELAY)

    def count(self):
        self._block()
        return 1

    def upsert(self, **kwargs):
        self._block()

    def delete(self, **kwargs):
        self._block()

    def get(self, **kwargs):
        self._block()
        return {"ids": [], "embeddings": [], "metadatas": [], "documents": []}

    def query(self, **kwargs):
        self._block()
        return {"ids": [[]], "distances": [[]], "metadatas": [[]], "documents": [[]], "embeddings": [[]]}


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


@pytest.mark.parametrize("operation", ["add_vectors", "search_vectors", "get_vector", "update_vector", "delete_vector"])
@pytest.mark.asyncio
async def test_collection_calls_do_not_block_the_event_loop(operation):
    """A slow Chroma call must not freeze every other request on the server."""
    store = ChromaStore(StoreConfig(name="test", connection_params={}))
    assert await store.connect()
    store._collections["slow"] = _SlowCollection()

    calls = {
        "add_vectors": lambda: store.add_vectors(vectors=[[0.1, 0.2]], ids=["a"], collection_name="slow"),
        "search_vectors": lambda: store.search_vectors(query_vector=[0.1, 0.2], collection_name="slow"),
        "get_vector": lambda: store.get_vector(vector_id="a", collection_name="slow"),
        "update_vector": lambda: store.update_vector(vector_id="a", vector=[0.1, 0.2], collection_name="slow"),
        "delete_vector": lambda: store.delete_vector(vector_id="a", collection_name="slow"),
    }
    try:
        ticks = await _ticks_while(calls[operation])
    finally:
        await store.disconnect()

    # Each operation blocks for at least 0.3 s (the cache-validating count() plus the call itself).
    # A free loop ticks every 10 ms; a blocked one ticks about once.
    assert ticks >= 10, f"{operation} blocked the event loop (ticks={ticks})"


def _persistent_store(path):
    return ChromaStore(StoreConfig(name="test", connection_params={"persist_directory": str(path)}))


def _vectors(count):
    return [[float(i + 1), 1.0] for i in range(count)], [f"id_{i}" for i in range(count)]


def _meta(count):
    return [{"chunk_index": i} for i in range(count)]


@pytest.mark.asyncio
async def test_empty_collection_cleanup_does_not_erase_a_concurrent_upload(tmp_path, monkeypatch):
    """An upload that arrives between the empty check and the delete must survive.

    Two stores are used because each file retriever builds its own store on the same directory.
    """
    deleter, uploader = _persistent_store(tmp_path), _persistent_store(tmp_path)
    assert await deleter.connect() and await uploader.connect()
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
    assert await uploader.add_vectors([[0.1, 0.2]], ["new"], _meta(1), collection_name="shared")
    assert await cleanup is True

    assert (await uploader.get_collection_info("shared"))["count"] == 1


@pytest.mark.asyncio
async def test_delete_collection_if_empty_keeps_a_collection_with_vectors(tmp_path):
    store = _persistent_store(tmp_path)
    assert await store.connect()
    assert await store.add_vectors([[0.1, 0.2]], ["a"], _meta(1), collection_name="shared")

    assert await store.delete_collection_if_empty("shared") is False
    assert await store.collection_exists("shared")


@pytest.mark.asyncio
async def test_add_vectors_recovers_from_a_deleted_collection_handle(tmp_path):
    """A cached handle to a collection deleted elsewhere must not make uploads fail."""
    store, other = _persistent_store(tmp_path), _persistent_store(tmp_path)
    assert await store.connect() and await other.connect()
    assert await store.add_vectors([[0.1, 0.2]], ["old"], _meta(1), collection_name="shared")
    assert await other.delete_collection("shared")

    assert await store.add_vectors([[0.1, 0.2]], ["new"], _meta(1), collection_name="shared")
    assert (await store.get_collection_info("shared"))["count"] == 1


@pytest.mark.asyncio
async def test_add_vectors_accepts_more_than_chromas_max_batch(tmp_path):
    store = _persistent_store(tmp_path)
    assert await store.connect()
    count = store._client.get_max_batch_size() + 1
    vectors, ids = _vectors(count)

    assert await store.add_vectors(vectors, ids, _meta(count), collection_name="large")
    assert (await store.get_collection_info("large"))["count"] == count


@pytest.mark.asyncio
async def test_failed_add_vectors_removes_only_the_vectors_it_added(tmp_path, monkeypatch):
    """A write that fails partway must not leave part of a file searchable, or drop older vectors."""
    store = _persistent_store(tmp_path)
    assert await store.connect()
    vectors, ids = _vectors(250)
    assert await store.add_vectors(vectors[:1], ids[:1], _meta(1), collection_name="shared")

    collection = store._collections["shared"]
    upsert = collection.upsert
    calls = 0

    def failing_upsert(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("disk full")
        upsert(**kwargs)

    monkeypatch.setattr(collection, "upsert", failing_upsert)

    assert await store.add_vectors(vectors, ids, _meta(250), collection_name="shared") is False
    assert calls == 2
    assert collection.get()["ids"] == ["id_0"]


@pytest.mark.asyncio
async def test_add_vectors_rejects_mismatched_lengths(tmp_path):
    store = _persistent_store(tmp_path)
    assert await store.connect()
    assert await store.add_vectors([[0.1, 0.2]], ["a", "b"], _meta(1), collection_name="shared") is False
    assert await store.add_vectors([], [], collection_name="shared") is False


@pytest.mark.asyncio
async def test_chroma_calls_do_not_wait_for_the_default_thread_pool(tmp_path):
    """Slow LLM calls can fill asyncio's default pool; searches must not queue behind them."""
    store = _persistent_store(tmp_path)
    assert await store.connect()
    assert await store.add_vectors([[0.1, 0.2]], ["a"], _meta(1), collection_name="shared")

    release = threading.Event()
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
    blocker = asyncio.create_task(asyncio.to_thread(release.wait, 10))
    await asyncio.sleep(0)
    try:
        results = await asyncio.wait_for(store.search_vectors([0.1, 0.2], collection_name="shared"), timeout=3)
    finally:
        release.set()
        await blocker
    assert [r["id"] for r in results] == ["a"]


def _pause(monkeypatch, target, name, on_call=1):
    """Make the given call to `target.name` wait in its thread, before it does its work."""
    original = getattr(target, name)
    started, release = threading.Event(), threading.Event()
    calls = 0

    def paused(**kwargs):
        nonlocal calls
        calls += 1
        if calls == on_call:
            started.set()
            release.wait(10)
        return original(**kwargs)

    monkeypatch.setattr(target, name, paused)
    return started, release


@pytest.mark.parametrize("count, paused_batch", [(1, 1), (250, 2)])
@pytest.mark.parametrize("cancels", [1, 2])
@pytest.mark.asyncio
async def test_cancelled_add_vectors_removes_what_it_added(tmp_path, monkeypatch, count, paused_batch, cancels):
    """The write already running in a thread must finish and be undone, and older vectors kept."""
    store = _persistent_store(tmp_path)
    assert await store.connect()
    assert await store.add_vectors([[0.1, 0.2]], ["old"], _meta(1), collection_name="shared")
    collection = store._collections["shared"]
    started, release = _pause(monkeypatch, collection, "upsert", paused_batch)

    vectors, ids = _vectors(count)
    upload = asyncio.create_task(store.add_vectors(vectors, ids, _meta(count), collection_name="shared"))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        for _ in range(cancels):
            upload.cancel()
            await asyncio.sleep(0.05)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await upload

    await asyncio.sleep(0.2)  # let any write that outlived the upload land
    assert collection.get()["ids"] == ["old"]


@pytest.mark.asyncio
async def test_cancelled_delete_collection_does_not_erase_a_later_upload(tmp_path, monkeypatch):
    deleter, uploader = _persistent_store(tmp_path), _persistent_store(tmp_path)
    assert await deleter.connect() and await uploader.connect()
    assert await deleter.create_collection("shared", 2)
    started, release = _pause(monkeypatch, deleter._client, "delete_collection")

    cleanup = asyncio.create_task(deleter.delete_collection_if_empty("shared"))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        cleanup.cancel()
        upload = asyncio.create_task(
            uploader.add_vectors([[0.1, 0.2]], ["new"], _meta(1), collection_name="shared")
        )
        await asyncio.sleep(0.3)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await cleanup

    assert await upload
    await asyncio.sleep(0.2)  # let a delete that outlived its request land
    assert (await uploader.get_collection_info("shared")).get("count") == 1


@pytest.mark.asyncio
async def test_add_vectors_rejects_duplicate_ids_across_batches(tmp_path):
    store = _persistent_store(tmp_path)
    assert await store.connect()
    vectors, ids = _vectors(101)
    ids[100] = ids[0]

    assert await store.add_vectors(vectors, ids, _meta(101), collection_name="shared") is False
    assert not await store.collection_exists("shared")
