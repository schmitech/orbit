"""
Base HTTP retriever for intent-based HTTP datasources (Elasticsearch, Solr, REST APIs, etc.)

This base class provides HTTP transport and intent-based query translation for all HTTP-based
data sources, following the same architecture as IntentSQLRetriever but for HTTP endpoints.
"""

import logging
import traceback
import json
import asyncio
import httpx
from typing import Any, Optional
from abc import abstractmethod
from datetime import datetime
from pathlib import Path

from .base_retriever import BaseRetriever
from .intent_domain_components import IntentDomainComponentsMixin, record_intent_telemetry
from retrievers.implementations.intent.domain.response.table_renderer import TableRenderer
from retrievers.implementations.intent.template_processor import TemplateProcessor
from utils.async_utils import close_client
from services.intent_followup_state import store_last_turn

logger = logging.getLogger(__name__)


class IntentHTTPRetriever(IntentDomainComponentsMixin, BaseRetriever):
    """
    Unified base class for intent-based HTTP retrievers.

    This class combines intent functionality with HTTP operations, similar to how
    IntentSQLRetriever works for SQL databases. It provides:
    - HTTP client management with authentication
    - Vector store integration for template matching
    - Natural language to HTTP request translation
    - Response processing and formatting

    Subclasses should implement:
    - _execute_http_request: Execute the actual HTTP request
    - _format_http_response: Format the HTTP response
    - _process_http_template: Process template-specific HTTP configurations
    """

    def __init__(self, config: dict[str, Any], domain_adapter=None,
                 datasource: Any = None, **kwargs):
        """
        Initialize Intent HTTP retriever.

        Args:
            config: Configuration dictionary
            domain_adapter: Optional domain adapter
            datasource: Optional datasource instance
            **kwargs: Additional arguments
        """
        super().__init__(config=config, domain_adapter=domain_adapter, **kwargs)

        # Get intent-specific configuration from standardized key
        self.intent_config = config.get('adapter_config', {})

        # Context table format from capabilities section (None = default pipe-separated)
        self.context_format = config.get('capabilities', {}).get('context_format')

        # Override return_results from intent_config if specified (fixes default of 3 in parent class)
        if 'return_results' in self.intent_config:
            self.return_results = self.intent_config.get('return_results')
            logger.debug(f"Intent HTTP retriever: return_results set to {self.return_results} from adapter config")
        else:
            logger.debug(f"Intent HTTP retriever: using default return_results={self.return_results} from parent class")

        # Store configuration for vector store
        self.store_name = self.intent_config.get('store_name')
        if not self.store_name:
            raise ValueError("store_name is required in adapter configuration. Please specify a store from stores.yaml")
        self.store_manager = None

        # HTTP configuration
        self.base_url = self.intent_config.get('base_url')
        self.timeout = self.intent_config.get('timeout', 30)
        self.verify_ssl = self.intent_config.get('verify_ssl', True)
        self.auth_config = self.intent_config.get('auth', {})

        # HTTP client (will be initialized during initialize())
        self.http_client: Optional[httpx.AsyncClient] = None

        # Resolve once so the domain adapter's result-filtering threshold and this
        # retriever's template-matching threshold can never diverge on the same config key.
        self.confidence_threshold = self.intent_config.get('confidence_threshold', 0.1)
        self.followup_rewrite_ttl_seconds = self.intent_config.get('followup_rewrite_ttl_seconds', 300)

        # Create domain adapter if not provided
        if not domain_adapter:
            from adapters.factory import DocumentAdapterFactory
            adapter_type = self.intent_config.get('adapter_type', 'http')
            domain_adapter = DocumentAdapterFactory.create_adapter(
                adapter_type,
                domain_config_path=self.intent_config.get('domain_config_path'),
                template_library_path=self.intent_config.get('template_library_path'),
                confidence_threshold=self.confidence_threshold,
                config=self.intent_config
            )

        self.domain_adapter = domain_adapter

        # Intent-specific settings
        self.template_collection_name = self.intent_config.get('template_collection_name',
                                                               'intent_http_templates')
        self.max_templates = self.intent_config.get('max_templates', 5)

        # Debug configuration
        logger.info(f"IntentHTTPRetriever resolved confidence_threshold={self.confidence_threshold}")
        logger.debug(f"Intent HTTP config loaded - confidence_threshold: {self.confidence_threshold}, "
                          f"template_collection_name: {self.template_collection_name}, "
                          f"max_templates: {self.max_templates}")

        # Initialize service clients
        self.embedding_client = None
        self._embedding_reinit_lock = asyncio.Lock()
        self.inference_client = None
        self.template_store = None

        # Domain-aware components
        self.parameter_extractor = None
        self.response_generator = None
        self.template_reranker = None
        self.template_processor: Optional[TemplateProcessor] = None

    def _get_store_config(self) -> dict[str, Any]:
        """Get store configuration from stores.yaml based on store_name."""
        if not self.store_manager or not self.store_manager._config:
            raise ValueError(f"Store manager not initialized. Cannot retrieve store configuration for '{self.store_name}'")

        vector_stores = self.store_manager._config.get('vector_stores', {})

        if self.store_name not in vector_stores:
            raise ValueError(f"Store '{self.store_name}' not found in stores.yaml configuration")

        store_config = vector_stores[self.store_name]
        if not store_config.get('enabled', True):
            raise ValueError(f"Store '{self.store_name}' is disabled in stores.yaml configuration")

        connection_params = store_config.get('connection_params', {}).copy()
        connection_params['collection_name'] = self.template_collection_name

        return {
            'type': self.store_name,
            'connection_params': connection_params,
            'pool_size': store_config.get('pool_size', 5),
            'timeout': store_config.get('timeout', 30),
            'ephemeral': connection_params.get('ephemeral', False),
            'auto_cleanup': store_config.get('auto_cleanup', True)
        }

    def dump_results_to_file(self, results: Any, prefix: str = "http_results"):
        """
        Dump HTTP query results to a timestamped JSON file for debugging.
        Only executes when log level is DEBUG.

        Args:
            results: HTTP query results (list, dict, or any JSON-serializable data)
            prefix: File prefix (default: "http_results")
        """
        # Only dump to file if DEBUG logging is enabled
        if not logger.isEnabledFor(logging.DEBUG):
            return
        
        try:
            log_dir = Path("logs")
            log_dir.mkdir(exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            file_path = log_dir / f"{prefix}_{timestamp}.json"

            with open(file_path, 'w') as f:
                json.dump(results, f, indent=2, default=str)

            logger.debug(f"HTTP query results saved to {file_path}")
        except Exception as e:  # noqa: BLE001 - best-effort debug dump of query results
            logger.error(f"Failed to dump HTTP query results: {e}")

    async def initialize(self) -> None:
        """Initialize HTTP client and intent-specific features."""
        try:
            logger.debug(f"Initializing {self.__class__.__name__} for intent-based HTTP queries")

            # Initialize HTTP client
            await self._initialize_http_client()

            # Initialize embedding client
            await self._initialize_embedding_client()

            # Initialize inference client
            await self._initialize_inference_client()

            # Initialize vector store for template storage
            await self._initialize_vector_store()

            # Load templates into vector store
            await self._load_templates()

            self._rebuild_domain_components()

            logger.debug(f"{self.__class__.__name__} initialization complete")

        except Exception as e:
            # Cleanup HTTP client on partial initialization failure
            if hasattr(self, 'http_client') and self.http_client:
                try:
                    await self.http_client.aclose()
                except Exception:  # noqa: BLE001 - best-effort HTTP client close during cleanup
                    pass
                self.http_client = None
            logger.error(f"Failed to initialize {self.__class__.__name__}: {e}")
            logger.error(traceback.format_exc())
            raise

    async def _initialize_http_client(self):
        """Initialize HTTP client with authentication and SSL settings."""
        if not self.base_url:
            logger.debug("Skipping generic HTTP client initialization because base_url is not configured")
            return

        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'ORBIT-Intent-Retriever/1.0'
        }

        # Add authentication headers
        auth_headers = self._build_auth_headers()
        headers.update(auth_headers)

        # Create HTTP client with connection pooling
        self.http_client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=self.timeout,
            verify=self.verify_ssl,
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10)
        )

        logger.info(f"HTTP client initialized for base URL: {self.base_url}")

    def _build_auth_headers(self, template: Optional[dict] = None) -> dict[str, str]:
        """
        Build authentication headers based on configuration.

        Supports: basic_auth, api_key, bearer_token
        """
        headers = {}
        auth_type = self.auth_config.get('type', 'none')

        if auth_type == 'basic_auth':
            import os
            import base64
            username_env = self.auth_config.get('username_env', 'HTTP_USERNAME')
            password_env = self.auth_config.get('password_env', 'HTTP_PASSWORD')

            username = os.getenv(username_env)
            password = os.getenv(password_env)

            if username and password:
                credentials = f"{username}:{password}"
                encoded = base64.b64encode(credentials.encode()).decode()
                headers['Authorization'] = f'Basic {encoded}'

        elif auth_type == 'api_key':
            import os
            api_key_env = self.auth_config.get('api_key_env', 'HTTP_API_KEY')
            api_key = os.getenv(api_key_env)
            header_name = self.auth_config.get('header_name', 'X-API-Key')
            if api_key:
                headers[header_name] = api_key

        elif auth_type == 'bearer_token':
            import os
            token_env = self.auth_config.get('token_env', 'HTTP_TOKEN')
            token = os.getenv(token_env)
            if token:
                headers['Authorization'] = f'Bearer {token}'

        return headers

    async def _initialize_embedding_client(self):
        """Initialize embedding client with fallback support."""
        embedding_provider = self.config.get('embedding', {}).get('provider')

        # Store for re-initialization if client is closed by cache cleanup
        self._embedding_provider = embedding_provider

        from embeddings.base import EmbeddingServiceFactory

        try:
            if embedding_provider:
                self.embedding_client = EmbeddingServiceFactory.create_embedding_service(
                    self.config, embedding_provider)
            else:
                self.embedding_client = EmbeddingServiceFactory.create_embedding_service(self.config)
            self._owns_embedding_client = False

            logger.debug(
                f"[EmbeddingTrace] HTTP adapter embedding client resolved: "
                f"provider={embedding_provider}, "
                f"service_class={self.embedding_client.__class__.__name__}, "
                f"model={getattr(self.embedding_client, 'model', 'N/A')}, "
                f"dimensions={getattr(self.embedding_client, 'dimensions', 'N/A')}"
            )

            if not self.embedding_client.initialized:
                await self.embedding_client.initialize()
                logger.debug(f"Successfully initialized {embedding_provider} embedding provider")
            else:
                logger.debug("Embedding service already initialized, skipping initialization")

        except Exception as e:  # noqa: BLE001 - embedding-provider init boundary, falls back to Ollama
            logger.warning(f"Failed to initialize {embedding_provider}: {e}")
            logger.info("Falling back to Ollama embedding provider")

            try:
                self._embedding_provider = 'ollama'
                self.embedding_client = EmbeddingServiceFactory.create_embedding_service(
                    self.config, 'ollama')
                self._owns_embedding_client = False
                if not self.embedding_client.initialized:
                    await self.embedding_client.initialize()
                    logger.debug("Successfully initialized Ollama fallback embedding provider")
            except Exception as fallback_error:  # noqa: BLE001 - embedding-provider init boundary, last-resort failure
                logger.error(f"Failed to initialize fallback embedding provider: {fallback_error}")
                raise Exception("Unable to initialize any embedding provider")

    async def _ensure_embedding_client_valid(self) -> bool:
        """
        Ensure the embedding client is valid and ready for use.

        If the underlying client was closed (e.g., by cache cleanup of another adapter),
        re-initialize the embedding service. Uses an asyncio lock to prevent concurrent
        re-initialization races.

        Returns:
            True if the client is valid, False if re-initialization failed
        """
        # Quick check without lock
        if self.embedding_client is not None and not self._is_embedding_client_closed():
            return True

        async with self._embedding_reinit_lock:
            # Re-check under lock
            if self.embedding_client is not None and not self._is_embedding_client_closed():
                return True

            if self.embedding_client is None:
                logger.warning("HTTP intent retriever embedding client is None, reinitializing...")
                await self._initialize_embedding_client()
                return self.embedding_client is not None

            # Client was closed, re-initialize
            provider = getattr(self, '_embedding_provider', None) or 'unknown'
            logger.warning(
                f"HTTP intent retriever's {provider} embedding client was closed "
                f"(likely by cache cleanup of another adapter). Reinitializing..."
            )

            from embeddings.base import EmbeddingServiceFactory

            try:
                provider_to_use = self._embedding_provider or self.config.get('embedding', {}).get('provider', 'ollama')
                factory_instances = EmbeddingServiceFactory.get_cached_instances()
                keys_to_remove = [k for k in factory_instances.keys() if k.startswith(f"{provider_to_use}:")]
                if keys_to_remove:
                    with EmbeddingServiceFactory._get_lock():
                        for key in keys_to_remove:
                            if key in EmbeddingServiceFactory._instances:
                                del EmbeddingServiceFactory._instances[key]

                self.embedding_client = EmbeddingServiceFactory.create_embedding_service(
                    self.config, provider_to_use
                )

                if not self.embedding_client.initialized:
                    await self.embedding_client.initialize()

                logger.info(f"Successfully reinitialized {provider_to_use} embedding client for HTTP intent retriever")
                return True

            except Exception as e:  # noqa: BLE001 - embedding-client reinit against arbitrary provider, must return False not crash
                logger.error(f"Failed to reinitialize embedding client: {e}")
                return False

    def _is_embedding_client_closed(self) -> bool:
        """Check if the embedding client's underlying connection was closed."""
        if self.embedding_client is None:
            return True

        # Google/Gemini embedding services use a lazily-created _genai_client and
        # inherit an unused ProviderAIService.client attribute that stays None.
        if hasattr(self.embedding_client, '_genai_client'):
            return False

        # Services that manage their own session (e.g. Voyage, OpenRouter)
        # use self.session instead of self.client — check that first
        if hasattr(self.embedding_client, 'session') and self.embedding_client.session is not None:
            return False

        # Services with a session_manager (e.g. Jina) handle their own lifecycle
        if hasattr(self.embedding_client, 'session_manager'):
            return False

        # For SDK-based services, client=None means the connection was closed
        return (
            hasattr(self.embedding_client, 'client') and
            self.embedding_client.client is None
        )

    async def _initialize_inference_client(self):
        """Initialize inference client with adapter-specific override support."""
        from inference.pipeline.providers import UnifiedProviderFactory as ProviderFactory

        inference_provider = self.config.get('inference_provider')

        if inference_provider:
            logger.debug(f"Using adapter-specific inference provider: {inference_provider}")
            self.inference_client = ProviderFactory.create_provider_by_name(
                inference_provider, self.config)
        else:
            logger.debug("Using default inference provider from config")
            self.inference_client = ProviderFactory.create_provider(self.config)

        await self.inference_client.initialize()

    async def _initialize_vector_store(self):
        """Initialize vector store for template storage using the StoreManager."""
        try:
            from vector_stores.base.store_manager import StoreManager
            from vector_stores.services.template_embedding_store import TemplateEmbeddingStore

            if not self.store_manager:
                self.store_manager = StoreManager()
                if hasattr(self.config, 'get') and self.config.get('stores'):
                    self.store_manager._config = self.config.get('stores', {})
                else:
                    import yaml
                    from pathlib import Path
                    stores_config_path = Path('config/stores.yaml')
                    if stores_config_path.exists():
                        with open(stores_config_path, 'r') as f:
                            self.store_manager._config = yaml.safe_load(f)
                    else:
                        raise ValueError("stores.yaml configuration file not found")

            store_config = self._get_store_config()

            logger.debug(f"Using store '{self.store_name}' with type '{store_config.get('type', 'chroma')}'")

            self.template_store = TemplateEmbeddingStore(
                store_name=f'intent_http_templates_{self.store_name}',
                store_type=store_config.get('type', 'chroma'),
                collection_name=self.template_collection_name,
                config=store_config.get('connection_params', {}),
                store_manager=self.store_manager
            )

            if hasattr(self.template_store, 'initialize'):
                await self.template_store.initialize()

            # Clear existing templates if they have wrong dimensions
            try:
                test_embedding = await self.embedding_client.embed_query("test")
                expected_dim = len(test_embedding) if test_embedding else 768
                logger.debug(f"Expected embedding dimension from current client: {expected_dim}")

                stats = await self.template_store.get_statistics()
                existing_dim = stats.get('collection_metadata', {}).get('dimension')

                if existing_dim and existing_dim != expected_dim:
                    logger.warning(f"Existing collection has wrong dimension ({existing_dim}), "
                                 f"expected {expected_dim}, recreating collection")

                    if hasattr(self.template_store, '_vector_store'):
                        vector_store = self.template_store._vector_store
                        collection_name = self.template_store.collection_name

                        if await vector_store.collection_exists(collection_name):
                            await vector_store.delete_collection(collection_name)
                            logger.info(f"Deleted collection {collection_name}")

                        await vector_store.create_collection(collection_name, dimension=expected_dim)
                        logger.info(f"Recreated collection {collection_name} with dimension {expected_dim}")

            except Exception as e:  # noqa: BLE001 - vector-store collection maintenance boundary
                logger.warning(f"Could not check/clear collection dimensions: {e}")

            # Set the embedding client
            if hasattr(self.template_store, 'set_embedding_client'):
                self.template_store.set_embedding_client(self.embedding_client)

            logger.debug(f"Initialized vector store for template collection: {self.template_collection_name}")

        except ImportError as e:
            logger.error(f"Vector store system not available: {e}")
            raise Exception("Intent adapter requires vector store support") from e
        except Exception as e:
            logger.error(f"Error initializing vector store: {e}")
            raise Exception(f"Intent adapter requires a properly configured vector store. "
                          f"Failed to initialize store '{self.store_name}'.") from e

    async def _load_templates(self):
        """Load HTTP templates from the adapter into vector store."""
        try:
            if not self.template_store:
                logger.warning("Template store not initialized, skipping template loading")
                return

            templates = self.domain_adapter.get_all_templates()

            if not templates:
                logger.warning("No templates found in template library")
                return

            logger.debug(f"Loading {len(templates)} templates into vector store")

            force_reload = self.intent_config.get('force_reload_templates', False)
            reload_on_start = self.intent_config.get('reload_templates_on_start', True)

            # Check if we should reload
            dimension_changed = False
            try:
                stats = await self.template_store.get_statistics()
                existing_dim = stats.get('collection_metadata', {}).get('dimension')
                test_embedding = await self.embedding_client.embed_query("test")
                expected_dim = len(test_embedding) if test_embedding else 768
                if existing_dim and existing_dim != expected_dim:
                    dimension_changed = True
                    logger.info(f"Dimension changed from {existing_dim} to {expected_dim}, forcing reload")
            except Exception:  # noqa: BLE001 - best-effort dimension check against vector store
                pass

            if not force_reload and not reload_on_start and not dimension_changed:
                try:
                    stats = await self.template_store.get_statistics()
                    existing_count = stats.get('total_templates', 0)
                    if existing_count > 0:
                        logger.debug(f"Found {existing_count} existing templates, skipping reload")
                        return
                except Exception:  # noqa: BLE001 - best-effort existing-template count check
                    pass

            # Build per-example vector entries: (vector_id, template, embedding_text)
            # Each nl_example gets its own vector for precise matching
            vector_entries = []
            for template in templates:
                if not isinstance(template, dict):
                    continue

                template_id = template.get('id')
                if not template_id:
                    continue

                for embedding_text, suffix in self._create_example_embedding_texts(template):
                    vector_id = f"{template_id}::{suffix}"
                    vector_entries.append((vector_id, template, embedding_text))

            embedding_texts = [entry[2] for entry in vector_entries]

            # Batch generate embeddings
            embeddings = []
            if embedding_texts:
                try:
                    logger.info(f"Generating embeddings for {len(embedding_texts)} templates in batch...")
                    logger.debug(
                        f"[EmbeddingTrace] embed_documents call: "
                        f"provider={self._embedding_provider}, "
                        f"service={self.embedding_client.__class__.__name__}, "
                        f"model={getattr(self.embedding_client, 'model', 'N/A')}, "
                        f"num_texts={len(embedding_texts)}"
                    )
                    usage_sink = {}
                    if hasattr(self.embedding_client, "embed_documents_tracked"):
                        embeddings = await self.embedding_client.embed_documents_tracked(
                            embedding_texts, usage_sink=usage_sink
                        )
                    else:
                        embeddings = await self.embedding_client.embed_documents(embedding_texts)
                    await self.audit_embedding_usage(
                        usage_sink, "[intent template indexing]"
                    )
                    logger.info(f"Successfully generated {len(embeddings)} embeddings")
                    if embeddings:
                        logger.debug(
                            f"[EmbeddingTrace] embed_documents result: "
                            f"count={len(embeddings)}, dims={len(embeddings[0]) if embeddings[0] else 0}"
                        )
                except Exception as e:  # noqa: BLE001 - batch embedding generation against arbitrary embedding client
                    logger.error(f"Failed to batch generate embeddings: {e}")
                    logger.info("Falling back to individual embedding generation...")
                    for text in embedding_texts:
                        try:
                            usage_sink = {}
                            if hasattr(self.embedding_client, "embed_query_tracked"):
                                embedding = await self.embedding_client.embed_query_tracked(
                                    text, usage_sink=usage_sink
                                )
                            else:
                                embedding = await self.embedding_client.embed_query(text)
                            await self.audit_embedding_usage(
                                usage_sink, "[intent template indexing]"
                            )
                            embeddings.append(embedding)
                        except Exception as e2:  # noqa: BLE001 - per-item embedding fallback, must not abort the batch
                            logger.error(f"Failed to generate embedding: {e2}")
                            embeddings.append(None)

            # Prepare templates with embeddings
            templates_with_embeddings = []
            for (vector_id, template, _), embedding in zip(vector_entries, embeddings):
                if embedding:
                    # Store the appropriate template field based on type
                    template_field = template.get('query_dsl') or template.get('http_request') or template.get('endpoint_template', '')
                    template_data = {
                        'query_dsl': template_field,  # Generic field for any HTTP template
                        'description': template.get('description', ''),
                        'category': template.get('category', 'general'),
                        'parameters': template.get('parameters', []),
                        'examples': template.get('nl_examples', [])
                    }
                    templates_with_embeddings.append((vector_id, template_data, embedding))

            # Batch add templates
            if templates_with_embeddings:
                try:
                    logger.debug(f"Adding {len(templates_with_embeddings)} templates with embeddings to store")
                    results = await self.template_store.batch_add_templates(templates_with_embeddings)
                    loaded_count = sum(1 for success in results.values() if success)
                    logger.info(f"Successfully loaded {loaded_count} templates into vector store")

                    try:
                        post_stats = await self.template_store.get_statistics()
                        logger.debug(f"Vector store now contains {post_stats.get('total_templates', 0)} templates")
                    except Exception as e:  # noqa: BLE001 - best-effort post-load stats logging
                        logger.debug(f"Could not get post-load stats: {e}")

                except Exception as e:  # noqa: BLE001 - template-store write boundary
                    logger.error(f"Failed to add templates to store: {e}")
                    logger.error(traceback.format_exc())

        except Exception as e:  # noqa: BLE001 - top-level template-loading boundary, must not crash startup
            logger.error(f"Error loading templates: {e}")
            logger.error(traceback.format_exc())

    async def reload_templates(self) -> dict[str, Any]:
        """
        Reload templates from YAML files and re-index in vector store.

        This method:
        1. Reloads the domain adapter to re-read YAML template files from disk
        2. Clears existing templates from the vector store collection
        3. Re-embeds and re-indexes all templates

        Returns:
            Summary dict with templates_loaded count and other details
        """
        try:
            logger.info(f"Reloading templates for collection '{self.template_collection_name}'...")

            # 1. Reload domain adapter to pick up YAML changes
            from adapters.factory import DocumentAdapterFactory
            adapter_type = self.intent_config.get('adapter_type', 'http')
            self.domain_adapter = DocumentAdapterFactory.create_adapter(
                adapter_type,
                domain_config_path=self.intent_config.get('domain_config_path'),
                template_library_path=self.intent_config.get('template_library_path'),
                confidence_threshold=self.confidence_threshold,
                config=self.intent_config
            )

            self._rebuild_domain_components()

            # 2. Clear existing templates from vector store
            if self.template_store:
                await self.template_store.clear_all_templates()
                logger.info(f"Cleared existing templates from collection '{self.template_collection_name}'")

            # 3. Re-load templates (re-embed and re-index)
            await self._load_templates()

            # 4. Get stats and return summary
            stats = await self.template_store.get_statistics() if self.template_store else {}
            templates_loaded = stats.get('total_templates', 0)

            logger.info(f"Template reload complete: {templates_loaded} templates loaded into '{self.template_collection_name}'")

            return {
                "templates_loaded": templates_loaded,
                "collection_name": self.template_collection_name,
                "template_library_path": self.intent_config.get('template_library_path'),
                "domain_config_path": self.intent_config.get('domain_config_path')
            }

        except Exception as e:
            logger.error(f"Error reloading templates: {e}")
            logger.error(traceback.format_exc())
            raise

    def _create_embedding_text(self, template: dict[str, Any]) -> str:
        """Create text for embedding from template."""
        tags = template.get('tags', [])
        string_tags = [tag for tag in tags if isinstance(tag, str)]

        parts = [
            template.get('description', ''),
            ' '.join(template.get('nl_examples', [])),
            ' '.join(string_tags)
        ]

        param_names = [p.get('name', '').replace('_', ' ') for p in template.get('parameters', []) if p.get('name')]
        parts.extend(param_names)

        if 'semantic_tags' in template:
            tags = template['semantic_tags']
            parts.append(tags.get('action', ''))
            primary_entity = tags.get('primary_entity', '')
            parts.append(primary_entity)
            if tags.get('secondary_entity'):
                parts.append(tags['secondary_entity'])
            parts.extend(tags.get('qualifiers', []))

            domain_config = self.domain_adapter.get_domain_config()
            if domain_config and primary_entity:
                vocabulary = domain_config.get('vocabulary', {})
                entity_synonyms = vocabulary.get('entity_synonyms', {})
                if primary_entity in entity_synonyms:
                    parts.extend(entity_synonyms[primary_entity])

        return ' '.join(filter(None, parts))

    def _create_example_embedding_texts(self, template: dict[str, Any]) -> list[tuple[str, str]]:
        """
        Create per-example embedding texts for a template.

        Instead of one large blob per template, each nl_example gets its own
        focused embedding combined with short context (description + primary entity).
        This dramatically improves match precision — exact nl_example queries
        score 0.9+ instead of ~0.65 with the concatenated blob approach.

        Returns:
            List of (embedding_text, id_suffix) tuples.
            The id_suffix is used to create unique vector IDs: "{template_id}::{suffix}".
        """
        description = template.get('description', '')
        nl_examples = template.get('nl_examples', [])

        # Build short context: description + primary entity + action
        context_parts = [description]
        if 'semantic_tags' in template:
            sem = template['semantic_tags']
            if sem.get('primary_entity'):
                context_parts.append(sem['primary_entity'])
            if sem.get('action'):
                context_parts.append(sem['action'])
        context = ' '.join(filter(None, context_parts))

        texts = []
        for i, example in enumerate(nl_examples):
            if example and example.strip():
                texts.append((f"{example} {context}", f"ex{i}"))

        if not texts:
            # Fallback: templates without nl_examples use the full blob
            texts.append((self._create_embedding_text(template), "desc"))

        return texts

    async def get_relevant_context(self, query: str, api_key: Optional[str] = None,
                                   collection_name: Optional[str] = None,
                                   **kwargs) -> list[dict[str, Any]]:
        """Process a natural language query using intent-based HTTP translation,
        then record match-outcome metrics and misses for observability."""
        result = await self._get_relevant_context_impl(
            query, api_key=api_key, collection_name=collection_name, **kwargs
        )
        record_intent_telemetry(self, query, result)
        return result

    async def _get_relevant_context_impl(self, query: str, api_key: Optional[str] = None,
                                   collection_name: Optional[str] = None,
                                   **kwargs) -> list[dict[str, Any]]:
        """Process a natural language query using intent-based HTTP translation."""
        cancel_event = kwargs.pop('cancel_event', None)

        try:
            logger.debug(f"Processing intent query: {query}")

            # Check cancellation before starting
            if cancel_event and cancel_event.is_set():
                logger.debug("Intent HTTP query cancelled before template search")
                return []

            # Find best matching templates
            templates = await self._find_best_templates(
                query, usage_sink=kwargs.get("usage_sink")
            )

            if not templates:
                logger.warning("No matching templates found")
                return [{
                    "content": "I couldn't find a matching query pattern for your request.",
                    "metadata": {"source": "intent_http", "error": "no_matching_template"},
                    "confidence": 0.0
                }]

            # Rerank templates using domain-specific rules
            if self.template_reranker:
                templates = self.template_reranker.rerank_templates(templates, query)

            # Track template attempts for logging
            template_attempts = []
            failed_templates = []

            # Try templates in order of relevance
            for template_info in templates:
                # Check cancellation between template attempts
                if cancel_event and cancel_event.is_set():
                    logger.debug("Intent HTTP query cancelled during template iteration")
                    return []

                template = template_info['template']
                similarity = template_info['similarity']
                template_id = template.get('id', 'unknown')

                if similarity < self.confidence_threshold:
                    continue

                template_attempts.append(template_id)
                logger.debug(f"Attempting template: {template_id} (similarity: {similarity:.2%})")

                # Extract parameters
                if self.parameter_extractor:
                    parameters = await self.parameter_extractor.extract_parameters(query, template)
                    validation_errors = self.parameter_extractor.validate_parameters(parameters)
                    if validation_errors:
                        logger.warning(f"Template {template_id} parameter validation failed: {validation_errors}")
                        failed_templates.append((template_id, f"Parameter validation failed: {validation_errors}"))
                        continue
                else:
                    parameters = await self._extract_parameters(query, template)

                # Skip template if any required parameter is still missing after
                # extraction — otherwise this falls through to a live HTTP/GraphQL
                # call with an unfilled placeholder, which the remote API rejects
                # anyway (see e.g. "Unsubstituted template variables" /
                # "Variable ... of required type ... was not provided").
                missing_required = [
                    p['name'] for p in template.get('parameters', [])
                    if p.get('required', False)
                    and (p['name'] not in parameters or parameters[p['name']] is None)
                ]
                if missing_required:
                    logger.debug(
                        "Template %s missing required params %s, trying next candidate",
                        template_id, missing_required,
                    )
                    failed_templates.append((template_id, f"Missing required params: {missing_required}"))
                    continue

                # Execute template
                results, error = await self._execute_template(template, parameters)

                if error:
                    logger.warning(f"Template {template_id} execution failed: {error}")
                    failed_templates.append((template_id, error))
                    continue

                # Dump results to file for debugging
                if results:
                    result_count = len(results) if isinstance(results, list) else 1
                    logger.debug(f"Template {template_id} succeeded! HTTP query returned {result_count} result(s)")
                    
                    # Log summary if previous templates failed
                    if failed_templates:
                        failed_list = ", ".join([f"{tid} ({err[:50]}...)" if len(err) > 50 else f"{tid} ({err})" 
                                                for tid, err in failed_templates])
                        logger.info(f"Template retry summary: {len(failed_templates)} template(s) failed before success: {failed_list}")
                    
                    self.dump_results_to_file(results, prefix=f"http_{template.get('id', 'unknown')}")

                # Note: Intent-based retrievers should pass ALL results to the LLM
                # The return_results limit is for similarity-based retrievers, not intent queries
                # where the template already controls result limits (e.g., LIMIT in SQL, GraphQL limits)

                # Format response using domain-aware generator
                if self.response_generator:
                    formatted_data = self.response_generator.format_response_data(results, template)

                    content_parts = []
                    if formatted_data.get("message"):
                        content_parts.append(formatted_data["message"])

                    if formatted_data.get("summary"):
                        content_parts.append(formatted_data["summary"])
                    elif formatted_data.get("table") and formatted_data["table"].get("rows"):
                        table_data = formatted_data["table"]
                        columns = table_data["columns"]
                        rows = table_data["rows"]  # Include ALL rows for complete LLM context

                        table_text = TableRenderer.render(columns, rows, format=self.context_format)

                        content_parts.append(f"Found {formatted_data['result_count']} results:\n{table_text}")

                    if not content_parts:
                        content_parts.append(f"Query executed successfully. Found {len(results)} results.")

                    content = "\n\n".join(content_parts)
                    
                    logger.debug(f"Generated content for LLM context (length: {len(content)}):\n{content}")

                    self._store_followup_turn(kwargs.get('session_id'), query, template.get('id'), parameters)
                    return [{
                        "content": content,
                        "metadata": {
                            "source": "intent_http",
                            "template_id": template.get('id'),
                            "query_intent": template.get('description', ''),
                            "parameters_used": parameters,
                            "formatted_data": formatted_data,
                            "similarity": similarity,
                            "bundled_row_count": len(results),
                            "result_count": len(results),
                            "domain_aware": True,
                            "failed_templates": [{"template_id": tid, "error": err} for tid, err in failed_templates] if failed_templates else None
                        },
                        "confidence": similarity
                    }]
                else:
                    formatted_results = self._format_http_results(
                        results, template, parameters, similarity)
                    if formatted_results:
                        self._store_followup_turn(kwargs.get('session_id'), query, template.get('id'), parameters)
                        return formatted_results

            # All templates failed - log summary
            if failed_templates:
                failed_summary = "; ".join([f"{tid}: {err[:100]}" for tid, err in failed_templates])
                logger.warning(f"All {len(template_attempts)} template(s) failed. Attempted: {', '.join(template_attempts)}. Errors: {failed_summary}")

            # template_attempts only ever gains an entry once a candidate clears
            # confidence_threshold (see the `continue` above, before the
            # append) — an empty list here means every candidate scored below
            # threshold, not that extraction was attempted and failed.
            if not template_attempts:
                return [{
                    "content": "I found potential matches but none met the confidence threshold.",
                    "metadata": {
                        "source": "intent_http",
                        "error": "below_threshold",
                        "candidates": [
                            {"template_id": t['template'].get('id'), "similarity": t['similarity']}
                            for t in templates[:5]
                        ],
                    },
                    "confidence": 0.0
                }]

            return [{
                "content": "I found potential matches but couldn't extract the required information.",
                "metadata": {
                    "source": "intent_http",
                    "error": "parameter_extraction_failed",
                    "attempted_templates": template_attempts,
                    "failed_templates": [{"template_id": tid, "error": err} for tid, err in failed_templates] if failed_templates else None,
                    "candidates": [{"template_id": tid} for tid in template_attempts],
                },
                "confidence": 0.0
            }]

        except Exception as e:  # noqa: BLE001 - top-level intent-retrieval boundary, must not crash the request
            logger.error(f"Error in intent-based retrieval: {e}")
            logger.error(traceback.format_exc())
            return [{
                "content": "An error occurred while processing your query. Please try again.",
                "metadata": {"source": "intent_http", "error": str(e)},
                "confidence": 0.0
            }]

    async def _find_best_templates(
        self, query: str, usage_sink=None
    ) -> list[dict[str, Any]]:
        """Find best matching templates for the query."""
        try:
            if not self.template_store:
                logger.warning("Template store not available, cannot perform similarity search")
                return []

            try:
                stats = await self.template_store.get_statistics()
                total_templates = stats.get('total_templates', 0)
                logger.debug(f"Template store contains {total_templates} templates")
            except Exception as e:  # noqa: BLE001 - best-effort template-store stats logging
                logger.debug(f"Could not get template store stats: {e}")

            # Ensure embedding client is valid (may have been closed by cache cleanup)
            if not await self._ensure_embedding_client_valid():
                logger.error("Failed to ensure embedding client is valid")
                return []

            logger.debug(
                f"[EmbeddingTrace] embed_query call: "
                f"provider={self._embedding_provider}, "
                f"service={self.embedding_client.__class__.__name__}, "
                f"model={getattr(self.embedding_client, 'model', 'N/A')}, "
                f"query_preview={query[:80]!r}"
            )
            if hasattr(self.embedding_client, "embed_query_tracked"):
                local_usage = {}
                query_embedding = await self.embedding_client.embed_query_tracked(
                    query, usage_sink=local_usage
                )
                from ai_services.providers.usage_reporting import accumulate_usage_sink
                accumulate_usage_sink(usage_sink, local_usage)
            else:
                query_embedding = await self.embedding_client.embed_query(query)
            if not query_embedding:
                logger.error("Failed to get query embedding")
                return []

            logger.debug(f"[EmbeddingTrace] embed_query result: {len(query_embedding)} dimensions")

            # Per-example indexing means multiple vectors per template, so a fixed
            # limit can be exhausted by one template's many nl_examples, starving
            # other templates of result slots before dedup ever runs. Widen the
            # search until we have max_templates distinct base templates or the
            # store has no more results to give (capped to avoid unbounded scans).
            search_limit = self.max_templates * 3
            max_search_limit = self.max_templates * 20
            seen = {}
            search_results = []
            while True:
                raw_results = await self.template_store.search_similar_templates(
                    query_embedding=query_embedding,
                    limit=search_limit,
                    threshold=self.confidence_threshold
                )

                # Deduplicate: strip "::exN" suffix and keep the highest-scoring
                # hit per base template.
                seen = {}
                for result in raw_results:
                    raw_tid = result.get('template_id', '')
                    base_tid = raw_tid.rsplit('::', 1)[0] if '::' in raw_tid else raw_tid
                    score = result.get('score', 0)
                    if base_tid not in seen or score > seen[base_tid]['score']:
                        result['template_id'] = base_tid
                        seen[base_tid] = result

                if (len(seen) >= self.max_templates
                        or len(raw_results) < search_limit
                        or search_limit >= max_search_limit):
                    break
                search_limit *= 2

            if seen:
                search_results = sorted(seen.values(), key=lambda r: r.get('score', 0), reverse=True)
                search_results = search_results[:self.max_templates]

            if search_results:
                scores = [f"{result.get('score', 0):.3f}" for result in search_results]
                logger.debug(f"Found {len(search_results)} results with scores: [{', '.join(scores)}]")
            else:
                logger.debug("Similarity search returned 0 results")

            templates = []
            if search_results:
                for result in search_results:
                    template_id = result.get('template_id')
                    template = self.domain_adapter.get_template_by_id(template_id)
                    if template:
                        templates.append({
                            'template': template,
                            'similarity': result.get('score', 0),
                            'embedding_text': result.get('description', '')
                        })
                    else:
                        logger.warning(f"Template {template_id} not found in adapter")

            # nl_example exact-match rescue: always run, even when vector search is empty
            templates = self._rescue_by_nl_example(query, templates)

            logger.debug(f"Found {len(templates)} matching templates for query")
            return templates

        except Exception as e:  # noqa: BLE001 - top-level template-search boundary, must not crash the request
            logger.error(f"Error finding templates: {e}")
            logger.error(traceback.format_exc())
            return []

    def _rescue_by_nl_example(self, query: str, templates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Inject templates with a very close nl_example match that vector search missed."""
        try:
            existing_ids = {t['template'].get('id') for t in templates}
            query_lower = query.lower().strip()
            query_words = set(query_lower.split())

            all_templates = self.domain_adapter.get_all_templates()
            if not all_templates:
                return templates

            for tmpl in all_templates:
                tmpl_id = tmpl.get('id')
                if tmpl_id in existing_ids:
                    continue

                best_sim = 0.0
                for example in tmpl.get('nl_examples', []):
                    example_lower = example.lower().strip()
                    # Exact match
                    if example_lower == query_lower:
                        best_sim = 1.0
                        break
                    # Jaccard word similarity
                    example_words = set(example_lower.split())
                    union = query_words | example_words
                    if union:
                        sim = len(query_words & example_words) / len(union)
                        best_sim = max(best_sim, sim)

                if best_sim >= 0.6:
                    # Inject with a similarity score derived from the nl_example match
                    injected_score = min(0.95, 0.8 + best_sim * 0.15)
                    templates.append({
                        'template': tmpl,
                        'similarity': injected_score,
                        'embedding_text': '',
                        '_rescued_by_nl_example': True,
                    })
                    logger.debug(
                        f"Rescued template '{tmpl_id}' via nl_example match "
                        f"(sim={best_sim:.2f}, injected_score={injected_score:.2f})"
                    )
                    existing_ids.add(tmpl_id)

        except Exception as e:  # noqa: BLE001 - best-effort nl_example rescue scan
            logger.debug(f"nl_example rescue scan failed: {e}")

        return templates

    async def _extract_parameters(self, query: str, template: dict[str, Any]) -> dict[str, Any]:
        """Extract parameters from the query using LLM."""
        try:
            parameters = {}
            required_params = template.get('parameters', [])

            if not required_params:
                return parameters

            param_descriptions = []
            for param in required_params:
                param_name = param.get('name', 'unknown')
                param_type = param.get('type', 'string')
                param_desc = param.get('description', '')
                desc = f"- {param_name} ({param_type}): {param_desc}"
                if 'example' in param:
                    desc += f" (Example: {param['example']})"
                if 'allowed_values' in param:
                    desc += f" - Allowed values: {', '.join(param['allowed_values'])}"
                param_descriptions.append(desc)

            extraction_prompt = f"""Extract the following parameters from the user query.
Return ONLY a valid JSON object with the extracted values.
Use null for parameters that cannot be found.

Parameters needed:
{chr(10).join(param_descriptions)}

User query: "{query}"

JSON:"""

            response = await self.inference_client.generate(extraction_prompt)

            # Find the first { and try progressively smaller substrings to handle
            # LLM responses with trailing commentary after the JSON object
            start = response.find('{')
            if start != -1:
                for end in range(len(response), start, -1):
                    try:
                        parameters = json.loads(response[start:end])
                        break
                    except json.JSONDecodeError:
                        continue

            for param in required_params:
                pname = param.get('name')
                if pname and (pname not in parameters or
                    parameters[pname] is None) and 'default' in param:
                    parameters[pname] = param['default']

            logger.debug(f"Extracted parameters: {parameters}")

            return parameters

        except Exception as e:  # noqa: BLE001 - parameter-extraction boundary against arbitrary pluggable extractor
            logger.error(f"Error extracting parameters: {e}")
            return {}

    def _followup_adapter_key(self) -> str:
        return getattr(self, "audit_adapter_name", None) or self.__class__.__name__

    def _store_followup_turn(
        self, session_id: Optional[str], effective_query: str,
        template_id: Optional[str], parameters: dict[str, Any],
    ) -> None:
        """Record this turn's resolved state for the next turn's follow-up-rewrite
        step (server/inference/pipeline/steps/intent_query_rewrite.py)."""
        if not session_id:
            return
        store_last_turn(
            self._followup_adapter_key(), session_id,
            {"effective_query": effective_query, "template_id": template_id, "parameters": parameters},
            ttl=getattr(self, "followup_rewrite_ttl_seconds", 300.0),
        )

    @abstractmethod
    async def _execute_template(self, template: dict[str, Any],
                               parameters: dict[str, Any]) -> tuple[Any, Optional[str]]:
        """
        Execute HTTP template with parameters.

        Subclasses must implement this to handle their specific HTTP request format.
        """
        pass

    @abstractmethod
    def _format_http_results(self, results: Any, template: dict,
                            parameters: dict, similarity: float) -> list[dict[str, Any]]:
        """
        Format HTTP results into context documents.

        Subclasses must implement this to format their specific response format.
        """
        pass

    async def _execute_http_request(self, method: str, url: str,
                                     max_retries: int = 0, retry_delay: float = 1.0,
                                     **kwargs) -> httpx.Response:
        """
        Execute HTTP request using the configured client, with optional retry.

        This is a helper method that can be used by subclasses. Defaults to no
        retries so existing call sites that don't pass max_retries are unaffected.
        Retries on 5xx responses and other transient errors; never retries 4xx.
        """
        retries = 0
        last_error: Optional[Exception] = None

        while retries <= max_retries:
            try:
                response = await self.http_client.request(method=method, url=url, **kwargs)
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as e:
                if e.response.status_code < 500:
                    logger.error(f"HTTP error {e.response.status_code}: {e.response.text}")
                    raise
                last_error = e
                retries += 1
                if retries <= max_retries:
                    logger.warning(f"HTTP request failed with {e.response.status_code}, "
                                   f"retrying ({retries}/{max_retries})...")
                    await asyncio.sleep(retry_delay * retries)
                else:
                    logger.error(f"HTTP error {e.response.status_code}: {e.response.text}")
            except Exception as e:  # noqa: BLE001 - httpx retry loop must retry on any transient failure
                last_error = e
                retries += 1
                if retries <= max_retries:
                    logger.warning(f"HTTP request failed: {e}, retrying ({retries}/{max_retries})...")
                    await asyncio.sleep(retry_delay * retries)
                else:
                    logger.error(f"HTTP request failed: {e}")

        raise last_error

    async def set_collection(self, collection_name: str) -> None:
        """
        Set the current collection/index for HTTP queries.

        Args:
            collection_name: Name of the collection/index to use
        """
        if not collection_name:
            raise ValueError("Collection name cannot be empty")
        self.collection = collection_name
        logger.debug(f"{self.__class__.__name__} switched to collection: {collection_name}")

    async def close(self) -> None:
        """Close all connections and services."""
        errors = []
        
        # Close HTTP client
        if self.http_client:
            error = await close_client(self.http_client)
            if error:
                errors.append(f"http_client: {error}")
                logger.warning(f"Error closing HTTP client in {self.__class__.__name__}: {error}")

        # Close embedding client
        if self.embedding_client and getattr(self, '_owns_embedding_client', False):
            error = await close_client(self.embedding_client)
            if error:
                errors.append(f"embedding: {error}")
                logger.warning(f"Error closing embedding client in {self.__class__.__name__}: {error}")

        # Close inference client
        if self.inference_client:
            error = await close_client(self.inference_client)
            if error:
                errors.append(f"inference: {error}")
                logger.warning(f"Error closing inference client in {self.__class__.__name__}: {error}")

        # Close template store if it exists
        if hasattr(self, 'template_store') and self.template_store:
            try:
                if hasattr(self.template_store, 'close'):
                    if asyncio.iscoroutinefunction(self.template_store.close):
                        await self.template_store.close()
                    else:
                        self.template_store.close()
            except Exception as e:  # noqa: BLE001 - template-store close boundary during cleanup
                errors.append(f"template_store: {e}")
                logger.warning(f"Error closing template store in {self.__class__.__name__}: {e}")

        if errors:
            logger.error(f"Errors closing {self.__class__.__name__}: {'; '.join(errors)}")
