"""
Audit Service
=============

Unified audit service that provides a facade for storing audit trails
to different backends (Elasticsearch, SQLite, MongoDB).

This service follows the Strategy pattern to allow runtime selection
of the storage backend based on configuration.
"""

import logging
import ipaddress
from typing import Any, Optional, Union
from datetime import datetime

from .audit_storage_strategy import AuditStorageStrategy, AuditRecord
from .sqlite_audit_strategy import SQLiteAuditStrategy
from .mongodb_audit_strategy import MongoDBDAuditStrategy
from .postgres_audit_strategy import PostgresAuditStrategy
from .elasticsearch_audit_strategy import ElasticsearchAuditStrategy
from .admin_audit_storage_strategy import AdminAuditStorageStrategy, AdminAuditRecord
from .sqlite_admin_audit_strategy import SQLiteAdminAuditStrategy
from .mongodb_admin_audit_strategy import MongoDBAdminAuditStrategy
from .postgres_admin_audit_strategy import PostgresAdminAuditStrategy
from .elasticsearch_admin_audit_strategy import ElasticsearchAdminAuditStrategy
from utils.text_utils import mask_api_key
from utils.tls_utils import CertificateConfigurationError

logger = logging.getLogger(__name__)


class AuditService:
    """
    Unified audit service for conversation logging.

    This service provides a facade for storing audit records to different
    backends based on configuration.

    Configuration:
        internal_services.audit.enabled: Whether audit logging is enabled
        internal_services.audit.storage_backend: "elasticsearch", "sqlite", "mongodb", "postgres", or "database"
        internal_services.audit.collection_name: Name of the audit collection/table

    When storage_backend is "database", the service uses the same backend as
    configured in internal_services.backend.type (sqlite, mongodb, or postgres).
    """

    def __init__(self, config: dict[str, Any], database_service=None, api_key_service=None):
        """
        Initialize the audit service.

        Args:
            config: Application configuration dictionary
            database_service: Optional pre-initialized DatabaseService instance.
                             Used for sqlite and mongodb backends.
            api_key_service: Optional ApiKeyService instance. When provided,
                             log_conversation looks up the requesting key's
                             stable document id at write time (see
                             docs/roadmap/costs-by-api-key.md Phase 4) so
                             cost aggregation doesn't rely solely on a
                             6-character masked suffix. Never required —
                             audit logging degrades to masked-only when
                             absent or when the lookup fails.
        """
        self.config = config
        self._database_service = database_service
        self._api_key_service = api_key_service
        self._strategy: Optional[AuditStorageStrategy] = None
        self._admin_strategy: Optional[AdminAuditStorageStrategy] = None
        self._initialized = False

        # Get audit configuration
        audit_config = config.get('internal_services', {}).get('audit', {})
        self._enabled = audit_config.get('enabled', True)
        self._clear_on_startup = audit_config.get('clear_on_startup', False)

        # Admin events sub-configuration (opt-in)
        admin_cfg = audit_config.get('admin_events', {})
        self._admin_enabled = bool(admin_cfg.get('enabled', False))
        self._admin_clear_on_startup = bool(admin_cfg.get('clear_on_startup', False))

        # Get the inference provider from config (for default backend value)
        self._inference_provider = config.get('general', {}).get('inference_provider', 'ollama')

    def _resolve_storage_backend(self) -> str:
        """
        Resolve the storage backend type from configuration.

        Returns:
            The storage backend type: "elasticsearch", "sqlite", "mongodb", or "postgres"
        """
        audit_config = self.config.get('internal_services', {}).get('audit', {})
        storage_backend = audit_config.get('storage_backend', 'elasticsearch')

        # If "database", use the same backend as internal_services.backend.type
        if storage_backend == 'database':
            backend_type = self.config.get('internal_services', {}).get('backend', {}).get('type', 'sqlite')
            logger.debug(f"Audit storage_backend='database' resolved to '{backend_type}'")
            return backend_type

        return storage_backend

    def _create_strategy(self) -> AuditStorageStrategy:
        """
        Create the appropriate storage strategy based on configuration.

        Returns:
            AuditStorageStrategy instance
        """
        backend = self._resolve_storage_backend()

        if backend == 'elasticsearch':
            logger.debug("Using Elasticsearch for audit storage")
            return ElasticsearchAuditStrategy(self.config)
        elif backend == 'sqlite':
            logger.debug("Using SQLite for audit storage")
            return SQLiteAuditStrategy(self.config, self._database_service)
        elif backend == 'mongodb':
            logger.debug("Using MongoDB for audit storage")
            return MongoDBDAuditStrategy(self.config, self._database_service)
        elif backend == 'postgres':
            logger.debug("Using PostgreSQL for audit storage")
            return PostgresAuditStrategy(self.config, self._postgres_database_service())
        else:
            raise ValueError(f"Unsupported audit storage backend: {backend}")

    def _create_admin_strategy(self) -> AdminAuditStorageStrategy:
        """Create the admin-audit storage strategy on the same backend."""
        backend = self._resolve_storage_backend()

        if backend == 'elasticsearch':
            logger.debug("Using Elasticsearch for admin audit storage")
            return ElasticsearchAdminAuditStrategy(self.config)
        elif backend == 'sqlite':
            logger.debug("Using SQLite for admin audit storage")
            return SQLiteAdminAuditStrategy(self.config, self._database_service)
        elif backend == 'mongodb':
            logger.debug("Using MongoDB for admin audit storage")
            return MongoDBAdminAuditStrategy(self.config, self._database_service)
        elif backend == 'postgres':
            logger.debug("Using PostgreSQL for admin audit storage")
            return PostgresAdminAuditStrategy(self.config, self._postgres_database_service())
        else:
            raise ValueError(f"Unsupported admin audit storage backend: {backend}")

    def _postgres_database_service(self):
        """
        Return the shared database_service only if it's actually a Postgres backend.

        Audit storage_backend may be set to "postgres" explicitly even when
        internal_services.backend.type is sqlite/mongodb (i.e. not via the
        "database" alias). In that case self._database_service is the wrong
        backend type, so return None and let PostgresAuditStrategy construct
        its own dedicated PostgresService instead of writing audit records to
        the unrelated shared backend.
        """
        backend_type = self.config.get('internal_services', {}).get('backend', {}).get('type')
        return self._database_service if backend_type == 'postgres' else None

    async def initialize(self) -> None:
        """
        Initialize the audit service and its storage strategy.
        """
        if self._initialized:
            return

        if not self._enabled:
            logger.info("Audit service is disabled in configuration")
            self._initialized = True
            return

        try:
            self._strategy = self._create_strategy()
            await self._strategy.initialize()

            if self._strategy.is_initialized():
                logger.debug(f"Audit service initialized with {self._strategy.backend_name} backend")
                self._initialized = True

                # Clear audit logs if configured
                if self._clear_on_startup:
                    logger.warning("clear_on_startup is enabled - clearing all audit logs")
                    success = await self._strategy.clear()
                    if success:
                        logger.info("Audit logs cleared successfully on startup")
                    else:
                        logger.warning("Failed to clear audit logs on startup")
            else:
                logger.warning(f"Audit strategy {self._strategy.backend_name} failed to initialize")

        except CertificateConfigurationError:
            raise  # must stop startup: running on would silently drop the audit trail
        except Exception as e:  # noqa: BLE001 - pluggable audit backend init must not fail app startup
            logger.error(f"Failed to initialize audit service: {e}")
            # Don't fail the application if audit service fails
            self._initialized = True

        # Initialize admin-audit strategy if enabled (independent from conversation audit)
        if self._admin_enabled:
            try:
                self._admin_strategy = self._create_admin_strategy()
                await self._admin_strategy.initialize()
                if self._admin_strategy.is_initialized():
                    logger.debug(
                        f"Admin audit storage initialized with {self._admin_strategy.backend_name} backend"
                    )
                    if self._admin_clear_on_startup:
                        logger.warning(
                            "admin_events.clear_on_startup is enabled - clearing all admin audit logs"
                        )
                        success = await self._admin_strategy.clear()
                        if success:
                            logger.info("Admin audit logs cleared successfully on startup")
                        else:
                            logger.warning("Failed to clear admin audit logs on startup")
                else:
                    logger.warning(
                        f"Admin audit strategy {self._admin_strategy.backend_name} failed to initialize"
                    )
            except CertificateConfigurationError:
                await self.close()
                raise
            except Exception as e:  # noqa: BLE001 - pluggable audit backend init must not fail app startup
                logger.error(f"Failed to initialize admin audit storage: {e}")
                self._admin_strategy = None

    def _format_ip_address(self, ip: Optional[Union[str, list[str]]]) -> dict[str, Any]:
        """
        Convert a raw IP value (or list thereof) into structured IP metadata.

        Args:
            ip: IP address string or list of IP strings

        Returns:
            Dictionary with IP metadata
        """
        default_val = "unknown"
        default_metadata = {
            "address": default_val,
            "type": "unknown",
            "isLocal": False,
            "source": "unknown",
            "originalValue": ", ".join(ip) if isinstance(ip, list) else (ip or default_val)
        }

        ip_value: Optional[str] = None
        if isinstance(ip, list):
            ip_value = ip[0] if ip else None
        elif isinstance(ip, str):
            ip_value = ip

        if not ip_value:
            return default_metadata

        clean_ip = ip_value.strip()

        # Check for localhost variants
        if clean_ip in ("::1", "::ffff:127.0.0.1", "127.0.0.1") or clean_ip.startswith("::ffff:127."):
            return {
                "address": "localhost",
                "type": "local",
                "isLocal": True,
                "source": "direct",
                "originalValue": clean_ip
            }

        # Handle IPv4-mapped IPv6 addresses
        if clean_ip.startswith("::ffff:"):
            clean_ip = clean_ip[7:]
            ip_type = "ipv4"
        elif ":" in clean_ip:
            ip_type = "ipv6"
        else:
            ip_type = "ipv4"

        return {
            "address": clean_ip,
            "type": ip_type,
            "isLocal": self._is_local_ip(clean_ip),
            "source": "proxy" if isinstance(ip, list) else "direct",
            "originalValue": clean_ip
        }

    def _is_local_ip(self, ip: str) -> bool:
        """Determine if an IP address is local (private or loopback)."""
        try:
            return ipaddress.ip_address(ip).is_private or ipaddress.ip_address(ip).is_loopback
        except ValueError:
            return False

    def _detect_blocked_response(self, response: str, blocked: bool) -> bool:
        """
        Detect if a response indicates a blocked query.

        Args:
            response: The response text
            blocked: Explicit blocked flag

        Returns:
            True if the response appears to be blocked
        """
        if blocked:
            return True

        blocked_phrases = [
            "i cannot assist with that type of request",
            "i cannot assist with that request",
            "i'm unable to help with that",
            "i cannot help with that"
        ]

        return any(phrase in response.lower() for phrase in blocked_phrases)

    async def _resolve_api_key_id(self, api_key: str) -> Optional[str]:
        """
        Look up the raw API key's document id, for stable cost grouping.

        Best-effort: returns None (never raises) when no api_key_service was
        wired in, the key isn't found (e.g. it was deleted between the
        request being authorized and this write), or the lookup itself
        fails — audit logging must not break because of this.
        """
        if not self._api_key_service:
            return None
        try:
            key_doc = await self._api_key_service._find_by_raw_key(api_key)
            if key_doc and key_doc.get("_id") is not None:
                return str(key_doc["_id"])
        except Exception as e:  # noqa: BLE001 - best-effort lookup must not fail the audit record
            logger.warning(f"Failed to resolve API key id for audit record: {e}")
        return None

    async def log_conversation(
        self,
        query: str,
        response: str,
        ip: Optional[str] = None,
        provider: Optional[str] = None,
        blocked: bool = False,
        api_key: Optional[str] = None,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        adapter_name: Optional[str] = None,
        model: Optional[str] = None,
        usage: Optional[dict[str, Any]] = None
    ) -> None:
        """
        Log a conversation interaction to the configured audit backend.

        Args:
            query: The user's query
            response: The system's response
            ip: The IP address of the user
            provider: The provider used for the response
            blocked: Whether the query was blocked
            api_key: The API key used for the request
            session_id: The session ID for the conversation
            user_id: The user ID if available
            adapter_name: The name of the adapter used for this request
            model: The actual model used for this request
            usage: Optional token usage/cost dict (see LLMInferenceStep._record_usage)
        """
        if not self._enabled or not self._strategy or not self._strategy.is_initialized():
            return

        try:
            timestamp = datetime.now()
            ip_metadata = self._format_ip_address(ip)
            is_blocked = self._detect_blocked_response(response, blocked)

            # Use provided provider or fall back to the configured inference provider.
            used_provider = provider or self._inference_provider

            # Build API key metadata if provided (masked for security). The
            # stable "id" is best-effort: an extra lookup by the raw key
            # against the api_keys collection, so a rotated/renamed key or a
            # masked-suffix collision doesn't merge two different clients'
            # spend once this record is aggregated.
            api_key_data = None
            if api_key:
                api_key_data = {
                    "key": mask_api_key(api_key, show_last=True, num_chars=6),
                    "timestamp": timestamp.isoformat()
                }
                key_id = await self._resolve_api_key_id(api_key)
                if key_id:
                    api_key_data["id"] = key_id

            usage = usage or {}

            # Create audit record
            record = AuditRecord(
                timestamp=timestamp,
                query=query,
                response=response,
                provider=used_provider,
                blocked=is_blocked,
                ip=ip_metadata.get("address", "unknown"),
                ip_metadata=ip_metadata,
                api_key=api_key_data,
                session_id=session_id,
                user_id=user_id,
                adapter_name=adapter_name,
                model=model,
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                total_tokens=usage.get("total_tokens"),
                reasoning_tokens=usage.get("reasoning_tokens"),
                cached_prompt_tokens=usage.get("cached_prompt_tokens"),
                cost_usd=usage.get("cost_usd"),
                input_rate_per_1m=usage.get("input_rate_per_1m"),
                output_rate_per_1m=usage.get("output_rate_per_1m"),
                pricing_source=usage.get("pricing_source"),
                usage_unit=usage.get("usage_unit"),
                usage_quantity=usage.get("usage_quantity"),
                call_type=usage.get("call_type") or "chat",
            )

            # Store the record
            success = await self._strategy.store(record)

            if not success:
                logger.warning("Failed to store audit record")

        except Exception as e:  # noqa: BLE001 - best-effort audit logging must not fail the request
            logger.error(f"Error logging conversation to audit: {e}")
            # Don't fail the request if audit logging fails

    async def query_audit_logs(
        self,
        filters: Optional[dict[str, Any]] = None,
        limit: int = 100,
        offset: int = 0,
        sort_by: str = 'timestamp',
        sort_order: int = -1,
        search: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """
        Query audit logs with optional filters.

        Args:
            filters: Query criteria (e.g., {'session_id': 'abc', 'blocked': True})
            limit: Maximum number of records to return
            offset: Number of records to skip
            sort_by: Field to sort by (default: 'timestamp')
            sort_order: Sort direction (1=ascending, -1=descending)
            search: Free-text match, pushed down to the active backend's
                indexed query rather than requiring the caller to oversample
                and filter in Python.

        Returns:
            List of matching audit records
        """
        if not self._enabled or not self._strategy or not self._strategy.is_initialized():
            return []

        try:
            return await self._strategy.query(
                filters=filters or {},
                limit=limit,
                offset=offset,
                sort_by=sort_by,
                sort_order=sort_order,
                search=search,
            )
        except Exception as e:  # noqa: BLE001 - pluggable audit backend boundary, must fail safe with empty results
            logger.error(f"Error querying audit logs: {e}")
            return []

    _EMPTY_USAGE_AGGREGATE = {
        "totals": {
            "requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
            "cost_usd": 0.0, "unpriced_requests": 0, "unreported_requests": 0,
        },
        "series": [],
        "groups": [],
    }

    async def aggregate_usage(
        self,
        since: str,
        until: str,
        bucket: str = "day",
        group_by: str = "model",
        filters: Optional[dict[str, Any]] = None,
        limit_groups: int = 10,
    ) -> dict[str, Any]:
        """
        Aggregate token usage/cost for the Observability page. Always returns
        the zeroed skeleton (never raises) when audit is disabled or the
        active backend doesn't implement aggregation, so the route can 200
        with empty data instead of 500ing.
        """
        if not self._enabled or not self._strategy or not self._strategy.is_initialized():
            return dict(self._EMPTY_USAGE_AGGREGATE)
        try:
            return await self._strategy.aggregate_usage(
                since=since, until=until, bucket=bucket, group_by=group_by,
                filters=filters, limit_groups=limit_groups,
            )
        except NotImplementedError:
            logger.debug(f"aggregate_usage not implemented for backend {self._strategy.backend_name}")
            return dict(self._EMPTY_USAGE_AGGREGATE)
        except Exception:
            logger.exception("Error aggregating usage")
            return dict(self._EMPTY_USAGE_AGGREGATE)

    async def aggregate_usage_strict(self, **query: Any) -> dict[str, Any]:
        """
        Like aggregate_usage, for callers that must not mistake a failure for
        zero spend: raises when audit is unavailable, when the backend fails,
        and when it could answer for only part of the data.
        """
        if not self.chat_events_enabled:
            raise RuntimeError("Chat request audit is disabled or not initialized")
        result = await self._strategy.aggregate_usage(**query)
        if result.get("partial"):
            raise RuntimeError(f"{self._strategy.backend_name} returned a partial usage aggregate")
        return result

    async def log_admin_event(self, record: AdminAuditRecord) -> None:
        """
        Log a single admin/auth audit event.

        Errors never propagate — audit write failures must not break the
        underlying admin action.
        """
        if not self._admin_strategy or not self._admin_strategy.is_initialized():
            return

        try:
            success = await self._admin_strategy.store(record)
            if not success:
                logger.warning("Failed to store admin audit record")
        except Exception as e:  # noqa: BLE001 - best-effort audit logging must not fail the request
            logger.error(f"Error logging admin audit event: {e}")

    async def query_admin_events(
        self,
        filters: Optional[dict[str, Any]] = None,
        limit: int = 100,
        offset: int = 0,
        sort_by: str = 'timestamp',
        sort_order: int = -1,
        search: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Query stored admin audit events.

        `search` free-text matches, pushed down to the active backend's
        indexed query rather than requiring the caller to oversample and
        filter in Python.
        """
        if not self._admin_strategy or not self._admin_strategy.is_initialized():
            return []
        try:
            return await self._admin_strategy.query(
                filters=filters or {},
                limit=limit,
                offset=offset,
                sort_by=sort_by,
                sort_order=sort_order,
                search=search,
            )
        except Exception as e:  # noqa: BLE001 - pluggable audit backend boundary, must fail safe with empty results
            logger.error(f"Error querying admin audit events: {e}")
            return []

    async def close(self) -> None:
        """Close the audit service and its storage strategy."""
        if self._strategy:
            await self._strategy.close()
        if self._admin_strategy:
            await self._admin_strategy.close()
        self._initialized = False
        logger.debug("Audit service closed")

    @property
    def is_enabled(self) -> bool:
        """Check if audit service is enabled."""
        return self._enabled

    @property
    def chat_events_enabled(self) -> bool:
        """Check if chat-request auditing is enabled and initialized."""
        return bool(
            self._enabled
            and self._strategy is not None
            and self._strategy.is_initialized()
        )

    @property
    def admin_events_enabled(self) -> bool:
        """Check if admin-event auditing is enabled and initialized."""
        return bool(
            self._admin_enabled
            and self._admin_strategy is not None
            and self._admin_strategy.is_initialized()
        )

    @property
    def backend_name(self) -> str:
        """Get the name of the current storage backend."""
        if self._strategy:
            return self._strategy.backend_name
        return "none"
