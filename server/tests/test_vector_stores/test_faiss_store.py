"""
Tests for FaissStore.

A second store opened on the same directory, without disconnecting the first,
stands in for a server that restarts after a crash.
"""

import asyncio
import json
import os
import sys
import threading
from pathlib import Path

import pytest

faiss = pytest.importorskip("faiss")
import numpy as np

SCRIPT_DIR = Path(__file__).parent.absolute()
SERVER_DIR = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SERVER_DIR))

from vector_stores.base.base_store import StoreConfig
from vector_stores.base.base_vector_store import BaseVectorStore
from vector_stores.implementations.faiss_store import FaissStore


async def _open_store(directory):
    store = FaissStore(StoreConfig(
        name="test", connection_params={"persist_directory": str(directory), "dimension": 2}
    ))
    assert await store.connect()
    return store


async def _add(store, vector_id, vector, text="text"):
    return await store.add_vectors([vector], [vector_id], [{"text": text}], collection_name="docs")


async def _search(store, vector=(1.0, 0.0), limit=10):
    hits = await store.search_vectors(list(vector), limit=limit, collection_name="docs")
    return [(hit["id"], hit["text"]) for hit in hits]


async def _count(store):
    return (await store.get_collection_info("docs")).get("count")


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.asyncio
async def test_adding_an_existing_id_replaces_its_vector(tmp_path, restart):
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "old")
    if restart:
        # hash() gives other values in a new process, so the saved integer ID is not the one computed now
        store._collections["docs"]["index"].remove_ids(
            np.array([store._collections["docs"]["metadata"]["a"]["int_id"]])
        )
        store._collections["docs"]["index"].add_with_ids(np.array([[1.0, 0.0]], dtype=np.float32), np.array([7]))
        store._collections["docs"]["metadata"]["a"]["int_id"] = 7

    assert await _add(store, "a", [0.0, 1.0], "new")

    assert await _count(store) == 1
    assert await _search(store) == [("a", "new")]
    assert (await store.get_vector("a", "docs"))["vector"] == [0.0, 1.0]


@pytest.mark.parametrize("vectors, ids", [([[1.0, 2.0, 3.0]], ["a"]), ([[0.0, 1.0]], ["a", "b"])])
@pytest.mark.asyncio
async def test_rejected_vectors_leave_the_stored_one_in_place(tmp_path, vectors, ids):
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "old")

    assert await store.add_vectors(vectors, ids, collection_name="docs") is False

    assert await _search(store) == [("a", "old")]


@pytest.mark.asyncio
async def test_writes_survive_a_crash(tmp_path):
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "a")
    assert await _add(store, "b", [0.0, 1.0], "b")
    assert await _search(await _open_store(tmp_path)) == [("a", "a"), ("b", "b")]

    assert await store.delete_vector("a", "docs")
    assert await _search(await _open_store(tmp_path)) == [("b", "b")]

    assert await store.create_collection("empty", 2)
    assert await (await _open_store(tmp_path)).collection_exists("empty")


def _fail_next(monkeypatch, target, name):
    """Make the next call to `target.name` fail, as on a full disk."""
    original = getattr(target, name)
    failed = False

    def fail_once(*args, **kwargs):
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("disk full")
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, fail_once)


@pytest.mark.parametrize("target, name", [(faiss, "write_index"), (json, "dump"), (os, "replace")])
@pytest.mark.parametrize("operation", ["add", "replace", "delete"])
@pytest.mark.asyncio
async def test_a_failed_save_changes_nothing(tmp_path, monkeypatch, operation, target, name):
    """Neither the live store, the files, nor the next successful save may contain the failed change."""
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "a")
    _fail_next(monkeypatch, target, name)

    if operation == "add":
        assert await _add(store, "b", [0.0, 1.0], "b") is False
    elif operation == "replace":
        assert await _add(store, "a", [0.0, 1.0], "new") is False
    else:
        assert await store.delete_vector("a", "docs") is False

    for current in (store, await _open_store(tmp_path)):
        assert await _search(current) == [("a", "a")]
        assert (await current.get_vector("a", "docs"))["vector"] == [1.0, 0.0]

    assert await _add(store, "c", [0.0, 1.0], "c")
    for current in (store, await _open_store(tmp_path)):
        assert await _search(current) == [("a", "a"), ("c", "c")]
        assert await _count(current) == 2


