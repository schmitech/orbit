"""
Unified Intent SQL Retriever base class that combines intent functionality
with database-specific implementations to reduce duplication.
"""

import asyncio
import json
import logging
import re
import traceback
from typing import Any, Optional

from adapters.intent.adapter import IntentAdapter
from retrievers.implementations.intent.domain.response.table_renderer import TableRenderer
from retrievers.implementations.intent.template_processor import TemplateProcessor
from services.intent_clarification_state import pop_pending, store_pending
from services.intent_followup_state import store_last_turn
from services.metrics_service import get_metrics_service_instance
from utils.async_utils import close_client

from .base_sql_database import BaseSQLDatabaseRetriever
from .intent_domain_components import IntentDomainComponentsMixin, record_intent_telemetry
from .sql_param_binding import detect_placeholder_style, extract_ordered_param_names

logger = logging.getLogger(__name__)


class IntentSQLRetriever(IntentDomainComponentsMixin, BaseSQLDatabaseRetriever):
    """
    Unified base class for intent-based SQL retrievers.
    Combines intent functionality with database operations.
    """
    
    def __init__(self, config: dict[str, Any], domain_adapter=None, datasource: Any = None, **kwargs):
        """
        Initialize Intent SQL retriever.

        Args:
            config: Configuration dictionary
            domain_adapter: Optional domain adapter
            datasource: Datasource instance from the registry
            **kwargs: Additional arguments
        """
        super().__init__(config=config, datasource=datasource, **kwargs)

        # Get intent-specific configuration from standardized key
        self.intent_config = config.get('adapter_config', {})

        # Context table format from capabilities section (None = default pipe-separated)
        self.context_format = config.get('capabilities', {}).get('context_format')
        logger.debug("IntentSQLRetriever context_format=%s (capabilities keys: %s)", self.context_format, list(config.get('capabilities', {}).keys()))

        # Override return_results from intent_config if specified (fixes default of 3 in parent class)
        if 'return_results' in self.intent_config:
            self.return_results = self.intent_config.get('return_results')
            logger.debug(f"Intent SQL retriever: return_results set to {self.return_results} from adapter config")
        else:
            logger.debug(f"Intent SQL retriever: using default return_results={self.return_results} from parent class")

        # Store configuration for vector store
        self.store_name = self.intent_config.get('store_name')
        if not self.store_name:
            raise ValueError("store_name is required in adapter configuration. Please specify a store from stores.yaml")
        self.store_manager = None

        # Resolve once so the domain adapter's result-filtering threshold and this
        # retriever's template-matching threshold can never diverge on the same config key.
        self.confidence_threshold = self.intent_config.get('confidence_threshold', 0.1)

        # Create IntentAdapter if not provided
        if not domain_adapter:
            domain_adapter = IntentAdapter(
                domain_config_path=self.intent_config.get('domain_config_path'),
                template_library_path=self.intent_config.get('template_library_path'),
                confidence_threshold=self.confidence_threshold,
                config=self.intent_config
            )

        self.domain_adapter = domain_adapter

        # Intent-specific settings
        self.template_collection_name = self.intent_config.get('template_collection_name', 'intent_query_templates')
        self.max_templates = self.intent_config.get('max_templates', 5)

        # Fail initialization instead of falling back to Ollama embeddings, which would
        # index templates with a different model than the one configured.
        self.require_configured_embedding = self.intent_config.get('require_configured_embedding', False)

        # Query safety guard: rejects rendered SQL with more than one statement
        # or a write/DDL operation, and caps unbounded result sets. See query_guard.py.
        self.query_guard_enabled = self.intent_config.get('query_guard_enabled', True)
        self.query_guard_max_rows = self.intent_config.get('query_guard_max_rows', 1000)

        # Graceful degradation (Phase 5): confidence-banded disambiguation/slot-filling
        # instead of a flat threshold. Off by default — see docs/roadmap/intent-template-retrieval.md.
        self.clarification_enabled = self.intent_config.get('clarification_enabled', False)
        self.clarification_high_threshold = self.intent_config.get('clarification_high_threshold', 0.65)
        self.clarification_ambiguity_gap = self.intent_config.get('clarification_ambiguity_gap', 0.05)
        self.clarification_max_rounds = self.intent_config.get('clarification_max_rounds', 2)
        self.clarification_ttl_seconds = self.intent_config.get('clarification_ttl_seconds', 300)
        self.followup_rewrite_ttl_seconds = self.intent_config.get('followup_rewrite_ttl_seconds', 300)
        self.no_match_message = self.intent_config.get(
            'no_match_message', "I couldn't find a matching query pattern for your request."
        )

        # Debug configuration values
        logger.info(f"IntentSQLRetriever resolved confidence_threshold={self.confidence_threshold}")
        logger.debug(f"Intent config loaded - confidence_threshold: {self.confidence_threshold}, template_collection_name: {self.template_collection_name}, max_templates: {self.max_templates}")
        logger.debug(f"Intent config keys: {list(self.intent_config.keys())}")
        
        # Initialize service clients
        self.embedding_client = None
        self._embedding_reinit_lock = asyncio.Lock()
        self.inference_client = None
        self.store_manager = None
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

        # Get vector stores configuration
        vector_stores = self.store_manager._config.get('vector_stores', {})

        # Find the store configuration
        if self.store_name not in vector_stores:
            raise ValueError(f"Store '{self.store_name}' not found in stores.yaml configuration")

        store_config = vector_stores[self.store_name]
        if not store_config.get('enabled', True):
            raise ValueError(f"Store '{self.store_name}' is disabled in stores.yaml configuration")

        # Get connection params and other settings directly from store config
        connection_params = store_config.get('connection_params', {}).copy()

        # Add collection name to connection params
        connection_params['collection_name'] = self.template_collection_name

        return {
            'type': self.store_name,
            'connection_params': connection_params,
            'pool_size': store_config.get('pool_size', 5),
            'timeout': store_config.get('timeout', 30),
            'ephemeral': connection_params.get('ephemeral', False),
            'auto_cleanup': store_config.get('auto_cleanup', True)
        }
    
    async def initialize(self) -> None:
        """Initialize intent-specific features and database connection."""
        try:
            logger.debug(f"Initializing {self.__class__.__name__} for intent-based queries")

            # Ensure datasource is initialized (connection will be obtained automatically via property)
            await self._ensure_datasource_initialized()
            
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
            logger.error(f"Failed to initialize {self.__class__.__name__}: {e}")
            logger.error(traceback.format_exc())
            raise

    async def _initialize_embedding_client(self):
        """Initialize embedding client with fallback support."""
        embedding_provider = self.config.get('embedding', {}).get('provider')
        logger.debug(f"Using global embedding provider: {embedding_provider}")

        # Store for re-initialization if client is closed by cache cleanup
        self._embedding_provider = embedding_provider

        from embeddings.base import EmbeddingServiceFactory

        try:
            if embedding_provider:
                self.embedding_client = EmbeddingServiceFactory.create_embedding_service(self.config, embedding_provider)
            else:
                self.embedding_client = EmbeddingServiceFactory.create_embedding_service(self.config)
            self._owns_embedding_client = False

            logger.debug(
                f"[EmbeddingTrace] Adapter embedding client resolved: "
                f"provider={embedding_provider}, "
                f"service_class={self.embedding_client.__class__.__name__}, "
                f"model={getattr(self.embedding_client, 'model', 'N/A')}, "
                f"dimensions={getattr(self.embedding_client, 'dimensions', 'N/A')}"
            )

            # Only initialize if not already initialized (singleton may be pre-initialized)
            if not self.embedding_client.initialized:
                await self.embedding_client.initialize()
                logger.debug(f"Successfully initialized {embedding_provider} embedding provider")
            else:
                logger.debug("Embedding service already initialized, skipping initialization")

            if self.require_configured_embedding:
                await self._verify_configured_embedding(embedding_provider)

        except Exception as e:  # embedding-provider init boundary, falls back to Ollama unless strict
            if self.require_configured_embedding:
                raise RuntimeError(
                    f"Embedding provider '{embedding_provider}' is unavailable and "
                    f"require_configured_embedding is set: {e}"
                ) from e

            logger.warning(f"Failed to initialize {embedding_provider}: {e}")
            logger.info("Falling back to Ollama embedding provider")

            try:
                self._embedding_provider = 'ollama'
                self.embedding_client = EmbeddingServiceFactory.create_embedding_service(self.config, 'ollama')
                self._owns_embedding_client = False
                # Only initialize if not already initialized (singleton may be pre-initialized)
                if not self.embedding_client.initialized:
                    await self.embedding_client.initialize()
                    logger.debug("Successfully initialized Ollama fallback embedding provider")
                else:
                    logger.debug("Ollama embedding service already initialized, skipping initialization")
            except Exception as fallback_error:  # noqa: BLE001 - embedding-provider init boundary, last-resort failure
                logger.error(f"Failed to initialize fallback embedding provider: {fallback_error}")
                raise Exception("Unable to initialize any embedding provider")

    async def _verify_configured_embedding(self, provider: str | None) -> None:
        """Raise unless the client uses the configured model and can embed text."""
        # Some providers return False from initialize() instead of raising.
        if not self.embedding_client.initialized:
            raise RuntimeError("client did not initialize")

        from embeddings.base import get_configured_embedding_model

        configured_model = get_configured_embedding_model(provider, self.config)
        if not configured_model:
            raise RuntimeError("no embedding model or deployment is configured")

        actual_model = getattr(self.embedding_client, 'model', None)
        if actual_model != configured_model:
            raise RuntimeError(f"client uses model '{actual_model}', expected '{configured_model}'")

        # Several providers only build a client in initialize(), so bad credentials
        # would otherwise surface after the template store is opened.
        if not await self.embedding_client.embed_query("test"):
            raise RuntimeError("provider returned an empty embedding")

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
                logger.warning("Intent retriever embedding client is None, reinitializing...")
                await self._initialize_embedding_client()
                return self.embedding_client is not None

            # Client was closed, re-initialize
            provider = getattr(self, '_embedding_provider', None) or 'unknown'
            logger.warning(
                f"Intent retriever's {provider} embedding client was closed "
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

                logger.info(f"Successfully reinitialized {provider_to_use} embedding client for intent retriever")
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
        
        # Check if there's an inference_provider override in the config
        # This would be set by the DynamicAdapterManager when it loads the adapter
        inference_provider = self.config.get('inference_provider')
        
        if inference_provider:
            logger.debug(f"Using adapter-specific inference provider: {inference_provider}")
            self.inference_client = ProviderFactory.create_provider_by_name(inference_provider, self.config)
        else:
            # Fall back to default provider
            logger.debug("Using default inference provider from config")
            self.inference_client = ProviderFactory.create_provider(self.config)
        
        await self.inference_client.initialize()
    
    async def _initialize_vector_store(self):
        """Initialize vector store for template storage using the StoreManager."""
        try:
            # Import store components
            from vector_stores.base.store_manager import StoreManager
            from vector_stores.services.template_embedding_store import TemplateEmbeddingStore
            
            # Initialize store manager if not already available
            if not self.store_manager:
                self.store_manager = StoreManager()
                # Load configuration from the main config
                if hasattr(self.config, 'get') and self.config.get('stores'):
                    # If stores config is in main config, use it
                    self.store_manager._config = self.config.get('stores', {})
                else:
                    # Try to load from stores.yaml file
                    from pathlib import Path

                    import yaml
                    stores_config_path = Path('config/stores.yaml')
                    if stores_config_path.exists():
                        with open(stores_config_path, 'r') as f:
                            self.store_manager._config = yaml.safe_load(f)
                    else:
                        raise ValueError("stores.yaml configuration file not found and no stores config in main config")
            
            # Get store configuration from stores.yaml
            store_config = self._get_store_config()
            
            
            logger.debug(f"Using store '{self.store_name}' with type '{store_config.get('type', 'chroma')}'")
            
            # Create template embedding store with store manager
            self.template_store = TemplateEmbeddingStore(
                store_name=f'intent_templates_{self.store_name}',
                store_type=store_config.get('type', 'chroma'),
                collection_name=self.template_collection_name,
                config=store_config.get('connection_params', {}),
                store_manager=self.store_manager
            )
            
            # Initialize the template store
            if hasattr(self.template_store, 'initialize'):
                await self.template_store.initialize()
                
            # Clear existing templates if they have wrong dimensions
            try:
                # Get the expected dimension from current embedding client
                test_embedding = await self.embedding_client.embed_query("test")
                expected_dim = len(test_embedding) if test_embedding else 768
                logger.debug(f"Expected embedding dimension from current client: {expected_dim}")

                stats = await self.template_store.get_statistics()
                existing_dim = stats.get('collection_metadata', {}).get('dimension')

                if existing_dim and existing_dim != expected_dim:
                    logger.warning(f"Existing collection has wrong dimension ({existing_dim}), expected {expected_dim}, recreating collection")

                    # Delete the collection entirely and recreate with correct dimension
                    if hasattr(self.template_store, '_vector_store'):
                        vector_store = self.template_store._vector_store
                        collection_name = self.template_store.collection_name

                        # Delete the collection
                        if await vector_store.collection_exists(collection_name):
                            await vector_store.delete_collection(collection_name)
                            logger.info(f"Deleted collection {collection_name}")

                        # Recreate with correct dimension
                        await vector_store.create_collection(collection_name, dimension=expected_dim)
                        logger.info(f"Recreated collection {collection_name} with dimension {expected_dim}")
                        
            except Exception as e:  # noqa: BLE001 - vector-store collection maintenance boundary
                logger.warning(f"Could not check/clear collection dimensions: {e}")
            
            # Set the embedding client if the store supports it
            if hasattr(self.template_store, 'set_embedding_client'):
                self.template_store.set_embedding_client(self.embedding_client)
            
            # Initialize the domain adapter embeddings if it supports it
            if hasattr(self.domain_adapter, 'initialize_embeddings'):
                # Pass the template store directly since we don't have a store manager
                await self.domain_adapter.initialize_embeddings()
            
            logger.debug(f"Initialized vector store for template collection: {self.template_collection_name}")
            
        except ImportError as e:
            logger.error(f"Vector store system not available: {e}")
            raise Exception("Intent adapter requires vector store support. Install required dependencies.") from e
        except Exception as e:
            logger.error(f"Error initializing vector store: {e}")
            raise Exception(f"Intent adapter requires a properly configured vector store. Failed to initialize store '{self.store_name}'.") from e
    
    async def _load_templates(self):
        """Load SQL templates from the adapter into vector store."""
        try:
            if not self.template_store:
                logger.warning("Template store not initialized, skipping template loading")
                return
            
            templates = self.domain_adapter.get_all_templates()
            
            if not templates:
                logger.warning("No templates found in template library")
                return
            
            logger.debug(f"Loading {len(templates)} templates into vector store")
            logger.debug("=== Template Loading Debug Info ===")
            logger.debug(f"  Store name: {self.store_name}")
            logger.debug(f"  Collection name: {self.template_collection_name}")
            logger.debug(f"  Template store collection: {self.template_store.collection_name}")
            logger.debug(f"  Template store name: {self.template_store.store_name}")
            logger.debug(f"  Template library path: {self.intent_config.get('template_library_path')}")
            logger.debug(f"  Template IDs (first 3): {[t.get('id', 'no-id') for t in templates[:3]]}")
            logger.debug("===================================")

            # Check if we should reload templates
            force_reload = self.intent_config.get('force_reload_templates', False)
            reload_on_start = self.intent_config.get('reload_templates_on_start', True)
            
            # Also force reload if dimensions have changed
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
                # Check if templates already exist
                try:
                    stats = await self.template_store.get_statistics()
                    existing_count = stats.get('total_templates', 0)
                    if existing_count > 0:
                        logger.debug(f"Found {existing_count} existing templates, skipping reload")
                        return
                except Exception:  # noqa: BLE001 - best-effort existing-template count check
                    pass

            # Load templates into the template store
            loaded_count = 0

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

            # Batch generate embeddings for all example texts
            embeddings = []
            if embedding_texts:
                try:
                    logger.info(f"Generating embeddings for {len(embedding_texts)} template examples in batch "
                               f"(from {len(templates)} templates)...")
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
                    template_data = {
                        'sql': template.get('sql', ''),
                        'description': template.get('description', ''),
                        'category': template.get('category', 'general'),
                        'parameters': template.get('parameters', []),
                        'examples': template.get('nl_examples', [])
                    }
                    templates_with_embeddings.append((vector_id, template_data, embedding))
            
            # Batch add templates to the store
            if templates_with_embeddings:
                try:
                    logger.debug(f"Adding {len(templates_with_embeddings)} templates with embeddings to store")
                    results = await self.template_store.batch_add_templates(templates_with_embeddings)
                    loaded_count = sum(1 for success in results.values() if success)
                    logger.info(f"Successfully loaded {loaded_count} templates into vector store")
                    
                    # Verify the templates are actually in the store
                    try:
                        post_stats = await self.template_store.get_statistics()
                        logger.debug(f"Vector store now contains {post_stats.get('total_templates', 0)} templates")
                    except Exception as e:  # noqa: BLE001 - best-effort post-load stats logging
                        logger.debug(f"Could not get post-load stats: {e}")
                        
                except Exception as e:  # noqa: BLE001 - template-store write boundary
                    logger.error(f"Failed to add templates to store: {e}")
                    logger.error(traceback.format_exc())
            
            if loaded_count == 0:
                logger.warning("No templates were loaded into vector store")
                if templates:
                    logger.debug(f"Found {len(templates)} templates from adapter but none were loaded")
            else:
                logger.info(f"Template loading complete: {loaded_count} templates loaded")
            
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
            self.domain_adapter = IntentAdapter(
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
        # Extract only string tags (ignore dict tags which contain function metadata)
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

    def _create_template_metadata(self, template: dict[str, Any]) -> dict[str, Any]:
        """Create metadata for ChromaDB storage."""
        metadata = {
            'template_id': template.get('id', ''),
            'description': template.get('description', ''),
            'category': template.get('category', 'general'),
            'complexity': template.get('complexity', 'medium')
        }
        
        if 'semantic_tags' in template:
            for key, value in template['semantic_tags'].items():
                metadata[f'semantic_{key}'] = str(value)
        
        return metadata
    
    async def get_relevant_context(self, query: str, api_key: Optional[str] = None,
                                 collection_name: Optional[str] = None, **kwargs) -> list[dict[str, Any]]:
        """Process a natural language query using intent-based SQL translation,
        then record match-outcome metrics and misses for observability."""
        result = await self._get_relevant_context_impl(
            query, api_key=api_key, collection_name=collection_name, **kwargs
        )
        record_intent_telemetry(self, query, result)
        return result

    async def _get_relevant_context_impl(self, query: str, api_key: Optional[str] = None,
                                 collection_name: Optional[str] = None, **kwargs) -> list[dict[str, Any]]:
        """Process a natural language query using intent-based SQL translation."""
        cancel_event = kwargs.pop('cancel_event', None)
        session_id = kwargs.get('session_id')

        try:
            logger.debug(f"Processing intent query: {query}")

            # Check cancellation before starting
            if cancel_event and cancel_event.is_set():
                logger.debug("Intent query cancelled before template search")
                return []

            # Resume a pending disambiguation/slot-fill question from a prior turn, if any.
            if self.clarification_enabled and session_id:
                pending = pop_pending(self._clarification_adapter_key(), session_id)
                if pending:
                    resumed = await self._resume_pending_clarification(query, pending, session_id)
                    if resumed is not None:
                        return resumed

            # Find best matching template
            templates = await self._find_best_templates(
                query, usage_sink=kwargs.get("usage_sink")
            )

            if not templates:
                logger.warning("No matching templates found")
                return [{
                    "content": self.no_match_message,
                    "metadata": {"source": "intent", "error": "no_matching_template"},
                    "confidence": 0.0
                }]

            # Rerank templates using domain-specific rules
            if self.template_reranker:
                templates = self.template_reranker.rerank_templates(templates, query)

            # Graceful degradation (Phase 5): ask a disambiguation question up front when
            # the top two candidates are close and both clear the low threshold.
            if self.clarification_enabled and len(templates) > 1:
                top_sim = templates[0]['similarity']
                second_sim = templates[1]['similarity']
                if (
                    self.confidence_threshold <= top_sim < self.clarification_high_threshold
                    and second_sim >= self.confidence_threshold
                    and (top_sim - second_sim) < self.clarification_ambiguity_gap
                ):
                    return self._build_disambiguation_response(templates, session_id, query)

            # A clear winner in the low/high band still executes, but is flagged so the
            # prompt can hedge — only meaningful for the top-ranked candidate.
            mark_low_confidence = (
                self.clarification_enabled
                and self.confidence_threshold <= templates[0]['similarity'] < self.clarification_high_threshold
            )

            # Try templates in order of relevance
            datasource_unavailable = False
            any_above_threshold = False
            for idx, template_info in enumerate(templates):
                # Check cancellation between template attempts
                if cancel_event and cancel_event.is_set():
                    logger.debug("Intent query cancelled during template iteration")
                    return []

                template = template_info['template']
                similarity = template_info['similarity']

                if similarity < self.confidence_threshold:
                    continue
                any_above_threshold = True

                logger.debug(f"Trying template: {template.get('id')} (similarity: {similarity:.2%})")

                parameters = await self._extract_parameters_for_template(query, template)
                if parameters is None:
                    # Validation failed against the extractor's own rules — try next candidate.
                    continue

                missing_required = self._missing_required_params(template, parameters)
                if missing_required:
                    # Highest-confidence candidate, clearly matched, just missing a slot:
                    # ask for it instead of silently moving on to a worse-matching template.
                    if self.clarification_enabled and idx == 0 and similarity >= self.clarification_high_threshold:
                        return self._build_slot_fill_clarification(
                            template, parameters, missing_required, similarity, session_id,
                            originating_effective_query=query,
                        )
                    logger.debug(
                        "Template %s missing required params %s, trying next candidate",
                        template.get('id'), missing_required,
                    )
                    continue

                # Execute template
                results, error = await self._execute_template(template, parameters)

                if error:
                    logger.debug(f"Template {template.get('id')} execution failed: {error}")
                    # If the datasource itself is unavailable, stop trying more templates
                    if 'not initialized' in error.lower() or 'connection' in error.lower():
                        logger.warning(f"Datasource unavailable ({error}), skipping remaining templates")
                        datasource_unavailable = True
                        break
                    continue

                response = self._format_execution_response(template, parameters, results, similarity)
                if response is not None:
                    if idx == 0 and mark_low_confidence:
                        response[0].setdefault("metadata", {})["low_confidence"] = True
                    self._store_followup_turn(session_id, query, template.get('id'), parameters)
                    return response

            if datasource_unavailable:
                return [{
                    "content": "The data source is temporarily unavailable. Please try again.",
                    "metadata": {"source": "intent", "error": "datasource_unavailable"},
                    "confidence": 0.0
                }]

            candidates = [
                {
                    "template_id": t['template'].get('id'),
                    "similarity": t['similarity'],
                    "description": t['template'].get('description', ''),
                }
                for t in templates[:5]
            ]

            if not any_above_threshold:
                return [{
                    "content": "I found potential matches but none met the confidence threshold.",
                    "metadata": {
                        "source": "intent",
                        "error": "below_threshold",
                        "candidates": candidates,
                    },
                    "confidence": 0.0
                }]

            return [{
                "content": "I found potential matches but couldn't extract the required information.",
                "metadata": {
                    "source": "intent",
                    "error": "parameter_extraction_failed",
                    "candidates": candidates,
                },
                "confidence": 0.0
            }]

        except Exception as e:  # noqa: BLE001 - top-level intent-retrieval boundary, must not crash the request
            logger.error(f"Error in intent-based retrieval: {e}")
            logger.error(traceback.format_exc())
            return [{
                "content": "An error occurred while processing your query. Please try again.",
                "metadata": {"source": "intent", "error": str(e)},
                "confidence": 0.0
            }]

    def _format_execution_response(
        self, template: dict[str, Any], parameters: dict[str, Any],
        results: list[dict[str, Any]], similarity: float,
    ) -> Optional[list[dict[str, Any]]]:
        """Format a successfully-executed template's results for the LLM context.
        Returns None when there's nothing to show (caller should try the next candidate,
        or in the clarification-resume path, fall back to a generic message)."""
        # Track original count before any truncation
        original_result_count = len(results) if results else 0
        was_truncated = False

        if results:
            logger.debug(f"SQL query returned {original_result_count} rows from database")

        # Apply truncation if needed
        if results and self.return_results is not None and len(results) > self.return_results:
            logger.info(f"Truncating result set from {len(results)} to {self.return_results} results based on adapter config (return_results={self.return_results})")
            results = results[:self.return_results]
            was_truncated = True

        # Format response using domain-aware generator
        if self.response_generator:
            formatted_data = self.response_generator.format_response_data(results, template)

            # Create content string from formatted data
            content_parts = []
            if formatted_data.get("message"):
                content_parts.append(formatted_data["message"])

            # Add summary or table based on format
            if formatted_data.get("summary"):
                content_parts.append(formatted_data["summary"])
            elif formatted_data.get("table") and formatted_data["table"].get("rows"):
                # Format table using TableRenderer
                table_data = formatted_data["table"]
                columns = table_data["columns"]
                rows = table_data["rows"][:self.return_results] if self.return_results else table_data["rows"]

                table_text = TableRenderer.render(columns, rows, format=self.context_format)

                # Build query context line so the LLM knows what filters produced this data
                query_context = ""
                if parameters:
                    param_parts = [f"{k}={v}" for k, v in parameters.items() if v is not None]
                    if param_parts:
                        query_context = f"Query filters: {', '.join(param_parts)}\n"

                # Show truncation status in message
                if was_truncated:
                    result_message = f"{query_context}Showing {len(results)} of {original_result_count} total results (truncated):\n{table_text}"
                else:
                    result_message = f"{query_context}Found {formatted_data['result_count']} results:\n{table_text}"

                content_parts.append(result_message)

            if not content_parts:
                # Fallback to simple result summary
                if was_truncated:
                    content_parts.append(f"Query executed successfully. Showing {len(results)} of {original_result_count} total results.")
                else:
                    content_parts.append(f"Query executed successfully. Found {len(results)} results.")

            content = "\n\n".join(content_parts)

            logger.debug(f"Generated content for LLM context (length: {len(content)}):\n{content}")
            if was_truncated:
                logger.debug(f"Note: LLM will only see {len(results)} of {original_result_count} records")

            return [{
                "content": content,
                "metadata": {
                    "source": "intent",
                    "template_id": template.get('id'),
                    "query_intent": template.get('description', ''),
                    "parameters_used": parameters,
                    "formatted_data": formatted_data,
                    "similarity": similarity,
                    "bundled_row_count": len(results),
                    "result_count": len(results),  # Actual count passed to LLM
                    "total_available": original_result_count,  # Total from SQL
                    "truncated": was_truncated,  # Truncation flag
                    "has_results": original_result_count > 0,  # Structured signal (Phase 3)
                    "domain_aware": True
                },
                "confidence": similarity
            }]
        else:
            # Pass original count and truncation info to fallback formatter
            return self._format_sql_results(
                results, template, parameters, similarity,
                original_count=original_result_count,
                was_truncated=was_truncated
            ) or None

    # ------------------------------------------------------------------
    # Phase 5: graceful degradation (disambiguation / slot-filling)
    # ------------------------------------------------------------------

    def _clarification_adapter_key(self) -> str:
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
            self._clarification_adapter_key(), session_id,
            {"effective_query": effective_query, "template_id": template_id, "parameters": parameters},
            ttl=getattr(self, "followup_rewrite_ttl_seconds", 300.0),
        )

    async def _extract_parameters_for_template(self, query: str, template: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Extract parameters for one template. Returns None when the extractor's own
        validation rejects the result (fresh-match loop treats that like a missing template)."""
        if self.parameter_extractor:
            parameters = await self.parameter_extractor.extract_parameters(query, template)
            validation_errors = self.parameter_extractor.validate_parameters(parameters)
            if validation_errors:
                logger.debug(f"Parameter validation failed for template {template.get('id')}: {validation_errors}")
                return None
            return parameters
        return await self._extract_parameters(query, template)

    def _missing_required_params(self, template: dict[str, Any], parameters: dict[str, Any]) -> list[str]:
        return [
            p['name'] for p in template.get('parameters', [])
            if p.get('required', False)
            and (p['name'] not in parameters or parameters[p['name']] is None)
        ]

    def _build_disambiguation_response(
        self, templates: list[dict[str, Any]], session_id: Optional[str],
        originating_effective_query: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        top_candidates = templates[:3]
        candidates = [
            {
                "template_id": t['template'].get('id'),
                "similarity": t['similarity'],
                "description": t['template'].get('description', ''),
            }
            for t in top_candidates
        ]
        lines = [f"{i + 1}. {c['description'] or c['template_id']}" for i, c in enumerate(candidates)]
        question = "I found a few things that might match — which did you mean?\n" + "\n".join(lines)

        if session_id:
            store_pending(
                self._clarification_adapter_key(), session_id,
                {
                    "kind": "disambiguate",
                    "candidates": [c["template_id"] for c in candidates],
                    "round": 1,
                    "originating_effective_query": originating_effective_query,
                },
                ttl=self.clarification_ttl_seconds,
            )

        return [{
            "content": question,
            "metadata": {
                "source": "intent",
                "intent_action": "clarify",
                "clarify_kind": "disambiguate",
                "candidates": candidates,
            },
            "confidence": templates[0]['similarity'],
        }]

    def _build_slot_fill_clarification(
        self, template: dict[str, Any], parameters: dict[str, Any],
        missing_required: list[str], similarity: float, session_id: Optional[str],
        round_num: int = 1, originating_effective_query: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        missing_specs = [p for p in template.get('parameters', []) if p['name'] in missing_required]
        prompts = [p.get('description') or p['name'] for p in missing_specs] or missing_required
        question = "I can help with that — could you tell me: " + "; ".join(prompts) + "?"

        template_id = template.get('id')
        if session_id:
            store_pending(
                self._clarification_adapter_key(), session_id,
                {
                    "kind": "slot_fill",
                    "template_id": template_id,
                    "template_hash": template.get('_content_hash'),
                    "extracted": parameters,
                    "missing_params": missing_required,
                    "round": round_num,
                    "originating_effective_query": originating_effective_query,
                },
                ttl=self.clarification_ttl_seconds,
            )

        return [{
            "content": question,
            "metadata": {
                "source": "intent",
                "intent_action": "clarify",
                "clarify_kind": "slot_fill",
                "missing_params": missing_required,
                "pending": {
                    "template_id": template_id,
                    "template_hash": template.get('_content_hash'),
                    "extracted": parameters,
                },
            },
            "confidence": similarity,
        }]

    def _match_disambiguation_choice(self, query: str, candidate_ids: list[str]) -> Optional[str]:
        """Best-effort match of a follow-up answer ("1", "the second one", or a
        template id/keyword) to one of the offered candidates."""
        text = (query or "").strip().lower()
        # Checked in priority tiers so an unambiguous ordinal word ("second") wins over
        # a generic number word ("one") that can appear as ordinary English ("the second one").
        ordinal_tiers = (
            {"first": 0, "second": 1, "third": 2},
            {"1": 0, "2": 1, "3": 2},
            {"one": 0, "two": 1, "three": 2},
        )
        for tier in ordinal_tiers:
            for key, idx in tier.items():
                if re.search(rf"\b{re.escape(key)}\b", text) and idx < len(candidate_ids):
                    return candidate_ids[idx]
        for candidate_id in candidate_ids:
            if candidate_id and candidate_id.lower() in text:
                return candidate_id
        return None

    async def _resume_pending_clarification(
        self, query: str, pending: dict[str, Any], session_id: str,
    ) -> Optional[list[dict[str, Any]]]:
        """Resume a disambiguation/slot-fill question from a prior turn. Returns None to
        fall through to fresh matching (e.g. the pinned template no longer exists)."""
        kind = pending.get("kind")

        if kind == "disambiguate":
            chosen_id = self._match_disambiguation_choice(query, pending.get("candidates", []))
            if not chosen_id:
                return None
            template = self.domain_adapter.get_template_by_id(chosen_id) if self.domain_adapter else None
            if not template:
                return None
            originating_effective_query = pending.get("originating_effective_query") or query
            parameters = await self._extract_parameters_for_template(query, template) or {}
            missing_required = self._missing_required_params(template, parameters)
            if missing_required:
                return self._build_slot_fill_clarification(
                    template, parameters, missing_required, 1.0, session_id,
                    originating_effective_query=originating_effective_query,
                )
            results, error = await self._execute_template(template, parameters)
            if error:
                return [{
                    "content": "An error occurred while processing your query. Please try again.",
                    "metadata": {"source": "intent", "error": "datasource_unavailable"},
                    "confidence": 0.0
                }]
            self._store_followup_turn(session_id, originating_effective_query, template.get('id'), parameters)
            return self._format_execution_response(template, parameters, results, 1.0) or [{
                "content": "Query executed successfully. Found 0 results.",
                "metadata": {"source": "intent", "template_id": template.get('id'), "result_count": 0, "bundled_row_count": 0, "has_results": False},
                "confidence": 1.0,
            }]

        if kind == "slot_fill":
            round_num = pending.get("round", 1)
            template = self.domain_adapter.get_template_by_id(pending["template_id"]) if self.domain_adapter else None
            if not template or template.get('_content_hash') != pending.get("template_hash"):
                return None

            originating_effective_query = pending.get("originating_effective_query") or query
            new_params = await self._extract_parameters_for_template(query, template) or {}
            merged = dict(pending.get("extracted") or {})
            for key, value in new_params.items():
                if value is not None:
                    merged[key] = value

            missing_required = self._missing_required_params(template, merged)
            if missing_required:
                if round_num >= self.clarification_max_rounds:
                    return [{
                        "content": "I still couldn't get all the information I need for that request.",
                        "metadata": {"source": "intent", "error": "parameter_extraction_failed", "candidates": []},
                        "confidence": 0.0
                    }]
                return self._build_slot_fill_clarification(
                    template, merged, missing_required, 1.0, session_id, round_num=round_num + 1,
                    originating_effective_query=originating_effective_query,
                )

            results, error = await self._execute_template(template, merged)
            if error:
                return [{
                    "content": "An error occurred while processing your query. Please try again.",
                    "metadata": {"source": "intent", "error": "datasource_unavailable"},
                    "confidence": 0.0
                }]
            self._store_followup_turn(session_id, originating_effective_query, template.get('id'), merged)
            return self._format_execution_response(template, merged, results, 1.0) or [{
                "content": "Query executed successfully. Found 0 results.",
                "metadata": {"source": "intent", "template_id": template.get('id'), "result_count": 0, "bundled_row_count": 0, "has_results": False},
                "confidence": 1.0,
            }]

        return None
    
    async def _find_best_templates(
        self, query: str, usage_sink=None
    ) -> list[dict[str, Any]]:
        """Find best matching templates for the query."""
        try:
            if not self.template_store:
                logger.warning("Template store not available, cannot perform similarity search")
                return []
            
            # Check template store stats
            try:
                stats = await self.template_store.get_statistics()
                total_templates = stats.get('total_templates', 0)
                cached_templates = stats.get('cached_templates', 0)
                collection_name = stats.get('collection_name', 'unknown')
                logger.debug(f"Template store stats - total: {total_templates}, cached: {cached_templates}, collection: {collection_name}")
            except Exception as e:  # noqa: BLE001 - best-effort template-store stats logging
                logger.debug(f"Could not get template store stats: {e}")

            # Ensure embedding client is valid (may have been closed by cache cleanup)
            if not await self._ensure_embedding_client_valid():
                logger.error("Failed to ensure embedding client is valid")
                return []

            # Get query embedding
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
            
            # Check dimension compatibility
            try:
                stats = await self.template_store.get_statistics()
                collection_dim = stats.get('collection_metadata', {}).get('dimension')
                if collection_dim and collection_dim != len(query_embedding):
                    logger.error(f"Dimension mismatch: query embedding has {len(query_embedding)} dims, collection has {collection_dim} dims")
                    logger.error("This will prevent similarity search from working. Collection needs to be recreated with matching dimensions.")
                    return []
            except Exception as e:  # noqa: BLE001 - best-effort dimension-compatibility check against vector store
                logger.debug(f"Could not verify dimension compatibility: {e}")
            
            # Debug logging for template collection isolation
            logger.debug("=== Template Search Debug Info ===")
            logger.debug(f"  Adapter config store_name: {self.store_name}")
            logger.debug(f"  Template collection name: {self.template_collection_name}")
            logger.debug(f"  Template store collection: {self.template_store.collection_name}")
            logger.debug(f"  Template store name: {self.template_store.store_name}")
            logger.debug(f"  Template store type: {self.template_store.store_type}")
            logger.debug("==================================")

            # Search for similar templates. Per-example indexing means multiple
            # vectors per template, so a fixed limit can be exhausted by one
            # template's many nl_examples, starving other templates of result
            # slots before dedup ever runs. Widen the search until we have
            # max_templates distinct base templates or the store has no more
            # results to give (capped to avoid unbounded scans).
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
                scores_str = ", ".join(scores)
                template_ids = [result.get('template_id', 'unknown') for result in search_results]
                logger.debug(f"Similarity search with threshold {self.confidence_threshold} returned {len(search_results)} results with scores: [{scores_str}]")
                logger.debug(f"Found template IDs: {template_ids[:3]}...")
            else:
                logger.debug(f"Similarity search with threshold {self.confidence_threshold} returned 0 results")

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
                # Apply default if parameter is missing or None
                pname = param.get('name')
                if pname and (pname not in parameters or parameters[pname] is None) and 'default' in param:
                    parameters[pname] = param['default']
            
            logger.debug(f"Extracted parameters: {parameters}")
            
            return parameters
            
        except Exception as e:  # noqa: BLE001 - parameter-extraction boundary against arbitrary pluggable extractor
            logger.error(f"Error extracting parameters: {e}")
            return {}
    
    async def _execute_template(self, template: dict[str, Any], parameters: dict[str, Any]) -> tuple[list[dict], Optional[str]]:
        """Execute SQL template with parameters."""
        try:
            sql_template = template.get('sql_template', template.get('sql', ''))

            if not sql_template:
                return [], "Template has no SQL query"

            formatted_parameters = parameters.copy()
            for param_name, param_value in formatted_parameters.items():
                if param_value and isinstance(param_value, str) and 'name' in param_name.lower() and 'LIKE' in sql_template.upper():
                    cleaned_value = param_value.strip().strip('"').strip("'")
                    formatted_parameters[param_name] = f"%{cleaned_value}%"

            # Resolve template defaults before anything downstream reads
            # formatted_parameters — including the query guard's bound-LIMIT
            # clamp below. A caller can omit a parameter entirely (e.g. an
            # empty {}), and the per-placeholder-style default-filling further
            # down only runs *after* the guard, so an oversized template
            # default (e.g. a `limit` param defaulting above the row cap)
            # would clamp against a missing value now and get inserted
            # unclamped later when the placeholder is actually bound.
            for param_def in template.get('parameters', []):
                param_name = param_def.get('name')
                if param_name and param_name not in formatted_parameters and 'default' in param_def:
                    formatted_parameters[param_name] = param_def['default']

            sql_query = self._process_sql_template(sql_template, formatted_parameters)

            if self.query_guard_enabled:
                from retrievers.base.query_guard import (
                    QueryGuardError,
                    assert_read_only,
                    assert_single_statement,
                    clamp_bound_limit_parameter,
                    enforce_row_cap,
                    resolve_dialect,
                )
                dialect = resolve_dialect(self._get_datasource_name())
                adapter_label = self.audit_adapter_name or self.__class__.__name__
                try:
                    assert_single_statement(sql_query, dialect=dialect)
                    assert_read_only(sql_query, dialect=dialect)
                    sql_query_before_cap = sql_query
                    sql_query = enforce_row_cap(sql_query, self.query_guard_max_rows, dialect=dialect)
                    if sql_query != sql_query_before_cap:
                        metrics = get_metrics_service_instance()
                        if metrics:
                            metrics.record_intent_row_cap_applied(adapter_label)
                    # enforce_row_cap only clamps a *literal* LIMIT — when the
                    # LIMIT count is bound to a placeholder (e.g. the DuckDB
                    # analytics templates' `LIMIT :limit`), the value isn't in
                    # the SQL text at all, it's in formatted_parameters, which
                    # is resolved before the guard ever runs. Clamp it there.
                    bound_limit_clamped = clamp_bound_limit_parameter(
                        sql_query, formatted_parameters, self.query_guard_max_rows,
                        dialect=dialect,
                        positional_param_names=[p.get('name') for p in template.get('parameters', [])],
                    )
                    if bound_limit_clamped:
                        metrics = get_metrics_service_instance()
                        if metrics:
                            metrics.record_intent_row_cap_applied(adapter_label)
                except QueryGuardError as e:
                    logger.error(
                        f"Query guard rejected rendered SQL for template {template.get('id')}: {e}"
                    )
                    metrics = get_metrics_service_instance()
                    if metrics:
                        metrics.record_intent_guard_rejection(adapter_label, reason=type(e).__name__)
                    return [], f"Query rejected by safety guard: {e}"

            logger.debug(f"Executing SQL: {sql_query}")

            # Detect which placeholder style the rendered SQL uses (shared
            # detection -- see retrievers/base/sql_param_binding.py).
            placeholder_style = detect_placeholder_style(sql_query)
            param_list = template.get('parameters', [])

            if placeholder_style in ('pyformat', 'colon'):
                # Named parameters: %(name)s (pyformat) or :name (colon).
                # Ensure all referenced parameters are in the dict (even if
                # None), falling back to template defaults.
                param_names_in_sql = extract_ordered_param_names(sql_query, placeholder_style)
                for param_name in param_names_in_sql:
                    if param_name not in formatted_parameters:
                        param_def = next((p for p in param_list if p.get('name') == param_name), None)
                        if param_def and 'default' in param_def:
                            formatted_parameters[param_name] = param_def['default']
                        else:
                            formatted_parameters[param_name] = None
                # Use dict for named parameters; each backend's
                # _execute_raw_query converts to its driver's native style
                # (e.g. DuckDB always converts to '?', Athena always converts
                # to pyformat) if it isn't already in that style.
                results = await self.execute_query(sql_query, formatted_parameters)
            elif placeholder_style == 'qmark' and param_list:
                # Positional parameters: ?
                # Build tuple in order of template parameters
                param_tuple = tuple(formatted_parameters.get(p['name'], p.get('default')) for p in param_list)

                # Verify binding count matches placeholder count
                placeholder_count = sql_query.count('?')
                if placeholder_count != len(param_tuple):
                    logger.warning(
                        f"Positional parameter mismatch: SQL has {placeholder_count} placeholders "
                        f"but {len(param_tuple)} values supplied. Template: {template.get('id', 'unknown')}"
                    )

                results = await self.execute_query(sql_query, param_tuple)
            else:
                # No parameters or unknown format, use the dict
                results = await self.execute_query(sql_query, formatted_parameters)

            return results, None

        except Exception as e:  # noqa: BLE001 - SQL execution boundary against arbitrary datasource
            error_msg = str(e)
            logger.error(f"Error executing template: {error_msg}")
            return [], error_msg
    
    def _process_sql_template(self, sql_template: str, parameters: dict[str, Any]) -> str:
        """Process SQL template with parameter substitution."""
        try:
            if self.template_processor:
                rendered = self.template_processor.render_sql(
                    sql_template,
                    parameters=parameters,
                    preserve_unknown=False,
                )
                if '{{' in rendered or '{%' in rendered:
                    logger.debug("Rendered SQL still contains unresolved delimiters: %s", rendered)
                return rendered

            def replace_if_block(match):
                param_name = match.group(1).strip()
                content = match.group(2)
                
                if param_name in parameters and parameters[param_name] is not None:
                    return content
                else:
                    return ""
            
            pattern = r'{% *if +([^%]+) *%}(.*?){% *endif *%}'
            processed_sql = re.sub(pattern, replace_if_block, sql_template, flags=re.DOTALL)

            # Also handle {{param}} template variable substitution
            for param_name, param_value in parameters.items():
                if param_value is not None:
                    processed_sql = processed_sql.replace(f'{{{{{param_name}}}}}', str(param_value))

            return processed_sql.strip()
            
        except Exception as e:  # noqa: BLE001 - SQL template processing boundary, falls back to raw template
            logger.warning(f"Error processing SQL template: {e}")
            return sql_template
    
    def _format_sql_results(self, results: list[dict], template: dict, parameters: dict, similarity: float,
                           original_count: int = None, was_truncated: bool = False) -> list[dict[str, Any]]:
        """Format SQL results into context documents."""
        if not results:
            return [{
                "content": "No results found for your query.",
                "metadata": {
                    "source": "intent",
                    "template_id": template.get('id'),
                    "parameters_used": parameters,
                    "similarity": similarity,
                    "bundled_row_count": 0,
                    "result_count": 0,
                    "total_available": 0,
                    "truncated": False,
                    "has_results": False
                },
                "confidence": similarity
            }]

        # Set original count if not provided
        if original_count is None:
            original_count = len(results)

        formatted_doc = self.domain_adapter.format_document(
            raw_doc=json.dumps(results, default=str),
            metadata={
                "source": "intent",
                "template_id": template.get('id'),
                "query_intent": template.get('description', ''),
                "parameters_used": parameters,
                "results": results,
                "similarity": similarity,
                "bundled_row_count": len(results),
                "result_count": len(results),  # Actual count passed to LLM
                "total_available": original_count,  # Total from SQL
                "truncated": was_truncated,  # Truncation flag
                "has_results": original_count > 0  # Structured signal (Phase 3)
            }
        )

        formatted_doc["confidence"] = similarity

        return [formatted_doc]
    
    async def set_collection(self, collection_name: str) -> None:
        """
        Set the current collection/table for intent-based queries.
        
        Args:
            collection_name: Name of the table to use for SQL execution
        """
        if not collection_name:
            raise ValueError("Collection name cannot be empty")
            
        # Set the collection name (this affects SQL execution context)
        self.collection = collection_name
        logger.debug(f"{self.__class__.__name__} switched to collection (table): {collection_name}")

    async def close(self) -> None:
        """
        Close adapter-specific resources (embedding, inference, template store).
        
        Note: Database connections are managed by the datasource registry with
        reference counting. They should NOT be closed here - the registry will
        close them when the reference count reaches 0.
        """
        errors = []
        
        # DO NOT close database connection here - it's managed by datasource registry
        # The datasource registry uses reference counting and will close the connection
        # when all adapters using it are removed (reference count reaches 0).
        # Closing it here would break other adapters sharing the same datasource.
        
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
