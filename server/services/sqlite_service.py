"""
SQLite Service
==============

This service provides a SQLite-based database implementation that follows the
DatabaseService interface. It uses the standard sqlite3 library with a ThreadPoolExecutor
for async operations, providing compatibility with the existing async service architecture.

Implements singleton pattern to share SQLite connections across services.
"""

import sqlite3
import json
import logging
import threading
import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional, Union
from collections.abc import Callable, Awaitable
from datetime import datetime
from pathlib import Path

from services.database_service import (
    JSON_LIST_FIELDS,
    DatabaseDuplicateKeyError,
    DatabaseLockLostError,
    DatabaseOperationError,
    DatabaseService,
    LockClaim,
)
from utils.id_utils import generate_id, ensure_id, id_to_string

logger = logging.getLogger(__name__)


def _make_json_serializable(obj: Any) -> Any:
    """
    Convert non-JSON-serializable objects to serializable format.

    Handles:
    - Elasticsearch ObjectApiResponse objects
    - datetime objects
    - Custom objects with __dict__
    - Other special types
    """
    # Handle Elasticsearch ObjectApiResponse
    if hasattr(obj, '__class__') and 'ObjectApiResponse' in obj.__class__.__name__:
        # Convert to dict or list based on structure
        if hasattr(obj, 'body'):
            return obj.body
        elif hasattr(obj, '__dict__'):
            return {k: v for k, v in obj.__dict__.items() if not k.startswith('_')}
        else:
            return str(obj)

    # Handle datetime
    if isinstance(obj, datetime):
        return obj.isoformat()

    # Handle dict recursively
    if isinstance(obj, dict):
        return {k: _make_json_serializable(v) for k, v in obj.items()}

    # Handle list/tuple recursively
    if isinstance(obj, (list, tuple)):
        return [_make_json_serializable(item) for item in obj]

    # Handle objects with __dict__
    if hasattr(obj, '__dict__') and not isinstance(obj, type):
        return {k: _make_json_serializable(v) for k, v in obj.__dict__.items() if not k.startswith('_')}

    # Return as-is for basic types
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj

    # Last resort: convert to string
    return str(obj)


