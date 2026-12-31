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
import time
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
