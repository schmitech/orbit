"""
Chat History Service
====================

This service manages chat conversation history with database persistence
(supports both MongoDB and SQLite backends).
"""

import logging
import asyncio
import hashlib
from typing import Any, Optional
from datetime import datetime, timedelta, UTC

from ai_services.connection import retry_on_error
from services.provider_metadata import get_provider_context_window_info
from services.database_service import (
    DatabaseConnectionError,
    DatabaseOperationError,
    DatabaseDuplicateKeyError,
    DatabaseTimeoutError
)
from utils.text_utils import hash_api_key, mask_api_key
from utils.generation_memory import GENERATION_ADAPTER_TYPES, generation_memory_key

# Conservative estimate shared by the real tokenizer fallback below and by
# ChatHistoryService._estimate_token_count, so the ratio only lives in one place.
CHARS_PER_TOKEN_ESTIMATE = 3

# Import tokenizer utilities for token counting
try:
    from services.file_processing.chunking.utils import get_tokenizer
except ImportError:
    # Fallback if tokenizer utilities not available
    def get_tokenizer(tokenizer=None):
        class SimpleTokenizer:
            def count_tokens(self, text: str) -> int:
                return len(text) // CHARS_PER_TOKEN_ESTIMATE
        return SimpleTokenizer()

logger = logging.getLogger(__name__)

# Shared retry config for chat-history database operations: 2 retries (3 total
# calls), matching the prior `with_retry()`'s max_attempts=3 exactly.
# `retry_on_error`'s `max_retries` counts retries on top of the first attempt
# (RetryHandler.execute_with_retry: `for attempt in range(max_retries + 1)`),
# whereas the removed `with_retry(max_attempts=3)` looped `range(max_attempts)`
# directly — so `max_retries=2` here is required to preserve the same total
# call count, not `max_retries=3`.
_DB_RETRY_ON = (DatabaseConnectionError, DatabaseTimeoutError, DatabaseOperationError)


class SessionOwnershipError(Exception):
    """Raised when an API key operates on a session owned by a different key."""


class OwnershipChangeError(Exception):
    """An admin ownership change was refused (wrong current owner, bad new owner)."""


class ChatHistoryUnavailableError(Exception):
    """
    Chat history may not be served yet: the session-owner migration has not run, or
    the SQL schema predates v2.3. History-backed routes answer 503.
    """


# Session owner records (one per session, see docs/roadmap/complete/session-ownership-keyless-lanes.md).
# `owner` is one of: "key:<sha256 hash>", "legacy:<masked key>", "keyless", "denied".
SESSION_OWNERS_COLLECTION = "chat_session_owners"
OWNER_KEYLESS = "keyless"
OWNER_DENIED = "denied"


def caller_owner_values(api_key: Optional[str]) -> tuple[str, ...]:
    """
    The owner values a caller may act as.

    A keyed caller matches its own hash, or the masked form of its key for sessions
    backfilled from rows that predate api_key_hash. A keyless caller matches only
    "keyless". No caller matches "denied".
    """
    if not api_key:
        return (OWNER_KEYLESS,)
    return (
        f"key:{hash_api_key(api_key)}",
        f"legacy:{mask_api_key(api_key, show_last=True, num_chars=6)}",
    )


# Reads select the newest visible version of each logical message before applying
# any limit, from lightweight stubs of every visible row of the session.
_VERSION_STUB_FIELDS = ["message_key", "owner_epoch", "owner_seq", "timestamp", "edit_id", "edit_keys"]


def _as_utc(value: Any) -> Any:
    """Make a naive datetime (as some backends return) comparable with aware ones."""
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def claim_owner_value(api_key: Optional[str]) -> str:
    """The owner value written when a caller claims a new session."""
    return caller_owner_values(api_key)[0]