class SQLiteService(DatabaseService):
    """Service for handling SQLite database operations with singleton pattern"""

    _instances: dict[str, 'SQLiteService'] = {}
    _lock = threading.Lock()

    def __new__(cls, config: dict[str, Any]):
        """
        Implement singleton pattern for SQLite service.
        Returns existing instance if configuration matches.
        """
        # Create cache key based on SQLite configuration
        cache_key = cls._create_cache_key(config)

        with cls._lock:
            if cache_key not in cls._instances:
                logger.debug(f"Creating new SQLite service instance for key: {cache_key}")
                instance = super().__new__(cls)
                cls._instances[cache_key] = instance
            else:
                logger.debug(f"Reusing cached SQLite service instance for key: {cache_key}")

            return cls._instances[cache_key]

    @classmethod
    def _create_cache_key(cls, config: dict[str, Any]) -> str:
        """Create a cache key based on SQLite configuration."""
        sqlite_config = config.get('internal_services', {}).get('backend', {}).get('sqlite', {})

        # Use database path to create unique key
        database_path = sqlite_config.get('database_path', 'orbit.db')

        return f"sqlite:{database_path}"

    def __init__(self, config: dict[str, Any]):
        """Initialize the SQLite service with configuration"""
        # Prevent re-initialization of singleton instances
        if hasattr(self, '_initialized') and self._initialized:
            return

        super().__init__(config)

        # Get SQLite configuration
        sqlite_config = config.get('internal_services', {}).get('backend', {}).get('sqlite', {})
        self.database_path = sqlite_config.get('database_path', 'orbit.db')

        # Initialize connection and executor
        self.connection = None
        self.executor = ThreadPoolExecutor(max_workers=10, thread_name_prefix='sqlite_')
        self._collections = {}
        
        # Lock for thread-safe database operations (SQLite doesn't handle concurrent writes well)
        self._db_lock = threading.Lock()

        # Track pending indexes for tables that don't exist yet
        self._pending_indexes = {}

        # Schema definitions
        self._schema = {
            'users': '''
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password TEXT NOT NULL,
                    role TEXT NOT NULL,
                    roles TEXT,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    last_login TEXT,
                    provider TEXT,
                    external_id TEXT,
                    email TEXT,
                    failed_login_attempts INTEGER NOT NULL DEFAULT 0,
                    last_failed_login_at TEXT,
                    locked_until TEXT,
                    authz_version INTEGER NOT NULL DEFAULT 0
                )
            ''',
            'sessions': '''
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    token TEXT UNIQUE NOT NULL,
                    user_id TEXT NOT NULL,
                    username TEXT NOT NULL,
                    expires TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    ip_address TEXT,
                    user_agent TEXT,
                    last_seen_at TEXT,
                    mfa_verified_until TEXT,
                    authz_version INTEGER NOT NULL DEFAULT 0
                )
            ''',
            'user_mfa': '''
                CREATE TABLE IF NOT EXISTS user_mfa (
                    id TEXT PRIMARY KEY,
                    user_id TEXT UNIQUE NOT NULL,
                    totp_secret_encrypted TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    recovery_codes_hashed TEXT,
                    remembered_devices TEXT,
                    created_at TEXT NOT NULL,
                    enabled_at TEXT
                )
            ''',
            'mfa_pending': '''
                CREATE TABLE IF NOT EXISTS mfa_pending (
                    id TEXT PRIMARY KEY,
                    token TEXT UNIQUE NOT NULL,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires TEXT NOT NULL
                )
            ''',
            'mfa_used_totp': '''
                CREATE TABLE IF NOT EXISTS mfa_used_totp (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    time_step INTEGER NOT NULL
                )
            ''',
            'user_blacklist': '''
                CREATE TABLE IF NOT EXISTS user_blacklist (
                    id TEXT PRIMARY KEY,
                    pattern TEXT NOT NULL,
                    entry_type TEXT NOT NULL,
                    reason TEXT,
                    created_by TEXT,
                    created_at TEXT NOT NULL
                )
            ''',
            'user_allowlist': '''
                CREATE TABLE IF NOT EXISTS user_allowlist (
                    id TEXT PRIMARY KEY,
                    pattern TEXT NOT NULL,
                    entry_type TEXT NOT NULL,
                    reason TEXT,
                    created_by TEXT,
                    created_at TEXT NOT NULL
                )
            ''',
            'identity_rule_locks': '''
                CREATE TABLE IF NOT EXISTS identity_rule_locks (
                    id TEXT PRIMARY KEY,
                    token INTEGER NOT NULL,
                    expires_at TEXT NOT NULL
                )
            ''',
            'admin_ip_rules': '''
                CREATE TABLE IF NOT EXISTS admin_ip_rules (
                    id TEXT PRIMARY KEY,
                    cidr TEXT NOT NULL,
                    reason TEXT,
                    created_by TEXT,
                    created_at TEXT NOT NULL
                )
            ''',
            'api_keys': '''
                CREATE TABLE IF NOT EXISTS api_keys (
                    id TEXT PRIMARY KEY,
                    api_key_hash TEXT NOT NULL,
                    key_suffix TEXT,
                    client_name TEXT NOT NULL,
                    notes TEXT,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    adapter_name TEXT,
                    system_prompt_id TEXT,
                    quota_daily_limit INTEGER,
                    quota_monthly_limit INTEGER,
                    quota_throttle_enabled INTEGER,
                    quota_throttle_priority INTEGER,
                    allowed_user_ids TEXT,
                    allowed_emails TEXT,
                    expires_at TEXT,
                    expiration_policy TEXT,
                    expiration_justification TEXT
                )
            ''',
            'system_prompts': '''
                CREATE TABLE IF NOT EXISTS system_prompts (
                    id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    prompt TEXT NOT NULL,
                    version TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            ''',
            'tool_skills': '''
                CREATE TABLE IF NOT EXISTS tool_skills (
                    id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    description TEXT NOT NULL,
                    mcp_tools TEXT NOT NULL,
                    body TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    version TEXT,
                    priority INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            ''',
            'chat_history': '''
                CREATE TABLE IF NOT EXISTS chat_history (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    user_id TEXT,
                    api_key TEXT,
                    api_key_hash TEXT,
                    metadata_json TEXT,
                    message_hash TEXT,
                    token_count INTEGER,
                    owner_epoch INTEGER,
                    owner_seq INTEGER,
                    message_key TEXT,
                    edit_id TEXT,
                    edit_keys TEXT
                )
            ''',
            'chat_session_owners': '''
                CREATE TABLE IF NOT EXISTS chat_session_owners (
                    id TEXT PRIMARY KEY,
                    session_id TEXT UNIQUE NOT NULL,
                    owner TEXT NOT NULL,
                    epoch INTEGER NOT NULL,
                    seq INTEGER NOT NULL,
                    inherited TEXT,
                    source TEXT,
                    changed_at TEXT,
                    changed_by TEXT
                )
            ''',
            'conversation_threads': '''
                CREATE TABLE IF NOT EXISTS conversation_threads (
                    id TEXT PRIMARY KEY,
                    parent_message_id TEXT NOT NULL,
                    parent_session_id TEXT NOT NULL,
                    thread_session_id TEXT NOT NULL,
                    adapter_name TEXT NOT NULL,
                    query_context TEXT NOT NULL,
                    dataset_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    metadata_json TEXT,
                    owner_api_key_hash TEXT
                )
            ''',
            'thread_datasets': '''
                CREATE TABLE IF NOT EXISTS thread_datasets (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    dataset_json TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            ''',
            'uploaded_files': '''
                CREATE TABLE IF NOT EXISTS uploaded_files (
                    id TEXT PRIMARY KEY,
                    api_key TEXT,
                    api_key_hash TEXT,
                    filename TEXT NOT NULL,
                    mime_type TEXT,
                    file_size INTEGER,
                    upload_timestamp TEXT,
                    processing_status TEXT,
                    storage_key TEXT,
                    chunk_count INTEGER DEFAULT 0,
                    vector_store TEXT,
                    collection_name TEXT,
                    storage_type TEXT DEFAULT 'vector',
                    metadata_json TEXT,
                    embedding_provider TEXT,
                    embedding_dimensions INTEGER,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            ''',
            'file_chunks': '''
                CREATE TABLE IF NOT EXISTS file_chunks (
                    id TEXT PRIMARY KEY,
                    file_id TEXT NOT NULL,
                    chunk_index INTEGER,
                    vector_store_id TEXT,
                    collection_name TEXT,
                    chunk_metadata TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (file_id) REFERENCES uploaded_files(id)
                )
            ''',
            'audit_logs': '''
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    query TEXT NOT NULL,
                    response TEXT NOT NULL,
                    response_plain TEXT,
                    response_compressed INTEGER NOT NULL DEFAULT 0,
                    provider TEXT,
                    blocked INTEGER NOT NULL DEFAULT 0,
                    ip TEXT,
                    ip_type TEXT,
                    ip_is_local INTEGER DEFAULT 0,
                    ip_source TEXT,
                    ip_original_value TEXT,
                    api_key_value TEXT,
                    api_key_timestamp TEXT,
                    api_key_id TEXT,
                    session_id TEXT,
                    user_id TEXT,
                    adapter_name TEXT,
                    model TEXT,
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    total_tokens INTEGER,
                    reasoning_tokens INTEGER,
                    cached_prompt_tokens INTEGER,
                    cost_usd REAL,
                    input_rate_per_1m REAL,
                    output_rate_per_1m REAL,
                    pricing_source TEXT,
                    usage_unit TEXT,
                    usage_quantity REAL,
                    call_type TEXT
                )
            ''',
            'feedback': '''
                CREATE TABLE IF NOT EXISTS feedback (
                    id TEXT PRIMARY KEY,
                    message_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    user_id TEXT,
                    feedback_type TEXT NOT NULL,
                    adapter_name TEXT,
                    comment TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            ''',
            'audit_admin_logs': '''
                CREATE TABLE IF NOT EXISTS audit_admin_logs (
                    id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    resource_id TEXT,
                    actor_type TEXT NOT NULL,
                    actor_id TEXT,
                    actor_username TEXT,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    success INTEGER NOT NULL DEFAULT 0,
                    ip TEXT,
                    ip_type TEXT,
                    ip_is_local INTEGER DEFAULT 0,
                    ip_source TEXT,
                    ip_original_value TEXT,
                    user_agent TEXT,
                    error_message TEXT,
                    request_summary TEXT
                )
            ''',
            'system_state': '''
                CREATE TABLE IF NOT EXISTS system_state (
                    id TEXT PRIMARY KEY,
                    value INTEGER,
                    value_text TEXT
                )
            ''',
            'cost_alert_deliveries': '''
                CREATE TABLE IF NOT EXISTS cost_alert_deliveries (
                    id TEXT PRIMARY KEY,
                    rule_id TEXT NOT NULL,
                    period TEXT NOT NULL,
                    period_start TEXT NOT NULL,
                    threshold_percent REAL NOT NULL,
                    transport TEXT NOT NULL,
                    state TEXT NOT NULL,
                    payload TEXT,
                    attempts INTEGER NOT NULL,
                    due_at TEXT,
                    response_status INTEGER,
                    error TEXT,
                    changed_at TEXT NOT NULL
                )
            ''',
            'adapter_reload_state': '''
                CREATE TABLE IF NOT EXISTS adapter_reload_state (
                    id TEXT PRIMARY KEY,
                    generation INTEGER
                )
            '''
        }

        # Index definitions
        self._indexes = {
            'users': [
                'CREATE INDEX IF NOT EXISTS idx_users_username ON users(username)',
            ],
            'sessions': [
                'CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token)',
                'CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires)',
            ],
            'api_keys': [
                'CREATE UNIQUE INDEX IF NOT EXISTS idx_api_keys_api_key_hash ON api_keys(api_key_hash)',
            ],
            'system_prompts': [
                'CREATE INDEX IF NOT EXISTS idx_system_prompts_name ON system_prompts(name)',
            ],
            'tool_skills': [
                'CREATE UNIQUE INDEX IF NOT EXISTS idx_tool_skills_name ON tool_skills(name)',
            ],
            'admin_ip_rules': [
                'CREATE UNIQUE INDEX IF NOT EXISTS idx_admin_ip_rules_cidr ON admin_ip_rules(cidr)',
            ],
            'chat_history': [
                'CREATE INDEX IF NOT EXISTS idx_chat_history_session ON chat_history(session_id, timestamp)',
                'CREATE INDEX IF NOT EXISTS idx_chat_history_user ON chat_history(user_id, timestamp)',
                'CREATE INDEX IF NOT EXISTS idx_chat_history_timestamp ON chat_history(timestamp)',
                'CREATE INDEX IF NOT EXISTS idx_chat_history_api_key ON chat_history(api_key)',
                'CREATE INDEX IF NOT EXISTS idx_chat_history_api_key_hash ON chat_history(session_id, api_key_hash)',
                'CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_history_hash ON chat_history(session_id, message_hash)',
            ],
            'conversation_threads': [
                'CREATE INDEX IF NOT EXISTS idx_conversation_threads_parent_message ON conversation_threads(parent_message_id)',
                'CREATE INDEX IF NOT EXISTS idx_conversation_threads_parent_session ON conversation_threads(parent_session_id)',
                'CREATE INDEX IF NOT EXISTS idx_conversation_threads_thread_session ON conversation_threads(thread_session_id)',
                'CREATE INDEX IF NOT EXISTS idx_conversation_threads_expires_at ON conversation_threads(expires_at)',
                'CREATE INDEX IF NOT EXISTS idx_conversation_threads_owner ON conversation_threads(owner_api_key_hash)',
            ],
            'thread_datasets': [
                'CREATE INDEX IF NOT EXISTS idx_thread_datasets_thread_id ON thread_datasets(thread_id)',
                'CREATE INDEX IF NOT EXISTS idx_thread_datasets_expires_at ON thread_datasets(expires_at)',
            ],
            'uploaded_files': [
                'CREATE INDEX IF NOT EXISTS idx_uploaded_files_api_key ON uploaded_files(api_key)',
                'CREATE INDEX IF NOT EXISTS idx_uploaded_files_api_key_hash ON uploaded_files(api_key_hash)',
                'CREATE INDEX IF NOT EXISTS idx_uploaded_files_processing_status ON uploaded_files(processing_status)',
            ],
            'file_chunks': [
                'CREATE INDEX IF NOT EXISTS idx_file_chunks_file_id ON file_chunks(file_id)',
            ],
            'audit_logs': [
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_timestamp ON audit_logs(timestamp)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_session_id ON audit_logs(session_id)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_user_id ON audit_logs(user_id)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_blocked ON audit_logs(blocked)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_provider ON audit_logs(provider)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_adapter_name ON audit_logs(adapter_name)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_model ON audit_logs(model)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_call_type ON audit_logs(call_type)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_api_key_value ON audit_logs(api_key_value)',
                'CREATE INDEX IF NOT EXISTS idx_audit_logs_api_key_id ON audit_logs(api_key_id)',
            ],
            'feedback': [
                'CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_message_session ON feedback(message_id, session_id)',
                'CREATE INDEX IF NOT EXISTS idx_feedback_session ON feedback(session_id)',
                'CREATE INDEX IF NOT EXISTS idx_feedback_type ON feedback(feedback_type)',
                'CREATE INDEX IF NOT EXISTS idx_feedback_adapter ON feedback(adapter_name)',
            ],
            'audit_admin_logs': [
                'CREATE INDEX IF NOT EXISTS idx_audit_admin_logs_timestamp ON audit_admin_logs(timestamp)',
                'CREATE INDEX IF NOT EXISTS idx_audit_admin_logs_actor_id ON audit_admin_logs(actor_id)',
                'CREATE INDEX IF NOT EXISTS idx_audit_admin_logs_event_type ON audit_admin_logs(event_type)',
                'CREATE INDEX IF NOT EXISTS idx_audit_admin_logs_resource_type ON audit_admin_logs(resource_type)',
                'CREATE INDEX IF NOT EXISTS idx_audit_admin_logs_success ON audit_admin_logs(success)',
            ],
        }

    async def initialize(self) -> None:
        """Initialize connection to SQLite database and create tables"""
        if self._initialized:
            return

        try:
            # Log SQLite configuration
            logger.debug(f"Initializing SQLite connection to: {self.database_path}")

            # Ensure parent directory exists
            db_path = Path(self.database_path)
            db_path.parent.mkdir(parents=True, exist_ok=True)

            # Connect to SQLite database in a thread
            loop = asyncio.get_running_loop()
            self.connection = await loop.run_in_executor(
                self.executor,
                self._connect_db
            )

            # Create tables and indexes
            await self._create_tables()
            await self._create_indexes()

            logger.debug("SQLite Service initialized successfully")

            self._initialized = True

        except Exception as e:
            # Close connection if it was created before failure
            if hasattr(self, 'connection') and self.connection:
                try:
                    self.connection.close()
                except Exception:  # noqa: BLE001 - best-effort connection close during failed initialization; already failing, must not mask the original error
                    pass
            logger.error(f"Failed to initialize SQLite Service: {e!s}")
            raise

    def _connect_db(self) -> sqlite3.Connection:
        """Connect to SQLite database (runs in thread)"""
        conn = sqlite3.connect(self.database_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row  # Enable column access by name
        # Enable foreign keys
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    async def _create_tables(self) -> None:
        """Create database tables"""
        loop = asyncio.get_running_loop()
        for table_name, schema in self._schema.items():
            await loop.run_in_executor(
                self.executor,
                self._execute_sql,
                schema,
                ()
            )
            logger.debug(f"Created table: {table_name}")

    async def _create_indexes(self) -> None:
        """Create database indexes"""
        loop = asyncio.get_running_loop()
        for table_name, indexes in self._indexes.items():
            for index_sql in indexes:
                await loop.run_in_executor(
                    self.executor,
                    self._execute_sql,
                    index_sql,
                    ()
                )

    def _execute_sql(self, sql: str, params: tuple) -> sqlite3.Cursor:
        """Execute SQL statement (runs in thread) - thread-safe.

        Commits, or rolls back on error: a failed write would otherwise leave its
        transaction open and lock other processes out of the database.
        """
        with self._db_lock, self.connection:
            cursor = self.connection.cursor()
            cursor.execute(sql, params)
            return cursor

    def _execute_sql_fetchone(self, sql: str, params: tuple) -> dict[str, Any] | None:
        """Execute SQL and fetch one result (runs in thread) - thread-safe"""
        with self._db_lock:
            cursor = self.connection.cursor()
            cursor.execute(sql, params)
            row = cursor.fetchone()
            if row:
                return dict(row)
            return None

    def _execute_sql_fetchall(self, sql: str, params: tuple) -> list[dict[str, Any]]:
        """Execute SQL and fetch all results (runs in thread) - thread-safe"""
        with self._db_lock:
            cursor = self.connection.cursor()
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            return [dict(row) for row in rows]

    def _execute_sql_delete_returning(self, sql: str, params: tuple) -> list[dict[str, Any]]:
        """Execute a DELETE ... RETURNING statement and commit (runs in thread) - thread-safe.

        Fetching the returned rows and committing happen under the same lock
        acquisition as the delete itself, so the reported rows are exactly
        (and only) the rows this statement deleted — no separate tally query
        that could race against a concurrent writer.
        """
        with self._db_lock, self.connection:
            cursor = self.connection.cursor()
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            return [dict(row) for row in rows]

    def _table_exists(self, table_name: str) -> bool:
        """Check if a table exists (runs in thread) - thread-safe"""
        with self._db_lock:
            cursor = self.connection.cursor()
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table_name,)
            )
            return cursor.fetchone() is not None

    def _create_table_from_document(self, table_name: str, document: dict[str, Any]) -> None:
        """
        Dynamically create a table based on the document structure (runs in thread)

        Args:
            table_name: Name of the table to create
            document: Sample document to infer schema from
        """
        # Base columns that all tables should have (use "id" not "_id")
        columns = ['"id" TEXT PRIMARY KEY']

        # Add columns based on document structure
        for key, value in document.items():
            if key in ['_id', 'id']:  # Skip ID fields as they're already added
                continue

            # Quote column names to handle reserved keywords
            quoted_key = f'"{key}"'

            # Infer SQL type from Python type
            if isinstance(value, bool):
                columns.append(f"{quoted_key} INTEGER")  # SQLite uses INTEGER for boolean
            elif isinstance(value, int):
                columns.append(f"{quoted_key} INTEGER")
            elif isinstance(value, float):
                columns.append(f"{quoted_key} REAL")
            elif isinstance(value, (datetime, str)):
                columns.append(f"{quoted_key} TEXT")  # Store datetime as ISO string
            elif isinstance(value, (dict, list)):
                columns.append(f"{quoted_key} TEXT")  # Store JSON as TEXT
            else:
                columns.append(f"{quoted_key} TEXT")  # Default to TEXT

        # Create the table
        sql = f"CREATE TABLE IF NOT EXISTS {table_name} ({', '.join(columns)})"
        with self._db_lock, self.connection:
            cursor = self.connection.cursor()
            cursor.execute(sql)

        logger.debug(f"Auto-created table: {table_name}")

    async def _ensure_table_exists(self, table_name: str, document: dict[str, Any]) -> None:
        """Ensure a table exists, create it if not"""
        loop = asyncio.get_running_loop()

        # Check if table exists
        exists = await loop.run_in_executor(
            self.executor,
            self._table_exists,
            table_name
        )

        # Create table if it doesn't exist
        if not exists:
            await loop.run_in_executor(
                self.executor,
                self._create_table_from_document,
                table_name,
                document
            )

            # Apply any pending indexes for this table
            if table_name in self._pending_indexes:
                for index_def in self._pending_indexes[table_name]:
                    # Build index SQL
                    unique_str = "UNIQUE " if index_def['unique'] else ""
                    field_name = index_def['field_name']

                    if isinstance(field_name, list):
                        fields_str = ', '.join([f'"{f[0]}"' for f in field_name])
                    else:
                        fields_str = f'"{field_name}"'

                    index_sql = f"CREATE {unique_str}INDEX IF NOT EXISTS {index_def['name']} ON {table_name}({fields_str})"

                    await loop.run_in_executor(
                        self.executor,
                        self._execute_sql,
                        index_sql,
                        ()
                    )

                    logger.debug(f"Applied pending index {index_def['name']} on table {table_name}")

                # Clear pending indexes for this table
                del self._pending_indexes[table_name]

    def get_collection(self, collection_name: str):
        """
        Get a collection/table by name

        Args:
            collection_name: Name of the table

        Returns:
            The table name (for SQLite, we just return the name)
        """
        if not self._initialized:
            raise ValueError("SQLite Service not initialized. Call initialize() first.")

        return collection_name

    async def create_index(
        self,
        collection_name: str,
        field_name: Union[str, list[tuple[str, int]]],
        unique: bool = False,
        sparse: bool = False,
        ttl_seconds: int | None = None
    ) -> str:
        """
        Create an index on a table field

        Args:
            collection_name: Name of the table
            field_name: Field to index (string) or list of (field, direction) tuples
            unique: Whether the index should enforce uniqueness
            sparse: Whether the index should be sparse (not applicable to SQLite)
            ttl_seconds: TTL in seconds (not applicable to SQLite, ignored)

        Returns:
            Name of the created index
        """
        if not self._initialized:
            await self.initialize()

        loop = asyncio.get_running_loop()

        # Check if table exists first
        table_exists = await loop.run_in_executor(
            self.executor,
            self._table_exists,
            collection_name
        )

        if not table_exists:
            # Table doesn't exist yet - store as pending index
            if collection_name not in self._pending_indexes:
                self._pending_indexes[collection_name] = []

            # Generate index name
            if isinstance(field_name, list):
                field_str = '_'.join([f[0] for f in field_name])
            else:
                field_str = field_name
            index_name = f"idx_{collection_name}_{field_str}"

            # Store index definition
            self._pending_indexes[collection_name].append({
                'name': index_name,
                'field_name': field_name,
                'unique': unique
            })

            logger.debug(f"Queued index {index_name} for table {collection_name} (will be created when table is created)")

            return index_name

        # Callers may pass MongoDB-style "_id" (e.g. to mirror a compound index
        # ending in the document id across all three backends) — map it to the
        # actual storage column name, same as _projection_storage_columns does
        # for find_many.
        def _storage_column(name: str) -> str:
            return "id" if name == "_id" else name

        # Generate index name
        if isinstance(field_name, list):
            field_str = '_'.join([_storage_column(f[0]) for f in field_name])
        else:
            field_str = _storage_column(field_name)

        index_name = f"idx_{collection_name}_{field_str}"

        # Build index SQL (quote column names to handle reserved keywords)
        unique_str = "UNIQUE " if unique else ""

        if isinstance(field_name, list):
            fields_str = ', '.join([f'"{_storage_column(f[0])}"' for f in field_name])
        else:
            fields_str = f'"{_storage_column(field_name)}"'

        index_sql = f"CREATE {unique_str}INDEX IF NOT EXISTS {index_name} ON {collection_name}({fields_str})"

        await loop.run_in_executor(
            self.executor,
            self._execute_sql,
            index_sql,
            ()
        )

        logger.debug(f"Created index on {collection_name}.{field_name}")

        return index_name

    def _convert_query_to_sql(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> tuple[str, tuple]:
        """
        Convert MongoDB-style query to SQL WHERE clause

        Args:
            collection_name: Name of the table
            query: MongoDB-style query

        Returns:
            Tuple of (WHERE clause, parameters)
        """
        if not query:
            return "", ()

        conditions = []
        params = []

        for key, value in query.items():
            if key == '$or':
                sub_clauses = []
                for sub_query in value:
                    sub_where, sub_params = self._convert_query_to_sql(collection_name, sub_query)
                    if sub_where:
                        sub_clauses.append(f"({sub_where})")
                        params.extend(sub_params)
                if sub_clauses:
                    conditions.append("(" + " OR ".join(sub_clauses) + ")")
            elif key == '_id' and isinstance(value, dict) and '$in' in value:
                # Convert _id to id (quote to handle reserved keywords); ids are
                # strings, so route through id_to_string rather than the generic
                # $in branch below (which uses _convert_value_for_sql)
                placeholders = ','.join(['?' for _ in value['$in']])
                conditions.append(f'"id" IN ({placeholders})')
                params.extend(id_to_string(v) for v in value['$in'])
            elif key == '_id':
                # Convert _id to id (quote to handle reserved keywords)
                conditions.append('"id" = ?')
                params.append(id_to_string(value))
            elif isinstance(value, dict):
                # Quote column name to handle reserved keywords
                quoted_key = f'"{key}"'
                # Handle operators
                for op, op_value in value.items():
                    if op == '$lt':
                        conditions.append(f"{quoted_key} < ?")
                        params.append(self._convert_value_for_sql(op_value))
                    elif op == '$lte':
                        conditions.append(f"{quoted_key} <= ?")
                        params.append(self._convert_value_for_sql(op_value))
                    elif op == '$gt':
                        conditions.append(f"{quoted_key} > ?")
                        params.append(self._convert_value_for_sql(op_value))
                    elif op == '$gte':
                        conditions.append(f"{quoted_key} >= ?")
                        params.append(self._convert_value_for_sql(op_value))
                    elif op == '$ne' and op_value is None:
                        conditions.append(f"{quoted_key} IS NOT NULL")
                    elif op == '$ne':
                        conditions.append(f"{quoted_key} != ?")
                        params.append(self._convert_value_for_sql(op_value))
                    elif op == '$in':
                        placeholders = ','.join(['?' for _ in op_value])
                        conditions.append(f"{quoted_key} IN ({placeholders})")
                        params.extend([self._convert_value_for_sql(v) for v in op_value])
                    elif op == '$regex':
                        conditions.append(f"{quoted_key} LIKE ?")
                        # Convert regex to SQL LIKE pattern
                        pattern = op_value.replace('.*', '%').replace('.', '_')
                        params.append(f"%{pattern}%")
                    elif op == '$contains':
                        # Literal case-insensitive substring match: unlike
                        # $regex above, op_value is NOT a pattern — % and _
                        # (LIKE wildcards) in it are escaped so a search term
                        # containing them matches literally instead of being
                        # interpreted as a wildcard.
                        escaped = (
                            str(op_value)
                            .replace('\\', '\\\\')
                            .replace('%', '\\%')
                            .replace('_', '\\_')
                        )
                        conditions.append(f"{quoted_key} LIKE ? ESCAPE '\\'")
                        params.append(f"%{escaped}%")
            elif value is None:
                # Handle None/NULL comparisons
                quoted_key = f'"{key}"'
                conditions.append(f"{quoted_key} IS NULL")
            else:
                # Quote column name to handle reserved keywords
                quoted_key = f'"{key}"'
                # Simple equality
                conditions.append(f"{quoted_key} = ?")
                params.append(self._convert_value_for_sql(value))

        where_clause = " AND ".join(conditions)
        return where_clause, tuple(params)

    def _convert_value_for_sql(self, value: Any) -> Any:
        """Convert a value to SQL-compatible format"""
        if value is None:
            return None
        elif isinstance(value, datetime):
            return value.isoformat()
        elif isinstance(value, bool):
            return 1 if value else 0
        else:
            return id_to_string(value) if hasattr(value, '__str__') and not isinstance(value, (str, int, float)) else value

    def _convert_document_for_insert(
        self,
        collection_name: str,
        document: dict[str, Any]
    ) -> tuple[str, str, tuple]:
        """
        Convert a document for SQL INSERT

        Args:
            collection_name: Name of the table
            document: Document to insert

        Returns:
            Tuple of (columns, placeholders, values)
        """
        # Generate ID if not provided
        if '_id' not in document and 'id' not in document:
            document['id'] = generate_id('sqlite')
        elif '_id' in document:
            document['id'] = id_to_string(document.pop('_id'))

        # Handle metadata field for chat_history
        if collection_name == 'chat_history' and 'metadata' in document:
            # Sanitize metadata to handle non-serializable objects (e.g., Elasticsearch ObjectApiResponse)
            metadata = document.pop('metadata')
            sanitized_metadata = _make_json_serializable(metadata)
            document['metadata_json'] = json.dumps(sanitized_metadata)

        # Users.roles is a list (Mongo stores it natively); SQLite has no array
        # column type, so store it as a JSON string.
        if collection_name == 'users' and isinstance(document.get('roles'), list):
            document['roles'] = json.dumps(document['roles'])

        # API-key allowlists have no native array column type either.
        if collection_name == 'api_keys':
            for field in ('allowed_user_ids', 'allowed_emails'):
                if isinstance(document.get(field), list):
                    document[field] = json.dumps(document[field])

        for field in JSON_LIST_FIELDS.get(collection_name, ()):
            if isinstance(document.get(field), list):
                document[field] = json.dumps(document[field])

        # Convert datetime objects to ISO strings
        for key, value in document.items():
            if isinstance(value, datetime):
                document[key] = value.isoformat()
            elif isinstance(value, bool):
                document[key] = 1 if value else 0

        # Quote column names to handle reserved keywords
        columns = ', '.join([f'"{key}"' for key in document.keys()])
        placeholders = ', '.join(['?' for _ in document.keys()])
        values = tuple(document.values())

        return columns, placeholders, values

    async def find_one(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> dict[str, Any] | None:
        """
        Find a single record in a table

        Args:
            collection_name: Name of the table
            query: Query criteria

        Returns:
            The record if found, None otherwise
        """
        if not self._initialized:
            await self.initialize()

        try:
            where_clause, params = self._convert_query_to_sql(collection_name, query)

            if where_clause:
                sql = f"SELECT * FROM {collection_name} WHERE {where_clause} LIMIT 1"
            else:
                sql = f"SELECT * FROM {collection_name} LIMIT 1"

            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                self.executor,
                self._execute_sql_fetchone,
                sql,
                params
            )

            if result:
                return self._convert_row_to_document(collection_name, result)

            return None

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error finding document in {collection_name}: {e!s}")
            return None

    async def find_one_strict(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> dict[str, Any] | None:
        if not self._initialized:
            await self.initialize()

        try:
            where_clause, params = self._convert_query_to_sql(collection_name, query)

            if where_clause:
                sql = f"SELECT * FROM {collection_name} WHERE {where_clause} LIMIT 1"
            else:
                sql = f"SELECT * FROM {collection_name} LIMIT 1"

            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                self.executor,
                self._execute_sql_fetchone,
                sql,
                params
            )

            if result:
                return self._convert_row_to_document(collection_name, result)

            return None

        except Exception as e:
            logger.error(f"Error finding document in {collection_name}: {e!s}")
            raise DatabaseOperationError(str(e)) from e

    async def find_many(
        self,
        collection_name: str,
        query: dict[str, Any],
        limit: int | None = 100,
        sort: list[tuple[str, int]] | None = None,
        skip: int = 0,
        projection: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """
        Find multiple records in a table

        Args:
            collection_name: Name of the table
            query: Query criteria
            limit: Maximum number of records to return; None for no limit
            sort: List of (field, direction) tuples for sorting (1=asc, -1=desc)
            skip: Number of records to skip
            projection: Optional list of column names to return; the row id
                (`id`, exposed as `_id`) is always included in addition

        Returns:
            List of matching records
        """
        if not self._initialized:
            await self.initialize()

        try:
            where_clause, params = self._convert_query_to_sql(collection_name, query)

            if projection is not None:
                columns = ", ".join(
                    f'"{field}"' for field in self._projection_storage_columns(collection_name, projection)
                )
                sql = f"SELECT {columns} FROM {collection_name}"
            else:
                sql = f"SELECT * FROM {collection_name}"

            if where_clause:
                sql += f" WHERE {where_clause}"

            if sort:
                order_parts = []
                for field, direction in sort:
                    # Quote column names to handle reserved keywords
                    order_parts.append(f'"{field}" {"ASC" if direction == 1 else "DESC"}')
                sql += f" ORDER BY {', '.join(order_parts)}"

            # LIMIT -1 is SQLite's "no limit"
            sql += f" LIMIT {limit if limit is not None else -1} OFFSET {skip}"

            loop = asyncio.get_running_loop()
            results = await loop.run_in_executor(
                self.executor,
                self._execute_sql_fetchall,
                sql,
                params
            )

            return [self._convert_row_to_document(collection_name, row) for row in results]

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error finding documents in {collection_name}: {e!s}")
            return []

    async def insert_one(
        self,
        collection_name: str,
        document: dict[str, Any]
    ) -> str | None:
        """
        Insert a record into a table

        Args:
            collection_name: Name of the table
            document: Record to insert

        Returns:
            ID of the inserted record, or None if insertion failed
        """
        if not self._initialized:
            await self.initialize()

        try:
            # Make a copy to avoid modifying the original
            doc_copy = document.copy()

            # Ensure table exists before inserting
            await self._ensure_table_exists(collection_name, doc_copy)

            columns, placeholders, values = self._convert_document_for_insert(collection_name, doc_copy)

            sql = f"INSERT INTO {collection_name} ({columns}) VALUES ({placeholders})"

            loop = asyncio.get_running_loop()
            await loop.run_in_executor(
                self.executor,
                self._execute_sql,
                sql,
                values
            )

            # Return the generated ID
            return doc_copy['id']

        except sqlite3.IntegrityError as e:
            # Handle duplicate key errors
            if "UNIQUE constraint failed" in str(e):
                logger.warning(f"Duplicate key error inserting into {collection_name}: {e!s}")
                # Raise the abstraction-layer exception, not the raw driver error, so
                # callers (e.g. auth_service._find_or_create_external_user) that catch
                # DatabaseDuplicateKeyError for graceful concurrent-insert handling work.
                raise DatabaseDuplicateKeyError(str(e)) from e
            logger.error(f"Integrity error inserting document into {collection_name}: {e!s}")
            return None
        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error inserting document into {collection_name}: {e!s}")
            return None

    async def update_one(
        self,
        collection_name: str,
        query: dict[str, Any],
        update: dict[str, Any]
    ) -> bool:
        """
        Update a record in a table

        Args:
            collection_name: Name of the table
            query: Query criteria to find the record
            update: Update operation (MongoDB-style $set, etc.)

        Returns:
            True if a record was updated, False otherwise
        """
        if not self._initialized:
            await self.initialize()

        try:
            # Extract $set operation
            if '$set' not in update:
                logger.warning(f"Update operation without $set: {update}")
                return False

            set_data = update['$set']

            # Convert datetime objects to ISO strings and sanitize complex objects
            for key, value in set_data.items():
                if isinstance(value, datetime):
                    set_data[key] = value.isoformat()
                elif isinstance(value, bool):
                    set_data[key] = 1 if value else 0
                # Sanitize complex objects (e.g., Elasticsearch ObjectApiResponse)
                elif hasattr(value, '__class__') and 'ObjectApiResponse' in value.__class__.__name__:
                    set_data[key] = _make_json_serializable(value)
                elif isinstance(value, (dict, list)) and key == 'metadata_json':
                    # If updating metadata_json, ensure it's serializable
                    set_data[key] = json.dumps(_make_json_serializable(value))
                elif isinstance(value, list) and key == 'roles' and collection_name == 'users':
                    set_data[key] = json.dumps(value)
                elif isinstance(value, list) and key in ('allowed_user_ids', 'allowed_emails') and collection_name == 'api_keys':
                    set_data[key] = json.dumps(value)
                elif isinstance(value, list) and key in JSON_LIST_FIELDS.get(collection_name, ()):
                    set_data[key] = json.dumps(value)

            # Build SET clause (quote column names to handle reserved keywords)
            set_parts = [f'"{key}" = ?' for key in set_data.keys()]
            set_clause = ', '.join(set_parts)
            set_values = list(set_data.values())

            # Build WHERE clause
            where_clause, where_params = self._convert_query_to_sql(collection_name, query)

            if not where_clause:
                logger.warning("Update operation without WHERE clause")
                return False

            sql = f"UPDATE {collection_name} SET {set_clause} WHERE {where_clause}"
            params = tuple(set_values + list(where_params))

            loop = asyncio.get_running_loop()
            cursor = await loop.run_in_executor(
                self.executor,
                self._execute_sql,
                sql,
                params
            )

            return cursor.rowcount > 0

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error updating document in {collection_name}: {e!s}")
            return False

    def _build_atomic_update_sql(
        self, collection_name: str, query: dict[str, Any], update: dict[str, Any]
    ) -> tuple[str, tuple]:
        """
        Build one `UPDATE ... RETURNING *` statement for find_one_and_update.

        The row is picked by a sub-select (one row, like MongoDB), and the full
        query is repeated on the outer statement so the match is re-checked on the
        row being updated rather than only on the snapshot the sub-select saw.
        """
        unsupported = set(update) - {'$set', '$inc'}
        if unsupported or not update:
            raise ValueError(f"find_one_and_update supports only $set and $inc, got {sorted(update)}")

        set_parts: list[str] = []
        set_values: list[Any] = []
        for key, value in (update.get('$set') or {}).items():
            if isinstance(value, list) and key in JSON_LIST_FIELDS.get(collection_name, ()):
                value = json.dumps(value)
            set_parts.append(f'"{key}" = ?')
            set_values.append(self._convert_value_for_sql(value))
        for key, value in (update.get('$inc') or {}).items():
            set_parts.append(f'"{key}" = COALESCE("{key}", 0) + ?')
            set_values.append(value)

        where_clause, where_params = self._convert_query_to_sql(collection_name, query)
        if not where_clause:
            raise ValueError("find_one_and_update requires a query")

        sql = (
            f"UPDATE {collection_name} SET {', '.join(set_parts)} "
            f"WHERE \"id\" = (SELECT \"id\" FROM {collection_name} WHERE {where_clause} LIMIT 1) "
            f"AND {where_clause} RETURNING *"
        )
        return sql, tuple(set_values) + tuple(where_params) + tuple(where_params)

    async def find_one_and_update(
        self,
        collection_name: str,
        query: dict[str, Any],
        update: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Atomically update one record and return its post-update state (see DatabaseService)."""
        if not self._initialized:
            await self.initialize()

        sql, params = self._build_atomic_update_sql(collection_name, query, update)
        try:
            loop = asyncio.get_running_loop()
            # Same lock acquisition for the update, the RETURNING fetch and the commit.
            rows = await loop.run_in_executor(
                self.executor,
                self._execute_sql_delete_returning,
                sql,
                params
            )
        except Exception as e:
            logger.error(f"Error in find_one_and_update on {collection_name}: {e!s}")
            raise DatabaseOperationError(str(e)) from e
        return self._convert_row_to_document(collection_name, rows[0]) if rows else None

    async def record_failed_login_attempt(
        self,
        collection_name: str,
        user_id: Any,
        failed_at: datetime,
        reset_before: datetime,
        max_failed_attempts: int,
        locked_until: datetime,
    ) -> bool:
        """Atomically increment a user's durable failed-login state."""
        if not self._initialized:
            await self.initialize()

        next_attempts = (
            "CASE WHEN last_failed_login_at IS NULL OR "
            "last_failed_login_at < ? THEN 1 ELSE failed_login_attempts + 1 END"
        )
        sql = f'''UPDATE {collection_name}
            SET failed_login_attempts = {next_attempts},
                last_failed_login_at = ?,
                locked_until = CASE WHEN ({next_attempts}) >= ? THEN ? ELSE locked_until END
            WHERE id = ?'''
        params = (
            reset_before.isoformat(),
            failed_at.isoformat(),
            reset_before.isoformat(),
            max_failed_attempts,
            locked_until.isoformat(),
            ensure_id(user_id, 'sqlite'),
        )
        try:
            loop = asyncio.get_running_loop()
            cursor = await loop.run_in_executor(
                self.executor, self._execute_sql, sql, params
            )
            return cursor.rowcount > 0
        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error recording failed login attempt: {e!s}")
            return False

    async def delete_one(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> bool:
        """
        Delete a record from a table

        Args:
            collection_name: Name of the table
            query: Query criteria to find the record

        Returns:
            True if a record was deleted, False otherwise
        """
        if not self._initialized:
            await self.initialize()

        try:
            where_clause, params = self._convert_query_to_sql(collection_name, query)

            if not where_clause:
                logger.warning("Delete operation without WHERE clause")
                return False

            # SQLite doesn't support LIMIT in DELETE without ORDER BY
            # Instead, use a subquery to find the first matching row
            sql = f"""DELETE FROM {collection_name}
                     WHERE rowid = (SELECT rowid FROM {collection_name} WHERE {where_clause} LIMIT 1)"""

            loop = asyncio.get_running_loop()
            cursor = await loop.run_in_executor(
                self.executor,
                self._execute_sql,
                sql,
                params
            )

            return cursor.rowcount > 0

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error deleting document from {collection_name}: {e!s}")
            return False

    async def delete_many(
        self,
        collection_name: str,
        query: dict[str, Any]
    ) -> int:
        """
        Delete multiple records from a table

        Args:
            collection_name: Name of the table
            query: Query criteria to find the records

        Returns:
            Number of records deleted
        """
        if not self._initialized:
            await self.initialize()

        try:
            where_clause, params = self._convert_query_to_sql(collection_name, query)

            if not where_clause:
                logger.warning("Delete operation without WHERE clause")
                return 0

            sql = f"DELETE FROM {collection_name} WHERE {where_clause}"

            loop = asyncio.get_running_loop()
            cursor = await loop.run_in_executor(
                self.executor,
                self._execute_sql,
                sql,
                params
            )

            return cursor.rowcount

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error deleting documents from {collection_name}: {e!s}")
            return 0

    async def count(self, collection_name: str, query: dict[str, Any]) -> int:
        """Count records matching a query."""
        if not self._initialized:
            await self.initialize()

        try:
            where_clause, params = self._convert_query_to_sql(collection_name, query)

            sql = f"SELECT COUNT(*) as cnt FROM {collection_name}"
            if where_clause:
                sql += f" WHERE {where_clause}"

            loop = asyncio.get_running_loop()
            row = await loop.run_in_executor(
                self.executor,
                self._execute_sql_fetchone,
                sql,
                params
            )
            return row["cnt"] if row else 0

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error counting records in {collection_name}: {e!s}")
            return 0

    async def count_strict(self, collection_name: str, query: dict[str, Any]) -> int:
        """Like count(), but raises DatabaseOperationError on a query failure
        instead of swallowing it to 0 - see DatabaseService.count_strict()."""
        if not self._initialized:
            await self.initialize()

        try:
            where_clause, params = self._convert_query_to_sql(collection_name, query)

            sql = f"SELECT COUNT(*) as cnt FROM {collection_name}"
            if where_clause:
                sql += f" WHERE {where_clause}"

            loop = asyncio.get_running_loop()
            row = await loop.run_in_executor(
                self.executor,
                self._execute_sql_fetchone,
                sql,
                params
            )
            if row is None:
                raise DatabaseOperationError("COUNT query returned no row")
            return row["cnt"]

        except Exception as e:
            logger.error(f"Error counting records in {collection_name}: {e!s}")
            raise DatabaseOperationError(str(e)) from e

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
        if not self._initialized:
            await self.initialize()

        try:
            if include_summary:
                sql = f'''
                    WITH agg AS (
                        SELECT session_id,
                               COUNT(*) AS message_count,
                               MIN(timestamp) AS first_activity,
                               MAX(timestamp) AS last_activity
                        FROM {collection_name}
                        WHERE user_id = ?
                        GROUP BY session_id
                    ),
                    ranked AS (
                        SELECT session_id, "{content_field}" AS rc, "{role_field}" AS rr,
                               ROW_NUMBER() OVER (
                                   PARTITION BY session_id ORDER BY timestamp DESC, id DESC
                               ) AS rn
                        FROM {collection_name}
                        WHERE user_id = ?
                    )
                    SELECT agg.session_id AS session_id,
                           agg.message_count AS message_count,
                           agg.first_activity AS first_activity,
                           agg.last_activity AS last_activity,
                           ranked.rc AS last_message_content,
                           ranked.rr AS last_message_role
                    FROM agg
                    LEFT JOIN ranked ON ranked.session_id = agg.session_id AND ranked.rn = 1
                    ORDER BY agg.last_activity DESC, agg.session_id ASC
                    LIMIT ? OFFSET ?
                '''
                params = (user_id, user_id, limit, offset)
            else:
                sql = f'''
                    SELECT session_id AS session_id,
                           COUNT(*) AS message_count,
                           MIN(timestamp) AS first_activity,
                           MAX(timestamp) AS last_activity
                    FROM {collection_name}
                    WHERE user_id = ?
                    GROUP BY session_id
                    ORDER BY last_activity DESC, session_id ASC
                    LIMIT ? OFFSET ?
                '''
                params = (user_id, limit, offset)

            loop = asyncio.get_running_loop()
            rows = await loop.run_in_executor(
                self.executor, self._execute_sql_fetchall, sql, params
            )
            results = []
            for row in rows:
                doc = dict(row)
                for field in ("first_activity", "last_activity"):
                    if doc.get(field):
                        try:
                            doc[field] = datetime.fromisoformat(doc[field])
                        except (ValueError, TypeError):
                            pass
                results.append(doc)
            return results

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error finding session summaries in {collection_name}: {e!s}")
            return []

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
        if not self._initialized:
            await self.initialize()

        try:
            where_clause, params = self._convert_query_to_sql(collection_name, session_filter)
            if not where_clause:
                logger.warning("delete_messages_beyond_token_budget called without a session filter")
                return {"deleted_count": 0, "tokens_removed": 0}

            base_sql = f'''
                SELECT id, timestamp,
                       CASE WHEN "{token_field}" IS NOT NULL THEN "{token_field}"
                            ELSE MAX(1, LENGTH("{content_field}") / ?) END AS effective_tokens
                FROM {collection_name}
                WHERE {where_clause}
            '''
            ranked_sql = f'''
                SELECT id, timestamp, effective_tokens,
                       SUM(effective_tokens) OVER (ORDER BY timestamp DESC, id DESC) AS running_total
                FROM ({base_sql})
            '''
            boundary_sql = f'''
                SELECT id, timestamp FROM ({ranked_sql})
                WHERE running_total > ?
                ORDER BY timestamp DESC, id DESC
                LIMIT 1
            '''
            boundary_params = (chars_per_token_estimate,) + params + (budget,)

            loop = asyncio.get_running_loop()
            boundary = await loop.run_in_executor(
                self.executor, self._execute_sql_fetchone, boundary_sql, boundary_params
            )
            if not boundary:
                return {"deleted_count": 0, "tokens_removed": 0}

            # Cut by timestamp alone: every row sharing the boundary's timestamp goes
            # with it. All versions of one message share its timestamp, so they are
            # trimmed together and an older version can never outlive the newest.
            b_ts = boundary["timestamp"]

            delete_predicate = 'timestamp <= ?'
            delete_params = (b_ts,)

            # DELETE ... RETURNING computes and deletes in one atomic statement
            # (single connection, single lock acquisition) — deleted_count and
            # tokens_removed are derived only from the rows this statement
            # actually deleted, never from a separate tally that could race
            # against a concurrent writer touching the same session.
            delete_sql = f'''
                DELETE FROM {collection_name}
                WHERE {where_clause} AND {delete_predicate}
                RETURNING (
                    CASE WHEN "{token_field}" IS NOT NULL THEN "{token_field}"
                         ELSE MAX(1, LENGTH("{content_field}") / ?) END
                ) AS effective_tokens
            '''
            deleted_rows = await loop.run_in_executor(
                self.executor,
                self._execute_sql_delete_returning,
                delete_sql,
                params + delete_params + (chars_per_token_estimate,),
            )

            deleted_count = len(deleted_rows)
            tokens_removed = sum(row["effective_tokens"] for row in deleted_rows)

            return {"deleted_count": deleted_count, "tokens_removed": tokens_removed}

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error deleting messages beyond token budget in {collection_name}: {e!s}")
            return {"deleted_count": 0, "tokens_removed": 0}

    async def clear_collection(self, collection_name: str) -> int:
        """
        Delete ALL records from a table.

        This is an explicit method for clearing entire tables, bypassing
        the safety guard in delete_many that prevents deletion without WHERE clause.

        Args:
            collection_name: Name of the table to clear

        Returns:
            Number of records deleted
        """
        if not self._initialized:
            await self.initialize()

        try:
            sql = f"DELETE FROM {collection_name}"

            loop = asyncio.get_running_loop()
            cursor = await loop.run_in_executor(
                self.executor,
                self._execute_sql,
                sql,
                ()
            )

            deleted_count = cursor.rowcount
            logger.info(f"Cleared {deleted_count} records from table '{collection_name}'")
            return deleted_count

        except Exception as e:  # noqa: BLE001 - sqlite3 driver call with a version-dependent error surface
            logger.error(f"Error clearing table {collection_name}: {e!s}")
            return 0

    async def execute_transaction(
        self,
        operations: Callable[[Any], Awaitable[Any]]
    ) -> Any:
        """
        Execute operations within an explicit SQLite transaction.

        Uses BEGIN IMMEDIATE to acquire a write lock upfront, preventing
        deadlocks when multiple writers compete. Commits on success,
        rolls back on failure.

        Args:
            operations: Async function that performs operations

        Returns:
            Result of the operations
        """
        if not self._initialized:
            await self.initialize()

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            self.executor,
            lambda: self.connection.execute("BEGIN IMMEDIATE")
        )
        try:
            result = await operations(None)
            await loop.run_in_executor(
                self.executor,
                self.connection.commit
            )
            return result
        except Exception:
            await loop.run_in_executor(
                self.executor,
                self.connection.rollback
            )
            raise

    async def ensure_id_is_object_id(self, id_value: Union[str, Any]) -> str:
        """
        Ensure that an ID is in the correct format for SQLite (UUID string)

        Args:
            id_value: ID value, either as string or other type

        Returns:
            The ID as a string
        """
        return ensure_id(id_value, 'sqlite')

    def _projection_storage_columns(self, collection_name: str, projection: list[str]) -> set[str]:
        """
        Map logical (MongoDB-style) field names in a `find_many` projection to
        their SQL storage column names, mirroring `_convert_row_to_document`'s
        reverse mapping. `_id` is stored as `id`, and `chat_history.metadata`
        is stored as the JSON-serialized `metadata_json` column.

        Args:
            collection_name: Name of the table
            projection: Logical field names requested by the caller

        Returns:
            Set of storage column names to select, always including `id`
        """
        field_map = {"_id": "id"}
        if collection_name == "chat_history":
            field_map["metadata"] = "metadata_json"

        columns = {field_map.get(field, field) for field in projection}
        columns.add("id")
        return columns

    def _convert_row_to_document(
        self,
        collection_name: str,
        row: dict[str, Any]
    ) -> dict[str, Any]:
        """
        Convert a SQLite row to a document (MongoDB-style)

        Args:
            collection_name: Name of the table
            row: SQLite row

        Returns:
            Document with _id field
        """
        doc = dict(row)

        # Convert 'id' to '_id'
        if 'id' in doc:
            doc['_id'] = doc.pop('id')

        # Convert metadata_json back to metadata
        if collection_name == 'chat_history' and 'metadata_json' in doc:
            if doc['metadata_json']:
                try:
                    doc['metadata'] = json.loads(doc['metadata_json'])
                except json.JSONDecodeError:
                    doc['metadata'] = {}
            doc.pop('metadata_json', None)

        # Convert users.roles JSON string back to a list
        if collection_name == 'users' and isinstance(doc.get('roles'), str):
            try:
                doc['roles'] = json.loads(doc['roles'])
            except json.JSONDecodeError:
                doc['roles'] = None

        # Convert API-key allowlist JSON strings back to lists.
        if collection_name == 'api_keys':
            for field in ('allowed_user_ids', 'allowed_emails'):
                if isinstance(doc.get(field), str):
                    try:
                        doc[field] = json.loads(doc[field])
                    except json.JSONDecodeError:
                        doc[field] = None

        for field in JSON_LIST_FIELDS.get(collection_name, ()):
            if isinstance(doc.get(field), str):
                doc[field] = json.loads(doc[field])

        # Convert ISO strings back to datetime objects where appropriate
        datetime_fields = ['created_at', 'updated_at', 'last_login', 'expires', 'timestamp', 'expires_at']
        for field in datetime_fields:
            if field in doc and doc[field]:
                try:
                    doc[field] = datetime.fromisoformat(doc[field])
                except (ValueError, TypeError):
                    pass

        # Convert integer booleans back to booleans
        # Common boolean field names across the application
        bool_fields = ['active', 'verified', 'enabled', 'disabled', 'is_admin',
                       'is_active', 'is_verified', 'success', 'failed']
        for field in bool_fields:
            if field in doc and isinstance(doc[field], int) and doc[field] in (0, 1):
                # Convert to actual boolean (not just truthy/falsy)
                doc[field] = True if doc[field] == 1 else False

        return doc

    async def write_with_lock(
        self,
        claim: LockClaim,
        collection_name: str,
        record_id: Any,
        set_fields: dict[str, Any] | None = None
    ) -> bool:
        """Write one record in a single statement that also checks the claim (see DatabaseService)."""
        if not self._initialized:
            await self.initialize()

        if set_fields is None:
            action, values = f"DELETE FROM {collection_name}", []
        else:
            columns = ", ".join(f'"{key}" = ?' for key in set_fields)
            action = f"UPDATE {collection_name} SET {columns}"
            values = [self._convert_value_for_sql(value) for value in set_fields.values()]
        sql = f'{action} WHERE "id" = ? AND EXISTS (SELECT 1 FROM {claim.collection} WHERE "id" = ? AND "token" = ?)'
        params = (*values, id_to_string(record_id), claim.lock_id, claim.token)
        try:
            loop = asyncio.get_running_loop()
            cursor = await loop.run_in_executor(self.executor, self._execute_sql, sql, params)
        except Exception as e:  # noqa: BLE001 - sqlite3 driver call; same false-result fallback as update_one/delete_one
            logger.error(f"Error writing to {collection_name}: {e!s}")
            return False
        if cursor.rowcount > 0:
            return True
        if not await self.find_one(claim.collection, {"_id": claim.lock_id, "token": claim.token}):
            raise DatabaseLockLostError(f"Lock {claim.lock_id} was claimed by another writer")
        return False

    async def table_columns(self, collection_name: str) -> Optional[set[str]]:
        """The table's columns (empty if it does not exist); see DatabaseService."""
        if not self._initialized:
            await self.initialize()
        loop = asyncio.get_running_loop()
        rows = await loop.run_in_executor(
            self.executor, self._execute_sql_fetchall, f'PRAGMA table_info("{collection_name}")', ()
        )
        return {row["name"] for row in rows}

    def close(self) -> None:
        """Close the SQLite connection and shut down the executor"""
        if self.connection:
            self.connection.close()
            self.connection = None
            self._initialized = False
            self._collections = {}
        if hasattr(self, 'executor') and self.executor:
            self.executor.shutdown(wait=False)
            # Recreate executor so singleton instance remains reusable
            self.executor = ThreadPoolExecutor(max_workers=10, thread_name_prefix='sqlite_')

    @classmethod
    def clear_cache(cls) -> None:
        """Clear all cached SQLite service instances. Useful for testing or reloading."""
        with cls._lock:
            # Close all cached instances
            for instance in cls._instances.values():
                try:
                    if hasattr(instance, 'close'):
                        instance.close()
                except Exception as e:  # noqa: BLE001 - best-effort cleanup during cache clearing; must not block clearing other instances
                    logger.warning(f"Error closing SQLite instance: {e}")

            cls._instances.clear()
            logger.debug("Cleared all SQLite service instances from cache")

    @classmethod
    def get_cached_instances(cls) -> dict[str, 'SQLiteService']:
        """Get all currently cached SQLite service instances. Useful for debugging."""
        with cls._lock:
            return cls._instances.copy()

    @classmethod
    def get_cache_stats(cls) -> dict[str, Any]:
        """Get statistics about cached SQLite services."""
        with cls._lock:
            return {
                "total_cached_instances": len(cls._instances),
                "cached_connections": list(cls._instances.keys()),
                "memory_info": f"{len(cls._instances)} SQLite service instances cached"
            }
