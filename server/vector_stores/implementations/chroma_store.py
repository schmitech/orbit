"""
ChromaDB store implementation for vector operations.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, Optional
from weakref import WeakValueDictionary

from ..base.base_vector_store import BaseVectorStore
from ..base.base_store import StoreConfig, StoreStatus

logger = logging.getLogger(__name__)

# Chroma's native upsert holds the GIL until it returns, so a worker thread alone
# doesn't keep the event loop free. Small batches bound each stall.
_UPSERT_BATCH_SIZE = 100

# Chroma gets its own threads: asyncio's default pool is shared with LLM calls
# that can hold every thread for a whole generation.
_executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="orbit-chroma")

# Write locks by (persist directory, collection). Shared across stores because
# each file retriever builds its own ChromaStore on the same directory. An entry
# goes away once no write is using it.
_write_locks: WeakValueDictionary[tuple[str | None, str], asyncio.Lock] = WeakValueDictionary()


async def _run_blocking(func: Callable, *args, **kwargs) -> Any:
    """Run a blocking Chroma call on the Chroma thread pool."""
    return await asyncio.get_running_loop().run_in_executor(_executor, partial(func, *args, **kwargs))


async def _run_to_completion(func: Callable, *args, **kwargs) -> Any:
    """Like _run_blocking, but if cancelled, wait for the call to finish before raising.

    A thread can't be interrupted, so a cancelled write would otherwise carry on
    after its caller has released the write lock.
    """
    future = asyncio.ensure_future(_run_blocking(func, *args, **kwargs))
    cancelled = None
    while not future.done():
        try:
            await asyncio.wait([future])
        except asyncio.CancelledError as e:
            cancelled = e
    if cancelled:
        future.exception()  # mark as retrieved; the cancellation takes precedence
        raise cancelled
    return future.result()


def _sanitize_chroma_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """JSON-encode any dict-valued metadata field.

    ChromaDB's upsert() accepts only str/int/float/bool/list/None metadata
    values and rejects a dict outright (even an empty one), raising for the
    whole batch. Callers build chunk metadata by merging file-level metadata
    (e.g. HTMLProcessor's `meta_tags`) into every chunk, so a single
    dict-valued field anywhere upstream would otherwise fail indexing for
    every chunk in the file.
    """
    return {
        key: json.dumps(value) if isinstance(value, dict) else value
        for key, value in metadata.items()
    }


class ChromaStore(BaseVectorStore):
    """
    ChromaDB store implementation providing vector storage and similarity search.

    This implementation provides:
    - Vector storage and retrieval
    - Similarity search with various distance metrics
    - Collection managemen
    - Metadata filtering and search
    - Persistent and ephemeral storage options
    """

    def __init__(self, config: StoreConfig):
        """
        Initialize ChromaDB store.

        Args:
            config: Store configuration
        """
        super().__init__(config)

        # ChromaDB-specific configuration
        self.persist_directory = config.connection_params.get('persist_directory')
        self.allow_reset = config.connection_params.get('allow_reset', False)

        # Connection and state
        self._client = None
        self._collections = {}  # Cache for collection objects

        # Create persist directory if specified
        if self.persist_directory:
            Path(self.persist_directory).mkdir(parents=True, exist_ok=True)

    def _write_lock(self, collection_name: str) -> asyncio.Lock:
        """Lock that keeps a collection from being deleted while it is written to."""
        directory = str(Path(self.persist_directory).resolve()) if self.persist_directory else None
        return _write_locks.setdefault((directory, collection_name), asyncio.Lock())

    async def connect(self) -> bool:
        """
        Establish connection to ChromaDB.

        Returns:
            True if connection successful, False otherwise
        """
        if self.status == StoreStatus.CONNECTED:
            return True

        self.status = StoreStatus.CONNECTING

        try:
            import chromadb
            from chromadb.config import Settings

            # Configure ChromaDB clien
            if self.persist_directory:
                # Persistent clien
                self._client = chromadb.PersistentClient(
                    path=self.persist_directory,
                    settings=Settings(
                        allow_reset=self.allow_reset,
                        anonymized_telemetry=False
                    )
                )
            else:
                # Ephemeral clien
                self._client = chromadb.EphemeralClient(
                    settings=Settings(
                        allow_reset=self.allow_reset,
                        anonymized_telemetry=False
                    )
                )

            self.status = StoreStatus.CONNECTED
            logger.debug(f"ChromaDB store {self.config.name} connected successfully")
            return True

        except ImportError:
            logger.error("ChromaDB not available. Install with: pip install chromadb")
            self.status = StoreStatus.ERROR
            return False
        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error connecting to ChromaDB: {e}")
            self.status = StoreStatus.ERROR
            return False

    async def disconnect(self) -> None:
        """Close ChromaDB connection and cleanup resources."""
        if self._client:
            try:
                # Clear collection cache
                self._collections.clear()

                # ChromaDB client doesn't need explicit disconnection
                self._client = None
                self.status = StoreStatus.DISCONNECTED
                logger.info(f"ChromaDB store {self.config.name} disconnected")

            except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
                logger.error(f"Error disconnecting from ChromaDB: {e}")
                self.status = StoreStatus.ERROR

    async def health_check(self) -> bool:
        """
        Check if ChromaDB connection is healthy.

        Returns:
            True if healthy, False otherwise
        """
        try:
            if not self._client:
                return False

            # Try to list collections as a health check
            await _run_blocking(self._client.list_collections)
            return True

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"ChromaDB health check failed: {e}")
            return False

    async def add_vectors(self,
                         vectors: list[list[float]],
                         ids: list[str],
                         metadata: Optional[list[dict[str, Any]]] = None,
                         collection_name: Optional[str] = None,
                         documents: Optional[list[str]] = None) -> bool:
        """
        Add vectors to ChromaDB collection.

        Args:
            vectors: List of vector embeddings
            ids: Unique identifiers for each vector
            metadata: Optional metadata for each vector
            collection_name: Name of the collection to add to
            documents: Optional list of text documents (required for ChromaDB search)

        Returns:
            True if successful, False otherwise
        """
        await self.ensure_connected()
        self.update_access_time()

        collection_name = collection_name or self._default_collection

        try:
            # Batches are slices, which would hide a length mismatch from Chroma
            if not vectors or len(ids) != len(vectors) or (metadata and len(metadata) != len(vectors)):
                raise ValueError("vectors, ids and metadata must be non-empty and the same length")
            # Chroma only checks for duplicates within a batch
            if len(set(ids)) != len(ids):
                raise ValueError("ids must be unique")

            # Prepare documents (ChromaDB expects string documents)
            # If documents provided, use them; otherwise try to extract from metadata, or use placeholder
            if documents and len(documents) == len(vectors):
                doc_texts = documents
            elif metadata:
                # Try to extract text from metadata
                doc_texts = []
                for meta in metadata:
                    # Check for common text fields in metadata
                    text = meta.get('text') or meta.get('content') or meta.get('document') or ''
                    doc_texts.append(text if text else f"vector_{len(doc_texts)}")
            else:
                doc_texts = [f"vector_{i}" for i in range(len(vectors))]

            metadatas = [_sanitize_chroma_metadata(meta) for meta in metadata] if metadata else [{}] * len(vectors)

            from chromadb.errors import NotFoundError

            async with self._write_lock(collection_name):
                collection = await self._get_or_create_collection(collection_name, len(vectors[0]))
                try:
                    await self._upsert_batches(collection, vectors, ids, metadatas, doc_texts)
                except NotFoundError:
                    # The cached handle points to a collection that was deleted elsewhere
                    self._collections.pop(collection_name, None)
                    collection = await self._get_or_create_collection(collection_name, len(vectors[0]))
                    await self._upsert_batches(collection, vectors, ids, metadatas, doc_texts)

            logger.debug(f"Added {len(vectors)} vectors to collection {collection_name}")
            return True

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error adding vectors to ChromaDB: {e}")
            return False

    async def _upsert_batches(self, collection, vectors, ids, metadatas, documents) -> None:
        """
        Upsert in batches.

        On failure or cancellation, remove the vectors this call added. Vectors it
        had already overwritten keep their new values; they are not restored.
        """
        added = []

        def remove_added():
            for start in range(0, len(added), _UPSERT_BATCH_SIZE):
                collection.delete(ids=added[start:start + _UPSERT_BATCH_SIZE])

        try:
            for start in range(0, len(ids), _UPSERT_BATCH_SIZE):
                batch = slice(start, start + _UPSERT_BATCH_SIZE)
                existing = set((await _run_blocking(collection.get, ids=ids[batch], include=[]))['ids'])

                # Recorded before the write, since a cancelled write still lands
                added.extend(vector_id for vector_id in ids[batch] if vector_id not in existing)

                # Upsert rather than add: an id that already exists (e.g. a
                # ChunkManager retry re-storing a piece with a deterministic id)
                # must be recognized as already stored, not rejected as a
                # duplicate -- collection.add() raises on an existing id.
                await _run_to_completion(
                    collection.upsert,
                    embeddings=vectors[batch],
                    documents=documents[batch],
                    metadatas=metadatas[batch],
                    ids=ids[batch]
                )
        except BaseException:  # includes CancelledError
            try:
                await _run_to_completion(remove_added)
            except Exception as e:  # noqa: BLE001 - best-effort cleanup must not hide the original error
                logger.warning(f"Could not remove vectors from a failed write: {e}")
            raise

    async def search_vectors(self,
                           query_vector: list[float],
                           limit: int = 10,
                           collection_name: Optional[str] = None,
                           filter_metadata: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
        """
        Search for similar vectors in ChromaDB.

        Args:
            query_vector: Query vector for similarity search
            limit: Maximum number of results to return
            collection_name: Name of the collection to search
            filter_metadata: Optional metadata filters

        Returns:
            List of search results with scores and metadata
        """
        await self.ensure_connected()
        self.update_access_time()

        collection_name = collection_name or self._default_collection

        try:
            collection = await self._get_collection(collection_name)
            if not collection:
                logger.warning(f"Collection {collection_name} not found")
                return []

            # ChromaDB's `where` rejects a bare dict with more than one key
            # (it expects exactly one operator per clause) -- combine
            # multiple equality filters with $and.
            where = filter_metadata
            if filter_metadata and len(filter_metadata) > 1:
                where = {"$and": [{k: v} for k, v in filter_metadata.items()]}

            # Perform search (include documents for ChromaDB)
            results = await _run_blocking(
                collection.query,
                query_embeddings=[query_vector],
                n_results=limit,
                where=where,
                include=['embeddings', 'metadatas', 'distances', 'documents']
            )

            # Format results
            formatted_results = []
            if results['ids'] and results['ids'][0]:
                # Get distance function to properly convert to similarity
                collection_metadata = collection.metadata or {}
                distance_function = collection_metadata.get('hnsw:space', 'cosine')

                for i, vector_id in enumerate(results['ids'][0]):
                    distance = results['distances'][0][i]

                    # Convert distance to similarity score based on metric
                    if distance_function == 'cosine':
                        # ChromaDB cosine distance = 1 - cosine_similarity
                        # Distance range: [0, 2], Similarity range: [-1, 1]
                        # Clamp to [0, 1] for consistency with Qdran
                        score = max(0.0, 1.0 - distance)
                    elif distance_function == 'l2':
                        # L2 distance: [0, inf), use exponential decay
                        score = 1.0 / (1.0 + distance)
                    elif distance_function == 'ip':
                        # Inner product: higher is better, can be negative
                        score = distance  # Already a similarity measure
                    else:
                        # Default: assume smaller distance is better
                        score = max(0, 1.0 - distance)

                    # Get document text if available
                    document_text = ''
                    if results.get('documents') and results['documents'][0] and i < len(results['documents'][0]):
                        document_text = results['documents'][0][i] or ''

                    result_item = {
                        'id': vector_id,
                        'score': score,
                        'metadata': results['metadatas'][0][i] if results['metadatas'] else {},
                        'vector': results['embeddings'][0][i] if results['embeddings'] else None,
                        'text': document_text,  # Include document tex
                        'content': document_text  # Also include as 'content' for compatibility
                    }
                    formatted_results.append(result_item)

            return formatted_results

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            # Check if this is a stale collection error and invalidate cache
            error_str = str(e).lower()
            if "does not exist" in error_str or "not found" in error_str:
                if collection_name in self._collections:
                    del self._collections[collection_name]
                    logger.warning(f"Invalidated stale collection cache for {collection_name}")

            # Handle embedding dimension mismatch gracefully
            if "expecting embedding with dimension" in error_str:
                query_dim = len(query_vector)
                logger.error(
                    f"Embedding dimension mismatch for collection '{collection_name}': "
                    f"Query embedding has {query_dim} dimensions but collection expects a different size. "
                    f"Please ensure the embedding model matches the one used to create the collection."
                )
            else:
                logger.error(f"Error searching vectors in ChromaDB: {e}")
            return []

    async def get_vector(self,
                        vector_id: str,
                        collection_name: Optional[str] = None) -> Optional[dict[str, Any]]:
        """
        Get a specific vector by ID from ChromaDB.

        Args:
            vector_id: ID of the vector to retrieve
            collection_name: Name of the collection

        Returns:
            Vector data with metadata or None if not found
        """
        await self.ensure_connected()
        self.update_access_time()

        collection_name = collection_name or self._default_collection

        try:
            collection = await self._get_collection(collection_name)
            if not collection:
                return None

            # Get vector by ID
            results = await _run_blocking(
                collection.get,
                ids=[vector_id],
                include=['embeddings', 'metadatas']
            )

            if results['ids'] and len(results['ids']) > 0:
                return {
                    'id': results['ids'][0],
                    'vector': results['embeddings'][0] if results['embeddings'] else None,
                    'metadata': results['metadatas'][0] if results['metadatas'] else {}
                }

            return None

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error getting vector from ChromaDB: {e}")
            return None

    async def update_vector(self,
                           vector_id: str,
                           vector: Optional[list[float]] = None,
                           metadata: Optional[dict[str, Any]] = None,
                           collection_name: Optional[str] = None) -> bool:
        """
        Update a vector and/or its metadata in ChromaDB.

        Args:
            vector_id: ID of the vector to update
            vector: New vector embeddings (optional)
            metadata: New metadata (optional)
            collection_name: Name of the collection

        Returns:
            True if successful, False otherwise
        """
        await self.ensure_connected()
        self.update_access_time()

        collection_name = collection_name or self._default_collection

        try:
            collection = await self._get_collection(collection_name)
            if not collection:
                return False

            update_params = {'ids': [vector_id]}

            if vector:
                update_params['embeddings'] = [vector]
                update_params['documents'] = ["vector_updated"]

            if metadata:
                update_params['metadatas'] = [metadata]

            # ChromaDB uses upsert for updates
            async with self._write_lock(collection_name):
                await _run_to_completion(collection.upsert, **update_params)

            logger.debug(f"Updated vector {vector_id} in collection {collection_name}")
            return True

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error updating vector in ChromaDB: {e}")
            return False

    async def delete_vector(self,
                           vector_id: str,
                           collection_name: Optional[str] = None) -> bool:
        """
        Delete a vector from ChromaDB.

        Args:
            vector_id: ID of the vector to delete
            collection_name: Name of the collection

        Returns:
            True if successful, False otherwise
        """
        await self.ensure_connected()
        self.update_access_time()

        collection_name = collection_name or self._default_collection

        try:
            collection = await self._get_collection(collection_name)
            if not collection:
                return False

            await _run_blocking(collection.delete, ids=[vector_id])

            logger.debug(f"Deleted vector {vector_id} from collection {collection_name}")
            return True

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error deleting vector from ChromaDB: {e}")
            return False

    async def create_collection(self,
                               collection_name: str,
                               dimension: int,
                               **kwargs) -> bool:
        """
        Create a new ChromaDB collection.

        Args:
            collection_name: Name of the collection
            dimension: Vector dimension (stored in metadata)
            **kwargs: Additional collection parameters

        Returns:
            True if successful, False otherwise
        """
        await self.ensure_connected()

        try:
            # Get distance function from config or use cosine as defaul
            distance_function = self.config.connection_params.get('distance_function', 'cosine')

            # Use get_or_create_collection to avoid race conditions
            # This is atomic and handles concurrent requests safely
            async with self._write_lock(collection_name):
                collection = await _run_blocking(
                    self._client.get_or_create_collection,
                    name=collection_name,
                    metadata={"dimension": dimension, "hnsw:space": distance_function, **kwargs}
                )

                # Cache the collection
                self._collections[collection_name] = collection

            logger.debug(f"Created/retrieved ChromaDB collection: {collection_name}")
            return True

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error creating ChromaDB collection: {e}")
            return False

    async def delete_collection(self, collection_name: str) -> bool:
        """
        Delete a ChromaDB collection.

        Args:
            collection_name: Name of the collection to delete

        Returns:
            True if successful, False otherwise
        """
        async with self._write_lock(collection_name):
            return await self._delete_collection_locked(collection_name)

    async def delete_collection_if_empty(self, collection_name: str) -> bool:
        """Delete a collection only if it is empty, with no write able to land in between."""
        async with self._write_lock(collection_name):
            info = await self.get_collection_info(collection_name)
            if info.get('count') != 0:
                return False
            return await self._delete_collection_locked(collection_name)

    async def _delete_collection_locked(self, collection_name: str) -> bool:
        """Delete a collection. The caller must hold its write lock."""
        await self.ensure_connected()

        try:
            try:
                await _run_to_completion(self._client.delete_collection, name=collection_name)
            finally:
                # Remove from cache, even if the delete failed or was cancelled
                self._collections.pop(collection_name, None)

            logger.debug(f"Deleted ChromaDB collection: {collection_name}")
            return True

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error deleting ChromaDB collection: {e}")
            return False

    async def list_collections(self) -> list[str]:
        """
        List all ChromaDB collections.

        Returns:
            List of collection names
        """
        await self.ensure_connected()

        try:
            collections = await _run_blocking(self._client.list_collections)
            return [col.name for col in collections]
        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error listing ChromaDB collections: {e}")
            return []

    async def collection_exists(self, collection_name: str) -> bool:
        """
        Check if a ChromaDB collection exists.

        Args:
            collection_name: Name of the collection

        Returns:
            True if exists, False otherwise
        """
        collections = await self.list_collections()
        return collection_name in collections

    async def get_collection_info(self, collection_name: str) -> dict[str, Any]:
        """
        Get information about a ChromaDB collection.

        Args:
            collection_name: Name of the collection

        Returns:
            Collection information dictionary
        """
        await self.ensure_connected()

        try:
            collection = await self._get_collection(collection_name)
            if not collection:
                return {'error': 'Collection not found'}

            # Get collection coun
            count = await _run_blocking(collection.count)

            return {
                'name': collection_name,
                'count': count,
                'metadata': collection.metadata or {}
            }

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error getting ChromaDB collection info: {e}")
            return {'error': str(e)}

    # ChromaDB-specific helper methods

    async def _get_collection(self, collection_name: str):
        """Get a ChromaDB collection object."""
        # Check cache firs
        if collection_name in self._collections:
            cached_collection = self._collections[collection_name]
            # Validate the cached collection still exists
            try:
                await _run_blocking(cached_collection.count)  # This will fail if collection no longer exists
                return cached_collection
            except Exception:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
                # Collection no longer exists, remove stale entry from cache
                self._collections.pop(collection_name, None)
                logger.debug(f"Removed stale collection {collection_name} from cache")

        try:
            collection = await _run_blocking(self._client.get_collection, name=collection_name)
            self._collections[collection_name] = collection
            logger.debug(f"Retrieved existing ChromaDB collection: {collection_name}")
            return collection
        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.debug(f"Collection {collection_name} not found: {e}")
            return None

    async def _get_or_create_collection(self, collection_name: str, dimension: int):
        """
        Get existing collection or create new one. The caller must hold the
        collection's write lock. A cached handle is returned unchecked, so it
        may point to a collection that has since been deleted.
        """
        if collection_name in self._collections:
            return self._collections[collection_name]

        distance_function = self.config.connection_params.get('distance_function', 'cosine')
        collection = await _run_blocking(
            self._client.get_or_create_collection,
            name=collection_name,
            metadata={"dimension": dimension, "hnsw:space": distance_function}
        )
        self._collections[collection_name] = collection
        logger.debug(f"Got or created ChromaDB collection: {collection_name}")
        return collection