class ChatHistoryService:
    """Service for managing chat history and conversations"""

    def __init__(self, config: dict[str, Any], database_service=None, thread_dataset_service=None, adapter_manager=None):
        """
        Initialize the Chat History Service

        Args:
            config: Application configuration
            database_service: Database service instance
            thread_dataset_service: Thread dataset service instance (optional)
            adapter_manager: Optional adapter manager, used to resolve per-adapter
                context_window/max_tokens overrides for the conversation history
                token budget (falls back to the global default provider's budget
                when not provided or when an adapter has no override)
        """
        self.config = config
        # Use provided database service or create a new one using factory
        if database_service is None:
            from services.database_service import create_database_service
            database_service = create_database_service(config)
        self.database_service = database_service
        self.api_key_service = None
        self.adapter_manager = adapter_manager
        self._adapter_token_budgets: dict[Any, int] = {}  # keyed by adapter_name or (adapter_name, overrides)

        # Initialize thread dataset service for proper dataset deletion
        if thread_dataset_service is None:
            from services.thread_dataset_service import ThreadDatasetService
            thread_dataset_service = ThreadDatasetService(config)
        self.thread_dataset_service = thread_dataset_service
        
        # Extract chat history configuration
        self.chat_history_config = config.get('chat_history', {})
        self.enabled = self.chat_history_config.get('enabled', True)
        
        # Configuration parameters
        self.default_limit = self.chat_history_config.get('default_limit', 50)
        self.store_metadata = self.chat_history_config.get('store_metadata', True)
        self.retention_days = self.chat_history_config.get('retention_days', 90)
        self.max_tracked_sessions = self.chat_history_config.get('max_tracked_sessions', 10000)
        
        # Session configuration
        self.session_config = self.chat_history_config.get('session', {})
        self.session_auto_generate = self.session_config.get('auto_generate', True)
        self.session_required = self.session_config.get('required', True)
        self.session_header = self.session_config.get('header_name', 'X-Session-ID')
        
        # User configuration
        self.user_config = self.chat_history_config.get('user', {})
        self.user_header = self.user_config.get('header_name', 'X-User-ID')
        self.user_required = self.user_config.get('required', False)
        
        # MongoDB collection name
        self.collection_name = self.chat_history_config.get('collection_name', 'chat_history')
        self.owners_collection_name = SESSION_OWNERS_COLLECTION
        # Set at startup when history may not be served (see initialize()).
        self.unavailable_reason: Optional[str] = None
        
        # In-memory cache for active sessions (lightweight, temporary)
        self._active_sessions = {}  # session_id -> last_activity timestamp
        self._session_token_counts = {}  # session_id -> total token count

        # Per-session locks for thread-safe cleanup operations
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._locks_lock = asyncio.Lock()  # Lock for managing session locks

        self._initialized = False
        
        # Cleanup and backfill task handles
        self._cleanup_task = None
        self._backfill_task = None
        
        # Tokenization configuration
        self.tokenizer_config = self.chat_history_config.get('tokenizer', 'character')
        self._tokenizer = None  # Lazy initialization
        self._tokenization_queue = asyncio.Queue(maxsize=10000) if self.enabled else None
        self._tokenization_task = None
        
        # Calculate token budget for conversation history
        self.max_token_budget = self._calculate_max_token_budget()

        logger.info(f"Chat History Service initialized with max_token_budget={self.max_token_budget} tokens")
        
    def _get_tokenizer(self):
        """Get or create tokenizer instance (lazy initialization)"""
        if self._tokenizer is None:
            self._tokenizer = get_tokenizer(self.tokenizer_config)
        return self._tokenizer
    
    def _estimate_token_count(self, content: str) -> int:
        """
        Estimate token count for a message (fast, used for immediate storage).
        
        Uses character-based estimation: ~3 characters per token (conservative).
        Actual tokenization happens asynchronously.
        """
        return max(1, len(content) // CHARS_PER_TOKEN_ESTIMATE)

    def _get_msg_token_count(self, msg: dict[str, Any]) -> int:
        """Token count for a stored message: actual if already tokenized, else estimated."""
        token_count = msg.get("token_count")
        if token_count is None:
            token_count = self._estimate_token_count(msg.get("content", ""))
        return token_count

    def _resolve_preset_config(self, provider: str, provider_config: dict[str, Any]) -> dict[str, Any]:
        """Merge preset values into provider_config when a use_preset reference is present.

        Some providers (e.g. llama_cpp) store the actual context/token settings in a
        named preset rather than inline in inference.yaml. Without resolving the preset,
        _calculate_max_token_budget falls back to tiny provider-type defaults (4096 for
        llama_cpp) even when the real preset declares n_ctx=32768+.
        """
        use_preset = provider_config.get('use_preset')
        if not use_preset:
            return provider_config
        preset_key = f"{provider}_presets"
        preset = self.config.get(preset_key, {}).get(use_preset, {})
        if not preset:
            return provider_config
        # Preset values are the base; explicit inference.yaml keys override them
        return {**preset, **{k: v for k, v in provider_config.items() if k != 'use_preset'}}

    def _calculate_max_token_budget(self, adapter_config: Optional[dict[str, Any]] = None) -> int:
        """
        Calculate the maximum token budget for conversation history.

        Args:
            adapter_config: Optional adapter config. When provided, its
                inference_provider/context_window/max_tokens override the global
                default provider and its inference.yaml settings (e.g. an adapter
                pinned to Claude's 1M-token context gets a much larger budget than
                the global default small local model).

        Returns:
            Maximum tokens available for conversation history
        """
        try:
            # Get the active inference provider (adapter override takes precedence)
            inference_provider = (
                (adapter_config or {}).get('inference_provider')
                or self.config.get('general', {}).get('inference_provider', 'ollama')
            )
            inference_config = dict(self.config.get('inference', {}).get(inference_provider, {}))

            # Resolve preset references (e.g. llama_cpp use_preset) so that
            # context-window and max-token settings are actually visible here.
            inference_config = self._resolve_preset_config(inference_provider, inference_config)

            # Apply adapter-level overrides on top of the provider's defaults.
            # Also write the provider's native context-window param name (e.g. ollama's
            # num_ctx) directly, since _get_context_window_size checks that key BEFORE
            # falling back to the generic 'context_window' name — without this, an
            # override would be silently shadowed by whatever inference.yaml already
            # set for that native key.
            if adapter_config:
                if adapter_config.get('context_window') is not None:
                    inference_config['context_window'] = adapter_config['context_window']
                    native_key = get_provider_context_window_info(inference_provider).context_window_param
                    if native_key != 'context_window':
                        inference_config[native_key] = adapter_config['context_window']
                if adapter_config.get('max_tokens') is not None:
                    inference_config['max_tokens'] = adapter_config['max_tokens']

            # Extract context window size
            context_window = self._get_context_window_size(inference_provider, inference_config)

            # Reserve space for: output generation + system prompt + current query buffer
            # max_tokens/num_predict: tokens reserved for the model's response
            max_output_tokens = (
                inference_config.get('max_tokens')
                or inference_config.get('num_predict')
                or 1024
            )
            # System prompt + chart instruction (when applicable) + current query
            # buffer. Configurable since the chart-formatting block alone can run
            # ~1200 tokens on adapters with supports_charts enabled; 700 badly
            # under-counted that. See history.system_overhead_tokens in config.yaml.
            overhead_tokens = self.config.get('history', {}).get('system_overhead_tokens', 1200)
            reserved_tokens = max_output_tokens + overhead_tokens

            # Calculate available tokens for conversation history
            available_tokens = max(0, context_window - reserved_tokens)
            
            # Apply safety bounds: minimum 100 tokens, maximum 800,000 tokens (for very large models)
            max_tokens = max(100, min(800000, available_tokens))
            
            logger.debug(
                "Token budget calculation: provider=%s, context_window=%s, "
                "reserved=%s, available=%s, max_budget=%s",
                inference_provider,
                context_window,
                reserved_tokens,
                available_tokens,
                max_tokens,
            )
            
            return max_tokens
            
        except (TypeError, ValueError, KeyError, AttributeError) as e:
            logger.warning(f"Error calculating max token budget: {e!s}. Using fallback value.")
            # Fallback to a reasonable default if calculation fails
            return 4000  # ~40 messages at 100 tokens each

    def _get_token_budget_for_adapter(
        self,
        adapter_name: Optional[str],
        runtime_param_overrides: Optional[dict[str, Any]] = None,
        runtime_provider: Optional[str] = None,
    ) -> int:
        """
        Resolve the conversation-history token budget for a given adapter.

        Adapters without a context_window/max_tokens override (or without an
        adapter_manager reference) fall back to the global default provider's
        budget computed at startup. Results are cached per (adapter, runtime
        provider, runtime overrides) combination since adapter configs don't
        change at runtime outside of a config reload, but a runtime override —
        e.g. the client picked a different allowed_models entry — varies per
        request.

        Args:
            adapter_name: The adapter name
            runtime_param_overrides: Optional temperature/max_tokens/context_window
                overrides from a runtime-selected allowed_models entry, layered on
                top of the adapter's own overrides for this calculation only
            runtime_provider: Optional provider from the same runtime-selected
                allowed_models entry. The actual LLM call uses this provider, so the
                budget must be computed against ITS context window/defaults, not the
                adapter's configured inference_provider — otherwise, e.g. picking a
                small local model via allowed_models would still size the history
                budget off the adapter's larger default cloud provider.
        """
        if not adapter_name or not self.adapter_manager:
            return self.max_token_budget

        if not runtime_param_overrides and not runtime_provider:
            cache_key = adapter_name
        else:
            cache_key = (
                adapter_name,
                runtime_provider,
                tuple(sorted((runtime_param_overrides or {}).items())),
            )
        if cache_key in self._adapter_token_budgets:
            return self._adapter_token_budgets[cache_key]

        adapter_config = self.adapter_manager.get_adapter_config(adapter_name)
        effective_config = {**(adapter_config or {}), **(runtime_param_overrides or {})}
        if runtime_provider:
            effective_config['inference_provider'] = runtime_provider
        if effective_config and (
            effective_config.get('context_window') is not None
            or effective_config.get('max_tokens') is not None
            or effective_config.get('inference_provider')
        ):
            budget = self._calculate_max_token_budget(effective_config)
        else:
            budget = self.max_token_budget

        self._adapter_token_budgets[cache_key] = budget
        return budget

    def _get_context_window_size(self, provider: str, provider_config: dict[str, Any]) -> int:
        """
        Extract context window size from provider configuration.
        
        This method reads the actual configuration parameters used by each provider
        to determine context window size, falling back to reasonable defaults only
        when the parameter isn't configured.
        
        Args:
            provider: The inference provider name
            provider_config: The provider-specific configuration
            
        Returns:
            Context window size in tokens
        """
        # Provider-specific context window parameter name and default size
        # (shared with the override logic in _calculate_max_token_budget, and
        # with ProviderCacheManager's own native-parameter-alias needs, via
        # provider_metadata.get_provider_context_window_info)
        provider_info = get_provider_context_window_info(provider)

        # Alternative parameter names that might indicate context window size
        # These are fallback parameters if the primary one isn't found.
        # 'context_window' is included so an adapter-level override still takes
        # effect for providers whose primary param has a different name (e.g.
        # ollama's num_ctx).
        default_alternatives = ['context_window', 'max_context_length', 'context_length']

        # First, try to read the primary context window parameter
        param_name = provider_info.context_window_param
        if param_name and param_name in provider_config:
            context_window = provider_config[param_name]
            if isinstance(context_window, int) and context_window > 0:
                logger.debug(
                    "Using configured %s=%s for provider %s",
                    param_name,
                    context_window,
                    provider,
                )
                return context_window
        
        # Second, try alternative parameter names
        alternatives = default_alternatives
        for alt_param in alternatives:
            if alt_param in provider_config:
                context_window = provider_config[alt_param]
                if isinstance(context_window, int) and context_window > 0:
                    logger.debug(
                        "Using configured %s=%s for provider %s",
                        alt_param,
                        context_window,
                        provider,
                    )
                    return context_window
        
        # Finally, fall back to the provider-specific default
        default_window = provider_info.default_context_window

        logger.debug(
            "No context window configured for %s, using default: %s tokens",
            provider,
            default_window,
        )
            
        return default_window
        
    async def initialize(self) -> None:
        """Initialize the chat history service"""
        if self._initialized:
            return
            
        if not self.enabled:
            logger.info("Chat history service is disabled")
            return
            
        try:
            # Ensure database service is available
            if not self.database_service:
                raise ValueError("Database service is required for chat history")

            # Initialize thread dataset service for proper dataset handling
            if self.thread_dataset_service:
                await self.thread_dataset_service.initialize()

            # Serve history only after the session-owner cutover. Until then, no
            # indexes (a pre-v2.3 SQL table lacks their columns) and no background
            # tasks (they would rewrite rows the migration has yet to classify).
            if not await self._check_cutover():
                self._initialized = True
                return

            # Create indexes for efficient querying
            await self._create_indexes()
            
            # Schedule cleanup tasks
            if self.retention_days > 0:
                self._cleanup_task = asyncio.create_task(self._cleanup_old_conversations())
                self._inactive_cleanup_task = asyncio.create_task(self._cleanup_inactive_sessions_periodic())
            
            # Start tokenization background task
            if self._tokenization_queue is not None:
                self._tokenization_task = asyncio.create_task(self._tokenization_worker())
                
            # Start batch backfill task for existing messages without token_count
            if self.enabled:
                self._backfill_task = asyncio.create_task(self._backfill_token_counts())
                
            self._initialized = True
            logger.info("Chat history service initialized successfully")
            
        except Exception as e:
            logger.error(f"Failed to initialize chat history service: {e!s}")
            raise
    
    async def _check_cutover(self) -> bool:
        """
        Whether history may be served: the session-owner migration has completed (or
        there was nothing to migrate) on a v2.3 schema. Otherwise record why in
        unavailable_reason, so every history operation is refused with it.

        After the cutover, unstamped rows written since the marker mean a pre-v2.3
        worker is still running against this database: they are invisible anyway,
        but are logged as an error naming the sessions.
        """
        from services.session_owner_migration import check_cutover, find_post_cutover_legacy_writes

        reason, cutover_at = await check_cutover(self.database_service, self.collection_name)
        if reason:
            self.unavailable_reason = reason
            logger.error("Chat history is unavailable (history routes answer 503): %s", reason)
            return False
        if cutover_at:
            try:
                sessions = await find_post_cutover_legacy_writes(
                    self.database_service, self.collection_name, cutover_at
                )
                if sessions:
                    logger.error(
                        "Chat history rows without an owner stamp were written after the "
                        "session-owner cutover (%s), so a pre-v2.3 ORBIT worker is still in "
                        "service. The rows are invisible to every caller. Sessions: %s",
                        cutover_at.isoformat(),
                        ", ".join(sessions),
                    )
            except Exception as e:  # noqa: BLE001 - advisory check, must not block startup
                logger.warning("Could not check for post-cutover legacy writes: %s", e)
        return True

    def _require_available(self) -> None:
        if self.unavailable_reason:
            raise ChatHistoryUnavailableError(self.unavailable_reason)

    def ensure_available(self) -> None:
        """
        Raise ChatHistoryUnavailableError (503) while history is gated, for routes that
        must refuse before side effects of their own (such as deleting files).
        """
        self._require_available()

    async def _create_indexes(self) -> None:
        """Create MongoDB indexes for efficient querying"""
        try:
            # Create compound index for session queries
            await self.database_service.create_index(
                self.collection_name,
                [("session_id", 1), ("timestamp", -1)]
            )
            
            # Create index for user queries
            await self.database_service.create_index(
                self.collection_name,
                [("user_id", 1), ("timestamp", -1)]
            )
            
            # Create index for cleanup queries
            await self.database_service.create_index(
                self.collection_name,
                "timestamp"
            )
            
            # Create index for API key queries
            await self.database_service.create_index(
                self.collection_name,
                "api_key"
            )

            # Create index for audit lookups of a session's writers by key fingerprint
            await self.database_service.create_index(
                self.collection_name,
                [("session_id", 1), ("api_key_hash", 1)]
            )

            # Create unique index for message deduplication
            await self.database_service.create_index(
                self.collection_name,
                [("session_id", 1), ("message_hash", 1)],
                unique=True,
                sparse=True  # Allow null values
            )
            
            # Create index for token-based queries (for rolling window)
            await self.database_service.create_index(
                self.collection_name,
                [("session_id", 1), ("timestamp", -1), ("token_count", 1)]
            )

            # find_user_session_summaries() matches on user_id and sorts
            # timestamp DESC, _id DESC (both the grouped-row window used for
            # message_count/first_activity/last_activity, and the per-session
            # latest-message ranking) — a compound index ending in _id lets
            # that exact sort be satisfied without a blocking in-memory sort.
            await self.database_service.create_index(
                self.collection_name,
                [("user_id", 1), ("timestamp", -1), ("_id", -1)]
            )

            # delete_messages_beyond_token_budget() matches on session_id and
            # walks messages in the same timestamp DESC, _id DESC order.
            await self.database_service.create_index(
                self.collection_name,
                [("session_id", 1), ("timestamp", -1), ("_id", -1)]
            )

            # Visibility filter: session_id plus the owner epoch/sequence stamps.
            await self.database_service.create_index(
                self.collection_name,
                [("session_id", 1), ("owner_epoch", 1), ("owner_seq", 1)]
            )

            # One owner record per session. Storage-enforced uniqueness is what makes
            # the first-owner claim in _claim_session() atomic across workers.
            await self.database_service.create_index(
                self.owners_collection_name,
                "session_id",
                unique=True
            )

            logger.debug("Created indexes for chat history collection")
                
        except Exception as e:
            logger.error(f"Error creating indexes: {e!s}")
            raise
    
    def _generate_message_hash(self, session_id: str, role: str, content: str, timestamp: datetime) -> str:
        """Generate a hash for message deduplication"""
        # Create a unique hash based on session, role, content, and timestamp
        hash_input = f"{session_id}:{role}:{content}:{timestamp.isoformat()}"
        return hashlib.sha256(hash_input.encode()).hexdigest()[:16]
    
    async def _calculate_actual_tokens(self, content: str) -> int:
        """
        Calculate actual token count for a message.
        
        This is the accurate tokenization that happens asynchronously.
        """
        try:
            tokenizer = self._get_tokenizer()
            # Count tokens in content, add overhead for role labels and formatting (~5 tokens)
            token_count = tokenizer.count_tokens(content) + 5
            return max(1, token_count)
        except Exception as e:  # noqa: BLE001 - tokenizer is a pluggable third-party component with no fixed exception surface
            logger.warning(f"Error calculating tokens, using estimate: {e!s}")
            return self._estimate_token_count(content)
    
    async def _tokenization_worker(self) -> None:
        """
        Background worker that processes tokenization queue.
        
        Calculates actual token counts for messages and updates the database.
        """
        while True:
            try:
                # Get message from queue (with timeout to allow cancellation)
                try:
                    item = await asyncio.wait_for(self._tokenization_queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                
                message_id, content = item
                
                # Calculate actual token count
                actual_token_count = await self._calculate_actual_tokens(content)
                
                # Update message in database
                try:
                    # Get the message to find its session_id for cache update
                    message = await self.database_service.find_one(
                        self.collection_name,
                        {"_id": message_id}
                    )
                    
                    if message:
                        old_token_count = message.get("token_count", 0)
                        session_id = message.get("session_id")
                        
                        # Update token count in database (wrap in $set for MongoDB/SQLite compatibility)
                        await self.database_service.update_one(
                            self.collection_name,
                            {"_id": message_id},
                            {"$set": {"token_count": actual_token_count}}
                        )
                        
                        # Update cache if session_id is available
                        if session_id:
                            # Adjust cache by the difference
                            current_cache = self._session_token_counts.get(session_id, 0)
                            adjustment = actual_token_count - old_token_count
                            self._session_token_counts[session_id] = current_cache + adjustment
                        
                        logger.debug(
                            "Updated token_count for message %s: %s",
                            message_id,
                            actual_token_count,
                        )
                    else:
                        logger.warning(f"Message {message_id} not found for token count update")
                        
                except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
                    logger.error(f"Error updating token_count for message {message_id}: {e!s}")
                
                # Mark task as done
                self._tokenization_queue.task_done()
                
            except asyncio.CancelledError:
                logger.info("Tokenization worker cancelled")
                break
            except Exception as e:  # noqa: BLE001 - background worker loop must keep running past an unexpected error
                logger.error(f"Error in tokenization worker: {e!s}")
                await asyncio.sleep(1)  # Brief pause before retrying
    
    async def _backfill_token_counts(self) -> None:
        """
        Background task to backfill token counts for existing messages.
        
        Processes messages in batches to avoid blocking.
        """
        try:
            # Wait a bit before starting backfill to let service fully initialize
            await asyncio.sleep(5)
            
            logger.debug("Starting token count backfill for existing messages")
            
            batch_size = 100
            processed = 0  # Count of messages actually updated

            while True:
                # Fetch only messages without token_count (targeted query)
                messages = await self.database_service.find_many(
                    self.collection_name,
                    {"token_count": None},
                    limit=batch_size
                )

                if not messages:
                    # No more messages to process
                    if processed > 0:
                        logger.debug(
                            "Token count backfill complete: processed %s messages",
                            processed,
                        )
                    break

                # Process batch
                for msg in messages:
                    message_id = msg.get("_id")
                    content = msg.get("content", "")

                    if message_id and content:
                        # Calculate actual token count
                        actual_token_count = await self._calculate_actual_tokens(content)

                        # Update message (wrap in $set for MongoDB/SQLite compatibility)
                        try:
                            await self.database_service.update_one(
                                self.collection_name,
                                {"_id": message_id},
                                {"$set": {"token_count": actual_token_count}}
                            )
                            processed += 1
                        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
                            logger.warning(f"Error updating token_count for message {message_id}: {e!s}")
                
                # Small delay between batches to avoid overwhelming the system
                await asyncio.sleep(0.1)

        except asyncio.CancelledError:
            logger.info("Token count backfill cancelled")
        except Exception as e:  # noqa: BLE001 - background worker loop must keep running past an unexpected error
            logger.error(f"Error in token count backfill: {e!s}")
    
    @retry_on_error(max_retries=2, initial_wait_ms=1000, max_wait_ms=10000, retry_on=_DB_RETRY_ON, jitter=True)
    async def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        user_id: Optional[str] = None,
        api_key: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None
    ) -> Optional[Any]:
        """
        Add a message to chat history with retry logic
        
        Args:
            session_id: Session identifier
            role: Message role (user/assistant/system)
            content: Message content
            user_id: Optional user identifier
            api_key: Optional API key
            metadata: Optional metadata to store
            idempotency_key: Optional key for deduplication
            
        Returns:
            Database ID of the inserted message, or None if disabled/failed
        """
        if not self.enabled:
            return None
            
        try:
            # session_id is client-supplied (X-Session-ID) and unvalidated, so a caller
            # may name a session it does not own. The owner record decides: the first
            # write claims the session, every later write must come from its owner
            # (keyed or keyless alike) and reserves a sequence number under it.
            record = await self._claim_session(session_id, api_key)
            owner_epoch, owner_seq = await self._reserve_seq(session_id, record, api_key)

            # Prepare message document
            timestamp = datetime.now(UTC)

            # Estimate token count immediately (fast, non-blocking)
            estimated_token_count = self._estimate_token_count(content)
            
            message_doc = {
                "session_id": session_id,
                "role": role,
                "content": content,
                "timestamp": timestamp,
                "token_count": estimated_token_count,  # Store estimate immediately
                # Visibility stamps (see _reserve_seq). A first version carries no
                # message_key: its logical message id is its own row id.
                "owner_epoch": owner_epoch,
                "owner_seq": owner_seq,
            }
            
            # Add optional fields
            if user_id:
                message_doc["user_id"] = user_id
                
            if api_key:
                # Masked form is for display/audit; the hash is the authorization
                # binding used to prove session ownership on delete. The raw key is
                # never persisted.
                message_doc["api_key"] = mask_api_key(api_key, show_last=True, num_chars=6)
                message_doc["api_key_hash"] = hash_api_key(api_key)

            if metadata and self.store_metadata:
                message_doc["metadata"] = metadata
            
            # Add deduplication hash
            if idempotency_key:
                message_doc["message_hash"] = idempotency_key
            else:
                message_doc["message_hash"] = self._generate_message_hash(
                    session_id, role, content, timestamp
                )
            
            # Insert into database with duplicate handling
            try:
                message_id = await self.database_service.insert_one(
                    self.collection_name,
                    message_doc
                )
                
                # Update session tracking
                self._active_sessions[session_id] = timestamp

                # Update token count cache (using estimate for now)
                self._session_token_counts[session_id] = \
                    self._session_token_counts.get(session_id, 0) + estimated_token_count
                
                # Enqueue actual tokenization (non-blocking)
                if self._tokenization_queue is not None and message_id:
                    try:
                        self._tokenization_queue.put_nowait((message_id, content))
                    except asyncio.QueueFull:
                        logger.warning(f"Tokenization queue full, skipping token calculation for message {message_id}")
                
                # Add useful progress logging
                current_tokens = self._session_token_counts.get(session_id, 0)
                logger.debug(
                    "Session %s: %s/%s tokens used (%s)",
                    session_id,
                    current_tokens,
                    self.max_token_budget,
                    role,
                )
                
                # Check if we need to clean up inactive sessions
                if len(self._active_sessions) > self.max_tracked_sessions:
                    await self._cleanup_inactive_sessions()
                
                return message_id

            except DatabaseDuplicateKeyError:
                logger.warning(f"Duplicate message detected for session {session_id}")
                return None
            
        except Exception as e:
            logger.error(f"Error adding message to history: {e!s}")
            raise
    
    def _ownership_denied(self, session_id: str, api_key: Optional[str]) -> SessionOwnershipError:
        caller = mask_api_key(api_key, show_last=True, num_chars=6) if api_key else "keyless caller"
        return SessionOwnershipError(f"{caller} is not authorized for session {session_id}")

    async def _get_owner_record(self, session_id: str) -> Optional[dict[str, Any]]:
        """
        Read a session's owner record. Raises on storage failure, so callers fail
        closed, and ChatHistoryUnavailableError before the session-owner cutover:
        every history operation passes through here.
        """
        self._require_available()
        return await self.database_service.find_one_strict(
            self.owners_collection_name, {"session_id": session_id}
        )

    async def _existing_owner_record(
        self, session_id: str, api_key: Optional[str]
    ) -> Optional[dict[str, Any]]:
        """
        Return session_id's owner record, or None for a new session (no record, no rows).

        A session that has history rows but no owner record is never claimable or
        readable (it predates the owner-record migration or was written by a
        pre-upgrade worker): it is refused for every caller. The caller is not judged
        here; see _session_access() and _reserve_seq().
        """
        record = await self._get_owner_record(session_id)
        if record:
            return record

        existing_rows = await self.database_service.count_strict(
            self.collection_name, {"session_id": session_id}
        )
        if not existing_rows:
            return None

        # A concurrent first write may have claimed the session and written its first
        # row between the lookup above and this count. Re-read before treating the
        # history as orphaned.
        record = await self._get_owner_record(session_id)
        if record:
            return record
        logger.error(
            "Session %s has %s history rows but no owner record; refusing access",
            session_id,
            existing_rows,
        )
        raise self._ownership_denied(session_id, api_key)

    async def _session_access(
        self, session_id: str, api_key: Optional[str]
    ) -> Optional[dict[str, Any]]:
        """
        Apply the access rules: return the owner record the caller may act under, or
        None for a new session. Raises SessionOwnershipError otherwise.

        Keyed and keyless callers are judged alike: a keyless caller may access only
        "keyless" sessions, and nobody may access a "denied" one.
        """
        record = await self._existing_owner_record(session_id, api_key)
        if record and record.get("owner") not in caller_owner_values(api_key):
            raise self._ownership_denied(session_id, api_key)
        return record

    @staticmethod
    def _visibility_filter(record: dict[str, Any]) -> dict[str, Any]:
        """
        Rows of record's session visible under that owner-record snapshot.

        A row is visible iff it was stamped in the current epoch at or below the
        record's seq, or falls within one of the inherited {epoch, max_seq} ranges.
        Visibility never depends on the caller's key, and rows without stamps
        (written by a pre-upgrade worker) match nothing.
        """
        ranges = [{"epoch": record["epoch"], "max_seq": record["seq"]}, *(record.get("inherited") or [])]
        return {
            "session_id": record["session_id"],
            "$or": [
                {"owner_epoch": int(r["epoch"]), "owner_seq": {"$lte": int(r["max_seq"])}}
                for r in ranges
            ],
        }

    async def _visible_rows_query(
        self, session_id: str, api_key: Optional[str], *, as_admin: bool = False
    ) -> Optional[dict[str, Any]]:
        """
        The query for the rows of session_id this caller may read, built from one
        owner-record snapshot read now. None means there is nothing to read.

        Authorizing earlier is not enough: a session can be claimed by someone else
        between that check and this fetch. Reading the record here and filtering by
        it means a reader whose snapshot shows no record queries nothing, and one
        whose snapshot shows another owner is refused.

        as_admin skips the access rules (not the visibility filter) for privileged
        administrative reads. Without an owner record there is no snapshot to filter
        by, so an admin read returns nothing rather than the session's raw rows.
        """
        if as_admin:
            record = await self._get_owner_record(session_id)
            return self._visibility_filter(record) if record else None
        record = await self._session_access(session_id, api_key)
        return self._visibility_filter(record) if record else None

    @staticmethod
    def _latest_versions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """
        Keep, per logical message, only its newest usable version, in input order.

        rows must be every visible row (or stub) of the session from one read. A
        row's logical message is its message_key, or its own id for a first version.
        Newest means highest (owner_epoch, owner_seq). A version row is usable only
        if, in the same rows:

        - its message's first version is present: once trimming, retention or a
          delete removed the message, a version can never bring it back, even one
          inserted by an edit racing that cleanup (or left behind by a worker that
          died mid-edit);
        - every other message of its edit (an edit+regenerate versions the prompt
          and the reply together) has its version of that edit present, unless that
          message itself is gone: a half-inserted edit shows neither half.

        A newer version rejected only because some other message of its edit looked
        present without its version is not final: on a read without snapshot
        isolation (MongoDB), that message may have been removed while the read ran.
        Such versions are kept on the chosen row under "_blocked_newer" (newest
        first, each with the message keys that blocked it), for _load_current() to
        settle against a later read.
        """
        def stamp(row: dict[str, Any]) -> tuple[int, int]:
            return (
                row["owner_epoch"] if row.get("owner_epoch") is not None else -1,
                row["owner_seq"] if row.get("owner_seq") is not None else -1,
            )

        first_versions = {str(row["_id"]) for row in rows if not row.get("message_key")}
        edits: dict[str, set[str]] = {}
        for row in rows:
            if row.get("edit_id") and row.get("message_key"):
                edits.setdefault(str(row["edit_id"]), set()).add(str(row["message_key"]))

        def blockers(row: dict[str, Any]) -> Optional[set[str]]:
            """None if row can never count; else the other messages of its edit whose
            version is missing while their first version is present (empty: usable)."""
            if not row.get("message_key"):
                return set()
            if str(row["message_key"]) not in first_versions:
                return None
            if not row.get("edit_id"):
                return set()
            present = edits.get(str(row["edit_id"]), set())
            return {
                str(key) for key in (row.get("edit_keys") or [])
                if str(key) not in present and str(key) in first_versions
            }

        candidates: dict[str, list[tuple[dict[str, Any], set[str]]]] = {}
        for row in rows:
            row_blockers = blockers(row)
            if row_blockers is not None:
                key = str(row.get("message_key") or row.get("_id"))
                candidates.setdefault(key, []).append((row, row_blockers))

        kept: dict[int, list[tuple[dict[str, Any], set[str]]]] = {}
        for versions in candidates.values():
            versions.sort(key=lambda version: stamp(version[0]), reverse=True)
            blocked_newer: list[tuple[dict[str, Any], set[str]]] = []
            for row, row_blockers in versions:
                if not row_blockers:
                    kept[id(row)] = blocked_newer
                    break
                blocked_newer.append((row, row_blockers))
        result = []
        for row in rows:
            if id(row) in kept:
                if kept[id(row)]:
                    row["_blocked_newer"] = kept[id(row)]
                result.append(row)
        return result

    async def _latest_visible_stubs(self, query: dict[str, Any]) -> list[dict[str, Any]]:
        """
        Stubs (id, message_key, stamps, timestamp) of the newest visible version of
        each logical message matching query, newest first.

        Versions are resolved over every visible row of the snapshot, in one
        unbounded query, before any read limit applies: older versions never consume
        a limit slot, and a superseded version cannot survive at a limit, date or
        token-budget cutoff whatever its timestamp. One query (rather than pages)
        keeps the scan a single consistent read even while cleanup deletes rows.
        """
        stubs = await self.database_service.find_many(
            self.collection_name,
            query,
            sort=[("timestamp", -1)],
            limit=None,
            projection=_VERSION_STUB_FIELDS,
        )
        return self._latest_versions(stubs)

    @staticmethod
    def _as_logical_message(row: dict[str, Any]) -> dict[str, Any]:
        """
        Present a stored version under its logical message id.

        Edits are stored as new rows (copy-on-write), but clients keep addressing a
        message by the id it was first stored under (regenerate, feedback, threads),
        as they did when edits updated rows in place. So a version row is returned
        with _id set to its message_key.
        """
        if row.get("message_key"):
            row["_id"] = row["message_key"]
        return row

    async def _load_current(self, stubs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """
        Full rows for stubs chosen by _latest_versions(), keyed by stub id, settled
        against one final read.

        That read loads, in one query, each chosen row, the newer versions that were
        rejected only because another message of their edit looked unfinished, every
        candidate's first version, and the first versions of the messages that
        blocked them. Per message, the newest candidate wins whose row and first
        version are still stored and whose blocking messages are gone; a message
        whose first version is gone is dropped (it was removed).

        Cleanup deletes a message's first version before any of its versions
        (see _delete_first_versions_first). So when a read without snapshot isolation
        (MongoDB) missed a version that was being deleted under it, that version's
        first version is already gone at this final read: if it was the message's
        newest version, the message reads as removed; if it was the other half of a
        completed edit, the edit counts after all. The read never returns superseded
        text in either case.
        """
        if not stubs:
            return {}
        ids: dict[str, Any] = {}
        for stub in stubs:
            for candidate, blocking in [*stub.get("_blocked_newer", []), (stub, set())]:
                ids.setdefault(str(candidate["_id"]), candidate["_id"])
                if candidate.get("message_key"):
                    ids.setdefault(str(candidate["message_key"]), candidate["message_key"])
                for key in blocking:
                    ids.setdefault(key, key)
        rows = await self.database_service.find_many(
            self.collection_name, {"_id": {"$in": list(ids.values())}}, limit=len(ids)
        )
        by_id = {str(row["_id"]): row for row in rows}

        loaded: dict[str, dict[str, Any]] = {}
        for stub in stubs:
            for candidate, blocking in [*stub.get("_blocked_newer", []), (stub, set())]:
                candidate_id = str(candidate["_id"])
                first_version = str(candidate.get("message_key") or candidate_id)
                if (
                    candidate_id in by_id
                    and first_version in by_id
                    and not any(key in by_id for key in blocking)
                ):
                    loaded[str(stub["_id"])] = by_id[candidate_id]
                    break
        return loaded

    async def _fetch_rows(self, stubs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Full rows for stubs, in the stubs' order, under their logical message ids."""
        loaded = await self._load_current(stubs)
        return [
            self._as_logical_message(loaded[str(stub["_id"])])
            for stub in stubs if str(stub["_id"]) in loaded
        ]

    async def _current_version(
        self, query: dict[str, Any], message_id: str, role: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        """
        The newest visible version of the logical message message_id names, or None.

        message_id may be the message's logical id or the id of any of its versions;
        the row it names must itself be visible under query (a visibility filter).
        A superseded version therefore always resolves to the current content.
        Returns the stored row, with its own _id (not the logical one).

        The reference and the message's versions are resolved from one read of the
        session's visible stubs, so cleanup running concurrently cannot make this
        return a superseded version: the newest version is then loaded by its own
        id, and if cleanup removed it meanwhile the message no longer exists (None).
        """
        stubs = await self.database_service.find_many(
            self.collection_name, query, limit=None, projection=[*_VERSION_STUB_FIELDS, "role"]
        )
        ref = next((stub for stub in stubs if str(stub["_id"]) == str(message_id)), None)
        if ref is None or (role and ref.get("role") != role):
            return None
        key = str(ref.get("message_key") or ref["_id"])
        newest = [
            stub for stub in self._latest_versions(stubs)
            if str(stub.get("message_key") or stub["_id"]) == key
        ]
        if not newest:
            return None
        return (await self._load_current(newest)).get(str(newest[0]["_id"]))

    async def get_visible_message(
        self, session_id: str, message_id: str, api_key: Optional[str]
    ) -> Optional[dict[str, Any]]:
        """
        Return the current version of one stored message of session_id, under its
        logical id, if this caller may see it; else None.

        Raises SessionOwnershipError when the caller may not access the session at all.
        """
        query = await self._visible_rows_query(session_id, api_key)
        if query is None:
            return None
        row = await self._current_version(query, message_id)
        return self._as_logical_message(row) if row else None

    async def thread_parent_visible(self, thread_info: dict[str, Any], api_key: Optional[str]) -> bool:
        """
        Whether a thread's parent message is still visible to this caller.

        A thread belongs to the message it was created from: once that message is
        deleted (an epoch bump) or hidden by an ownership change, the thread, its
        dataset and its own session are dead, even before the delete's cleanup has
        physically removed them. Raises on storage failure.
        """
        parent_session_id = thread_info.get("parent_session_id")
        parent_message_id = thread_info.get("parent_message_id")
        if not parent_session_id or not parent_message_id:
            return False
        try:
            return bool(await self.get_visible_message(parent_session_id, str(parent_message_id), api_key))
        except SessionOwnershipError:
            return False

    async def feedback_message_visible(
        self, session_id: str, message_id: str, api_key: Optional[str]
    ) -> bool:
        """
        Whether message_id is visible to this caller in session_id or in one of its
        threads (clients send feedback on a thread reply under the parent session id,
        while the reply is stored under the thread's own session).

        Raises SessionOwnershipError when the caller may not access session_id.
        """
        if await self.get_visible_message(session_id, message_id, api_key):
            return True
        threads = await self.database_service.find_many(
            "conversation_threads", {"parent_session_id": session_id}, limit=None
        )
        for thread in threads:
            thread_session_id = thread.get("thread_session_id")
            if not thread_session_id:
                continue
            try:
                if await self.get_visible_message(thread_session_id, message_id, api_key):
                    return True
            except SessionOwnershipError:
                continue
        return False

    async def _claim_session(self, session_id: str, api_key: Optional[str]) -> dict[str, Any]:
        """
        Return session_id's owner record, claiming the session for the caller if it has none.

        The claim is an insert against the unique index on session_id, so when two
        first writes race (in one process or across workers) storage lets exactly one
        through; the loser reads the winner's record and is judged against it by
        _reserve_seq(). A claim stands even if the message write after it fails: the
        session is then owned and empty, and only its owner can write the first turn.
        History without an owner record is never claimable (see _existing_owner_record).
        """
        record = await self._existing_owner_record(session_id, api_key)
        if record:
            return record

        try:
            await self.database_service.insert_one(
                self.owners_collection_name,
                {
                    "session_id": session_id,
                    "owner": claim_owner_value(api_key),
                    "epoch": 1,
                    "seq": 0,
                    "inherited": [],
                    "source": "claim",
                    "changed_at": datetime.now(UTC),
                },
            )
        except DatabaseDuplicateKeyError:
            # Another writer claimed the session first; its record decides below.
            pass

        # Read back whichever record won. insert_one() can also return None on a
        # non-duplicate failure, in which case no record exists and the write fails.
        record = await self._get_owner_record(session_id)
        if not record:
            raise DatabaseOperationError(f"Could not claim session {session_id}")
        return record

    async def _reserve_seq(
        self, session_id: str, record: dict[str, Any], api_key: Optional[str], count: int = 1
    ) -> tuple[int, int]:
        """
        Reserve the next sequence number (or the next count of them, as one
        commit point for several rows) for a write by the session's owner. Returns
        the epoch and the last sequence number reserved.

        One atomic conditional increment on the owner record, conditioned on the
        owner the caller was authorized as and the epoch it observed. It returns the
        record as it is after the increment, so the seq stamped on the row is the one
        reserved at this instant — the reservation is the write's commit point. Once
        an admin command changes the owner, or a delete bumps the epoch (even with
        the same owner), this matches nothing and the write is refused; a write that
        reserved before the change keeps its old epoch.
        """
        owner = record.get("owner")
        if owner not in caller_owner_values(api_key):
            raise self._ownership_denied(session_id, api_key)

        reserved = await self.database_service.find_one_and_update(
            self.owners_collection_name,
            {"session_id": session_id, "owner": owner, "epoch": record.get("epoch")},
            {"$inc": {"seq": count}},
        )
        if not reserved:
            raise self._ownership_denied(session_id, api_key)
        return int(reserved["epoch"]), int(reserved["seq"])

    async def _store_edit(
        self,
        session_id: str,
        record: dict[str, Any],
        edits: list[tuple[dict[str, Any], str]],
        api_key: Optional[str],
    ) -> bool:
        """
        Store each (current, content) pair as a new version of current's logical
        message (copy-on-write), as one commit.

        Edits never touch a stored row: each new text is inserted as a new row with
        the same message_key, and reads pick the newest visible version. One
        reservation covers every version of the edit (an edit+regenerate's prompt
        and reply), so they commit together: an ownership change refuses all of them
        or none, and of two concurrent edits one wins both halves. An edit from a
        caller that is no longer the owner cannot reserve and stores nothing; one
        reserved before an ownership change stays in the old epoch, below anything
        the new owner writes.

        A version keeps its message's original timestamp, so the message keeps its
        place and all its versions share one timestamp: trimming and retention, which
        cut by timestamp, remove them together. Reads never show an edit before all
        its versions are stored, nor a version whose message was removed (see
        _latest_versions). If cleanup removed an edited message after it was read,
        the edit reports it as gone (False) and removes its versions again, so the
        caller can store the turn anew; that removal only tidies up, since such
        versions are never visible.

        Args:
            session_id: Session the messages belong to
            record: Owner record the caller was authorized under (see _session_access)
            edits: (current version as found under that record, new text) pairs
            api_key: The caller's API key, None for a keyless caller

        Returns:
            True if every version was stored; False if an edited message was removed
            meanwhile (nothing is stored then)
        """
        owner_epoch, last_seq = await self._reserve_seq(session_id, record, api_key, count=len(edits))
        # Reads show an edit only once all its versions are present (see
        # _latest_versions), so no reader ever sees half of it.
        edit_id = f"{owner_epoch}:{last_seq}"
        edit_keys = [str(current.get("message_key") or current["_id"]) for current, _ in edits]
        inserted: list[Any] = []
        try:
            for offset, (current, content) in enumerate(edits):
                owner_seq = last_seq - len(edits) + 1 + offset
                message_key = str(current.get("message_key") or current["_id"])
                version_doc = {
                    "session_id": session_id,
                    "role": current["role"],
                    "content": content,
                    "timestamp": current["timestamp"],
                    "token_count": self._estimate_token_count(content),
                    "owner_epoch": owner_epoch,
                    "owner_seq": owner_seq,
                    "message_key": message_key,
                    "edit_id": edit_id,
                    "edit_keys": edit_keys,
                    # Unique per reservation, so versions never collide on the
                    # (session_id, message_hash) dedup index, even with identical content.
                    "message_hash": f"version:{message_key}:{owner_epoch}:{owner_seq}",
                }
                if current.get("user_id"):
                    version_doc["user_id"] = current["user_id"]
                if current.get("metadata") and self.store_metadata:
                    version_doc["metadata"] = current["metadata"]
                if api_key:
                    version_doc["api_key"] = mask_api_key(api_key, show_last=True, num_chars=6)
                    version_doc["api_key_hash"] = hash_api_key(api_key)
                version_id = await self.database_service.insert_one(self.collection_name, version_doc)
                if not version_id:
                    raise DatabaseOperationError(f"Could not store a version in session {session_id}")
                inserted.append(version_id)

            still_stored = await self.database_service.count_strict(
                self.collection_name, {"_id": {"$in": [current["_id"] for current, _ in edits]}}
            )
            if still_stored != len(edits):
                raise LookupError("edited message removed by cleanup")
        except BaseException as exc:
            for version_id in inserted:
                await self.database_service.delete_many(self.collection_name, {"_id": version_id})
            if isinstance(exc, LookupError):
                logger.debug("Edit in session %s dropped: the message was removed meanwhile", session_id)
                return False
            raise

        self._active_sessions[session_id] = datetime.now(UTC)
        for version_id, (_, content) in zip(inserted, edits, strict=True):
            estimated_token_count = self._estimate_token_count(content)
            self._session_token_counts[session_id] = \
                self._session_token_counts.get(session_id, 0) + estimated_token_count
            if self._tokenization_queue is not None:
                try:
                    self._tokenization_queue.put_nowait((version_id, content))
                except asyncio.QueueFull:
                    logger.warning(f"Tokenization queue full, skipping token calculation for message {version_id}")
        return True

    async def _preceding_user_message(
        self, query: dict[str, Any], assistant: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """
        The current version of the visible user message immediately preceding an
        assistant message, so an edit+regenerate can version that user turn too
        without the client tracking its id.
        """
        rows = await self.database_service.find_many(
            self.collection_name,
            {**query, "role": "user", "timestamp": {"$lte": assistant["timestamp"]}},
            sort=[("timestamp", -1)],
            limit=1,
        )
        if not rows:
            return None
        return await self._current_version(query, str(rows[0]["_id"]), "user")

    async def add_conversation_turn(
        self,
        session_id: str,
        user_message: str,
        assistant_response: str,
        user_id: Optional[str] = None,
        api_key: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        regenerate_of_message_id: Optional[str] = None,
        adapter_name: Optional[str] = None,
        runtime_param_overrides: Optional[dict[str, Any]] = None,
        runtime_provider: Optional[str] = None,
        user_metadata: Optional[dict[str, Any]] = None
    ) -> tuple[Optional[Any], Optional[Any]]:
        """
        Add a complete conversation turn (user message + assistant response).

        If regenerate_of_message_id is provided (regenerate, or edit+regenerate),
        store a new version of that assistant message — and of its paired user
        message, so an edited prompt replaces the original turn rather than appearing
        as a second, duplicate turn (see _store_edit). Both keep their message ids.
        Falls back to a normal insert if the referenced assistant message is not
        visible in this session (e.g. stale/cleared history).

        Args:
            session_id: Session identifier
            user_message: User's message
            assistant_response: Assistant's response
            user_id: Optional user identifier
            api_key: Optional API key
            metadata: Optional metadata to store
            regenerate_of_message_id: Optional id of an existing assistant message to
                store a new version of, instead of storing a new turn
            adapter_name: Optional adapter name, used to resolve a per-adapter token
                budget (context_window/max_tokens override) for cleanup
            runtime_param_overrides: Optional per-request overrides from a runtime-
                selected allowed_models entry, layered on top of the adapter's own
            runtime_provider: Optional provider from the same runtime-selected
                allowed_models entry (see _get_token_budget_for_adapter)
            user_metadata: Optional metadata stored on the user message only, such
                as its detected language, which does not describe the assistant reply

        Returns:
            Tuple of (user_message_id, assistant_message_id)
        """
        if not self.enabled:
            return None, None

        if regenerate_of_message_id:
            # Authorize against the owner record first: a caller that may not access
            # the session is refused (SessionOwnershipError), not silently given a new
            # turn. The edit reserves under this same record, so an ownership change
            # or delete landing in between refuses it.
            record = await self._session_access(session_id, api_key)
            if record:
                query = self._visibility_filter(record)
                assistant = await self._current_version(query, regenerate_of_message_id, "assistant")
                user = await self._preceding_user_message(query, assistant) if assistant else None
                edits = [(user, user_message)] if user else []
                if assistant and await self._store_edit(
                    session_id, record, [*edits, (assistant, assistant_response)], api_key
                ):
                    await self._cleanup_excess_messages(
                        session_id, adapter_name, runtime_param_overrides, runtime_provider
                    )
                    return (
                        str(user.get("message_key") or user["_id"]) if user else None,
                        str(assistant.get("message_key") or assistant["_id"]),
                    )
            # Assistant message not visible in this session (or removed by cleanup
            # while being edited) — fall through to a normal insert below (also guards
            # against a cross-session/forged message id).

        # Add user message (no idempotency key — dedup via content-based message_hash)
        user_msg_id = await self.add_message(
            session_id=session_id,
            role="user",
            content=user_message,
            user_id=user_id,
            api_key=api_key,
            metadata={**(metadata or {}), **user_metadata} if user_metadata else metadata
        )

        # Only add assistant response if user message was added successfully
        assistant_msg_id = None
        if user_msg_id:
            assistant_msg_id = await self.add_message(
                session_id=session_id,
                role="assistant",
                content=assistant_response,
                user_id=user_id,
                api_key=api_key,
                metadata=metadata
            )

        # Trigger cleanup if session exceeds token budget threshold
        await self._cleanup_excess_messages(session_id, adapter_name, runtime_param_overrides, runtime_provider)

        return user_msg_id, assistant_msg_id

    async def _get_session_lock(self, session_id: str) -> asyncio.Lock:
        """
        Get or create a lock for a specific session.

        This ensures thread-safe cleanup operations per session.
        Automatically prunes old locks when the dict grows too large.

        Args:
            session_id: Session identifier

        Returns:
            asyncio.Lock for the session
        """
        async with self._locks_lock:
            if session_id not in self._session_locks:
                # Prune unlocked entries when dict exceeds 2x max_tracked_sessions
                if len(self._session_locks) > self.max_tracked_sessions * 2:
                    unlocked = [
                        sid for sid, lock in self._session_locks.items()
                        if not lock.locked()
                    ]
                    for sid in unlocked:
                        del self._session_locks[sid]
                self._session_locks[session_id] = asyncio.Lock()
            return self._session_locks[session_id]

    async def _cleanup_excess_messages(
        self,
        session_id: str,
        adapter_name: Optional[str] = None,
        runtime_param_overrides: Optional[dict[str, Any]] = None,
        runtime_provider: Optional[str] = None,
    ) -> int:
        """
        Delete messages that fall outside the rolling window token budget.

        This method is called after adding new messages to keep the session
        within reasonable bounds. Messages are deleted from oldest to newest
        until the session fits within the token budget.

        Thread-safe: Uses per-session locking to prevent concurrent cleanup.

        Args:
            session_id: Session identifier
            adapter_name: Optional adapter name, used to resolve a per-adapter
                token budget (context_window/max_tokens override)
            runtime_param_overrides: Optional per-request overrides from a runtime-
                selected allowed_models entry, layered on top of the adapter's own
            runtime_provider: Optional provider from the same runtime-selected
                allowed_models entry (see _get_token_budget_for_adapter)

        Returns:
            Number of messages deleted
        """
        if not self.enabled:
            return 0

        token_budget = self._get_token_budget_for_adapter(
            adapter_name, runtime_param_overrides, runtime_provider
        )

        # Quick check before acquiring lock (avoid lock contention for normal case)
        current_tokens = self._session_token_counts.get(session_id, 0)
        cleanup_threshold = int(token_budget * 1.2)

        if current_tokens <= cleanup_threshold:
            return 0

        # Acquire per-session lock to prevent concurrent cleanup
        session_lock = await self._get_session_lock(session_id)

        async with session_lock:
            try:
                # Re-check after acquiring lock (another coroutine may have cleaned up)
                current_tokens = self._session_token_counts.get(session_id, 0)

                if current_tokens <= cleanup_threshold:
                    return 0

                logger.debug(
                    "Session %s exceeds cleanup threshold (%s/%s tokens), starting cleanup",
                    session_id,
                    current_tokens,
                    cleanup_threshold,
                )

                # Determines the delete boundary and performs the delete
                # server-side: walks messages newest-to-oldest, ordered
                # timestamp DESC, _id DESC, accumulating token_count (or the
                # legacy content-length estimate) until token_budget is
                # exceeded, then deletes that message and everything older.
                # Never materializes the full session's messages/ids.
                result = await self.database_service.delete_messages_beyond_token_budget(
                    self.collection_name,
                    {"session_id": session_id},
                    token_field="token_count",
                    content_field="content",
                    budget=token_budget,
                    chars_per_token_estimate=CHARS_PER_TOKEN_ESTIMATE,
                    first_version_field="message_key",
                )
                actual_deleted = result.get("deleted_count", 0)
                tokens_removed = result.get("tokens_removed", 0)

                # Update cache atomically within the lock
                if actual_deleted > 0:
                    self._session_token_counts[session_id] = max(
                        0,
                        self._session_token_counts.get(session_id, 0) - tokens_removed
                    )

                    logger.debug(
                        "Cleaned up %s old messages from session %s (freed %s tokens, now %s/%s)",
                        actual_deleted,
                        session_id,
                        tokens_removed,
                        self._session_token_counts.get(session_id, 0),
                        token_budget,
                    )

                return actual_deleted

            except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
                logger.error(f"Error cleaning up excess messages for session {session_id}: {e!s}")
                return 0

    @retry_on_error(max_retries=2, initial_wait_ms=1000, max_wait_ms=10000, retry_on=_DB_RETRY_ON, jitter=True)
    async def get_conversation_history(
        self,
        session_id: str,
        limit: Optional[int] = None,
        include_metadata: bool = False,
        before_timestamp: Optional[datetime] = None,
        api_key: Optional[str] = None,
        as_admin: bool = False,
    ) -> list[dict[str, Any]]:
        """
        Get conversation history for a session with retry logic
        
        Args:
            session_id: Session identifier
            limit: Maximum number of messages to return
            include_metadata: Whether to include metadata
            before_timestamp: Only get messages before this timestamp
            api_key: The caller's API key; None means a keyless caller
            as_admin: Privileged administrative read that skips the access rules
                (the visibility filter still applies)
            
        Returns:
            List of messages in chronological order

        Raises:
            SessionOwnershipError: The caller may not read this session
        """
        if not self.enabled:
            return []
            
        try:
            # Build query
            query = await self._visible_rows_query(session_id, api_key, as_admin=as_admin)
            if query is None:
                return []
            
            # Determine limit
            effective_limit = limit or self.default_limit
            
            # Remove noisy fetch logging - only debug level
            logger.debug(
                "Fetching chat history for session %s with limit %s",
                session_id,
                effective_limit,
            )
            
            # Newest version of each logical message, newest first. The timestamp
            # cutoff and the limit apply to logical messages, after versions are
            # resolved.
            stubs = await self._latest_visible_stubs(query)
            if before_timestamp:
                cutoff = _as_utc(before_timestamp)
                stubs = [stub for stub in stubs if _as_utc(stub.get("timestamp")) < cutoff]
            messages = await self._fetch_rows(stubs[:effective_limit])

            # Reverse to get chronological order
            messages.reverse()
            
            # Remove noisy retrieval logging - only debug level
            logger.debug(
                "Retrieved %s messages for session %s",
                len(messages),
                session_id,
            )
            
            # Process messages
            processed_messages = []
            for msg in messages:
                message_id = msg.get("_id") or msg.get("id")
                if message_id is not None:
                    message_id = str(message_id)

                processed_msg = {
                    "message_id": message_id,
                    "role": msg.get("role"),
                    "content": msg.get("content"),
                    "timestamp": msg.get("timestamp")
                }
                
                if include_metadata and "metadata" in msg:
                    processed_msg["metadata"] = msg["metadata"]
                    
                processed_messages.append(processed_msg)
            
            return processed_messages

        except SessionOwnershipError:
            # An expected authorization outcome, not a storage error.
            raise
        except Exception as e:
            logger.error(f"Error getting conversation history: {e!s}")
            raise
    
    async def get_user_sessions(
        self,
        user_id: str,
        limit: int = 10,
        offset: int = 0,
        include_summary: bool = True
    ) -> list[dict[str, Any]]:
        """
        Get list of sessions for a user

        Args:
            user_id: User identifier
            limit: Maximum number of sessions to return
            offset: Number of sessions to skip
            include_summary: Include first/last message preview

        Returns:
            List of session summaries
        """
        if not self.enabled:
            return []

        try:
            # Session summaries (count, first/last activity, and — when
            # include_summary — the latest message preview) are computed and
            # paginated entirely in the database, so this never fetches every
            # message or every session for the user.
            summaries = await self.database_service.find_user_session_summaries(
                self.collection_name,
                user_id,
                offset=offset,
                limit=limit,
                include_summary=include_summary,
            )

            paginated_results = []
            for summary in summaries:
                last_activity = summary.get("last_activity")
                first_activity = summary.get("first_activity")
                session_data = {
                    "session_id": summary.get("session_id"),
                    "last_activity": last_activity,
                    "first_activity": first_activity,
                    "message_count": summary.get("message_count", 0),
                    "duration_seconds": (
                        last_activity - first_activity
                    ).total_seconds() if last_activity and first_activity else 0
                }

                if include_summary:
                    content = summary.get("last_message_content") or ""
                    preview = content[:100]
                    if len(content) > 100:
                        preview += "..."
                    session_data["last_message_preview"] = preview
                    session_data["last_message_role"] = summary.get("last_message_role")

                paginated_results.append(session_data)

            return paginated_results

        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
            logger.error(f"Error getting user sessions: {e!s}")
            return []
    
    @staticmethod
    def _memory_scope(owner: str, epoch: int) -> str:
        """Generation-memory scope for one owner and epoch (see generation_memory_scope)."""
        return f"{hashlib.sha256(owner.encode()).hexdigest()[:16]}:{int(epoch)}"

    async def generation_memory_scope(self, session_id: str, api_key: Optional[str]) -> Optional[str]:
        """
        The scope this caller's generation memory for session_id is stored under, or
        None if the caller may not access the session.

        Generation memory (follow-up prompts of image/video/document generation, see
        inference/pipeline/steps/_utils.py) is keyed by the session's owner and epoch,
        like the rows it summarizes: a delete (epoch bump) or an ownership change
        makes it unreachable at once, and memory written afterwards lives under a new
        key that the delete's cleanup never touches. A session nobody has claimed yet
        is scoped to the caller at epoch 1, the epoch its first write will claim.
        Raises on storage failure.
        """
        try:
            record = await self._session_access(session_id, api_key)
        except SessionOwnershipError:
            return None
        if record:
            return self._memory_scope(record["owner"], record["epoch"])
        return self._memory_scope(claim_owner_value(api_key), 1)

    async def _delete_generation_memory(
        self, session_id: str, scopes: tuple[Optional[str], ...] = (None,)
    ) -> int:
        """Delete generation-memory rows (see inference/pipeline/steps/_utils.py) for
        every configured generation adapter under the given session id, in each of
        scopes (None: the unscoped key, used without a chat history service). Returns
        the number of rows actually deleted."""
        if not self.thread_dataset_service or not session_id:
            return 0

        generation_adapter_names = {
            adapter.get('name')
            for adapter in self.config.get('adapters', [])
            if isinstance(adapter, dict)
            and adapter.get('type') in GENERATION_ADAPTER_TYPES
            and adapter.get('name')
        }

        async def _delete_for_adapter(adapter_name: str, scope: Optional[str]) -> bool:
            try:
                dataset_key = self.thread_dataset_service._generate_dataset_key(
                    generation_memory_key(adapter_name, session_id, scope)
                )
                return await self.thread_dataset_service.delete_dataset(dataset_key)
            except Exception as e:  # noqa: BLE001 - best-effort cleanup of one item must not abort cleanup of the rest
                logger.debug(
                    "Failed to delete generation memory for adapter '%s' session %s: %s",
                    adapter_name, session_id, e,
                )
                return False

        results = await asyncio.gather(*(
            _delete_for_adapter(name, scope) for name in generation_adapter_names for scope in scopes
        ))
        return sum(1 for r in results if r)

    async def _cascade_delete_session(
        self,
        session_id: str,
        deleted_message_ids: set[str],
        memory_scopes: tuple[Optional[str], ...],
        api_key: Optional[str] = None,
        delete_files: bool = False,
        current_user_id: str | None = None,
        current_user_email: str | None = None,
    ) -> dict[str, int]:
        """
        Delete threads, datasets, thread messages, and optionally files for a session.

        Only data covered by the delete is removed. A thread belongs to the message it
        was created from, and is usable only while that message is visible (see
        thread_parent_visible), so the threads removed are those whose parent message
        is in deleted_message_ids; a thread created on a message written after the
        delete's epoch bump is left alone. Generation memory is removed only in
        memory_scopes (see generation_memory_scope); memory written under the new
        epoch has another key.

        Args:
            session_id: Session identifier
            deleted_message_ids: Ids (logical and stored) of the messages the delete
                made invisible
            memory_scopes: Generation-memory scopes the delete made unreachable
            api_key: API key (required if delete_files=True)
            delete_files: Whether to also delete uploaded files from vector stores
            current_user_id: Authenticated caller, so a user-restricted key resolves its adapter
            current_user_email: Authenticated caller's email, same purpose

        Returns:
            Dict with counts: threads_deleted, datasets_deleted, thread_messages_deleted, files_deleted
        """
        result = {
            "threads_deleted": 0,
            "datasets_deleted": 0,
            "thread_messages_deleted": 0,
            "files_deleted": 0,
        }

        # Generation-memory rows (image/video/document generation follow-up prompts,
        # see inference/pipeline/steps/_utils.py) are keyed by adapter+session directly
        # in ThreadDatasetService rather than through a conversation_threads row, so
        # they must be cleaned up unconditionally here — the conversation_threads
        # lookup below returns early when empty, which is the common case for a
        # session that only ever used generation adapters. A generation skill invoked
        # INSIDE an active thread stores its memory under the thread's own
        # thread_session_id (ContextRetrievalStep reassigns context.session_id to it
        # for thread follow-ups), not the parent session_id, so this same cleanup must
        # also run per-thread below once thread_session_id values are known.
        result["datasets_deleted"] += await self._delete_generation_memory(session_id, memory_scopes)

        try:
            threads = [
                thread for thread in await self.database_service.find_many(
                    "conversation_threads", {"parent_session_id": session_id}, limit=None
                )
                if str(thread.get("parent_message_id")) in deleted_message_ids
            ]

            if not threads:
                return result

            # Extract and delete uploaded files BEFORE deleting datasets
            if delete_files and api_key:
                file_ids_to_delete = set()
                for thread in threads:
                    dataset_key = thread.get('dataset_key')
                    if dataset_key:
                        try:
                            dataset = await self.thread_dataset_service.get_dataset(dataset_key)
                            if dataset:
                                _, raw_results = dataset
                                for r in (raw_results or []):
                                    if isinstance(r, dict):
                                        fid = (r.get('metadata') or {}).get('file_id')
                                        if fid:
                                            file_ids_to_delete.add(fid)
                                        fm = r.get('file_metadata')
                                        if isinstance(fm, dict):
                                            fid = fm.get('file_id')
                                            if fid:
                                                file_ids_to_delete.add(fid)
                        except Exception as e:  # noqa: BLE001 - best-effort cleanup of one item must not abort cleanup of the rest
                            logger.warning("Failed to extract file_ids from dataset %s: %s", dataset_key, e)

                if file_ids_to_delete:
                    file_processing_service = None
                    if hasattr(self, 'database_service') and hasattr(self.database_service, 'app_state'):
                        file_processing_service = getattr(self.database_service.app_state, 'file_processing_service', None)

                    if file_processing_service:
                        async def _delete_file(file_id: str) -> bool:
                            try:
                                return await file_processing_service.delete_file(
                                    file_id, api_key,
                                    current_user_id=current_user_id, current_user_email=current_user_email
                                )
                            except Exception as e:  # noqa: BLE001 - best-effort cleanup of one item must not abort cleanup of the rest
                                logger.warning("Error deleting file %s: %s", file_id, e)
                                return False

                        deleted_flags = await asyncio.gather(
                            *(_delete_file(fid) for fid in file_ids_to_delete)
                        )
                        result["files_deleted"] += sum(1 for d in deleted_flags if d)
                    else:
                        logger.warning(
                            "FileProcessingService not available - files will not be deleted. "
                            "This may leave orphaned chunks in vector stores."
                        )

            # Delete datasets and thread session messages
            for thread in threads:
                dataset_key = thread.get('dataset_key')
                if dataset_key:
                    try:
                        if await self.thread_dataset_service.delete_dataset(dataset_key):
                            result["datasets_deleted"] += 1
                    except Exception:  # noqa: BLE001 - best-effort cleanup of one item must not abort cleanup of the rest
                        pass

                thread_session_id = thread.get('thread_session_id')
                if thread_session_id:
                    try:
                        deleted = await self.database_service.delete_many(
                            self.collection_name,
                            {"session_id": thread_session_id}
                        )
                        result["thread_messages_deleted"] += deleted
                    except Exception as e:  # noqa: BLE001 - best-effort cleanup of one item must not abort cleanup of the rest
                        logger.warning("Failed to delete thread session %s: %s", thread_session_id, e)

                    # A generation skill (PDF, Image, ...) invoked while this thread was
                    # active stores its memory under thread_session_id, not the parent
                    # session_id handled above.
                    thread_record = await self._get_owner_record(thread_session_id)
                    thread_scopes = (None,) if not thread_record else (
                        None, self._memory_scope(thread_record["owner"], thread_record["epoch"])
                    )
                    result["datasets_deleted"] += await self._delete_generation_memory(
                        thread_session_id, thread_scopes
                    )

            # Delete thread records
            for thread in threads:
                result["threads_deleted"] += await self.database_service.delete_many(
                    "conversation_threads", {"_id": thread["_id"]}
                )

            if result["threads_deleted"] > 0:
                logger.debug(
                    "Deleted %s threads, %s datasets, %s files, %s thread messages for session %s",
                    result["threads_deleted"],
                    result["datasets_deleted"],
                    result["files_deleted"],
                    result["thread_messages_deleted"],
                    session_id,
                )

        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
            logger.warning(f"Error deleting threads for session {session_id}: {e!s}")

        return result

    def _untrack_session(self, session_id: str) -> None:
        """Drop a session from all in-memory tracking caches."""
        self._active_sessions.pop(session_id, None)
        self._session_token_counts.pop(session_id, None)
        self._session_locks.pop(session_id, None)

    async def clear_session_history(self, session_id: str) -> bool:
        """
        Clear all history for a session

        Args:
            session_id: Session identifier

        Returns:
            True if successful, False otherwise
        """
        if not self.enabled:
            return False

        try:
            # Not caller-initiated, so not conditioned on an owner: start a new epoch
            # for whoever owns the session (retried if a write moves the record), then
            # remove what that made invisible.
            for _ in range(3):
                record = await self._get_owner_record(session_id)
                if not record:
                    # No owner: only rows nobody can see (orphans) and unscoped
                    # generation memory can exist.
                    deleted_message_ids = await self._message_ids_through_epoch(session_id, None)
                    deleted_count = await self.database_service.delete_many(
                        self.collection_name, {"session_id": session_id}
                    )
                    await self._cascade_delete_session(session_id, deleted_message_ids, (None,))
                    break
                if await self._start_new_epoch(session_id, record):
                    deleted_count, _ = await self._delete_bumped_session(session_id, record)
                    break
            else:
                logger.error("Could not clear session %s: its owner record kept changing", session_id)
                return False

            self._untrack_session(session_id)

            logger.debug(
                "Cleared history for session %s: %s messages",
                session_id,
                deleted_count,
            )

            return deleted_count > 0

        except ChatHistoryUnavailableError:
            raise
        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
            logger.error(f"Error clearing session history: {e!s}")
            return False

    async def authorize_session(self, session_id: Optional[str], api_key: Optional[str]) -> bool:
        """
        Public ownership check for read and authorization paths: the fast up-front
        403 before work starts. Reads enforce ownership again at fetch time.

        Decided by the session's owner record, for keyed and keyless callers alike
        (api_key None means a keyless caller): a keyless caller is refused on a keyed
        session whatever api_keys.enabled / allow_default say. Returns True with no
        session, or for a new session nobody has claimed yet. Callers must treat False
        as a hard authorization failure, not as "no history": returning empty context
        instead would hide the failure and still let a caller operate against another
        tenant's session id. Fails closed on a storage error.
        """
        if not session_id:
            return True
        try:
            await self._session_access(session_id, api_key)
            return True
        except SessionOwnershipError:
            return False
        except ChatHistoryUnavailableError:
            raise
        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend); fail closed
            logger.error("Ownership check failed for session %s: %s", session_id, str(e))
            return False

    async def _start_new_epoch(self, session_id: str, record: dict[str, Any]) -> bool:
        """
        Start a new epoch under the same owner, making every stored row of the session
        invisible at once (a delete's commit point).

        One atomic conditional update, conditioned on the owner and epoch in record:
        it matches nothing, and nothing is deleted, if an ownership change or another
        delete landed since record was read. Writes that reserved under the old epoch
        stay invisible whenever their rows arrive; the owner keeps using the session
        id in the new epoch.
        """
        bumped = await self.database_service.find_one_and_update(
            self.owners_collection_name,
            {"session_id": session_id, "owner": record.get("owner"), "epoch": record.get("epoch")},
            {"$inc": {"epoch": 1}, "$set": {"seq": 0, "inherited": [], "changed_at": datetime.now(UTC)}},
        )
        return bool(bumped)

    # ------------------------------------------------------------------
    # Admin ownership changes (orbit sessions release-ownership / resolve-denied)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_keyed_owner(owner: Optional[str]) -> bool:
        return bool(owner) and (owner.startswith("key:") or owner.startswith("legacy:"))

    async def keyed_session_ids(self) -> list[str]:
        """Every session owned by an API key (key:<hash> or backfilled legacy:<masked>)."""
        self._require_available()
        records = await self.database_service.find_many(
            self.owners_collection_name, {}, projection=["session_id", "owner"], limit=None
        )
        return sorted(r["session_id"] for r in records if self._is_keyed_owner(r.get("owner")))

    def _check_ownership_change(
        self, session: str, record: Optional[dict[str, Any]], action: str, new_owner: str
    ) -> None:
        if not record:
            raise OwnershipChangeError(f"Session {session} has no owner record")
        if action == "release" and not self._is_keyed_owner(record.get("owner")):
            raise OwnershipChangeError(
                f"Session {session} is not owned by an API key (owner: {record.get('owner')}); "
                "only keyed sessions can be released (use resolve-denied for a denied session)"
            )
        if action == "resolve":
            if record.get("owner") != OWNER_DENIED:
                raise OwnershipChangeError(f"Session {session} is not denied (owner: {record.get('owner')})")
            if new_owner != OWNER_KEYLESS and not (
                new_owner.startswith("key:") and len(new_owner) == 68
                and all(c in "0123456789abcdef" for c in new_owner[4:])
            ):
                raise OwnershipChangeError("The new owner must be keyless or key:<64 hex characters>")

    async def preview_ownership_change(
        self, session_id: str, action: str, new_owner: str, with_history: bool
    ) -> dict[str, Any]:
        """
        What an ownership change of session_id would make visible, without changing
        anything: the messages the current owner sees now (they become visible to the
        new owner with history, and invisible to everyone without), and the number
        of distinct writers among them (a denied session can hold several). Messages
        are counted as history reads show them: one per message, its current version.

        The preview carries the owner and epoch it describes; applying the change
        with them as expected_owner/expected_epoch refuses a session that changed
        since. Raises OwnershipChangeError if the change is not allowed.
        """
        record = await self._get_owner_record(session_id)
        self._check_ownership_change(session_id, record, action, new_owner)
        rows = self._latest_versions(await self.database_service.find_many(
            self.collection_name,
            self._visibility_filter(record),
            projection=[*_VERSION_STUB_FIELDS, "api_key_hash", "api_key"],
            limit=None,
        ))
        writers = {row.get("api_key_hash") or row.get("api_key") or "keyless" for row in rows}
        return {
            "session_id": session_id,
            "old_owner": record["owner"],
            "epoch": record["epoch"],
            "new_owner": new_owner,
            "messages": len(rows),
            "writers": len(writers),
            "visible_to_new_owner": len(rows) if with_history else 0,
        }

    async def change_session_owner(
        self, session_id: str, action: str, new_owner: str, with_history: bool, changed_by: str,
        expected_owner: Optional[str] = None, expected_epoch: Optional[int] = None,
    ) -> dict[str, Any]:
        """
        Give session_id a new owner, starting a new epoch (an admin action).

        One conditional update on the owner record, matched on the owner, epoch and
        seq read just before: once it lands the former owner can no longer reserve,
        so it can neither add nor change anything the new owner sees. Retried when a
        write moved seq in between. with_history inherits everything the former
        owner could see (its inherited ranges plus {epoch, seq}), including writes it
        had reserved whose rows arrive later; without history the old rows stay
        stored but invisible. expected_owner/expected_epoch (from the preview) refuse
        a session whose owner or epoch changed since: the admin approved what the
        preview showed, not what the session became. Raises OwnershipChangeError if
        not allowed, or if the record kept changing.
        """
        for _ in range(5):
            record = await self._get_owner_record(session_id)
            self._check_ownership_change(session_id, record, action, new_owner)
            if (expected_owner is not None and record["owner"] != expected_owner) or (
                expected_epoch is not None and int(record["epoch"]) != int(expected_epoch)
            ):
                raise OwnershipChangeError(
                    f"Session {session_id} changed since the preview (owner {record['owner']}, "
                    f"epoch {record['epoch']}); preview again"
                )
            inherited = (
                [*(record.get("inherited") or []), {"epoch": record["epoch"], "max_seq": record["seq"]}]
                if with_history else []
            )
            changed = await self.database_service.find_one_and_update(
                self.owners_collection_name,
                {
                    "session_id": session_id,
                    "owner": record["owner"],
                    "epoch": record["epoch"],
                    "seq": record["seq"],
                },
                {"$set": {
                    "owner": new_owner,
                    "epoch": int(record["epoch"]) + 1,
                    "seq": 0,
                    "inherited": inherited,
                    "source": action,
                    "changed_at": datetime.now(UTC),
                    "changed_by": changed_by,
                }},
            )
            if changed:
                logger.info(
                    "Session %s ownership changed by %s (%s): %s -> %s, history %s, inherited %s",
                    session_id, changed_by, action, record["owner"], new_owner,
                    "kept" if with_history else "hidden", inherited,
                )
                return {
                    "session_id": session_id,
                    "old_owner": record["owner"],
                    "new_owner": new_owner,
                    "history": "with" if with_history else "without",
                    "inherited": inherited,
                }
        raise OwnershipChangeError(f"Session {session_id} kept changing; try again")

    async def _delete_rows_through_epoch(self, session_id: str, epoch: int) -> int:
        """
        Physically delete session_id's rows stamped at or before epoch, plus unstamped
        rows. After _start_new_epoch() these are all invisible; rows the owner writes
        in the new epoch meanwhile are left alone.
        """
        deleted = await self.database_service.delete_many(
            self.collection_name, {"session_id": session_id, "owner_epoch": {"$lte": epoch}}
        )
        deleted += await self.database_service.delete_many(
            self.collection_name, {"session_id": session_id, "owner_epoch": None}
        )
        return deleted

    async def _message_ids_through_epoch(self, session_id: str, epoch: Optional[int]) -> set[str]:
        """
        Logical and stored ids of session_id's rows stamped at or before epoch, plus
        unstamped rows (every row when epoch is None). After _start_new_epoch() this
        set is fixed: no new row can be visible in those epochs.
        """
        queries = [{"session_id": session_id}] if epoch is None else [
            {"session_id": session_id, "owner_epoch": {"$lte": epoch}},
            {"session_id": session_id, "owner_epoch": None},
        ]
        ids: set[str] = set()
        for query in queries:
            for row in await self.database_service.find_many(
                self.collection_name, query, limit=None, projection=["message_key"]
            ):
                ids.add(str(row["_id"]))
                if row.get("message_key"):
                    ids.add(str(row["message_key"]))
        return ids

    async def _delete_bumped_session(
        self,
        session_id: str,
        record: dict[str, Any],
        api_key: Optional[str] = None,
        delete_files: bool = False,
        current_user_id: str | None = None,
        current_user_email: str | None = None,
    ) -> tuple[int, dict[str, int]]:
        """
        After _start_new_epoch(session_id, record) succeeded: physically remove what
        it made invisible (rows of the old epochs, then the threads created from them
        and the old epoch's generation memory). Returns (rows deleted, cascade counts).
        """
        epoch = int(record["epoch"])
        deleted_message_ids = await self._message_ids_through_epoch(session_id, epoch)
        deleted_count = await self._delete_rows_through_epoch(session_id, epoch)
        cascade_result = await self._cascade_delete_session(
            session_id,
            deleted_message_ids,
            (None, self._memory_scope(record["owner"], epoch)),
            api_key=api_key,
            delete_files=delete_files,
            current_user_id=current_user_id,
            current_user_email=current_user_email,
        )
        return deleted_count, cascade_result

    async def clear_conversation_history(
        self,
        session_id: str,
        api_key: str,
        user_id: Optional[str] = None,
        api_key_service=None,
        current_user_id: str | None = None,
        current_user_email: str | None = None,
    ) -> dict[str, Any]:
        """
        Clear conversation history for a specific session with mandatory API key validation.

        Args:
            session_id: Session identifier to clear (required)
            api_key: API key for validation and authorization (required)
            user_id: Optional user ID for additional validation
            api_key_service: API key service for validation (preferred over self.api_key_service)
            current_user_id: Authenticated caller, checked against the key's user allowlist
            current_user_email: Authenticated caller's email, checked against the same allowlist

        Returns:
            Dictionary containing operation result and statistics
        """
        def _fail(error: str) -> dict[str, Any]:
            return {"success": False, "error": error, "deleted_count": 0}

        if not self.enabled:
            return _fail("Chat history service is disabled")

        if not session_id:
            return _fail("Session ID is required")

        if not api_key:
            return _fail("API key is required")

        try:
            # Prefer explicitly passed service over instance attribute to avoid shared-state races
            _api_key_svc = api_key_service or getattr(self, "api_key_service", None)
            if _api_key_svc:
                # Get adapter manager to check live configs (respects hot-reload)
                adapter_manager = None
                if hasattr(self, 'database_service') and hasattr(self.database_service, 'app_state'):
                    adapter_manager = getattr(self.database_service.app_state, 'adapter_manager', None)

                is_valid, adapter_name, _ = await _api_key_svc.validate_api_key(
                    api_key, adapter_manager,
                    current_user_id=current_user_id, current_user_email=current_user_email
                )
                if not is_valid:
                    return _fail("Invalid API key")
            else:
                return _fail("API key service not available")

            # Validating the key only proves it is a live key, not that it owns this
            # session. Without this check any valid key can delete any other tenant's
            # session by guessing/replaying its session_id (cross-tenant IDOR).
            # The owner record decides; the delete itself is an epoch bump conditioned
            # on the caller still being the owner, so a delete paused across an
            # ownership change removes nothing.
            try:
                record = await self._session_access(session_id, api_key)
                if record and not await self._start_new_epoch(session_id, record):
                    raise self._ownership_denied(session_id, api_key)
            except SessionOwnershipError:
                logger.warning(
                    "Denied clear_conversation_history for session %s: key %s does not own the session",
                    session_id,
                    mask_api_key(api_key, show_last=True, num_chars=6)
                )
                return _fail("Access denied")

            if record:
                deleted_count, cascade_result = await self._delete_bumped_session(
                    session_id, record, api_key=api_key, delete_files=True,
                    current_user_id=current_user_id, current_user_email=current_user_email
                )
            else:
                # New session: no owner and no rows, so nothing was bumped and there is
                # nothing to delete.
                deleted_count = 0
                cascade_result = {
                    "threads_deleted": 0, "datasets_deleted": 0,
                    "thread_messages_deleted": 0, "files_deleted": 0,
                }

            self._untrack_session(session_id)

            logger.debug(
                "Cleared conversation history for session %s: %s messages deleted, %s threads deleted, %s files deleted",
                session_id,
                deleted_count,
                cascade_result["threads_deleted"],
                cascade_result["files_deleted"],
            )

            return {
                "success": True,
                "session_id": session_id,
                "deleted_count": deleted_count,
                "deleted_threads": cascade_result["threads_deleted"],
                "deleted_files": cascade_result["files_deleted"],
                "deleted_thread_messages": cascade_result["thread_messages_deleted"],
                "api_key_validated": True,
                "adapter_name": adapter_name,
                "timestamp": datetime.now(UTC).isoformat()
            }

        except ChatHistoryUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
            logger.error(
                "Error clearing conversation history for session %s: %s",
                session_id,
                str(exc)
            )
            return _fail(str(exc))

    async def get_session_stats(self, session_id: str) -> dict[str, Any]:
        """
        Get statistics for a session

        Args:
            session_id: Session identifier

        Returns:
            Dictionary with session statistics
        """
        if not self.enabled:
            return {}

        try:
            # Get all messages for the session
            messages = await self.database_service.find_many(
                self.collection_name,
                {"session_id": session_id},
                sort=[("timestamp", 1)],  # Sort ascending to get first/last easily
                limit=10000  # reasonable limit
            )

            if not messages:
                return {"session_id": session_id, "message_count": 0}

            # Calculate stats in Python
            message_count = len(messages)
            user_messages = sum(1 for msg in messages if msg.get("role") == "user")
            assistant_messages = sum(1 for msg in messages if msg.get("role") == "assistant")
            total_chars = sum(len(msg.get("content", "")) for msg in messages)
            first_message = messages[0].get("timestamp") if messages else None
            last_message = messages[-1].get("timestamp") if messages else None

            return {
                "session_id": session_id,
                "message_count": message_count,
                "user_messages": user_messages,
                "assistant_messages": assistant_messages,
                "first_message": first_message,
                "last_message": last_message,
                "duration_seconds": (
                    last_message - first_message
                ).total_seconds() if last_message and first_message else 0,
                "total_characters": total_chars,
                "avg_message_length": total_chars // message_count if message_count > 0 else 0
            }

        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
            logger.error(f"Error getting session stats: {e!s}")
            return {"session_id": session_id, "error": str(e)}
    
    async def _get_rolling_window_token_count(
        self,
        session_id: str,
        adapter_name: Optional[str] = None,
        runtime_param_overrides: Optional[dict[str, Any]] = None,
        runtime_provider: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> int:
        """
        Get token count for messages that would be included in rolling window query.

        Delegates to get_context_messages which returns both messages and token count.

        Args:
            session_id: Session identifier
            adapter_name: Optional adapter name, used to resolve a per-adapter
                token budget (context_window/max_tokens override)
            runtime_param_overrides: Optional per-request overrides from a runtime-
                selected allowed_models entry, layered on top of the adapter's own
            runtime_provider: Optional provider from the same runtime-selected
                allowed_models entry (see _get_token_budget_for_adapter)

        Returns:
            Token count for messages that fit within token budget
        """
        _, accumulated_tokens = await self.get_context_messages(
            session_id,
            adapter_name=adapter_name,
            runtime_param_overrides=runtime_param_overrides,
            runtime_provider=runtime_provider,
            api_key=api_key,
        )
        return accumulated_tokens

    async def get_session_token_usage(
        self,
        session_id: str,
        adapter_name: Optional[str] = None,
        runtime_param_overrides: Optional[dict[str, Any]] = None,
        runtime_provider: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> tuple[int, int]:
        """
        Get current token usage and max budget for a session.

        Args:
            session_id: Session identifier
            adapter_name: Optional adapter name, used to resolve a per-adapter
                token budget (context_window/max_tokens override)
            runtime_param_overrides: Optional per-request overrides from a runtime-
                selected allowed_models entry, layered on top of the adapter's own
            runtime_provider: Optional provider from the same runtime-selected
                allowed_models entry (see _get_token_budget_for_adapter)

        Returns:
            Tuple of (current_tokens, max_tokens)
        """
        current = await self._get_rolling_window_token_count(
            session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
        )
        return current, self._get_token_budget_for_adapter(
            adapter_name, runtime_param_overrides, runtime_provider
        )

    async def _delete_first_versions_first(self, query: dict[str, Any]) -> int:
        """
        Delete the rows matching query, every message's first version before any of
        its later versions. A delete_many that is not one snapshot (MongoDB) could
        otherwise remove a message's newest version while its first version is still
        stored, and a concurrent read would take the older text for current; in
        this order such a read finds the first version gone (see _load_current).
        """
        deleted = await self.database_service.delete_many(
            self.collection_name, {**query, "message_key": None}
        )
        return deleted + await self.database_service.delete_many(self.collection_name, query)

    async def _cleanup_old_conversations(self) -> None:
        """Background task to clean up old conversations"""
        while True:
            try:
                if self.retention_days > 0:
                    cutoff_date = datetime.now(UTC) - timedelta(days=self.retention_days)

                    # Find old messages
                    old_messages = await self.database_service.find_many(
                        self.collection_name,
                        {"timestamp": {"$lt": cutoff_date}},
                        limit=10000  # Process in batches
                    )

                    # Extract unique session IDs
                    sessions_to_clean = set()
                    for msg in old_messages:
                        if "session_id" in msg:
                            sessions_to_clean.add(msg["session_id"])

                    total_deleted = 0
                    for session_id in sessions_to_clean:
                        # Delete old messages for this session
                        total_deleted += await self._delete_first_versions_first(
                            {"session_id": session_id, "timestamp": {"$lt": cutoff_date}}
                        )

                        # Check if any messages remain for this session
                        remaining = await self.database_service.find_many(
                            self.collection_name,
                            {"session_id": session_id},
                            limit=1
                        )
                        if not remaining:
                            self._active_sessions.pop(session_id, None)
                            self._session_token_counts.pop(session_id, None)

                    if total_deleted > 0:
                        logger.info(f"Cleaned up {total_deleted} old messages from {len(sessions_to_clean)} sessions")

                # Run cleanup once per day
                await asyncio.sleep(86400)

            except asyncio.CancelledError:
                logger.info("Cleanup task cancelled")
                break
            except Exception as e:  # noqa: BLE001 - background worker loop must keep running past an unexpected error
                logger.error(f"Error in cleanup task: {e!s}")
                await asyncio.sleep(3600)  # Retry in 1 hour on error
    
    async def get_context_messages(
        self,
        session_id: str,
        max_tokens: Optional[int] = None,
        adapter_name: Optional[str] = None,
        runtime_param_overrides: Optional[dict[str, Any]] = None,
        runtime_provider: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> tuple[list[dict[str, str]], int]:
        """
        Get conversation messages formatted for LLM context using rolling window query.

        Fetches messages from newest to oldest, accumulates tokens until the budget is
        reached, and returns messages in chronological order (oldest to newest).

        Args:
            session_id: Session identifier
            max_tokens: Explicit token budget for context; takes precedence over
                adapter_name/runtime_param_overrides/runtime_provider and the global default
            adapter_name: Optional adapter name, used to resolve a per-adapter
                token budget (context_window/max_tokens override) when max_tokens
                isn't explicitly given
            runtime_param_overrides: Optional per-request overrides from a runtime-
                selected allowed_models entry, layered on top of the adapter's own
            runtime_provider: Optional provider from the same runtime-selected
                allowed_models entry (see _get_token_budget_for_adapter)
            api_key: The caller's API key; None means a keyless caller. Ownership is
                enforced here, at fetch time, not only by an earlier authorization

        Returns:
            Tuple of (messages formatted for LLM context, accumulated token count)

        Raises:
            SessionOwnershipError: The caller may not read this session
        """
        if not self.enabled:
            return [], 0

        # Determine token budget
        token_budget = max_tokens or self._get_token_budget_for_adapter(
            adapter_name, runtime_param_overrides, runtime_provider
        )

        try:
            # Calculate intelligent fetch limit based on token budget
            # Assume conservative minimum of 50 tokens per message
            # Add 20% buffer to account for variation in message sizes
            estimated_messages_needed = int((token_budget / 50) * 1.2)
            # Cap at reasonable maximum to prevent excessive memory usage
            fetch_limit = min(max(estimated_messages_needed, 20), 1000)

            logger.debug(
                "Fetching up to %s messages for token budget %s",
                fetch_limit,
                token_budget,
            )

            query = await self._visible_rows_query(session_id, api_key)
            if query is None:
                return [], 0

            # Newest version of each logical message, newest first; the fetch limit
            # applies to logical messages, after versions are resolved.
            stubs = await self._latest_visible_stubs(query)
            all_messages = await self._fetch_rows(stubs[:fetch_limit])

            # Rolling window: accumulate messages from newest to oldest until token budget reached
            selected_messages = []
            accumulated_tokens = 0

            for msg in all_messages:
                token_count = self._get_msg_token_count(msg)

                # Check if adding this message would exceed budget
                if accumulated_tokens + token_count > token_budget:
                    # Stop here - we've reached the token budget
                    break

                # Add message to selection
                selected_messages.append(msg)
                accumulated_tokens += token_count

            # Reverse to get chronological order (oldest to newest)
            selected_messages.reverse()

            logger.debug(
                "Session %s: Selected %s messages using %s/%s tokens",
                session_id,
                len(selected_messages),
                accumulated_tokens,
                token_budget,
            )

            # Format for LLM context
            context_messages = []
            for msg in selected_messages:
                role = msg.get("role")
                if role in ["user", "assistant", "system"]:
                    entry = {
                        "role": role,
                        "content": msg.get("content", "")
                    }
                    # Surface which MCP tools this turn used (see
                    # response_processor.py), so MCPToolSelector's
                    # already-called-tool union guarantee still works once
                    # history is reloaded from storage — role/content alone
                    # carries no trace of a prior turn's tool calls.
                    mcp_tools_used = (msg.get("metadata") or {}).get("mcp_tools_used")
                    if mcp_tools_used:
                        entry["mcp_tools_used"] = mcp_tools_used
                    context_messages.append(entry)

            return context_messages, accumulated_tokens

        except (SessionOwnershipError, ChatHistoryUnavailableError):
            # Never downgrade an authorization failure or the cutover gate to "no history".
            raise
        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
            logger.error(f"Error getting context messages: {e!s}")
            return [], 0
    
    async def health_check(self) -> dict[str, Any]:
        """
        Check health of the service

        Returns:
            Dictionary with health status
        """
        try:
            # Test database connection by doing a simple query
            await self.database_service.find_one(self.collection_name, {})

            return {
                "status": "healthy",
                "database": "connected",
                "enabled": self.enabled,
                "active_sessions": len(self._active_sessions),
                "tracked_sessions": len(self._session_token_counts)
            }
        except Exception as e:  # noqa: BLE001 - health/metrics reporting must degrade to a status payload, not raise
            return {
                "status": "unhealthy",
                "database": "disconnected",
                "error": str(e)
            }
    
    async def get_metrics(self) -> dict[str, Any]:
        """
        Get service metrics for monitoring

        Returns:
            Dictionary with service metrics including:
            - active_sessions: Number of currently active sessions
            - tracked_sessions: Number of sessions being tracked
            - messages_today: Number of messages received today
            - oldest_tracked_session: Timestamp of the oldest tracked session
        """
        try:
            # Get today's message count using efficient count query
            today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
            today_count = await self.database_service.count(
                self.collection_name,
                {"timestamp": {"$gte": today_start}}
            )

            return {
                "active_sessions": len(self._active_sessions),
                "tracked_sessions": len(self._session_token_counts),
                "messages_today": today_count,
                "oldest_tracked_session": min(self._active_sessions.values()).isoformat() if self._active_sessions else None,
                "max_token_budget": self.max_token_budget,
                "max_tracked_sessions": self.max_tracked_sessions,
                "retention_days": self.retention_days
            }
        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
            logger.error(f"Error getting metrics: {e!s}")
            return {
                "error": str(e),
                "active_sessions": len(self._active_sessions),
                "tracked_sessions": len(self._session_token_counts)
            }
    
    async def _cleanup_inactive_sessions(self) -> None:
        """
        Remove inactive sessions from memory tracking
        
        This method removes sessions that have been inactive for more than 24 hours
        from the in-memory tracking caches.
        """
        try:
            cutoff = datetime.now(UTC) - timedelta(hours=24)
            inactive = [
                sid for sid, last_activity in self._active_sessions.items()
                if last_activity < cutoff
            ]
            
            for sid in inactive:
                self._untrack_session(sid)

            if inactive:
                logger.debug(
                    "Cleaned up %s inactive sessions from memory tracking",
                    len(inactive),
                )
                
        except Exception as e:  # noqa: BLE001 - database boundary (mongo/sqlite backend), must not crash caller on backend-specific errors
            logger.error(f"Error cleaning up inactive sessions: {e!s}")

    async def _cleanup_inactive_sessions_periodic(self) -> None:
        """
        Periodic task to clean up inactive sessions from memory tracking
        
        Runs every hour to prevent memory leaks from inactive session tracking.
        """
        while True:
            try:
                await self._cleanup_inactive_sessions()
                # Run cleanup every hour
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                logger.info("Inactive sessions cleanup task cancelled")
                break
            except Exception as e:  # noqa: BLE001 - background worker loop must keep running past an unexpected error
                logger.error(f"Error in inactive sessions cleanup task: {e!s}")
                # Retry in 5 minutes on error
                await asyncio.sleep(300)

    async def _cancel_task(self, task: Optional[asyncio.Task]) -> None:
        """Cancel a background task and await its cancellation, if it's still running."""
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def close(self) -> None:
        """Clean up resources"""
        await self._cancel_task(self._cleanup_task)
        await self._cancel_task(getattr(self, '_inactive_cleanup_task', None))
        await self._cancel_task(self._tokenization_task)
        await self._cancel_task(self._backfill_task)

        # Clear tracking
        self._active_sessions.clear()
        self._session_token_counts.clear()
        self._session_locks.clear()

        logger.info("Chat history service closed")
