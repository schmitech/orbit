"""
API Key Service
==============

This service handles API key authentication and retrieval of associated collection names
(supports MongoDB and SQLite backends). It provides functionality to validate API keys
and fetch the corresponding adapter configuration and system prompt for a given API key.

Updated to support adapter-based API keys per the adapter migration strategy.
"""

import hmac
import logging
import os
import secrets
import string
from typing import Any, Optional
from datetime import datetime, timedelta, UTC
from fastapi import HTTPException
from bson import ObjectId
import threading
import hashlib

from utils import is_true_value
from utils.text_utils import mask_api_key
from utils.generation_model_resolver import resolve_generation_model
from services.database_service import DatabaseService, DatabaseOperationError
from adapters.capabilities import AdapterCapabilities

logger = logging.getLogger(__name__)

_INSECURE_DEFAULT_PEPPER = "orbit-insecure-default-pepper-set-ORBIT_API_KEY_PEPPER"
_pepper_warning_logged = False
_PEPPER_STATE_COLLECTION = "system_state"


def _get_api_key_pepper(config: dict[str, Any]) -> str:
    """Resolve the server-side pepper used to hash API keys before storage.

    Read from the `ORBIT_API_KEY_PEPPER` environment variable, falling back to
    `api_keys.hash_pepper` in config, then to a fixed insecure default (with a
    one-time warning) so a fresh install still works before an operator sets one.
    """
    global _pepper_warning_logged
    pepper = os.environ.get("ORBIT_API_KEY_PEPPER") or config.get('api_keys', {}).get('hash_pepper')
    if not pepper:
        if not _pepper_warning_logged:
            logger.warning(
                "ORBIT_API_KEY_PEPPER is not set; using an insecure built-in default to hash API keys. "
                "Set ORBIT_API_KEY_PEPPER (or api_keys.hash_pepper in config) to a random secret in production."
            )
            _pepper_warning_logged = True
        pepper = _INSECURE_DEFAULT_PEPPER
    return pepper


def hash_api_key_for_storage(api_key: str, config: dict[str, Any]) -> str:
    """Deterministically hash a raw API key with HMAC-SHA256 for storage/lookup.

    Deterministic (not a slow password hash) by design: API keys are
    high-entropy random tokens, not user-chosen passwords, and validation
    happens on every inference request, so the lookup must stay index-backed.
    """
    pepper = _get_api_key_pepper(config)
    return hmac.new(pepper.encode(), api_key.encode(), hashlib.sha256).hexdigest()


def _pepper_fingerprint(pepper: str) -> str:
    """Non-reversible fingerprint of the active pepper, safe to persist/log.

    Never store or log the pepper itself - only enough of a hash to detect
    that it changed between restarts.
    """
    return hashlib.sha256(pepper.encode()).hexdigest()[:16]


async def count_active_or_total_api_keys(
    database: DatabaseService, collection_name: str, active_only: bool
) -> int:
    """Count API keys, matching the "active" semantics the rest of this module
    uses: a key is active unless its `active` field is explicitly False (see
    e.g. validate_api_key()/revoke_api_key() above) - NOT "active == True",
    which would wrongly exclude legacy/Mongo documents with no `active` field
    at all. Computed as total minus explicitly-inactive, since the datastore
    query layer's $ne doesn't match NULL/missing fields in SQL backends.

    Uses count_strict() so a database failure raises DatabaseOperationError
    rather than reporting a confident-looking zero - this count is used for a
    safety/blast-radius figure (dry-run pepper rotation, startup pepper-change
    warning) where silently reporting "0 affected" on an outage would be
    actively misleading.

    Raises:
        DatabaseOperationError: if either underlying count query fails.
    """
    total = await database.count_strict(collection_name, {})
    if not active_only:
        return total
    inactive = await database.count_strict(collection_name, {"active": False})
    return total - inactive


def _masked_key_display(key_doc: dict[str, Any]) -> str:
    """Build a masked key string ("***xxxx") from the non-secret `key_suffix`
    persisted at creation time. Never reads a plaintext key."""
    suffix = key_doc.get("key_suffix")
    if suffix:
        return f"***{suffix[-4:]}"
    return "****"


def _normalize_allowed_emails(allowed_emails: list | None) -> list | None:
    """Normalize persisted API-key email allowlist entries."""
    if not allowed_emails:
        return None
    normalized = []
    for email in allowed_emails:
        if not isinstance(email, str):
            continue
        email = email.strip().lower()
        if email and email not in normalized:
            normalized.append(email)
    return normalized or None


def _is_key_expired(key_doc: dict[str, Any], now: datetime | None = None) -> bool:
    """Return whether an API-key record's expires_at has passed. A missing/None
    expires_at (a non-expiring exception, or a not-yet-migrated legacy key) never
    expires."""
    expires_at = key_doc.get("expires_at")
    if not expires_at:
        return False
    if isinstance(expires_at, str):
        try:
            expires_at = datetime.fromisoformat(expires_at)
        except ValueError:
            return False
    now = now or datetime.now(UTC)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return now >= expires_at


def _is_caller_allowed(
    allowed_user_ids: list | None,
    allowed_emails: list | None,
    current_user_id: str | None,
    current_user_email: str | None,
) -> bool:
    """Return whether a caller matches either configured API-key allowlist."""
    allowed_user_ids = allowed_user_ids or []
    allowed_emails = allowed_emails or []
    if not (allowed_user_ids or allowed_emails):
        return True

    normalized_email = current_user_email.strip().lower() if current_user_email else None
    return bool(
        (current_user_id and current_user_id in allowed_user_ids) or
        (normalized_email and normalized_email in allowed_emails)
    )


