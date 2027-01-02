"""
FAISS store implementation for vector operations.
"""

import asyncio
import contextlib
import logging
import os
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

try:
    import faiss
    import numpy as np
except ImportError:
    raise ImportError("faiss-cpu and numpy are required for FaissStore. Please install with 'pip install faiss-cpu numpy'")

from ..base.base_vector_store import BaseVectorStore
from ..base.base_store import StoreConfig, StoreStatus

logger = logging.getLogger(__name__)

# Saving rewrites the whole collection, so it runs on a thread. It gets its own pool:
# asyncio's default pool is shared with LLM calls that can hold every thread for a
# whole generation.
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="orbit-faiss")

# Width of the number that ends a collection file: where its metadata starts
_OFFSET_DIGITS = 20


async def _run_to_completion(func: Callable, *args) -> Any:
    """Run a blocking call on a thread. If cancelled, wait for it to finish before raising.

    A thread can't be interrupted, so a cancelled save would otherwise carry on
    after its caller has released the write lock. If the call failed as well, its
    error is the cause of the CancelledError.
    """
    future = asyncio.get_running_loop().run_in_executor(_executor, func, *args)
    cancelled = None
    while not future.done():
        try:
            await asyncio.wait([future])
        except asyncio.CancelledError as e:
            cancelled = e
    if cancelled:
        raise cancelled from future.exception()
    return future.result()