@pytest.mark.parametrize("create", [
    lambda store: store.create_collection("docs", 2),
    lambda store: _add(store, "a", [1.0, 0.0]),
])
@pytest.mark.asyncio
async def test_a_failed_save_does_not_create_a_collection(tmp_path, monkeypatch, create):
    store = await _open_store(tmp_path)
    _fail_next(monkeypatch, faiss, "write_index")

    assert await create(store) is False

    assert not await store.collection_exists("docs")
    assert not await (await _open_store(tmp_path)).collection_exists("docs")


@pytest.mark.asyncio
async def test_a_failed_delete_keeps_the_collection(tmp_path, monkeypatch):
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "a")
    _fail_next(monkeypatch, os, "remove")

    assert await store.delete_collection("docs") is False

    for current in (store, await _open_store(tmp_path)):
        assert await _search(current) == [("a", "a")]


@pytest.mark.asyncio
async def test_a_cancelled_write_whose_save_fails_is_undone(tmp_path, monkeypatch):
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "a")
    _fail_next(monkeypatch, os, "replace")
    started, release = _pause_save(monkeypatch)

    upload = asyncio.create_task(_add(store, "b", [0.0, 1.0], "b"))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        upload.cancel()
        await asyncio.sleep(0.05)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await upload

    assert await _search(store) == [("a", "a")]


@pytest.mark.asyncio
async def test_a_repeated_id_in_one_batch_keeps_only_its_last_entry(tmp_path):
    store = await _open_store(tmp_path)

    assert await store.add_vectors(
        [[1.0, 0.0], [0.5, 0.5], [0.0, 1.0]], ["a", "b", "a"],
        [{"text": "first"}, {"text": "b"}, {"text": "last"}], collection_name="docs",
    )

    assert await _count(store) == 2
    assert await _search(store) == [("b", "b"), ("a", "last")]
    assert (await store.get_vector("a", "docs"))["vector"] == [0.0, 1.0]


@pytest.mark.asyncio
async def test_metadata_that_json_cannot_store_does_not_stop_saves(tmp_path):
    store = await _open_store(tmp_path)
    assert await store.add_vectors([[1.0, 0.0]], ["a"], [{"text": "a", "path": Path("x")}], collection_name="docs")
    assert await _search(await _open_store(tmp_path)) == [("a", "a")]


@pytest.mark.asyncio
async def test_get_vector_reads_a_collection_saved_by_an_older_version(tmp_path):
    """Older versions saved an IndexIDMap, which can't return a vector by ID."""
    (tmp_path / "docs").mkdir()
    index = faiss.IndexIDMap(faiss.IndexFlatL2(2))
    index.add_with_ids(np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32), np.array([7, 9]))
    faiss.write_index(index, str(tmp_path / "docs" / "faiss.index"))
    (tmp_path / "docs" / "metadata.json").write_text(json.dumps({
        "a": {"metadata": {"text": "a"}, "int_id": 7},
        "b": {"metadata": {"text": "b"}, "int_id": 9},
        "torn": {"metadata": {"text": "its vector was never saved"}, "int_id": 11},
    }))

    store = await _open_store(tmp_path)

    assert (await store.get_vector("b", "docs"))["vector"] == [0.0, 1.0]
    assert await store.get_vector("torn", "docs") is None
    assert await _search(store) == [("a", "a"), ("b", "b")]
    assert await store.delete_vector("a", "docs")
    assert await _search(await _open_store(tmp_path)) == [("b", "b")]
    assert await store.delete_collection("docs")
    assert not await (await _open_store(tmp_path)).collection_exists("docs")


