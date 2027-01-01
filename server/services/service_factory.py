"""
Service factory for managing application service initialization and lifecycle.

This module handles the creation, initialization, and management of all services
required by the inference server, including dependency injection and lifecycle management.
"""

import logging
from typing import Any
from fastapi import FastAPI

from utils import is_true_value
from utils.tls_utils import CertificateConfigurationError

from ai_services.registry import register_all_services

logger = logging.getLogger(__name__)


class ServiceFactory:
    """
    Factory class for managing service initialization and lifecycle.

    This class is responsible for:
    - Service discovery and instantiation
    - Dependency injection between services
    - Service lifecycle management
    - Health checking and verification
    """
    
    def __init__(self, config: dict[str, Any], logger: logging.Logger):
        """
        Initialize the ServiceFactory.

        Args:
            config: The application configuration dictionary
            logger: Logger instance for service initialization logging
        """
        self.config = config
        self.logger = logger
        self.chat_history_enabled = is_true_value(config.get('chat_history', {}).get('enabled', False))

        # Register AI services with config to enable selective loading
        register_all_services(config)

        # Log the mode detection for debugging
        logger.debug(f"ServiceFactory initialized - chat_history_enabled={self.chat_history_enabled}")
    
    async def initialize_all_services(self, app: FastAPI) -> None:
        """Initialize all services required by the application."""
        try:
            logger.debug(f"Starting service initialization - chat_history_enabled={self.chat_history_enabled}")

            # Initialize core services (database, cache service)
            await self._initialize_core_services(app)

            # Initialize full mode services
            logger.debug("Initializing full RAG mode services")
            await self._initialize_full_mode_services(app)
            
            # Initialize shared services (Logger, Moderator, Reranker)
            await self._initialize_shared_services(app)
            
            # Initialize LLM client
            await self._initialize_llm_client(app)
            
            # Initialize dependent services (chat service and health service)
            await self._initialize_dependent_services(app)

            # Start the in-process message consumer if configured (requires chat service)
            await self._initialize_message_consumer(app)

            logger.info("All services initialized successfully")
            
        except Exception as e:
            logger.error(f"Failed to initialize services: {e!s}")
            raise
    
    async def _initialize_core_services(self, app: FastAPI) -> None:
        """Initialize core services that are always needed."""
        # Authentication is always enabled (no option to disable)
        auth_enabled = True

        # Initialize database service if needed
        await self._initialize_database_if_needed(app, auth_enabled)

        # Initialize cache service (Redis, Memcached, ...) if enabled
        await self._initialize_cache_service(app)

        # Initialize thread dataset service (shared instance, requires cache service to be initialized first)
        await self._initialize_thread_dataset_service(app)

        # Initialize quota service for rate throttling (requires a cache service)
        await self._initialize_quota_service(app)

        # Initialize authentication service (requires database to be initialized first)
        await self._initialize_auth_service_if_available(app, auth_enabled)
    
    async def _initialize_database_if_needed(self, app: FastAPI, auth_enabled: bool) -> None:
        """Initialize database service if required by current configuration."""
        # Database is required when:
        # - Retriever adapters are present (full mode always initializes database)
        # - OR auth is enabled (for authentication) - auth is always enabled
        # - OR chat_history is enabled (for chat history storage)
        database_required = (
            auth_enabled or
            self.chat_history_enabled
        )

        if database_required:
            await self._initialize_database_service(app)

            # Log the specific reason(s) for database initialization
            reasons = []
            if auth_enabled:
                reasons.append("authentication")
            if self.chat_history_enabled:
                reasons.append("chat history")

            # Get backend type for logging
            backend_type = self.config.get('internal_services', {}).get('backend', {}).get('type', 'mongodb')
            logger.info(f"Database ({backend_type}) initialized for: {', '.join(reasons)}")
    
    async def _initialize_auth_service_if_available(self, app: FastAPI, auth_enabled: bool) -> None:
        """Initialize authentication service if database is available. Auth is always enabled."""
        if hasattr(app.state, 'database_service') and app.state.database_service is not None:
            await self._initialize_auth_service(app)
        else:
            # Auth is always enabled - log error if database is not available
            logger.error("Authentication is required but database service not available - server will not function properly")
        
    async def _initialize_auth_service(self, app: FastAPI) -> None:
        """Initialize the authentication service. Authentication is always enabled."""
        try:
            # Use the shared database service if available
            database_service = getattr(app.state, 'database_service', None)

            # Initialize auth service
            from services.auth_service import AuthService
            auth_service = AuthService(self.config, database_service)
            await auth_service.initialize()

            app.state.auth_service = auth_service
            logger.info("Authentication service initialized successfully")

        except Exception as e:  # noqa: BLE001 - auth service init must not crash startup; degrades to auth disabled
            logger.error(f"Failed to initialize authentication service: {e!s}")
            # Don't fail the entire startup if auth fails, but log it prominently
            app.state.auth_service = None
    
    async def _initialize_full_mode_services(self, app: FastAPI) -> None:
        """Initialize services specific to full RAG mode."""
        # Initialize API Key Service
        await self._initialize_api_key_service(app)
        
        # Initialize Prompt Service
        await self._initialize_prompt_service(app)
        
        # Initialize Vector Store Manager (for adapters that need it)
        await self._initialize_vector_store_manager(app)
        
        # Initialize Dynamic Adapter Manager
        await self._initialize_adapter_manager(app)

        # Configure chat history consistently with inference-only mode
        await self._configure_chat_history_service(app)
    
    async def _initialize_shared_services(self, app: FastAPI) -> None:
        """Initialize services that are used in both modes."""
        # Initialize Logger Service (always needed)
        await self._initialize_logger_service(app)

        # Initialize Pricing Service (for token-usage cost estimation; audit
        # service reads it indirectly via the pipeline, admin routes read
        # app.state.pricing_service directly)
        self._initialize_pricing_service(app)

        # Initialize Audit Service (for audit trail storage)
        await self._initialize_audit_service(app)

        # Initialize Tool Skill Service (Phase 3 DB-backed admin skills;
        # requires database to be initialized first, same as prompts/audit)
        await self._initialize_tool_skill_service(app)

        # Initialize Metrics Service (for monitoring dashboard)
        await self._initialize_metrics_service(app)

        # Cost budgets read their spend from the audit service; alerts are counted in the metrics
        self._initialize_cost_alert_service(app)
        
        # Initialize Clock Service
        await self._initialize_clock_service(app)
        
        # Initialize Moderator Service if enabled
        await self._initialize_moderator_service(app)
        
        # Initialize File Processing Service (for file upload API)
        await self._initialize_file_processing_service(app)

        # Initialize Reranker Service if enabled
        if is_true_value(self.config.get('reranker', {}).get('enabled', False)):
            await self._initialize_reranker_service(app)
        else:
            app.state.reranker_service = None
    
    async def _initialize_llm_client(self, app: FastAPI) -> None:
        """Initialize and verify the LLM client."""
        # Pipeline mode is now the default - no need to create traditional LLM client
        app.state.llm_client = None
        logger.info("Using pipeline architecture - traditional LLM client not needed")
    
    async def _initialize_dependent_services(self, app: FastAPI) -> None:
        """Initialize services that depend on other services."""
        # Initialize Chat Service (always needed)
        chat_history_service = getattr(app.state, 'chat_history_service', None)
        moderator_service = getattr(app.state, 'moderator_service', None)
        clock_service = getattr(app.state, 'clock_service', None)
        cache_service = getattr(app.state, 'cache_service', None)
        adapter_manager = getattr(app.state, 'adapter_manager', None)

        # Use pipeline-based chat service (now the default)
        from services.pipeline_chat_service import PipelineChatService
        audit_service = getattr(app.state, 'audit_service', None)
        database_service = getattr(app.state, 'database_service', None)
        thread_dataset_service = getattr(app.state, 'thread_dataset_service', None)
        file_processing_service = getattr(app.state, 'file_processing_service', None)
        pricing_service = getattr(app.state, 'pricing_service', None)
        app.state.chat_service = PipelineChatService(
            config=self.config,
            logger_service=app.state.logger_service,
            chat_history_service=chat_history_service,
            moderator_service=moderator_service,
            retriever=getattr(app.state, 'retriever', None),
            reranker_service=getattr(app.state, 'reranker_service', None),
            prompt_service=getattr(app.state, 'prompt_service', None),
            clock_service=clock_service,
            cache_service=cache_service,
            adapter_manager=adapter_manager,  # Pass shared adapter manager for reload support
            audit_service=audit_service,  # Pass audit service for audit trail storage
            database_service=database_service,  # Pass shared database service for thread operations
            thread_dataset_service=thread_dataset_service,  # Pass shared thread dataset service
            file_processing_service=file_processing_service,  # Pass for generated image persistence
            pricing_service=pricing_service  # Pass for token-usage cost estimation
        )
        # Initialize the pipeline provider
        try:
            await app.state.chat_service.initialize()
            logger.info("Initialized pipeline-based chat service")
        except ValueError as e:
            if "No service registered for inference with provider" in str(e):
                # Extract available providers from the error message
                error_msg = str(e)

                # Get the configured provider
                configured_provider = self.config.get('general', {}).get('inference_provider', 'unknown')

                logger.warning("=" * 80)
                logger.warning("CONFIGURATION WARNING: Main inference provider not available")
                logger.warning("=" * 80)
                logger.warning(f"The default inference provider '{configured_provider}' is not registered.")
                logger.warning("This is likely because the provider is disabled in config/inference.yaml.")
                logger.warning("")
                logger.warning("The server will continue to start, but:")
                logger.warning("  - Adapters WITHOUT their own inference_provider override will NOT work")
                logger.warning("  - Adapters WITH their own inference_provider override WILL work normally")
                logger.warning("")
                logger.warning("To fix this warning:")
                logger.warning(f"  1. Enable '{configured_provider}' in config/inference.yaml by setting 'enabled: true'")
                logger.warning("  2. Change 'inference_provider' in config/config.yaml to an enabled provider")
                logger.warning("")

                # Try to extract available providers from error message
                if "Available services:" in error_msg:
                    available_inference = error_msg.split("'inference': [")[1].split("]")[0] if "'inference': [" in error_msg else "unknown"
                    logger.warning(f"Available inference providers: [{available_inference}]")

                logger.warning("=" * 80)

                # Mark chat service as initialized but without default provider
                app.state.chat_service._pipeline_initialized = True
                app.state.chat_service._default_provider_available = False
                logger.warning("Chat service initialized WITHOUT default provider - only adapter overrides will work")
            else:
                # Re-raise other ValueError exceptions
                raise
        
        # Initialize Health Service
        from services.health_service import HealthService
        app.state.health_service = HealthService(
            config=self.config,
            datasource_client=getattr(app.state, 'datasource_client', None),
            llm_client=getattr(app.state, 'llm_client', None)  # May be None in pipeline mode
        )
        
        logger.info("Dependent services initialized successfully")
    
    async def _initialize_database_service(self, app: FastAPI) -> None:
        """Initialize database service using factory method."""
        from services.database_service import create_database_service

        # Create database service using factory
        app.state.database_service = create_database_service(self.config)
        app.state.mongodb_service = app.state.database_service

        backend_type = self.config.get('internal_services', {}).get('backend', {}).get('type', 'mongodb')
        logger.info(f"Initializing shared database service ({backend_type})...")

        try:
            await app.state.database_service.initialize()
            logger.info(f"Shared database service ({backend_type}) initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize shared database service: {e!s}")
            raise
    
    async def _initialize_cache_service(self, app: FastAPI) -> None:
        """Initialize the configured cache provider (Redis, Memcached, SQLite, ...) if enabled."""
        from services.cache_backends import (
            create_cache_service,
            get_provider_config,
            is_cache_master_enabled,
            is_provider_enabled,
        )

        if not is_cache_master_enabled(self.config):
            app.state.cache_service = None
            logger.warning(
                "Caching is disabled (internal_services.cache.enabled=false) - no cache service will be "
                "created. Dependent features (quota/throttling hard limits, autocomplete distributed cache, "
                "query burst cache, cache-backed conversation threading) will fall back to in-memory/no-op "
                "behavior. Set internal_services.cache.enabled to true to use these features."
            )
            return

        provider_name, provider_config = get_provider_config(self.config)
        provider_enabled = is_provider_enabled(provider_name, provider_config)

        if not provider_enabled:
            app.state.cache_service = None
            logger.debug(f"Cache service ({provider_name}) is disabled in configuration")
            return

        logger.debug(f"Cache provider configuration ({provider_name}):")
        if provider_config.get('host'):
            logger.debug(f"  Host: {provider_config.get('host')}")
            logger.debug(f"  Port: {provider_config.get('port')}")
        elif provider_config.get('database_path'):
            logger.debug(f"  Database path: {provider_config.get('database_path')}")

        app.state.cache_service = create_cache_service(self.config)
        logger.info(f"Initializing cache service ({provider_name})...")
        try:
            if await app.state.cache_service.initialize():
                logger.info(f"Cache service ({provider_name}) initialized successfully")
            else:
                logger.warning(f"Cache service ({provider_name}) initialization failed - service will be disabled")
                app.state.cache_service = None
        except Exception as e:  # noqa: BLE001 - cache backend init must not crash startup; degrades to cache disabled
            logger.error(f"Failed to initialize cache service ({provider_name}): {e!s}")
            app.state.cache_service = None
    
    async def _initialize_thread_dataset_service(self, app: FastAPI) -> None:
        """Initialize Thread Dataset Service (shared instance for all services)."""
        threading_config = self.config.get('conversation_threading', {})
        threading_enabled = is_true_value(threading_config.get('enabled', False))

        if threading_enabled:
            from services.thread_dataset_service import ThreadDatasetService
            logger.debug("Creating shared ThreadDatasetService instance...")
            # Pass the already-initialized cache_service to avoid creating duplicate instances
            cache_service = getattr(app.state, 'cache_service', None)
            app.state.thread_dataset_service = ThreadDatasetService(self.config, cache_service=cache_service)
            try:
                await app.state.thread_dataset_service.initialize()
                logger.debug("ThreadDatasetService initialized successfully")
            except Exception as e:  # noqa: BLE001 - thread dataset service init must not crash startup; degrades to service disabled
                logger.warning(f"Failed to initialize ThreadDatasetService: {e!s}")
                app.state.thread_dataset_service = None
        else:
            app.state.thread_dataset_service = None
            logger.debug("ThreadDatasetService is disabled (conversation_threading not enabled)")

    def build_message_consumer(self, app: FastAPI):
        """Construct a MessageConsumerService from initialized app.state services.

        Shared by the in-process path (below) and the standalone worker so the
        consumer sees the identical pipeline/auth wiring. Returns None when
        messaging is disabled or its dependencies are unavailable.
        """
        from services.message_brokers import is_messaging_enabled, create_message_broker
        from services.messaging import MessageConsumerService

        if not is_messaging_enabled(self.config):
            return None

        chat_service = getattr(app.state, 'chat_service', None)
        if chat_service is None:
            logger.warning("Messaging enabled but chat service is unavailable - consumer not created")
            return None

        broker = create_message_broker(self.config)
        return MessageConsumerService(
            self.config,
            broker,
            chat_service,
            api_key_service=getattr(app.state, 'api_key_service', None),
            adapter_manager=getattr(app.state, 'adapter_manager', None),
        )

    async def _initialize_message_consumer(self, app: FastAPI) -> None:
        """Start the in-process message consumer when messaging.run_in_server is true."""
        app.state.message_consumer = None

        messaging_config = self.config.get('messaging', {}) or {}
        if not is_true_value(messaging_config.get('enabled', False)):
            logger.debug("Messaging surface disabled")
            return
        if not is_true_value(messaging_config.get('run_in_server', False)):
            logger.info("Messaging enabled but run_in_server is false - use the 'orbit worker' command")
            return

        try:
            consumer = self.build_message_consumer(app)
            if consumer is None:
                return
            await consumer.start()
            app.state.message_consumer = consumer
            logger.info("In-process message consumer started")
        except Exception as e:  # noqa: BLE001 - message consumer startup must not crash the app; degrades to consumer disabled
            logger.error(f"Failed to start message consumer: {e!s}")
            app.state.message_consumer = None

    async def _initialize_quota_service(self, app: FastAPI) -> None:
        """
        Initialize Quota Service for rate throttling.

        Raises if throttling is enabled but can't be enforced: the throttle
        middleware lets every request through when there is no quota service.
        """
        throttle_config = self.config.get('security', {}).get('throttling', {})
        throttle_enabled = is_true_value(throttle_config.get('enabled', False))

        if not throttle_enabled:
            app.state.quota_service = None
            app.state.quota_background_tasks = None
            logger.debug("Quota Service disabled (throttling not enabled)")
            return

        # Throttling requires a cache service
        cache_service = getattr(app.state, 'cache_service', None)
        if not cache_service or not cache_service.enabled:
            raise RuntimeError(
                "Refusing to start: throttling is enabled but its cache is not available. Check that the "
                "cache provider (internal_services.cache) is enabled and reachable, or set "
                "security.throttling.enabled to false to start without it."
            )

        try:
            from services.quota_service import QuotaService
            from services.quota_background_tasks import QuotaBackgroundTasks

            # Get database service for quota persistence
            database_service = getattr(app.state, 'database_service', None)

            # Create quota service
            app.state.quota_service = QuotaService(
                self.config,
                database_service=database_service,
                cache_service=cache_service
            )
            await app.state.quota_service.initialize()

            # Start background tasks for periodic sync
            sync_interval = throttle_config.get('usage_sync_interval_seconds', 60)
            app.state.quota_background_tasks = QuotaBackgroundTasks(
                app.state.quota_service,
                sync_interval=sync_interval
            )
            await app.state.quota_background_tasks.start()

            logger.info("Quota Service initialized successfully")

        except Exception as e:
            raise RuntimeError(
                f"Refusing to start: throttling is enabled but its quota service could not be initialized: {e}. "
                "Fix the error, or set security.throttling.enabled to false to start without it."
            ) from e
    
    async def _initialize_chat_history_service(self, app: FastAPI) -> None:
        """Initialize Chat History Service."""
        logger.debug("Creating Chat History Service instance...")
        from services.chat_history_service import ChatHistoryService
        # Use shared thread_dataset_service if available
        thread_dataset_service = getattr(app.state, 'thread_dataset_service', None)
        app.state.chat_history_service = ChatHistoryService(
            self.config,
            app.state.database_service,
            thread_dataset_service=thread_dataset_service,
            adapter_manager=getattr(app.state, 'adapter_manager', None)
        )
        logger.debug("Initializing Chat History Service...")
        try:
            await app.state.chat_history_service.initialize()
            logger.info("Chat History Service initialized successfully")

            # Verify chat history service is working
            logger.debug("Performing Chat History Service health check...")
            health = await app.state.chat_history_service.health_check()
            if health["status"] != "healthy":
                logger.error(f"Chat History Service health check failed: {health}")
                app.state.chat_history_service = None
            else:
                logger.debug(f"Chat History Service health check passed: {health}")
        except Exception as e:  # noqa: BLE001 - chat history service init must not crash startup; feature is optional
            logger.error(f"Failed to initialize Chat History Service: {e!s}")
            # Don't raise - chat history is optional
            app.state.chat_history_service = None

    async def _configure_chat_history_service(self, app: FastAPI) -> None:
        """Enable or disable chat history service based on configuration."""
        if self.chat_history_enabled:
            logger.debug("Chat history is enabled - initializing Chat History Service")
            await self._initialize_chat_history_service(app)
        else:
            app.state.chat_history_service = None
            logger.info("Chat history is disabled")
    
    async def _initialize_api_key_service(self, app: FastAPI) -> None:
        """Initialize API Key Service."""
        from services.api_key_service import ApiKeyService
        app.state.api_key_service = ApiKeyService(self.config, app.state.database_service)
        logger.debug("Initializing API Key Service...")
        try:
            await app.state.api_key_service.initialize()
            logger.info("API Key Service initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize API Key Service: {e!s}")
            raise

    async def _initialize_prompt_service(self, app: FastAPI) -> None:
        """Initialize Prompt Service."""
        from services.prompt_service import PromptService
        # Pass the already-initialized cache_service to avoid creating duplicate instances
        cache_service = getattr(app.state, 'cache_service', None)
        app.state.prompt_service = PromptService(
            self.config,
            database_service=app.state.database_service,
            cache_service=cache_service
        )
        logger.debug("Initializing Prompt Service...")
        try:
            await app.state.prompt_service.initialize()
            logger.info("Prompt Service initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize Prompt Service: {e!s}")
            raise
    
    async def _initialize_tool_skill_service(self, app: FastAPI) -> None:
        """Initialize the DB-backed Tool Skill Service (docs/roadmap/mcp-tool-skills.md
        Phase 3) and merge its enabled skills into the process-wide
        ``ToolSkillRegistry`` (file skills loaded lazily on first use by the
        pipeline steps; this only adds the database layer on top, DB winning
        on a name collision per §2.6). A missing database service (no auth
        backend configured) leaves tool skills file-only, matching Phase 1/2
        behavior — not a startup failure."""
        database_service = getattr(app.state, 'database_service', None)
        if database_service is None:
            app.state.tool_skill_service = None
            return

        from services.tool_skill_service import ToolSkillService, refresh_tool_skill_registry_db
        app.state.tool_skill_service = ToolSkillService(self.config, database_service=database_service)
        try:
            await app.state.tool_skill_service.initialize()
            await refresh_tool_skill_registry_db(self.config, app.state.tool_skill_service)
            logger.info("Tool Skill Service initialized successfully")
        except Exception as e:  # noqa: BLE001 - tool skill service init must not crash startup; degrades to service disabled
            logger.error(f"Failed to initialize Tool Skill Service: {e!s}")
            app.state.tool_skill_service = None

    async def _initialize_adapter_manager(self, app: FastAPI) -> None:
        """Initialize Dynamic Adapter Manager for adapter-based routing."""
        try:
            # Always use fault tolerant adapter manager (core functionality)
            from services.fault_tolerant_adapter_manager import FaultTolerantAdapterManager
            from services.dynamic_adapter_manager import AdapterProxy
            
            # Create the fault tolerant adapter manager
            adapter_manager = FaultTolerantAdapterManager(self.config, app.state)
            
            # Create an adapter proxy that provides a retriever-like interface
            adapter_proxy = AdapterProxy(adapter_manager)
            
            # Store both the manager and proxy in app state
            app.state.adapter_manager = adapter_manager
            app.state.retriever = adapter_proxy  # LLM clients expect 'retriever'
            
            logger.debug("Fault Tolerant Adapter Manager initialized successfully")
            
            # Log available adapters - use the base adapter manager for both types
            base_adapter_manager = adapter_manager.base_adapter_manager if hasattr(adapter_manager, 'base_adapter_manager') else adapter_manager
            available_adapters = base_adapter_manager.get_available_adapters()
            logger.debug(f"Available adapters: {available_adapters}")
            self._warn_deprecated_voice_key_alias(base_adapter_manager, available_adapters)
            
            # Preload all adapters in parallel to prevent sequential blocking
            if available_adapters:
                # Get timeout from config (default 120s for Ollama cold starts)
                preload_timeout = self.config.get('performance', {}).get('adapter_preload_timeout', 120.0)
                logger.debug(f"Starting parallel adapter preloading (timeout: {preload_timeout}s per adapter)...")
                preload_results = await base_adapter_manager.preload_all_adapters(timeout_per_adapter=preload_timeout)
                
                # Log preloading results
                successful_adapters = [name for name, result in preload_results.items() if result["success"]]
                failed_adapters = [name for name, result in preload_results.items() if not result["success"]]
                
                logger.info(f"Adapter preloading completed: {len(successful_adapters)}/{len(available_adapters)} successful")
                if failed_adapters:
                    logger.warning(f"Failed to preload adapters: {failed_adapters}")
            
        except Exception as e:
            logger.error(f"Failed to initialize Dynamic Adapter Manager: {e!s}")
            raise
    
    @staticmethod
    def _warn_deprecated_voice_key_alias(adapter_manager, adapter_names) -> None:
        """
        Name each realtime voice adapter that still refuses keyless callers through
        requires_api_key_validation: true. The voice route honors it for one more
        release only; capabilities.requires_api_key replaces it.
        """
        from adapters.capabilities import uses_deprecated_voice_key_alias

        for name in adapter_names or []:
            if uses_deprecated_voice_key_alias(adapter_manager.get_adapter_config(name)):
                logger.warning(
                    "Adapter '%s': using capabilities.requires_api_key_validation: true to refuse keyless "
                    "/ws/voice callers is deprecated and stops working in the next release. Set "
                    "capabilities.requires_api_key: true instead (it refuses keyless callers under "
                    "api_keys.allow_default; requires_api_key_validation only passes the key to retrievers).",
                    name,
                )

    async def _shutdown_fault_tolerance_services(self, app: FastAPI) -> None:
        """Shutdown fault tolerance services."""
        try:
            adapter_manager = getattr(app.state, 'adapter_manager', None)
            if adapter_manager is not None and hasattr(adapter_manager, 'cleanup'):
                await adapter_manager.cleanup()
            logger.info("Fault tolerance services shutdown successfully")
        except Exception as e:  # noqa: BLE001 - best-effort shutdown of fault tolerance services; must not block other shutdown steps
            logger.error(f"Error shutting down fault tolerance services: {e!s}")
    
    async def _initialize_logger_service(self, app: FastAPI) -> None:
        """Initialize Logger Service."""
        from services.logger_service import LoggerService
        app.state.logger_service = LoggerService(self.config)
        await app.state.logger_service.initialize_elasticsearch()
        logger.info("Logger Service initialized successfully")

    def _initialize_pricing_service(self, app: FastAPI) -> None:
        """Initialize the local pricing table used to estimate inference cost."""
        try:
            from services.pricing_service import PricingService
            app.state.pricing_service = PricingService(self.config)
            logger.debug("Pricing Service initialized")
        except Exception as e:  # noqa: BLE001 - pricing service init must not crash startup; degrades to service disabled
            logger.warning(f"Failed to initialize Pricing Service: {e!s}")
            app.state.pricing_service = None

    async def _initialize_audit_service(self, app: FastAPI) -> None:
        """Initialize Audit Service for audit trail storage."""
        try:
            audit_config = self.config.get('internal_services', {}).get('audit', {})
            audit_enabled = audit_config.get('enabled', True)

            if not audit_enabled:
                app.state.audit_service = None
                logger.info("Audit Service disabled by configuration")
                return

            from services.audit import AuditService

            # Get database service if available (for SQLite/MongoDB backends)
            database_service = getattr(app.state, 'database_service', None)
            # api_key_service is initialized earlier in _initialize_full_mode_services;
            # passed through so log_conversation can resolve a stable key id
            # (see docs/roadmap/costs-by-api-key.md Phase 4).
            api_key_service = getattr(app.state, 'api_key_service', None)

            app.state.audit_service = AuditService(self.config, database_service, api_key_service)
            await app.state.audit_service.initialize()

            logger.info(f"Audit Service initialized with {app.state.audit_service.backend_name} backend")

        except CertificateConfigurationError:
            raise  # a configuration error, not an outage: don't run without the audit trail
        except Exception as e:  # noqa: BLE001 - audit service init must not crash startup; degrades to service disabled
            logger.warning(f"Failed to initialize Audit Service: {e!s}")
            # Don't fail startup if audit service fails
            app.state.audit_service = None

    def _initialize_cost_alert_service(self, app: FastAPI) -> None:
        """Set up the cost budgets; None when there are none. Starts tasks only for budgets with transports."""
        from services.alert_delivery_store import AlertDeliveryStore
        from services.alert_dispatcher import AlertDispatcher
        from services.cost_alert_scheduler import CostAlertScheduler
        from services.cost_alert_service import CostAlertService, parse_cost_alerts
        from services.notification_transports import WebhookTransport

        settings = parse_cost_alerts(self.config)
        budgets = settings.budgets
        audit_service = getattr(app.state, 'audit_service', None)
        app.state.cost_alert_service = CostAlertService(budgets, audit_service) if budgets else None
        app.state.cost_alert_scheduler = None
        if budgets and audit_service is None:
            logger.warning(
                "Cost budgets are configured but cannot be evaluated: "
                "they need internal_services.audit.enabled: true."
            )
        if not settings.transports or audit_service is None:
            return
        database_service = getattr(app.state, 'database_service', None)
        if database_service is None:
            logger.warning("Cost alerts are configured but cannot be sent: the database is not available.")
            return
        if metrics_service := getattr(app.state, 'metrics_service', None):
            metrics_service.prepare_cost_alert_deliveries(list(settings.transports))
        store = AlertDeliveryStore(database_service)
        transports = {name: WebhookTransport(webhook) for name, webhook in settings.transports.items()}
        app.state.cost_alert_scheduler = CostAlertScheduler(
            app.state.cost_alert_service, store, AlertDispatcher(store, transports), settings.evaluation_interval_seconds,
        )
        app.state.cost_alert_scheduler.start()
        logger.info(
            "Cost alerts started: checking every %d seconds, sending through %s",
            settings.evaluation_interval_seconds, ", ".join(transports),
        )

    async def _initialize_metrics_service(self, app: FastAPI) -> None:
        """Initialize Metrics Service for monitoring."""
        from services.metrics_service import MetricsService, set_metrics_service_instance
        try:
            # Check if monitoring is enabled in configuration
            monitoring_config = self.config.get('monitoring', {})
            monitoring_enabled = monitoring_config.get('enabled', True)

            if not monitoring_enabled:
                app.state.metrics_service = None
                # Retrievers read the metrics service via a module-level
                # singleton (they have no access to app.state), so a stale
                # instance from a previous app/test run must be cleared here
                # too — otherwise it keeps getting written to even though
                # this app considers metrics disabled.
                set_metrics_service_instance(None)
                logger.info("Metrics Service disabled by configuration")
                return

            app.state.metrics_service = MetricsService(self.config)
            await app.state.metrics_service.start_collection()
            set_metrics_service_instance(app.state.metrics_service)
            logger.info("Metrics Service initialized successfully")
        except Exception as e:  # noqa: BLE001 - metrics service init must not crash startup; degrades to service disabled
            logger.warning(f"Failed to initialize Metrics Service: {e!s}")
            # Don't fail startup if metrics service fails
            app.state.metrics_service = None
            set_metrics_service_instance(None)
    
    async def _initialize_clock_service(self, app: FastAPI) -> None:
        """Initialize the Clock Service."""
        clock_config = self.config.get('clock_service', {'enabled': False})
        if clock_config.get('enabled'):
            from services.clock_service import ClockService
            app.state.clock_service = ClockService(clock_config)
            logger.info("ClockService initialized successfully.")
        else:
            app.state.clock_service = None
            logger.info("ClockService is disabled in configuration.")
    
    async def _initialize_moderator_service(self, app: FastAPI) -> None:
        """Initialize Moderator Service if enabled."""
        # Get safety configuration
        safety_config = self.config.get('safety', {})
        
        # Check if safety is enabled
        safety_enabled = is_true_value(safety_config.get('enabled', False))
        
        if safety_enabled:
            from services.moderator_service import ModeratorService
            app.state.moderator_service = ModeratorService(self.config)
            logger.info("Initializing Moderator Service...")
            try:
                await app.state.moderator_service.initialize()
                logger.info("Moderator Service initialized successfully")
            except Exception as e:  # noqa: BLE001 - moderator service init must not crash startup; degrades to service disabled
                logger.error(f"Failed to initialize Moderator Service: {e!s}")
                # Don't raise here - allow server to continue without Moderator
                app.state.moderator_service = None
                logger.warning("Continuing without Moderator Service")
        else:
            app.state.moderator_service = None
            logger.info("Safety is disabled, skipping Moderator Service initialization")
    
    
    async def _initialize_file_processing_service(self, app: FastAPI) -> None:
        """Initialize File Processing Service for file upload API."""
        try:
            from services.file_processing.file_processing_service import FileProcessingService

            # Initialize file processing service with config and app_state for adapter-aware vision provider
            app.state.file_processing_service = FileProcessingService(
                config=self.config,
                app_state=app.state
            )
            logger.info("File Processing Service initialized successfully")
        except Exception as e:  # noqa: BLE001 - file processing service init must not crash startup; degrades to service disabled
            logger.error(f"Failed to initialize File Processing Service: {e!s}")
            # Don't raise - allow server to continue without file processing
            app.state.file_processing_service = None
            logger.warning("Continuing without File Processing Service")
    
    async def _initialize_reranker_service(self, app: FastAPI) -> None:
        """Initialize Reranker Service if enabled using the new unified architecture."""
        # Early return if reranker is disabled
        if not is_true_value(self.config.get('reranker', {}).get('enabled', False)):
            app.state.reranker_service = None
            logger.info("Reranker is disabled, skipping initialization")
            return

        # Create reranker service using the new unified architecture
        from services.reranker_service_manager import RerankingServiceManager

        try:
            # Get the provider name from config
            provider_name = self.config.get('reranker', {}).get('provider', 'ollama')

            # Create the reranker service (singleton)
            app.state.reranker_service = RerankingServiceManager.create_reranker_service(
                self.config,
                provider_name
            )

            # Initialize the reranker service
            if await app.state.reranker_service.initialize():
                logger.info(f"Reranker Service initialized successfully (provider: {provider_name})")
            else:
                logger.error("Failed to initialize Reranker Service")
                app.state.reranker_service = None

        except ValueError as e:
            logger.warning(f"Reranker provider not available: {e!s}")
            app.state.reranker_service = None
        except Exception as e:  # noqa: BLE001 - reranker service init must not crash startup; degrades to service disabled
            logger.error(f"Failed to initialize Reranker Service: {e!s}")
            app.state.reranker_service = None
    
    async def _initialize_vector_store_manager(self, app: FastAPI) -> None:
        """Initialize Vector Store Manager for adapters that need vector storage.
        
        This is initialized lazily - the manager is created but stores are only
        initialized when adapters actually request them.
        """
        try:
            # Check if vector stores configuration exists
            vector_stores_config = self.config.get('vector_stores', {})
            
            # Check if any vector store is enabled
            vector_stores_enabled = False
            for store_type in ['chroma', 'pinecone', 'qdrant']:
                if vector_stores_config.get(store_type, {}).get('enabled', False):
                    vector_stores_enabled = True
                    break
            
            if not vector_stores_enabled:
                app.state.vector_store_manager = None
                app.state.store_manager = None
                logger.info("No vector stores enabled in configuration")
                return
            
            # Import and create the store manager
            from vector_stores import get_store_manager
            
            # Look for stores configuration file
            stores_config_path = self.config.get('stores_config_path', 'config/stores.yaml')
            
            # Create the store manager (singleton)
            store_manager = get_store_manager(stores_config_path)
            app.state.vector_store_manager = store_manager
            app.state.store_manager = store_manager
            
            logger.debug("Store Manager initialized (lazy loading enabled)")
            
            # Log available store types
            stats = app.state.vector_store_manager.get_statistics()
            logger.debug(f"Available vector store types: {stats.get('available_store_types', [])}")
            
        except ImportError as e:
            logger.warning(f"Vector stores module not available: {e}")
            app.state.vector_store_manager = None
            app.state.store_manager = None
        except Exception as e:  # noqa: BLE001 - vector store manager init must not crash startup; degrades to stores disabled
            logger.warning(f"Failed to initialize Store Manager: {e}")
            # Don't fail startup if vector stores fail
            app.state.vector_store_manager = None
            app.state.store_manager = None
