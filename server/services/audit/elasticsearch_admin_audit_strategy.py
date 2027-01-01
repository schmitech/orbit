"""
Elasticsearch Admin Audit Storage Strategy
==========================================

Stores AdminAuditRecord documents into an Elasticsearch index
(default: `audit_admin_logs`) with explicit field mappings.
"""

import asyncio
import logging
import os
from typing import Any, ClassVar, Optional

from elasticsearch import AsyncElasticsearch
from elasticsearch.exceptions import ApiError
from utils.tls_utils import CertificateConfigurationError, certificate_error, elasticsearch_tls_options

from .admin_audit_storage_strategy import AdminAuditRecord, AdminAuditStorageStrategy
from .elasticsearch_audit_strategy import (
    CLIENT_KEYWORD_MAPPING,
    CONNECTION_TIMEOUT,
    IP_MAPPING,
    extract_client_ip,
    update_field_mappings,
)

logger = logging.getLogger(__name__)


class ElasticsearchAdminAuditStrategy(AdminAuditStorageStrategy):
    """Elasticsearch implementation of admin audit storage."""

    # Fields holding client-supplied values, mapped so that no value makes
    # Elasticsearch reject the record. Also applied to existing indexes.
    _CLIENT_FIELD_MAPPINGS: ClassVar[dict[str, Any]] = {
        "resource_id": CLIENT_KEYWORD_MAPPING,
        "actor_username": CLIENT_KEYWORD_MAPPING,
        "path": CLIENT_KEYWORD_MAPPING,
        "user_agent": CLIENT_KEYWORD_MAPPING,
        "ip": IP_MAPPING,
        "ip_chain": CLIENT_KEYWORD_MAPPING,
        "ip_metadata": {"properties": {"originalValue": CLIENT_KEYWORD_MAPPING}},
        # Only displayed, never searched. With dynamic mapping the first value of
        # a field sets its type, e.g. a date, and later values may not fit it.
        "request_summary": {"type": "object", "dynamic": False},
    }

    def __init__(self, config: dict[str, Any]):
        super().__init__(config)
        self._es_client: Optional[AsyncElasticsearch] = None
        admin_cfg = (
            config.get("internal_services", {})
            .get("audit", {})
            .get("admin_events", {})
        )
        self._index_name = admin_cfg.get("collection_name", "audit_admin_logs")

    async def initialize(self) -> None:
        if self._initialized:
            return

        es_config = self.config.get("internal_services", {}).get("elasticsearch", {})
        if not es_config.get("enabled", False):
            logger.warning("Elasticsearch is disabled in configuration")
            return

        username = os.environ.get("INTERNAL_SERVICES_ELASTICSEARCH_USERNAME")
        password = os.environ.get("INTERNAL_SERVICES_ELASTICSEARCH_PASSWORD")

        if not username or not password:
            logger.warning("Elasticsearch credentials not found in environment variables")
            return

        try:
            self._es_client = AsyncElasticsearch(
                es_config["node"],
                basic_auth=(username, password),
                **elasticsearch_tls_options(es_config),
                request_timeout=30,
                retry_on_timeout=True,
                max_retries=3,
                http_compress=True,
            )

            # The first request in _setup_index is also the connection test
            await self._setup_index()
            logger.debug("Connected to Elasticsearch for admin audit storage")
            self._initialized = True

        except CertificateConfigurationError:
            raise
        except asyncio.TimeoutError:
            logger.error("Elasticsearch connection timeout (admin audit)")
            self._es_client = None
        except Exception as e:
            untrusted = certificate_error(e, 'internal_services.elasticsearch', 'node')
            if untrusted:
                await self.close()
                raise untrusted from e
            logger.error(f"Failed to connect to Elasticsearch for admin audit: {e}")
            self._es_client = None

    async def _setup_index(self) -> None:
        if not self._es_client:
            return
        try:
            exists = await asyncio.wait_for(
                self._es_client.indices.exists(index=self._index_name), timeout=CONNECTION_TIMEOUT
            )
            if exists:
                logger.debug(f"Using existing admin audit index: {self._index_name}")
                await update_field_mappings(self._es_client, self._index_name, self._CLIENT_FIELD_MAPPINGS)
                return

            logger.debug(f"Creating admin audit index: {self._index_name}")
            await self._es_client.indices.create(
                index=self._index_name,
                settings={
                    "number_of_shards": 1,
                    "number_of_replicas": 0,
                    "refresh_interval": "1s",
                },
                mappings={
                    "properties": {
                        **self._CLIENT_FIELD_MAPPINGS,
                        "timestamp": {"type": "date"},
                        "event_type": {"type": "keyword"},
                        "action": {"type": "keyword"},
                        "resource_type": {"type": "keyword"},
                        "actor_type": {"type": "keyword"},
                        "actor_id": {"type": "keyword"},
                        "method": {"type": "keyword"},
                        "status_code": {"type": "integer"},
                        "success": {"type": "boolean"},
                        "ip_metadata": {
                            "properties": {
                                "type": {"type": "keyword"},
                                "isLocal": {"type": "boolean"},
                                "source": {"type": "keyword"},
                                "originalValue": CLIENT_KEYWORD_MAPPING,
                            }
                        },
                        "error_message": {"type": "text"},
                    }
                },
            )
            logger.debug(f"Created admin audit index: {self._index_name}")
        except Exception as e:
            logger.error(f"Failed to setup Elasticsearch admin audit index: {e}")
            raise

    async def store(self, record: AdminAuditRecord) -> bool:
        if not self._initialized or not self._es_client:
            logger.debug("Elasticsearch not available, skipping admin audit storage")
            return False

        try:
            if record.ip_metadata.get("type") == "local":
                ip_for_elastic = "127.0.0.1"
                ip_chain = None
            else:
                ip_for_elastic, ip_chain = extract_client_ip(record.ip)

            document = record.to_dict()
            document["ip"] = ip_for_elastic
            if ip_chain:
                document["ip_chain"] = ip_chain

            result = await self._es_client.index(
                index=self._index_name,
                document=document,
                refresh="wait_for",
            )
            logger.debug(f"Stored admin audit record in Elasticsearch: {result['_id']}")
            return True

        except ApiError as e:
            logger.error(f"Elasticsearch API error (admin audit): {e.info if hasattr(e, 'info') else e}")
            return False
        except Exception as e:  # noqa: BLE001 - elasticsearch client boundary beyond ApiError; audit write must fail safe
            logger.error(f"Failed to store admin audit record in Elasticsearch: {e}")
            return False

    # All admin-event search fields are mapped as "keyword" (exact-match), so
    # free-text search uses a case-insensitive wildcard (substring) query
    # rather than term/match. ip is mapped as the Elasticsearch "ip" type (no
    # substring queries), so ip_metadata's keyword-typed copy is used instead.
    _SEARCH_FIELDS = (
        "event_type", "action", "actor_username", "actor_id",
        "path", "resource_id", "resource_type", "ip_metadata.originalValue",
    )

    @staticmethod
    def _escape_wildcard(term: str) -> str:
        """Escape Lucene wildcard metacharacters so `search` is matched as a
        literal substring — otherwise a term containing `*`/`?` would be
        interpreted as a wildcard pattern instead of literal text."""
        return term.replace("\\", "\\\\").replace("*", "\\*").replace("?", "\\?")

    async def query(
        self,
        filters: dict[str, Any],
        limit: int = 100,
        offset: int = 0,
        sort_by: str = "timestamp",
        sort_order: int = -1,
        search: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        if not self._initialized or not self._es_client:
            return []

        try:
            must_clauses = []
            for key, value in filters.items():
                if isinstance(value, bool):
                    must_clauses.append({"term": {key: value}})
                elif isinstance(value, str):
                    must_clauses.append({"term": {key: value}})
                else:
                    must_clauses.append({"match": {key: value}})

            if search:
                pattern = f"*{self._escape_wildcard(search)}*"
                should_clauses = [
                    {"wildcard": {field: {"value": pattern, "case_insensitive": True}}}
                    for field in self._SEARCH_FIELDS
                ]
                must_clauses.append({"bool": {"should": should_clauses, "minimum_should_match": 1}})

            query = {"bool": {"must": must_clauses}} if must_clauses else {"match_all": {}}

            response = await self._es_client.search(
                index=self._index_name,
                query=query,
                sort=[{sort_by: {"order": "asc" if sort_order == 1 else "desc"}}],
                from_=offset,
                size=limit,
            )

            results = []
            for hit in response["hits"]["hits"]:
                doc = hit["_source"]
                doc["_id"] = hit["_id"]
                results.append(doc)
            return results

        except Exception as e:  # noqa: BLE001 - elasticsearch client boundary; audit query must fail safe
            logger.error(f"Failed to query admin audit records from Elasticsearch: {e}")
            return []

    async def clear(self) -> bool:
        if not self._initialized or not self._es_client:
            return False
        try:
            response = await self._es_client.delete_by_query(
                index=self._index_name,
                query={"match_all": {}},
                refresh=True,
            )
            deleted_count = response.get("deleted", 0)
            logger.info(
                f"Cleared {deleted_count} admin audit records from Elasticsearch index '{self._index_name}'"
            )
            return True
        except Exception as e:  # noqa: BLE001 - elasticsearch client boundary; audit clear must fail safe
            logger.error(f"Error clearing admin audit records from Elasticsearch: {e}")
            return False

    async def close(self) -> None:
        if self._es_client:
            try:
                await self._es_client.close()
                logger.info("Elasticsearch admin audit client closed")
            except Exception as e:  # noqa: BLE001 - elasticsearch client boundary; cleanup must not crash shutdown
                logger.error(f"Error closing Elasticsearch admin audit client: {e}")
        self._initialized = False
        self._es_client = None