@pytest.mark.asyncio
async def test_metadata_only_update_does_not_delete_the_vector(tmp_path):
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "a")

    assert await store.update_vector("a", metadata={"text": "new"}, collection_name="docs") is False

    assert await _search(store) == [("a", "a")]


def _pause_save(monkeypatch):
    """Make the next index save wait in its thread."""
    write_index = faiss.write_index
    started, release = threading.Event(), threading.Event()

    def paused(*args):
        if not started.is_set():
            started.set()
            release.wait(5)
        return write_index(*args)

    monkeypatch.setattr(faiss, "write_index", paused)
    return started, release


@pytest.mark.asyncio
async def test_a_slow_save_does_not_block_searches(tmp_path, monkeypatch):
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "a")
    started, release = _pause_save(monkeypatch)

    upload = asyncio.create_task(_add(store, "b", [0.0, 1.0], "b"))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        assert not upload.done()
        assert ("a", "a") in await _search(store)
    finally:
        release.set()
    assert await upload


@pytest.mark.asyncio
async def test_empty_collection_cleanup_does_not_erase_a_concurrent_upload(tmp_path, monkeypatch):
    store = await _open_store(tmp_path)
    assert await store.create_collection("docs", 2)
    started, release = _pause_save(monkeypatch)

    upload = asyncio.create_task(_add(store, "a", [1.0, 0.0], "a"))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        upload.cancel()  # the save keeps running, so the cleanup still has to wait for it
        cleanup = asyncio.create_task(store.delete_collection_if_empty("docs"))
        await asyncio.sleep(0.1)
        assert not cleanup.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await upload

    assert await cleanup is False
    assert await _search(await _open_store(tmp_path)) == [("a", "a")]
    assert await store.delete_vector("a", "docs")
    assert await store.delete_collection_if_empty("docs") is True
    assert not await (await _open_store(tmp_path)).collection_exists("docs")


@pytest.mark.asyncio
async def test_delete_vectors_saves_once(tmp_path, monkeypatch):
    """Each save rewrites the whole collection, so deleting a file must not save once per chunk."""
    store = await _open_store(tmp_path)
    for vector_id in ("a", "b", "c"):
        assert await _add(store, vector_id, [1.0, 0.0], vector_id)
    saves = []
    write_index = faiss.write_index
    monkeypatch.setattr(faiss, "write_index", lambda *args: (saves.append(1), write_index(*args)))

    assert await store.delete_vectors(["a", "missing", "b"], "docs") == ["missing"]

    assert len(saves) == 1
    for current in (store, await _open_store(tmp_path)):
        assert await _search(current) == [("c", "c")]


@pytest.mark.asyncio
async def test_delete_vectors_reports_every_id_when_the_save_fails(tmp_path, monkeypatch):
    store = await _open_store(tmp_path)
    assert await _add(store, "a", [1.0, 0.0], "a")
    assert await _add(store, "b", [0.0, 1.0], "b")
    _fail_next(monkeypatch, os, "replace")

    assert await store.delete_vectors(["a", "b"], "docs") == ["a", "b"]

    assert await _search(store) == [("a", "a"), ("b", "b")]


@pytest.mark.asyncio
async def test_default_delete_vectors_continues_after_a_failure(tmp_path, monkeypatch):
    """Stores with no batch delete of their own delete one at a time."""
    store = await _open_store(tmp_path)
    deleted = []

    async def delete_vector(vector_id, collection_name=None):
        if vector_id == "raises":
            raise RuntimeError("connection lost")
        deleted.append((vector_id, collection_name))
        return vector_id != "refused"

    monkeypatch.setattr(store, "delete_vector", delete_vector)

    failed = await BaseVectorStore.delete_vectors(store, ["a", "raises", "refused", "b"], "docs")

    assert failed == ["raises", "refused"]
    assert deleted == [("a", "docs"), ("refused", "docs"), ("b", "docs")]
