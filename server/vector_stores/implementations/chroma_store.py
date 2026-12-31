"""
ChromaDB store implementation for vector operations.
"""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Optional

from ..base.base_vector_store import BaseVectorStore
from ..base.base_store import StoreConfig, StoreStatus

logger = logging.getLogger(__name__)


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
        self._collection_lock = asyncio.Lock()  # Lock for thread-safe collection operations

        # Create persist directory if specified
        if self.persist_directory:
            Path(self.persist_directory).mkdir(parents=True, exist_ok=True)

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
            await asyncio.to_thread(self._client.list_collections)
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
            collection = await self._get_or_create_collection(collection_name, len(vectors[0]) if vectors else 768)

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

            # Upsert rather than add: an id that already exists (e.g. a
            # ChunkManager retry re-storing a piece with a deterministic id)
            # must be recognized as already stored, not rejected as a
            # duplicate -- collection.add() raises on an existing id.
            await asyncio.to_thread(
                collection.upsert,
                embeddings=vectors,
                documents=doc_texts,
                metadatas=[_sanitize_chroma_metadata(meta) for meta in metadata] if metadata else [{}] * len(vectors),
                ids=ids
            )

            logger.debug(f"Added {len(vectors)} vectors to collection {collection_name}")
            return True

        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.error(f"Error adding vectors to ChromaDB: {e}")
            return False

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
            results = await asyncio.to_thread(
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
            results = await asyncio.to_thread(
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
            await asyncio.to_thread(collection.upsert, **update_params)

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

            await asyncio.to_thread(collection.delete, ids=[vector_id])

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
            collection = await asyncio.to_thread(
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
        await self.ensure_connected()

        try:
            await asyncio.to_thread(self._client.delete_collection, name=collection_name)

            # Remove from cache
            if collection_name in self._collections:
                del self._collections[collection_name]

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
            collections = await asyncio.to_thread(self._client.list_collections)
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
            count = await asyncio.to_thread(collection.count)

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
                await asyncio.to_thread(cached_collection.count)  # This will fail if collection no longer exists
                return cached_collection
            except Exception:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
                # Collection no longer exists, remove stale entry from cache
                del self._collections[collection_name]
                logger.debug(f"Removed stale collection {collection_name} from cache")

        try:
            collection = await asyncio.to_thread(self._client.get_collection, name=collection_name)
            self._collections[collection_name] = collection
            logger.debug(f"Retrieved existing ChromaDB collection: {collection_name}")
            return collection
        except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
            logger.debug(f"Collection {collection_name} not found: {e}")
            return None

    async def _get_or_create_collection(self, collection_name: str, dimension: int):
        """
        Get existing collection or create new one.

        Uses locking to prevent race conditions when multiple requests
        try to create the same collection concurrently.
        """
        # Quick check without lock - if already cached, return immediately
        if collection_name in self._collections:
            return self._collections[collection_name]

        # Use lock to prevent race conditions during collection creation
        async with self._collection_lock:
            # Double-check after acquiring lock (another thread may have created it)
            if collection_name in self._collections:
                return self._collections[collection_name]

            try:
                # Use ChromaDB's atomic get_or_create_collection
                # This is thread-safe and handles concurrent requests properly
                distance_function = self.config.connection_params.get('distance_function', 'cosine')
                collection = await asyncio.to_thread(
                    self._client.get_or_create_collection,
                    name=collection_name,
                    metadata={"dimension": dimension, "hnsw:space": distance_function}
                )
                self._collections[collection_name] = collection
                logger.debug(f"Got or created ChromaDB collection: {collection_name}")
                return collection

            except Exception as e:  # noqa: BLE001 - chromadb client driver call, unstable third-party exception surface
                logger.error(f"Error in get_or_create_collection for {collection_name}: {e}")
                return None