class FaissStore(BaseVectorStore):
    """
    FAISS store implementation for vector operations.
    This store is file-based and supports multiple collections.
    Each collection is one file: the FAISS index, then the metadata as JSON, then the
    JSON's offset. Keeping both in one file lets a save replace them in a single step.
    """

    def __init__(self, config: StoreConfig):
        super().__init__(config)

        self.persist_directory = self.config.connection_params.get('persist_directory', './faiss_db')
        self.embedding_dim = self.config.connection_params.get('dimension', 768) # Should be set by embedding provider

        # Multi-collection support: collection_name -> {index, metadata}
        self._collections: dict[str, dict[str, Any]] = {}

        # Held while a collection is changed and saved
        self._write_lock = asyncio.Lock()

        if not os.path.exists(self.persist_directory):
            os.makedirs(self.persist_directory)

    def _get_collection_paths(self, collection_name: str):
        """Get the file paths for a collection."""
        collection_dir = os.path.join(self.persist_directory, collection_name)
        if not os.path.exists(collection_dir):
            os.makedirs(collection_dir)
        return {
            'data': os.path.join(collection_dir, 'collection.faiss'),
            # Older versions saved two files
            'index': os.path.join(collection_dir, 'faiss.index'),
            'metadata': os.path.join(collection_dir, 'metadata.json')
        }

    async def connect(self) -> bool:
        if self.status == StoreStatus.CONNECTED:
            return True
        self.status = StoreStatus.CONNECTING
        try:
            # Load all existing collections from disk
            self._load_all_collections()
            self.status = StoreStatus.CONNECTED
            logger.debug(f"FaissStore '{self.config.name}' connected and loaded from '{self.persist_directory}'.")
            return True
        except Exception as e:  # noqa: BLE001 - faiss/disk-load boundary; connection must fail safe
            logger.error(f"Error connecting to FaissStore: {e}")
            self.status = StoreStatus.ERROR
            return False

    async def disconnect(self) -> None:
        if self.status == StoreStatus.CONNECTED:
            # Every write is saved as it happens, so only wait for one in progress
            async with self._write_lock:
                self.status = StoreStatus.DISCONNECTED
            logger.info(f"FaissStore '{self.config.name}' disconnected.")

    async def health_check(self) -> bool:
        return self.status == StoreStatus.CONNECTED

    def _load_all_collections(self):
        """Load all collections from persist directory."""
        if not os.path.exists(self.persist_directory):
            return

        for collection_name in os.listdir(self.persist_directory):
            collection_path = os.path.join(self.persist_directory, collection_name)
            if os.path.isdir(collection_path):
                self._load_collection(collection_name)

    def _load_collection(self, collection_name: str):
        """Load a specific collection's index and metadata."""
        paths = self._get_collection_paths(collection_name)

        if os.path.exists(paths['data']):
            index = faiss.read_index(paths['data'])
            with open(paths['data'], 'rb') as f:
                f.seek(-_OFFSET_DIGITS, os.SEEK_END)
                f.seek(int(f.read()))
                metadata = json.loads(f.read()[:-_OFFSET_DIGITS])
        elif os.path.exists(paths['index']):
            index = self._with_vector_lookup(faiss.read_index(paths['index']))
            metadata = {}
            if os.path.exists(paths['metadata']):
                with open(paths['metadata'], 'r') as f:
                    metadata = json.load(f)
            # The two files were not saved together, so drop entries whose vector is missing
            stored = set(faiss.vector_to_array(index.id_map).tolist())
            metadata = {id_: entry for id_, entry in metadata.items() if entry['int_id'] in stored}
        else:
            return  # left by a collection that was never saved

        logger.debug(f"Loaded FAISS collection '{collection_name}'. Size: {index.ntotal}")
        self._collections[collection_name] = {
            'index': index,
            'metadata': metadata
        }

    @staticmethod
    def _with_vector_lookup(index):
        """Convert an IndexIDMap, which older versions saved, to one that can return a vector by ID."""
        if isinstance(index, faiss.IndexIDMap2):
            return index
        converted = faiss.IndexIDMap2(faiss.IndexFlatL2(index.d))
        if index.ntotal:
            converted.add_with_ids(index.index.reconstruct_n(0, index.ntotal), faiss.vector_to_array(index.id_map))
        return converted

    def _write_file(self, collection_name: str):
        """Write a collection to disk, replacing its file only once the new one is complete."""
        paths = self._get_collection_paths(collection_name)
        collection = self._collections[collection_name]
        temp_path = paths['data'] + '.tmp'

        faiss.write_index(collection['index'], temp_path)
        offset = os.path.getsize(temp_path)
        with open(temp_path, 'a') as f:
            json.dump(collection['metadata'], f, default=str)
            f.write(f"{offset:0{_OFFSET_DIGITS}d}")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, paths['data'])

        # No longer read now that the new file exists, so failing to remove them is harmless
        for old_path in (paths['index'], paths['metadata']):
            with contextlib.suppress(OSError):
                os.remove(old_path)

    async def _save_or_undo(self, collection_name: str, undo: Callable[[], Any]) -> bool:
        """Save a changed collection, or undo the change if that fails. The caller must hold the write lock."""
        try:
            await _run_to_completion(self._write_file, collection_name)
            return True
        except asyncio.CancelledError as e:
            if e.__cause__:
                undo()
            raise
        except Exception as e:  # noqa: BLE001 - faiss/disk-write boundary; report the failed write to the caller
            logger.error(f"Error saving FAISS collection '{collection_name}': {e}")
            undo()
            return False

    @staticmethod
    def _swap(collection: dict[str, Any], remove: list[str], add: dict[str, tuple]) -> dict[str, tuple]:
        """
        Remove and add vectors in memory.

        Args:
            collection: Collection to change
            remove: Vector IDs to remove; those not stored are ignored
            add: Vector ID to (vector, metadata entry)

        Returns:
            The removed vectors, in the same form as `add`, so that a second call can undo this one
        """
        index, entries = collection['index'], collection['metadata']
        # Use the saved integer IDs: hash() gives other values after a restart
        removed = {id_: (index.reconstruct(entries[id_]['int_id']), entries[id_]) for id_ in remove if id_ in entries}
        if removed:
            index.remove_ids(np.array([entry['int_id'] for _, entry in removed.values()]))
            for id_ in removed:
                del entries[id_]
        if add:
            index.add_with_ids(
                np.array([vector for vector, _ in add.values()], dtype=np.float32),
                np.array([entry['int_id'] for _, entry in add.values()])
            )
            entries.update({id_: entry for id_, (_, entry) in add.items()})
        return removed

    async def add_vectors(self, vectors: list[list[float]], ids: list[str], metadata: Optional[list[dict[str, Any]]] = None, collection_name: Optional[str] = None, documents: Optional[list[str]] = None) -> bool:
        if not vectors:
            return True

        collection_name = collection_name or self._default_collection

        np_vectors = np.array(vectors, dtype=np.float32)

        async with self._write_lock:
            # Checked before anything changes, so a rejected write can't remove stored vectors
            existing = self._collections.get(collection_name)
            dimension = existing['index'].d if existing else self.embedding_dim
            if np_vectors.shape != (len(ids), dimension):
                logger.error(
                    f"Cannot add vectors to FAISS collection '{collection_name}': got shape {np_vectors.shape}, "
                    f"expected {(len(ids), dimension)}"
                )
                return False

            # Ensure collection exists
            if not existing:
                self._new_collection(collection_name, dimension)

            collection = self._collections[collection_name]

            # By ID, so a repeated ID keeps only its last vector and metadata
            new = {}
            for i, id_str in enumerate(ids):
                # Prepare metadata with text support
                vector_metadata = metadata[i].copy() if metadata and i < len(metadata) else {}

                # Add document text if provided
                if documents and i < len(documents):
                    vector_metadata["text"] = documents[i]
                    vector_metadata["content"] = documents[i]
                elif "text" not in vector_metadata and "content" not in vector_metadata:
                    # Try to extract from existing metadata
                    text = vector_metadata.get('text') or vector_metadata.get('content') or vector_metadata.get('document')
                    if text:
                        vector_metadata["text"] = text
                        vector_metadata["content"] = text

                new[id_str] = (np_vectors[i], {
                    "metadata": vector_metadata,
                    # FAISS requires integer IDs for IndexIDMap2
                    "int_id": abs(hash(id_str)) % (2**63 - 1)
                })

            # FAISS keeps both vectors when an ID is added twice, so remove the stored one
            replaced = self._swap(collection, list(new), new)

            def undo():
                if existing:
                    self._swap(collection, list(new), replaced)
                else:
                    del self._collections[collection_name]

            if not await self._save_or_undo(collection_name, undo):
                return False

        logger.debug(f"Added {len(new)} vectors to FAISS collection '{collection_name}'")
        return True

    async def search_vectors(self, query_vector: list[float], limit: int = 10, collection_name: Optional[str] = None, filter_metadata: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
        collection_name = collection_name or self._default_collection

        # Check if collection exists
        if collection_name not in self._collections:
            logger.warning(f"Collection '{collection_name}' not found")
            return []

        collection = self._collections[collection_name]

        if collection['index'].ntotal == 0:
            return []

        np_query = np.array([query_vector], dtype=np.float32)
        distances, int_indices = collection['index'].search(np_query, limit)

        int_id_to_str_id = {v['int_id']: k for k, v in collection['metadata'].items()}

        results = []
        for i, int_id in enumerate(int_indices[0]):
            if int_id in int_id_to_str_id:
                str_id = int_id_to_str_id[int_id]
                meta = collection['metadata'][str_id]
                metadata = meta["metadata"]

                # Extract text for file chunking support
                text = metadata.get('text', metadata.get('content', ''))

                # Client-side metadata filtering (FAISS doesn't support server-side filtering)
                if filter_metadata:
                    matches = all(metadata.get(k) == v for k, v in filter_metadata.items())
                    if not matches:
                        continue

                results.append({
                    "id": str_id,
                    "score": 1.0 / (1.0 + distances[0][i]),  # L2 distance to similarity: [0, inf) -> (0, 1]
                    "metadata": metadata,
                    "text": text,
                    "content": text
                })

        return results

    async def get_vector(self, vector_id: str, collection_name: Optional[str] = None) -> Optional[dict[str, Any]]:
        collection_name = collection_name or self._default_collection

        if collection_name not in self._collections:
            return None

        collection = self._collections[collection_name]

        if vector_id in collection['metadata']:
            int_id = collection['metadata'][vector_id]["int_id"]
            vector = collection['index'].reconstruct(int_id)
            return {
                "id": vector_id,
                "vector": vector.tolist(),
                "metadata": collection['metadata'][vector_id]["metadata"]
            }
        return None

    async def update_vector(self, vector_id: str, vector: Optional[list[float]] = None, metadata: Optional[dict[str, Any]] = None, collection_name: Optional[str] = None) -> bool:
        logger.warning("FAISS does not support efficient updates. Re-adding the vector.")

        if vector is None:
            logger.error("Updating metadata without providing a vector is not supported in this FAISS implementation.")
            return False

        return await self.add_vectors([vector], [vector_id], [metadata] if metadata else None, collection_name)

    async def delete_vector(self, vector_id: str, collection_name: Optional[str] = None) -> bool:
        return not await self.delete_vectors([vector_id], collection_name)

    async def delete_vectors(self, vector_ids: list[str], collection_name: Optional[str] = None) -> list[str]:
        """Delete several vectors with a single save. Returns the IDs that could not be deleted."""
        collection_name = collection_name or self._default_collection

        async with self._write_lock:
            if collection_name not in self._collections:
                return vector_ids

            collection = self._collections[collection_name]
            removed = self._swap(collection, vector_ids, {})
            if removed and not await self._save_or_undo(
                collection_name, lambda: self._swap(collection, [], removed)
            ):
                return vector_ids
            return [id_ for id_ in vector_ids if id_ not in removed]

    async def create_collection(self, collection_name: str, dimension: int, **kwargs) -> bool:
        async with self._write_lock:
            if collection_name in self._collections:
                logger.debug(f"Collection '{collection_name}' already exists")
                return True

            self._new_collection(collection_name, dimension)
            return await self._save_or_undo(collection_name, lambda: self._collections.pop(collection_name))

    def _new_collection(self, collection_name: str, dimension: int) -> None:
        """Add an empty collection in memory. The caller must hold the write lock."""
        if dimension != self.embedding_dim:
            logger.warning(f"Dimension mismatch. Expected {self.embedding_dim}, got {dimension}. Using {self.embedding_dim}.")

        # Create new collection
        self._collections[collection_name] = {
            'index': faiss.IndexIDMap2(faiss.IndexFlatL2(self.embedding_dim)),
            'metadata': {}
        }

        logger.debug(f"Created FAISS collection '{collection_name}'")

    async def delete_collection(self, collection_name: str) -> bool:
        async with self._write_lock:
            return self._delete_collection_locked(collection_name)

    async def delete_collection_if_empty(self, collection_name: str) -> bool:
        """Delete a collection only if it is empty, with no write able to land in between."""
        async with self._write_lock:
            info = await self.get_collection_info(collection_name)
            if info.get('count') != 0:
                return False
            return self._delete_collection_locked(collection_name)

    def _delete_collection_locked(self, collection_name: str) -> bool:
        """Delete a collection. The caller must hold the write lock."""
        if collection_name not in self._collections:
            logger.warning(f"Collection '{collection_name}' does not exist")
            return False

        paths = self._get_collection_paths(collection_name)
        try:
            # The file that is loaded goes last, so a failure part way keeps the collection
            for path in (paths['index'], paths['metadata'], paths['data'] + '.tmp', paths['data']):
                if os.path.exists(path):
                    os.remove(path)
            del self._collections[collection_name]

            # Remove collection directory if empty
            collection_dir = os.path.dirname(paths['data'])
            if os.path.exists(collection_dir) and not os.listdir(collection_dir):
                os.rmdir(collection_dir)

            logger.info(f"Deleted FAISS collection '{collection_name}'")
            return True
        except Exception as e:  # noqa: BLE001 - filesystem cleanup boundary; best-effort deletion
            logger.error(f"Error deleting collection files: {e}")
            return False

    async def list_collections(self) -> list[str]:
        return list(self._collections.keys())

    async def collection_exists(self, collection_name: str) -> bool:
        return collection_name in self._collections

    async def get_collection_info(self, collection_name: str) -> dict[str, Any]:
        if collection_name not in self._collections:
            return {"error": "Collection not found", "name": collection_name}

        collection = self._collections[collection_name]
        return {
            "name": collection_name,
            "count": collection['index'].ntotal,
            "dimension": self.embedding_dim,
            "metadata": {
                "dimension": self.embedding_dim
            }
        }
