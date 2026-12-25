"""
Database Service Abstraction Layer
===================================

This module provides an abstract base class for database operations and a factory
method to create backend-specific implementations. This allows the application to
work with MongoDB, SQLite, or PostgreSQL without changing the service layer code.

The abstraction layer ensures that all database operations have a consistent
interface regardless of the underlying database technology.
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Union
from collections.abc import Callable, Awaitable

logger = logging.getLogger(__name__)


# Collections whose list-valued fields the SQL backends store as JSON text.
JSON_LIST_FIELDS: dict[str, tuple[str, ...]] = {
    'chat_session_owners': ('inherited',),
    'chat_history': ('edit_keys',),
    'users': ('roles',),
}


# Custom database exceptions for backend-agnostic error handling
class DatabaseError(Exception):
    """Base exception for all database errors"""
    pass


class DatabaseConnectionError(DatabaseError):
    """Raised when there's a connection error to the database"""
    pass


class DatabaseOperationError(DatabaseError):
    """Raised when a database operation fails"""
    pass


class DatabaseDuplicateKeyError(DatabaseError):
    """Raised when trying to insert a duplicate key"""
    pass


class DatabaseTimeoutError(DatabaseError):
    """Raised when a database operation times out"""
    pass


class DatabaseLockLostError(DatabaseError):
    """Raised when a write is refused because its lock was claimed by another writer"""
    pass


@dataclass(frozen=True)
class LockClaim:
    """One claim on a lock row, whose ``token`` column grows with every claim."""
    collection: str
    lock_id: str
    token: int