class ApiKeyService:
    """Service for handling API key authentication and adapter/collection mapping"""

    # Singleton pattern implementation
    _instances: dict[str, 'ApiKeyService'] = {}
    _lock = threading.Lock()

    def __new__(cls, config: dict[str, Any], database_service: DatabaseService | None = None):
        """Create or return existing API key service instance based on configuration"""
        cache_key = cls._create_cache_key(config, database_service)
        
        with cls._lock:
            if cache_key not in cls._instances:
                instance = super().__new__(cls)
                cls._instances[cache_key] = instance
                logger.debug(f"Created new API key service instance for: {cache_key}")
            else:
                logger.debug(f"Reusing existing API key service instance for: {cache_key}")
            return cls._instances[cache_key]
    
    @classmethod
    def _create_cache_key(cls, config: dict[str, Any], database_service: DatabaseService | None = None) -> str:
        """Create a cache key based on database configuration and collection name"""
        # Use database configuration for the cache key
        backend_config = config.get('internal_services', {}).get('backend', {})
        backend_type = backend_config.get('type', 'mongodb')

        collection_name = cls._get_api_key_collection_name(config, backend_type)

        # Create key based on backend type
        if backend_type == 'mongodb':
            mongodb_config = config.get('internal_services', {}).get('mongodb', {})
            key_parts = [
                'mongodb',
                mongodb_config.get('host', 'localhost'),
                str(mongodb_config.get('port', 27017)),
                mongodb_config.get('database', 'orbit'),
                collection_name
            ]
        else:  # sqlite
            sqlite_config = backend_config.get('sqlite', {})
            key_parts = [
                'sqlite',
                sqlite_config.get('database_path', 'orbit.db'),
                collection_name
            ]

        # Create hash of the key parts for consistency
        key_string = '|'.join(key_parts)
        return hashlib.md5(key_string.encode()).hexdigest()

    @staticmethod
    def _get_api_key_collection_name(config: dict[str, Any], backend_type: str) -> str:
        """Resolve the API key collection/table name from supported config layouts."""
        if backend_type != 'mongodb':
            return 'api_keys'

        internal_mongodb_config = config.get('internal_services', {}).get('mongodb', {})
        top_level_mongodb_config = config.get('mongodb', {})
        return (
            internal_mongodb_config.get('apikey_collection')
            or top_level_mongodb_config.get('apikey_collection')
            or 'api_keys'
        )
    
    @classmethod
    def get_cache_stats(cls) -> dict[str, Any]:
        """Get statistics about cached API key service instances"""
        with cls._lock:
            return {
                'total_cached_instances': len(cls._instances),
                'cached_configurations': list(cls._instances.keys()),
                'memory_info': f"{len(cls._instances)} API key service instances cached"
            }
    
    @classmethod
    def clear_cache(cls) -> None:
        """Clear all cached API key service instances (mainly for testing)"""
        with cls._lock:
            cls._instances.clear()
            logger.debug("Cleared API key service cache")
    
    def __init__(self, config: dict[str, Any], database_service: DatabaseService | None = None):
        """Initialize the API key service with configuration"""
        # Avoid re-initialization if this instance was already initialized
        if hasattr(self, '_singleton_initialized'):
            return

        self.config = config

        # Use provided database service or create a new one using factory
        if database_service is None:
            from services.database_service import create_database_service
            database_service = create_database_service(config)
        self.database = database_service

        # Collection/table name for API keys - read from backend-specific config
        backend_type = config.get('internal_services', {}).get('backend', {}).get('type', 'mongodb')

        self.collection_name = self._get_api_key_collection_name(config, backend_type)
        
        # Initialize state
        self._initialized = False
        self.api_keys_collection = None
        
        # Mark as initialized to prevent re-initialization
        self._singleton_initialized = True
        
    async def initialize(self) -> None:
        """Initialize the service"""
        # Check if already initialized to prevent duplicate initialization
        if self._initialized:
            logger.debug("API Key Service already initialized, skipping")
            return

        await self.database.initialize()

        # Set up the API keys collection
        self.api_keys_collection = self.database.get_collection(self.collection_name)

        # Create index on api_key_hash for faster lookups of hashed keys.
        await self.database.create_index(self.collection_name, "api_key_hash", unique=True)
        logger.info("Created unique index on api_key_hash field")

        await self._check_pepper_rotation()
        await self._warn_allow_default_with_keys()

        # Set initialized flag
        self._initialized = True

        logger.info("API Key Service initialized successfully")

    async def _check_pepper_rotation(self) -> None:
        """Warn loudly if ORBIT_API_KEY_PEPPER changed since the last restart.

        Persists a fingerprint of the active pepper (never the pepper itself) in
        the `system_state` collection, the same durable cross-restart store used
        by pause_state.py. Best-effort: a failure here must never block startup -
        this is advisory tooling, not a security gate.
        """
        fingerprint = _pepper_fingerprint(_get_api_key_pepper(self.config))
        doc_id = f"api_key_pepper_fingerprint:{self.collection_name}"

        try:
            existing = await self.database.find_one(_PEPPER_STATE_COLLECTION, {"_id": doc_id})
            # Mongo/legacy rows from before the dedicated value_text column stored the
            # fingerprint in 'value' - fall back to it so upgrading doesn't look like a
            # pepper rotation that never happened.
            stored_fingerprint = existing.get("value_text") if existing is not None else None
            if stored_fingerprint is None and existing is not None:
                stored_fingerprint = existing.get("value")
            if existing is not None and stored_fingerprint != fingerprint:
                try:
                    stale_count = await count_active_or_total_api_keys(
                        self.database, self.collection_name, active_only=True
                    )
                    logger.warning(
                        "ORBIT_API_KEY_PEPPER appears to have changed since the last restart: "
                        "%d active API key(s) will fail to validate until reissued.",
                        stale_count,
                    )
                except DatabaseOperationError:
                    # Count itself is unreliable right now - don't claim a number (see
                    # count_active_or_total_api_keys docstring); still warn that a
                    # rotation happened.
                    logger.warning(
                        "ORBIT_API_KEY_PEPPER appears to have changed since the last restart: "
                        "existing API keys will fail to validate until reissued "
                        "(could not determine exact count due to a database error)."
                    )

            if existing is None:
                await self.database.insert_one(_PEPPER_STATE_COLLECTION, {"_id": doc_id, "value_text": fingerprint})
            elif existing.get("value_text") != fingerprint:
                # Also covers migrating a legacy row (fingerprint only in 'value') onto
                # value_text even when the pepper itself hasn't changed.
                await self.database.update_one(
                    _PEPPER_STATE_COLLECTION, {"_id": doc_id}, {"$set": {"value_text": fingerprint}}
                )
        except Exception:
            logger.debug("Could not check ORBIT_API_KEY_PEPPER fingerprint", exc_info=True)

    async def _warn_allow_default_with_keys(self) -> None:
        """Warn when the keyless allow_default lane is open next to issued API keys.

        The combination stays allowed: session ownership keeps keyless callers out
        of keyed sessions. But every keyless request then lands on the default
        adapter, which is rarely intended once keys have been issued. Best-effort,
        like the pepper check: never blocks startup.
        """
        if not is_true_value(self.config.get('api_keys', {}).get('allow_default', False)):
            return
        try:
            issued = await count_active_or_total_api_keys(self.database, self.collection_name, active_only=False)
        except Exception:  # noqa: BLE001 - advisory check, must not block startup
            logger.debug("Could not count API keys for the allow_default check", exc_info=True)
            return
        if issued:
            logger.warning(
                "api_keys.allow_default is true while %d API key(s) are issued: requests "
                "without a key are served by the default adapter. Keyless callers cannot "
                "reach sessions created with a key, but set allow_default: false unless "
                "keyless access is intended.",
                issued,
            )

    def _generate_api_key(self, length: int = 32) -> str:
        """
        Generate a random API key
        
        Args:
            length: Length of the API key to generate
            
        Returns:
            A randomly generated API key
        """
        # Use combination of letters and digits for API key
        alphabet = string.ascii_letters + string.digits
        # Generate a random string of specified length
        api_key = ''.join(secrets.choice(alphabet) for _ in range(length))
        
        # Add a prefix for easier identification
        prefix = self.config.get('api_keys', {}).get('prefix', 'api_')
        return f"{prefix}{api_key}"
    
    def _get_adapter_config(self, adapter_name: str, adapter_manager=None) -> dict[str, Any] | None:
        """
        Get adapter configuration by name (only if enabled)

        IMPORTANT: This now checks the dynamic adapter manager's active configs
        to respect hot-reload changes. Falls back to static config if adapter_manager
        is not provided.

        Args:
            adapter_name: Name of the adapter to find
            adapter_manager: Optional adapter manager instance to check live configs

        Returns:
            Adapter configuration dict or None if not found or disabled
        """
        # Try to use adapter manager first (respects hot-reload)
        if adapter_manager:
            adapter_config = adapter_manager.get_adapter_config(adapter_name)
            if adapter_config:
                # Adapter exists in active configs (is enabled)
                return adapter_config
            else:
                # Adapter not in active configs (disabled or removed)
                return None

        # Fall back to static config (used during initialization)
        adapters = self.config.get('adapters', [])
        adapter = next((cfg for cfg in adapters if cfg.get('name') == adapter_name), None)

        # Check if adapter exists and is enabled
        if adapter and adapter.get('enabled', True):
            return adapter
        return None

    def _resolve_expiration(
        self,
        expires_at: datetime | None,
        non_expiring: bool,
        justification: str | None,
        now: datetime | None = None,
    ) -> tuple[datetime | None, str, str | None]:
        """
        Validate and resolve an expiration request for key creation/renewal.

        Returns (expires_at, expiration_policy, expiration_justification).
        Raises HTTPException(400) for a disallowed non-expiring request, an
        empty justification, a timezone-naive/past date, or a date beyond
        `max_lifetime_days`.
        """
        now = now or datetime.now(UTC)
        keys_config = self.config.get('api_keys', {})
        default_days = keys_config.get('default_lifetime_days', 90)
        max_days = keys_config.get('max_lifetime_days', 365)
        allow_non_expiring = keys_config.get('allow_non_expiring_exceptions', True)

        if non_expiring and expires_at is not None:
            raise HTTPException(
                status_code=400,
                detail="expires_at and non_expiring are mutually exclusive; provide only one",
            )

        if non_expiring:
            if not allow_non_expiring:
                raise HTTPException(status_code=400, detail="Non-expiring API keys are not permitted by policy")
            justification = justification.strip() if isinstance(justification, str) else None
            if not justification:
                raise HTTPException(status_code=400, detail="A justification is required for a non-expiring API key")
            return None, "non_expiring_exception", justification

        if expires_at is not None:
            if expires_at.tzinfo is None:
                raise HTTPException(status_code=400, detail="expires_at must be timezone-aware")
            expires_at = expires_at.astimezone(UTC)
            if expires_at <= now:
                raise HTTPException(status_code=400, detail="expires_at must be in the future")
            if expires_at > now + timedelta(days=max_days):
                raise HTTPException(status_code=400, detail=f"expires_at may not exceed {max_days} days from now")
            return expires_at, "managed", None

        return now + timedelta(days=default_days), "managed", None

    def _serialize_expiration(self, key_doc: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
        """Build the expires_at/expiration_policy/expired/days_remaining fields for a key document."""
        now = now or datetime.now(UTC)
        expires_at = key_doc.get("expires_at")
        if isinstance(expires_at, str):
            try:
                expires_at = datetime.fromisoformat(expires_at)
            except ValueError:
                expires_at = None
        days_remaining = None
        if expires_at:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            days_remaining = (expires_at - now).total_seconds() / 86400
        return {
            "expires_at": expires_at,
            "expiration_policy": key_doc.get("expiration_policy"),
            "expired": _is_key_expired(key_doc, now),
            "days_remaining": days_remaining,
        }

    async def get_api_key_status(self, api_key: str) -> dict[str, Any]:
        """
        Get the full status of an API key
        
        Args:
            api_key: The API key to check
            
        Returns:
            Dictionary with API key status information
        """
        try:
            key_doc = await self._find_by_raw_key(api_key)

            if not key_doc:
                return {
                    "exists": False,
                    "active": False,
                    "adapter_name": None,
                    "message": "API key does not exist"
                }
            
            # Get system prompt info if associated
            system_prompt_info = None
            if key_doc.get("system_prompt_id"):
                # Include basic info about the system prompt if it exists
                system_prompt_info = {
                    "id": str(key_doc["system_prompt_id"]),
                    "exists": True  # Mark as existing, details can be fetched separately
                }
            
            # For adapter-based keys, prefer adapter_name
            adapter_name = key_doc.get("adapter_name")

            return {
                "exists": True,
                "id": str(key_doc["_id"]) if key_doc.get("_id") else None,
                "masked_key": _masked_key_display(key_doc),
                "active": bool(key_doc.get("active")),  # Convert to boolean
                "adapter_name": adapter_name,
                "client_name": key_doc.get("client_name"),
                "created_at": key_doc.get("created_at"),
                "system_prompt": system_prompt_info,
                **self._serialize_expiration(key_doc),
            }
            
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error getting API key status: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error checking API key status: {e!s}")
    
    async def validate_api_key(
        self,
        api_key: str,
        adapter_manager=None,
        current_user_id: str | None = None,
        current_user_email: str | None = None,
    ) -> tuple[bool, str | None, ObjectId | None]:
        """
        Validate the API key and return the associated adapter name and system prompt ID

        Args:
            api_key: The API key to validate
            adapter_manager: Optional adapter manager to check live configs (respects hot-reload)
            current_user_id: ORBIT user id of the authenticated caller, if any.
            current_user_email: Authenticated caller email, if any. A caller matching either
                configured allowlist is authorized; keys with no allowlist remain unrestricted.

        Returns:
            Tuple of (is_valid, adapter_name, system_prompt_id)
        """
        # Check if default API key behavior is allowed
        if not api_key:
            allow_default = self.config.get('api_keys', {}).get('allow_default', False)
            if allow_default:
                # Return the first available enabled adapter as default
                available_adapters = self.config.get('adapters', [])
                enabled_adapters = [adapter for adapter in available_adapters if adapter.get('enabled', True)]
                default_adapter = enabled_adapters[0].get('name', 'qa-vector-chroma') if enabled_adapters else 'qa-vector-chroma'
                logger.debug(f"No API key provided, using default adapter: {default_adapter}")
                return True, default_adapter, None
            else:
                logger.warning("API key required but not provided")
                return False, None, None
            
        try:
            # Find the API key in the database
            key_doc = await self._find_by_raw_key(api_key)

            # Create a masked version of the API key for logging
            masked_key = mask_api_key(api_key)
            
            # Check if the key exists
            if not key_doc:
                logger.warning(f"Invalid API key: {masked_key}")
                return False, None, None
                
            # Check if the key is active - explicitly look for False
            active = key_doc.get("active")
            if active is False:  # Only check for explicit False, not falsy values like None
                logger.warning(f"API key is disabled: {masked_key}")
                return False, None, None

            # Reject expired keys before any adapter/allowlist/quota resolution.
            # No per-rejection audit write here (would flood the log); a masked
            # warning is sufficient, lifecycle changes are audited separately.
            if _is_key_expired(key_doc):
                logger.warning(f"API key is expired: {masked_key}")
                return False, None, None

            # Enforce the per-user allowlist, if configured.
            # An empty/absent list means the key is unrestricted.
            if not _is_caller_allowed(
                key_doc.get("allowed_user_ids"), key_doc.get("allowed_emails"),
                current_user_id, current_user_email,
            ):
                logger.warning(f"API key {masked_key} is restricted and caller is not on its allowlist")
                return False, None, None

            # Try new adapter-based approach first
            adapter_name = key_doc.get("adapter_name")
            if adapter_name:
                # Validate that the adapter exists in configuration
                # Pass adapter_manager to check live configs (respects hot-reload)
                adapter_config = self._get_adapter_config(adapter_name, adapter_manager)
                if not adapter_config:
                    logger.warning(f"API key {masked_key} references non-existent or disabled adapter: {adapter_name}")
                    return False, None, None
                
                # Get the system prompt ID if it exists
                system_prompt_id = key_doc.get("system_prompt_id")
                    
                logger.debug(f"Valid API key ({masked_key}). Using adapter: {adapter_name}")
                if system_prompt_id:
                    logger.debug(f"API key {masked_key} has associated system prompt ID: {system_prompt_id}")
                        
                return True, adapter_name, system_prompt_id
            
            # No adapter found
            logger.warning(f"API key {masked_key} has no associated adapter")
            return False, None, None
            
        except Exception as e:  # noqa: BLE001 - auth validation path must fail safe (return False) rather than crash the caller, matching auth_service.py
            logger.error(f"Error validating API key: {e!s}")
            return False, None, None
    
    async def get_adapter_for_api_key(
        self,
        api_key: str,
        adapter_manager=None,
        current_user_id: str | None = None,
        current_user_email: str | None = None,
    ) -> tuple[str, ObjectId | None]:
        """
        Get the adapter name and system prompt ID for a given API key

        Args:
            api_key: The API key to look up
            adapter_manager: Optional adapter manager to check live configs (respects hot-reload)
            current_user_id: ORBIT user id of the authenticated caller, if any. See
                `validate_api_key` for allowlist semantics.
            current_user_email: Authenticated caller email, if any.

        Returns:
            Tuple of (adapter_name, system_prompt_id)

        Raises:
            HTTPException: If the API key is invalid or has no associated adapter
        """
        is_valid, adapter_name, system_prompt_id = await self.validate_api_key(
            api_key, adapter_manager, current_user_id=current_user_id,
            current_user_email=current_user_email
        )

        if not is_valid:
            # Check if this is an empty API key and defaults are allowed
            if not api_key and self.config.get('api_keys', {}).get('allow_default', False):
                available_adapters = self.config.get('adapters', [])
                enabled_adapters = [adapter for adapter in available_adapters if adapter.get('enabled', True)]
                default_adapter = enabled_adapters[0].get('name', 'qa-vector-chroma') if enabled_adapters else 'qa-vector-chroma'
                return default_adapter, None
            raise HTTPException(status_code=401, detail="Invalid or missing API key")

        if not adapter_name:
            raise HTTPException(status_code=401, detail="No adapter associated with API key")

        return adapter_name, system_prompt_id

    async def get_adapter_info(
        self,
        api_key: str,
        adapter_manager=None,
        current_user_id: str | None = None,
        current_user_email: str | None = None,
    ) -> dict[str, Any]:
        """
        Get adapter information for a given API key.

        Returns the client name, adapter name, and model being used.
        This is useful for clients to display which configuration is active.

        Args:
            api_key: The API key to look up
            adapter_manager: Optional adapter manager to check live configs (respects hot-reload)
            current_user_id: ORBIT user id of the authenticated caller, if any. See
                `validate_api_key` for allowlist semantics.
            current_user_email: Authenticated caller email, if any.

        Returns:
            Dictionary containing:
                - client_name: Client name associated with the API key
                - adapter_name: Name of the adapter
                - model: The model name (from adapter config or global default)
                - isFileSupported: Boolean indicating if adapter supports file processing
                - supportsRealtimeVoice: Boolean indicating if the adapter is a real-time
                  speech-to-speech provider (capabilities.supports_realtime_audio), so
                  client proxies (e.g. orbitchat) can gate a voice UI without needing
                  their own static per-adapter config

        Raises:
            HTTPException: If the API key is invalid or adapter not found
        """
        # Get API key document from database
        key_doc = await self._find_by_raw_key(api_key)

        if not key_doc:
            raise HTTPException(status_code=401, detail="Invalid or missing API key")

        # Check if the key is active
        if key_doc.get("active") is False:
            raise HTTPException(status_code=401, detail="API key is disabled")

        if _is_key_expired(key_doc):
            raise HTTPException(status_code=401, detail="API key has expired")

        # Enforce the per-user allowlist, if configured (see validate_api_key)
        if not _is_caller_allowed(
            key_doc.get("allowed_user_ids"), key_doc.get("allowed_emails"),
            current_user_id, current_user_email,
        ):
            raise HTTPException(status_code=401, detail="API key is not authorized for this user")

        # Get client_name and adapter_name from the API key record
        client_name = key_doc.get("client_name")
        adapter_name = key_doc.get("adapter_name")

        if not adapter_name:
            raise HTTPException(status_code=401, detail="No adapter associated with API key")

        # Get adapter configuration - pass adapter_manager to get live config (respects hot-reload)
        adapter_config = self._get_adapter_config(adapter_name, adapter_manager)

        if not adapter_config:
            raise HTTPException(status_code=404, detail=f"Adapter '{adapter_name}' not found or disabled")

        # CRITICAL FIX: Use adapter_manager's config if available (respects hot-reload)
        # This ensures we get the latest inference provider and model settings after reload
        active_config = adapter_manager.config if adapter_manager else self.config

        # Build response
        adapter_info = {
            "client_name": client_name,
            "adapter_name": adapter_name,
            "notes": key_doc.get("notes")  # Include notes from API key record
        }

        debug_enabled = logger.isEnabledFor(logging.DEBUG)

        # Image/video/audio generation adapters don't run a text LLM — the response
        # comes from the image/video/TTS provider declared via image_provider/
        # video_provider/tts_provider, resolved against image.yaml/video.yaml/tts.yaml.
        model = resolve_generation_model(adapter_config, active_config)

        if debug_enabled and model:
            masked_key = mask_api_key(api_key)
            logger.debug(f"get_adapter_info for {masked_key}: resolved generation model = {model}")

        # Get model - check adapter config first, then fall back to global inference config
        if not model:
            model = adapter_config.get('model')

        if debug_enabled:
            masked_key = mask_api_key(api_key)
            logger.debug(f"get_adapter_info for {masked_key}: adapter_config.get('model') = {model}")
            logger.debug(f"get_adapter_info for {masked_key}: adapter_config.get('inference_provider') = {adapter_config.get('inference_provider')}")
            logger.debug(f"get_adapter_info for {masked_key}: using {'adapter_manager.config' if adapter_manager else 'self.config'}")

        if not model:
            # Get the inference provider for this adapter (or default)
            # Use active_config which comes from adapter_manager if available (respects hot-reload)
            general_config = active_config.get('general', {})
            inference_provider = adapter_config.get('inference_provider', general_config.get('inference_provider', 'ollama'))

            if debug_enabled:
                logger.debug(f"get_adapter_info for {masked_key}: inference_provider = {inference_provider}")

            # Try to get model from global inference config
            # Use active_config which comes from adapter_manager if available (respects hot-reload)
            inference_config = active_config.get('inference', {}).get(inference_provider, {})
            model = inference_config.get('model')

            if debug_enabled:
                logger.debug(f"get_adapter_info for {masked_key}: model from inference config = {model}")

        adapter_info['model'] = model

        # Extract capability flags from adapter config
        capabilities = adapter_config.get('capabilities', {})
        supports_file_ids = capabilities.get('supports_file_ids', False)
        adapter_info['isFileSupported'] = bool(supports_file_ids)

        # For supportsThreading, honour explicit YAML config. Legacy adapters without
        # capabilities default to false instead of inferring behavior from their names.
        if 'supports_threading' in capabilities:
            adapter_info['supportsThreading'] = bool(capabilities['supports_threading'])
        else:
            inferred = AdapterCapabilities.for_standard_retriever()
            adapter_info['supportsThreading'] = inferred.supports_threading

        adapter_info['supportsRealtimeVoice'] = bool(capabilities.get('supports_realtime_audio', False))

        if debug_enabled:
            logger.debug(
                f"Retrieved adapter info for API key {masked_key}: "
                f"client={client_name}, adapter={adapter_name}, model={model}, "
                f"isFileSupported={adapter_info['isFileSupported']}"
            )

        return adapter_info
    
    async def create_api_key(
        self,
        client_name: str,
        notes: str | None = None,
        system_prompt_id: ObjectId | None = None,
        adapter_name: str | None = None,
        allowed_user_ids: list | None = None,
        allowed_emails: list | None = None,
        adapter_manager=None,
        expires_at: datetime | None = None,
        non_expiring: bool = False,
        expiration_justification: str | None = None,
    ) -> dict[str, Any]:
        """
        Create a new API key for a specific adapter

        Args:
            client_name: Name of the client/organization
            notes: Optional notes about this API key
            system_prompt_id: Optional ID of the system prompt to associate
            adapter_name: Name of the adapter this key will access (required)
            allowed_user_ids: Optional list of ORBIT user ids permitted to use this key.
                Empty/None means unrestricted (any valid key works, current behavior).
            allowed_emails: Optional list of authenticated email addresses permitted to use
                this key. Matched case-insensitively.
            adapter_manager: Optional live adapter manager, so a newly created/hot-reloaded
                adapter validates correctly instead of against this service's config
                snapshot taken at startup (see _get_adapter_config).
            expires_at: Optional absolute expiration. Defaults to now + default_lifetime_days
                if neither this nor non_expiring is given.
            non_expiring: Explicit admin-approved non-expiring exception. Requires
                expiration_justification and `allow_non_expiring_exceptions` in config.
            expiration_justification: Required justification when non_expiring is True.

        Returns:
            Dictionary containing the new API key and metadata
        """
        try:
            # Validate that adapter_name is provided
            if not adapter_name:
                raise HTTPException(status_code=400, detail="adapter_name must be provided")

            # Validate adapter exists
            adapter_config = self._get_adapter_config(adapter_name, adapter_manager=adapter_manager)
            if not adapter_config:
                raise HTTPException(status_code=400, detail=f"Adapter '{adapter_name}' not found in configuration")

            allowed_emails = _normalize_allowed_emails(allowed_emails)

            if system_prompt_id:
                prompt_doc = await self.database.find_one('system_prompts', {"_id": system_prompt_id})
                if not prompt_doc:
                    raise HTTPException(status_code=404, detail="System prompt not found")

            # Generate a new API key
            api_key = self._generate_api_key()

            # Get current time with UTC timezone
            now = datetime.now(UTC)

            resolved_expires_at, expiration_policy, resolved_justification = self._resolve_expiration(
                expires_at, non_expiring, expiration_justification, now
            )

            # Create the document. Only the HMAC hash is persisted; the raw key
            # is returned to the caller once, in the response below, and never
            # stored in plaintext.
            key_hash = hash_api_key_for_storage(api_key, self.config)
            key_doc = {
                "api_key_hash": key_hash,
                # Last chars only — enough for admin-panel display/log correlation
                # (matches the existing mask_api_key(..., num_chars<=6) formats
                # used elsewhere), never enough to reconstruct the key.
                "key_suffix": api_key[-6:],
                "client_name": client_name,
                "notes": notes,
                "active": True,
                "created_at": now,
                "adapter_name": adapter_name,
                "allowed_user_ids": allowed_user_ids or None,
                "allowed_emails": allowed_emails,
                "expires_at": resolved_expires_at,
                "expiration_policy": expiration_policy,
                "expiration_justification": resolved_justification,
            }

            # Add system prompt ID if provided
            if system_prompt_id:
                # Convert to string to ensure consistency across backends
                # The database service will handle the appropriate format internally
                key_doc["system_prompt_id"] = str(system_prompt_id)

            # Insert into database
            inserted_id = await self.database.insert_one(self.collection_name, key_doc)
            if not inserted_id:
                raise HTTPException(status_code=500, detail="Failed to create API key")

            logger.debug(f"Created new API key for adapter: {adapter_name}")
            if system_prompt_id:
                logger.debug(f"Associated with system prompt ID: {system_prompt_id}")

            # Return the API key and metadata
            result = {
                "id": str(inserted_id),
                "api_key": api_key,
                "client_name": client_name,
                "notes": notes,
                "active": True,
                "created_at": now.timestamp(),  # Convert datetime to timestamp
                "system_prompt_id": str(system_prompt_id) if system_prompt_id else None,
                "adapter_name": adapter_name,
                "allowed_user_ids": allowed_user_ids or None,
                "allowed_emails": allowed_emails,
                "expires_at": resolved_expires_at.timestamp() if resolved_expires_at else None,
                "expiration_policy": expiration_policy,
                "expiration_justification": resolved_justification,
            }

            return result
            
        except HTTPException:
            # Re-raise HTTP exceptions as-is
            raise
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error creating API key: {e!s}")
            raise HTTPException(status_code=500, detail=f"Failed to create API key: {e!s}")
    
    async def update_api_key_system_prompt(self, api_key_or_id: str, system_prompt_id: ObjectId) -> bool:
        """
        Update the system prompt associated with an API key
        
        Args:
            api_key_or_id: The raw API key or API key record ID to update
            system_prompt_id: ID of the system prompt to associate
            
        Returns:
            True if the update was successful, False otherwise
        """
        try:
            # Accept either the raw API key or the persisted record ID.
            key_doc = await self.database.find_one(self.collection_name, {"_id": api_key_or_id})
            query = {"_id": api_key_or_id}
            if not key_doc:
                key_doc = await self._find_by_raw_key(api_key_or_id)
                if key_doc:
                    query = {"_id": str(key_doc.get("_id"))}
            if not key_doc:
                logger.warning(f"Attempted to update non-existent API key: {mask_api_key(api_key_or_id)}")
                return False
                
            # Convert to string for storing (both backends store as string for consistency)
            system_prompt_id_str = str(system_prompt_id)

            # Verify the system prompt exists (use original ID for query, database handles format)
            prompt_doc = await self.database.find_one('system_prompts', {"_id": system_prompt_id})
            if not prompt_doc:
                logger.warning(f"Attempted to associate non-existent system prompt: {system_prompt_id}")
                return False

            # Keep persona-to-key association singular in the admin workflow by clearing
            # any other key records currently pointing at the same system prompt.
            existing_links = await self.database.find_many(
                self.collection_name,
                {"system_prompt_id": system_prompt_id_str},
                limit=1000,
                skip=0
            )
            current_key_id = str(key_doc.get("_id")) if key_doc.get("_id") else None
            for linked_key in existing_links:
                linked_key_id = str(linked_key.get("_id")) if linked_key.get("_id") else None
                if linked_key_id and linked_key_id != current_key_id:
                    await self.database.update_one(
                        self.collection_name,
                        {"_id": linked_key_id},
                        {"$set": {"system_prompt_id": None}}
                    )

            # Update the API key document (store as string for consistency)
            result = await self.database.update_one(
                self.collection_name,
                query,
                {"$set": {"system_prompt_id": system_prompt_id_str}}
            )

            logger.debug(
                f"Updated system prompt for API key {_masked_key_display(key_doc)} to {system_prompt_id_str}"
            )
                
            return result
            
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error updating API key system prompt: {e!s}")
            return False

    async def clear_system_prompt_associations(self, system_prompt_id: str) -> int:
        """Remove a deleted system prompt from any API keys that reference it."""
        try:
            system_prompt_id_str = str(system_prompt_id)
            cleared = 0
            while True:
                linked_keys = await self.database.find_many(
                    self.collection_name,
                    {"system_prompt_id": system_prompt_id_str},
                    limit=1000,
                    skip=0,
                )
                if not linked_keys:
                    break

                batch_cleared = 0
                for key_doc in linked_keys:
                    key_id = str(key_doc.get("_id")) if key_doc.get("_id") else None
                    if not key_id:
                        continue
                    updated = await self.database.update_one(
                        self.collection_name,
                        {"_id": key_id},
                        {"$set": {"system_prompt_id": None}},
                    )
                    if updated:
                        cleared += 1
                        batch_cleared += 1
                if batch_cleared == 0:
                    break

            if cleared:
                logger.info(
                    "Cleared deleted system prompt %s from %s API key association(s)",
                    system_prompt_id_str,
                    cleared,
                )
            return cleared
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error clearing API key prompt associations: {e!s}")
            return 0

    async def update_api_key_metadata(
        self,
        api_key_or_id: str,
        client_name: str,
        adapter_name: str,
        system_prompt_id: str | None = None,
        notes: str | None = None,
        allowed_user_ids: list | None = None,
        allowed_emails: list | None = None,
        adapter_manager=None
    ) -> bool:
        """Update editable metadata for an API key record."""
        try:
            key_doc = await self._resolve_key_doc(api_key_or_id)
            doc_id = str(key_doc["_id"])

            client_name = (client_name or "").strip()
            adapter_name = (adapter_name or "").strip()
            notes = notes.strip() if isinstance(notes, str) else notes
            system_prompt_id = system_prompt_id.strip() if isinstance(system_prompt_id, str) else system_prompt_id

            if not client_name:
                raise HTTPException(status_code=422, detail="client_name must be provided")
            if not adapter_name:
                raise HTTPException(status_code=422, detail="adapter_name must be provided")

            adapter_config = self._get_adapter_config(adapter_name, adapter_manager=adapter_manager)
            if not adapter_config:
                raise HTTPException(status_code=400, detail=f"Adapter '{adapter_name}' not found in configuration")

            if system_prompt_id:
                prompt_doc = await self.database.find_one("system_prompts", {"_id": system_prompt_id})
                if not prompt_doc:
                    raise HTTPException(status_code=404, detail="System prompt not found")

                existing_links = await self.database.find_many(
                    self.collection_name,
                    {"system_prompt_id": system_prompt_id},
                    limit=1000,
                    skip=0
                )
                for linked_key in existing_links:
                    linked_key_id = str(linked_key.get("_id")) if linked_key.get("_id") else None
                    if linked_key_id and linked_key_id != doc_id:
                        await self.database.update_one(
                            self.collection_name,
                            {"_id": linked_key_id},
                            {"$set": {"system_prompt_id": None}}
                        )

            next_notes = notes or None
            next_prompt_id = system_prompt_id or None
            next_allowed_user_ids = list(allowed_user_ids) if allowed_user_ids else None
            next_allowed_emails = _normalize_allowed_emails(allowed_emails)
            current_prompt_id = str(key_doc.get("system_prompt_id")) if key_doc.get("system_prompt_id") else None
            current_notes = key_doc.get("notes") or None
            current_allowed_user_ids = key_doc.get("allowed_user_ids") or None
            current_allowed_emails = _normalize_allowed_emails(key_doc.get("allowed_emails"))

            if (
                (key_doc.get("client_name") or "") == client_name and
                (key_doc.get("adapter_name") or "") == adapter_name and
                current_prompt_id == next_prompt_id and
                current_notes == next_notes and
                current_allowed_user_ids == next_allowed_user_ids and
                current_allowed_emails == next_allowed_emails
            ):
                return True

            return await self.database.update_one(
                self.collection_name,
                {"_id": doc_id},
                {"$set": {
                    "client_name": client_name,
                    "adapter_name": adapter_name,
                    "system_prompt_id": next_prompt_id,
                    "notes": next_notes,
                    "allowed_user_ids": next_allowed_user_ids,
                    "allowed_emails": next_allowed_emails,
                }}
            )
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error updating API key metadata: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error updating API key metadata: {e!s}")
    
    async def _find_by_raw_key(self, api_key: str) -> dict | None:
        """Resolve an API key document from a raw (plaintext) key value by its HMAC hash."""
        key_hash = hash_api_key_for_storage(api_key, self.config)
        return await self.database.find_one(self.collection_name, {"api_key_hash": key_hash})

    async def _resolve_key_doc(self, api_key_or_id: str) -> dict:
        """
        Resolve an API key document by _id first, then by raw api_key value.
        Returns the document or raises 404.
        """
        doc = await self.database.find_one(self.collection_name, {"_id": api_key_or_id})
        if not doc:
            doc = await self._find_by_raw_key(api_key_or_id)
        if not doc:
            raise HTTPException(status_code=404, detail="API key not found")
        return doc

    async def get_api_key_status_by_id(self, api_key_id: str) -> dict[str, Any]:
        """Get the full status of an API key by record _id or raw key value."""
        try:
            key_doc = await self.database.find_one(self.collection_name, {"_id": api_key_id})
            if not key_doc:
                key_doc = await self._find_by_raw_key(api_key_id)
            if not key_doc:
                return {
                    "exists": False, "active": False,
                    "adapter_name": None, "message": "API key does not exist"
                }
            system_prompt_info = None
            if key_doc.get("system_prompt_id"):
                system_prompt_info = {"id": str(key_doc["system_prompt_id"]), "exists": True}
            return {
                "exists": True,
                "id": str(key_doc["_id"]) if key_doc.get("_id") else None,
                "masked_key": _masked_key_display(key_doc),
                "active": bool(key_doc.get("active")),
                "adapter_name": key_doc.get("adapter_name"),
                "client_name": key_doc.get("client_name"),
                "created_at": key_doc.get("created_at"),
                "system_prompt": system_prompt_info,
                **self._serialize_expiration(key_doc),
            }
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error getting API key status by id: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error checking API key status: {e!s}")

    async def renew_api_key(
        self,
        api_key_or_id: str,
        expires_at: datetime | None = None,
        non_expiring: bool = False,
        expiration_justification: str | None = None,
    ) -> dict[str, Any]:
        """
        Renew an API key's expiration: an absolute new `expires_at`, or an approved
        non-expiring exception with justification.

        Returns a dict with the actor-facing before/after state for the caller to
        record as an audit event: {previous_expires_at, previous_expiration_policy,
        expires_at, expiration_policy, expiration_justification}.
        """
        key_doc = await self._resolve_key_doc(api_key_or_id)
        doc_id = str(key_doc["_id"])

        now = datetime.now(UTC)
        resolved_expires_at, expiration_policy, resolved_justification = self._resolve_expiration(
            expires_at, non_expiring, expiration_justification, now
        )

        previous_expires_at = key_doc.get("expires_at")
        if isinstance(previous_expires_at, datetime):
            previous_expires_at = previous_expires_at.timestamp()

        updated = await self.database.update_one(
            self.collection_name,
            {"_id": doc_id},
            {"$set": {
                "expires_at": resolved_expires_at,
                "expiration_policy": expiration_policy,
                "expiration_justification": resolved_justification,
            }}
        )
        if not updated:
            raise HTTPException(status_code=500, detail="Failed to renew API key")

        return {
            "id": doc_id,
            "previous_expires_at": previous_expires_at,
            "previous_expiration_policy": key_doc.get("expiration_policy"),
            "expires_at": resolved_expires_at.timestamp() if resolved_expires_at else None,
            "expiration_policy": expiration_policy,
            "expiration_justification": resolved_justification,
        }

    async def rename_api_key_by_id(self, api_key_id: str, new_api_key: str) -> bool:
        """Rename an API key identified by record _id or raw key value."""
        try:
            key_doc = await self._resolve_key_doc(api_key_id)
            doc_id = str(key_doc["_id"])
            existing = await self._find_by_raw_key(new_api_key)
            if existing:
                raise HTTPException(status_code=409, detail="New API key already exists")
            result = await self.database.update_one(
                self.collection_name, {"_id": doc_id},
                {"$set": {"api_key_hash": hash_api_key_for_storage(new_api_key, self.config), "key_suffix": new_api_key[-6:]}}
            )
            return result
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error renaming API key by id: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error renaming API key: {e!s}")

    async def deactivate_api_key_by_id(self, api_key_id: str) -> bool:
        """Deactivate an API key identified by record _id or raw key value."""
        try:
            key_doc = await self._resolve_key_doc(api_key_id)
            doc_id = str(key_doc["_id"])
            return await self.database.update_one(
                self.collection_name, {"_id": doc_id},
                {"$set": {"active": False}}
            )
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error deactivating API key by id: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error deactivating API key: {e!s}")

    async def activate_api_key_by_id(self, api_key_id: str) -> bool:
        """Activate an API key identified by record _id or raw key value."""
        try:
            key_doc = await self._resolve_key_doc(api_key_id)
            doc_id = str(key_doc["_id"])
            return await self.database.update_one(
                self.collection_name, {"_id": doc_id},
                {"$set": {"active": True}}
            )
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error activating API key by id: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error activating API key: {e!s}")

    async def delete_api_key_by_id(self, api_key_id: str) -> bool:
        """Delete an API key identified by record _id or raw key value."""
        try:
            key_doc = await self._resolve_key_doc(api_key_id)
            doc_id = str(key_doc["_id"])
            return await self.database.delete_one(self.collection_name, {"_id": doc_id})
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error deleting API key by id: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error deleting API key: {e!s}")

    async def rename_api_key(self, old_api_key: str, new_api_key: str) -> bool:
        """
        Rename an API key by updating its api_key value

        Args:
            old_api_key: The current API key to rename
            new_api_key: The new API key value

        Returns:
            True if successful, False otherwise

        Raises:
            HTTPException: If the new key already exists or the old key doesn't exist
        """
        try:
            # First check if the old API key exists
            old_key_doc = await self._find_by_raw_key(old_api_key)
            if not old_key_doc:
                masked_old_key = mask_api_key(old_api_key)
                logger.warning(f"Attempted to rename non-existent API key: {masked_old_key}")
                raise HTTPException(status_code=404, detail="Old API key not found")

            # Check if the new API key already exists
            new_key_doc = await self._find_by_raw_key(new_api_key)
            if new_key_doc:
                masked_new_key = mask_api_key(new_api_key)
                logger.warning(f"Attempted to rename to existing API key: {masked_new_key}")
                raise HTTPException(status_code=409, detail="New API key already exists")

            # Update the API key
            result = await self.database.update_one(
                self.collection_name,
                {"_id": str(old_key_doc.get("_id"))},
                {"$set": {"api_key_hash": hash_api_key_for_storage(new_api_key, self.config), "key_suffix": new_api_key[-6:]}}
            )

            if result:
                masked_old_key = mask_api_key(old_api_key)
                masked_new_key = mask_api_key(new_api_key)
                logger.debug(f"Renamed API key from {masked_old_key} to {masked_new_key}")

            return result

        except HTTPException:
            # Re-raise HTTP exceptions as-is
            raise
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error renaming API key: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error renaming API key: {e!s}")

    async def deactivate_api_key(self, api_key: str) -> bool:
        """
        Deactivate an API key

        Args:
            api_key: The API key to deactivate

        Returns:
            True if successful, False otherwise
        """
        try:
            key_doc = await self._find_by_raw_key(api_key)
            if not key_doc:
                return False
            return await self.database.update_one(
                self.collection_name,
                {"_id": str(key_doc.get("_id"))},
                {"$set": {"active": False}}
            )
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error deactivating API key: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error deactivating API key: {e!s}")

    async def delete_api_key(self, api_key: str) -> bool:
        """
        Delete an API key

        Args:
            api_key: The API key to delete

        Returns:
            True if successful, False otherwise
        """
        try:
            key_doc = await self._find_by_raw_key(api_key)
            if not key_doc:
                return False
            return await self.database.delete_one(self.collection_name, {"_id": str(key_doc.get("_id"))})
        except Exception as e:  # noqa: BLE001 - database-backend call (mongodb/sqlite); exception surface not fully known or stable across backends
            logger.error(f"Error deleting API key: {e!s}")
            raise HTTPException(status_code=500, detail=f"Error deleting API key: {e!s}")
    
    async def close(self) -> None:
        """Close the API key service (does not close shared database service)"""
        # Since database service might be shared, we don't close it
        # The service itself doesn't maintain any persistent connections beyond the database
        self._initialized = False
        self.api_keys_collection = None