class DatabaseService(ABC):
    """
    Abstract base class for database operations.

    This class defines the interface that all database implementations must follow.
    It provides methods for common CRUD operations, indexing, and transactions.
    """

    def __init__(self, config: dict[str, Any]):
        """
        Initialize the database service with configuration.

        Args:
            config: Application configuration dictionary
        """
        self.config = config
        self._initialized = False

    @abstractmethod
    async def initialize(self) -> None:
        """
        Initialize the database connection and set up required collections/tables.

        This method should be called before any database operations.
        Implementations should set self._initialized = True when complete.
        """
        pass

    @abstractmethod
    def get_collection(self, collection_name: str):
        """
        Get a collection/table reference by name.

        Args:
            collection_name: Name of the collection/table

        Returns:
            Collection/table reference (type depends on implementation)
        """
        pass

    @abstractmethod
    async def create_index(
        self,
        collection_name: str,
        field_name: Union[str, list[tuple[str, int]]],
        unique: bool = False,
        sparse: bool = False,
        ttl_seconds: Optional[int] = None
    ) -> str:
        """
        Create an index on a collection/table field.

        Args:
            collection_name: Name of the collection/table
            field_name: Field to index (string) or list of (field, direction) tuples
            unique: Whether the index should enforce uniqueness
            sparse: Whether the index should be sparse (only include documents with the field)
            ttl_seconds: TTL in seconds for automatic document expiration (MongoDB only)

        Returns:
            Name of the created index
        """
        pass

    @abstractmethod
    async def find_one(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """
        Find a single document/record in a collection/table.

        Args:
            collection_name: Name of the collection/table
            query: Query criteria

        Returns:
            The document/record if found, None otherwise
        """
        pass

    @abstractmethod
    async def find_one_strict(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """
        Like find_one(), but raises DatabaseOperationError on a query failure
        instead of swallowing it to None. A None return here means the document
        is genuinely absent; find_one() cannot make that distinction, which is
        unsafe for callers that must fail closed on an outage (e.g. cross-process
        coordination flags) rather than misread it as "not set".

        Args:
            collection_name: Name of the collection/table
            query: Query criteria

        Returns:
            The document/record if found, None if genuinely absent

        Raises:
            DatabaseOperationError: if the query itself failed
        """
        pass

    @abstractmethod
    async def find_many(
        self,
        collection_name: str,
        query: dict[str, Any],
        limit: Optional[int] = 100,
        sort: Optional[list[tuple[str, int]]] = None,
        skip: int = 0,
        projection: Optional[list[str]] = None
    ) -> list[dict[str, Any]]:
        """
        Find multiple documents/records in a collection/table.

        Args:
            collection_name: Name of the collection/table
            query: Query criteria
            limit: Maximum number of documents/records to return; None for no limit
            sort: List of (field, direction) tuples for sorting (1=asc, -1=desc)
            skip: Number of documents/records to skip
            projection: Optional list of field names to return. When None
                (default), all fields are returned. The document/record id
                (`_id`) is always included regardless of whether it is
                listed. Use this to avoid loading large fields (e.g. message
                `content`) when only a few fields are needed.

        Returns:
            List of matching documents/records, containing only the
            projected fields (plus id) when `projection` is given
        """
        pass

    @abstractmethod
    async def insert_one(
        self,
        collection_name: str,
        document: dict[str, Any]
    ) -> Optional[Any]:
        """
        Insert a document/record into a collection/table.

        Args:
            collection_name: Name of the collection/table
            document: Document/record to insert

        Returns:
            ID of the inserted document/record, or None if insertion failed
        """
        pass

    @abstractmethod
    async def update_one(
        self,
        collection_name: str,
        query: dict[str, Any],
        update: dict[str, Any]
    ) -> bool:
        """
        Update a document/record in a collection/table.

        Args:
            collection_name: Name of the collection/table
            query: Query criteria to find the document/record
            update: Update operation (MongoDB-style $set, $inc, etc.)

        Returns:
            True if a document/record was updated, False otherwise
        """
        pass

    @abstractmethod
    async def find_one_and_update(
        self,
        collection_name: str,
        query: dict[str, Any],
        update: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """
        Atomically update one document/record and return it as it is after the update.

        The match, the update and the read-back happen as one storage operation, so
        the returned document reflects exactly this update: no concurrent writer can
        change the record between them. Supports the `$set` and `$inc` operators.

        Args:
            collection_name: Name of the collection/table
            query: Query criteria to find the document/record
            update: Update operation (`$set` and/or `$inc`)

        Returns:
            The updated document, or None if nothing matched

        Raises:
            DatabaseOperationError: If the storage operation itself fails, so a
                caller relying on the atomic result never mistakes a failure for
                "no match"
        """
        pass

    @abstractmethod
    async def record_failed_login_attempt(
        self,
        collection_name: str,
        user_id: Any,
        failed_at: datetime,
        reset_before: datetime,
        max_failed_attempts: int,
        locked_until: datetime,
    ) -> bool:
        """Atomically persist a failed local-password attempt and lockout state."""
        pass

    @abstractmethod
    async def delete_one(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> bool:
        """
        Delete a document/record from a collection/table.

        Args:
            collection_name: Name of the collection/table
            query: Query criteria to find the document/record

        Returns:
            True if a document/record was deleted, False otherwise
        """
        pass

    @abstractmethod
    async def delete_many(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> int:
        """
        Delete multiple documents/records from a collection/table.

        Args:
            collection_name: Name of the collection/table
            query: Query criteria to find the documents/records

        Returns:
            Number of documents/records deleted
        """
        pass

    async def count(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> int:
        """
        Count documents/records matching a query.

        Default implementation fetches all matching documents and counts them.
        Backends should override with a more efficient implementation.

        Args:
            collection_name: Name of the collection/table
            query: Query criteria

        Returns:
            Number of matching documents/records
        """
        results = await self.find_many(collection_name, query, limit=100000)
        return len(results)

    @abstractmethod
    async def count_strict(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> int:
        """
        Like count(), but raises DatabaseOperationError on a query failure
        instead of swallowing it to 0. Every backend's count() catches its
        driver's exceptions and returns 0 on failure (consistent with the rest
        of this class's best-effort read methods), which is indistinguishable
        from "zero matching records" - unsafe for a caller that reports a
        count as a safety/blast-radius figure (e.g. how many API keys a pepper
        rotation would invalidate) and must not silently tell an operator
        "zero" when the real answer is "unknown".

        Backends must implement this without delegating to a count method that
        turns database failures into zero.

        Raises:
            DatabaseOperationError: if the query itself failed
        """
        raise NotImplementedError

    @abstractmethod
    async def find_user_session_summaries(
        self,
        collection_name: str,
        user_id: Any,
        offset: int,
        limit: int,
        include_summary: bool,
        content_field: str = "content",
        role_field: str = "role",
    ) -> list[dict[str, Any]]:
        """
        Return one page of per-session summaries for a user, computed and
        paginated entirely in the database (never fetching every message or
        every session).

        Groups messages by `session_id` filtered to `user_id`, computing per
        session: `message_count`, `first_activity` (min timestamp),
        `last_activity` (max timestamp), and — only when
        `include_summary=True` — the latest message's `content_field`/
        `role_field` (returned as `last_message_content`/`last_message_role`).
        When `include_summary=False`, those two fields must not be fetched
        or computed at all.

        Session groups are ordered `last_activity DESC, session_id ASC`
        (`session_id` is the tie-breaker for a grouped row, which has no
        message id to break ties on), with `offset`/`limit` applied in the
        database before returning. Selecting which message is "latest"
        within a session is a separate ordering, over individual message
        rows: `timestamp DESC, _id DESC`.

        Args:
            collection_name: Name of the collection/table
            user_id: User to summarize sessions for
            offset: Number of session groups to skip
            limit: Maximum number of session groups to return
            include_summary: Whether to include the latest message preview
            content_field: Name of the message content field
            role_field: Name of the message role field

        Returns:
            List of dicts with keys `session_id`, `message_count`,
            `first_activity`, `last_activity`, and (when `include_summary`)
            `last_message_content`, `last_message_role`.
        """
        pass

    @abstractmethod
    async def delete_messages_beyond_token_budget(
        self,
        collection_name: str,
        session_filter: dict[str, Any],
        token_field: str,
        content_field: str,
        budget: int,
        chars_per_token_estimate: int,
        first_version_field: Optional[str] = None,
    ) -> dict[str, int]:
        """
        Delete a session's oldest messages once their accumulated token
        count exceeds `budget`, determining the delete boundary and
        performing the delete server-side — never materializing every
        message/id in the session, even transiently.

        Walks messages newest-to-oldest, ordered `timestamp DESC, _id DESC`,
        accumulating `token_field` (or, for legacy rows where it is NULL,
        `max(1, len(content_field) // chars_per_token_estimate)`, matching
        `_estimate_token_count()`'s exact semantics including Unicode
        codepoint length) until `budget` is exceeded, then deletes that
        message and everything older, including every message sharing its
        timestamp (all versions of one message share their timestamp, so a
        message's versions are always deleted together).

        Args:
            collection_name: Name of the collection/table
            session_filter: Query identifying the session's messages
            token_field: Name of the stored token-count field
            content_field: Name of the message content field
            budget: Token budget; messages pushing the running total past
                this are deleted
            chars_per_token_estimate: Characters-per-token ratio for
                estimating legacy rows with no stored token count
            first_version_field: Optional field that is null on a message's
                first version and names it on its later versions. Backends whose
                delete is not one atomic statement delete first versions before
                later ones, so a concurrent reader never sees a message's later
                versions gone while its first version remains (see
                ChatHistoryService._load_current). The SQL backends delete in one
                statement and ignore it.

        Returns:
            `{"deleted_count": int, "tokens_removed": int}` — reflecting
            only messages actually, successfully deleted.
        """
        pass

    @abstractmethod
    async def execute_transaction(
        self,
        operations: Callable[[Any], Awaitable[Any]]
    ) -> Any:
        """
        Execute operations within a transaction.

        Args:
            operations: Async function that takes a session and performs operations

        Returns:
            Result of the operations
        """
        pass

    @abstractmethod
    async def ensure_id_is_object_id(self, id_value: Union[str, Any]) -> Any:
        """
        Ensure that an ID is in the correct format for the database.

        Args:
            id_value: ID value, either as string or native type

        Returns:
            The ID in the correct format for this database
        """
        pass

    async def table_columns(self, collection_name: str) -> Optional[set[str]]:
        """
        The columns of a SQL table, or None for a schemaless backend (MongoDB).

        Used to detect a table created by an older ORBIT version: SQL queries cannot
        detect a missing column reliably (SQLite reads an unknown double-quoted
        identifier as a string literal instead of failing).
        """
        return None

    async def fence_collection(self, claim: LockClaim, collection_name: str) -> None:
        """
        Make write_with_lock refuse writes to this collection under older claims.

        Call after claiming a lock and before reading what the write depends on. A
        no-op on SQL backends, whose write_with_lock reads the lock row itself.
        """

    @abstractmethod
    async def write_with_lock(
        self,
        claim: LockClaim,
        collection_name: str,
        record_id: Any,
        set_fields: Optional[dict[str, Any]] = None
    ) -> bool:
        """
        Update one record, or delete it if set_fields is None, only if no newer claim exists.

        The claim is checked in the same atomic operation as the write, so a writer
        that stalled past its lease cannot write once another writer took over.

        Returns:
            True if the record was written, False if it doesn't exist or the write failed

        Raises:
            DatabaseLockLostError: If a newer claim exists; nothing was written
        """
        pass

    @abstractmethod
    def close(self) -> None:
        """Close the database connection and clean up resources."""
        pass


def create_database_service(config: dict[str, Any]) -> DatabaseService:
    """
    Factory method to create the appropriate database service based on configuration.

    This function reads the backend type from the configuration and instantiates
    the corresponding database service implementation.

    Args:
        config: Application configuration dictionary

    Returns:
        DatabaseService instance (MongoDBService, SQLiteService, or PostgresService)

    Raises:
        ValueError: If the backend type is not supported or not configured
    """
    # Get backend configuration
    backend_config = config.get('internal_services', {}).get('backend', {})
    backend_type = backend_config.get('type', 'mongodb')

    if backend_type == 'mongodb':
        from services.mongodb_service import MongoDBService
        logger.debug("Using MongoDB as database backend")
        return MongoDBService(config)
    elif backend_type == 'sqlite':
        from services.sqlite_service import SQLiteService
        logger.debug("Using SQLite as database backend")
        return SQLiteService(config)
    elif backend_type == 'postgres':
        from services.postgres_service import PostgresService
        logger.debug("Using PostgreSQL as database backend")
        return PostgresService(config)
    else:
        raise ValueError(f"Unsupported database backend type: {backend_type}")
