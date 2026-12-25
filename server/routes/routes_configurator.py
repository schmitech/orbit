"""
Route configuration utilities for the inference server.

This module handles all route setup and configuration, including:
- Endpoint registration and configuration
- Dependency injection setup
- Request validation and authentication
- Response formatting and error handling
"""

import json
import uuid
import logging
from typing import Optional, Any
from fastapi import APIRouter, FastAPI, Request, Depends, HTTPException, Response
from fastapi.responses import JSONResponse, StreamingResponse
from bson import ObjectId
from pydantic import BaseModel, ConfigDict, Field

from adapters.capabilities import ApiKeyRequiredError, AuthenticatedUserRequiredError, refuses_keyless
from utils import is_true_value
from utils.text_utils import hash_api_key
from services.chat_history_service import ChatHistoryUnavailableError, SessionOwnershipError
from utils.ip_utils import extract_ip, parse_trusted_networks
from services.stream_registry import stream_registry
from ai_services.services.inference_service import OpenAIResponseFormatter
from services.chat_handlers.streaming_events import (
    AudioChunkEvent,
    DoneEvent,
    ErrorEvent,
    RawEvent,
    ResponseEvent,
)
from routes.auth_helpers import (
    resolve_authenticated_user,
    resolve_authenticated_user_id,
    resolve_api_key,
    is_authenticated_user_required,
)

logger = logging.getLogger(__name__)


class RouteConfigurator:
    """
    Handles all aspects of route configuration for the inference server.
    
    This class is responsible for:
    - Setting up API endpoints and their dependencies
    - Configuring request validation and authentication
    - Managing response formatting and error handling
    - Providing extensible endpoint registration
    """
    
    def __init__(self, config: dict[str, Any], logger: logging.Logger):
        """
        Initialize the RouteConfigurator.
        
        Args:
            config: The application configuration dictionary
            logger: Logger instance for route configuration logging
        """
        self.config = config
        self.logger = logger
        # Reuse the rate limiter's proxy-trust configuration exactly, so the
        # chat audit trail can't disagree with the rate limiter and admin IP
        # allowlist about who a request actually came from.
        self._rate_limit_cfg = ((config or {}).get("security", {}) or {}).get("rate_limiting", {}) or {}
    
    def configure_routes(self, app: FastAPI) -> None:
        """
        Configure all routes and endpoints for the FastAPI application.
        
        This method sets up all the API endpoints and their dependencies, including:
        - Chat endpoint with MCP protocol support
        - Health check endpoint
        - API key management endpoints
        - System prompt management endpoints
        
        Each endpoint is configured with appropriate:
        - Request validation
        - Authentication checks
        - Response formatting
        - Error handling
        
        Args:
            app: The FastAPI application instance
        """
        # Configure dependencies
        self._create_dependencies()

        self._configure_error_handlers(app)

        # Configure basic endpoints
        self._configure_basic_endpoints(app)

        # Configure main chat endpoint
        self._configure_chat_endpoint(app)

        # Configure stop streaming endpoint
        self._configure_stop_endpoint(app)

        # Configure autocomplete endpoint
        self._configure_autocomplete_endpoint(app)

        # Configure health endpoint
        self._configure_health_endpoint(app)

        # Configure thread endpoints
        self._configure_thread_endpoints(app)

        # Configure feedback endpoints
        self._configure_feedback_endpoints(app)

        # Include admin router
        self._include_admin_routes(app)

        logger.info("Routes configured successfully")

    def _create_dependencies(self) -> None:
        """Create all FastAPI dependencies as instance attributes."""
        self.get_chat_service = self._create_chat_service_dependency()
        self.get_health_service = self._create_health_service_dependency()
        self.get_api_key_service = self._create_api_key_service_dependency()
        self.get_prompt_service = self._create_prompt_service_dependency()
        self.get_thread_service = self._create_thread_service_dependency()
        self.get_feedback_service = self._create_feedback_service_dependency()
        self.get_autocomplete_service = self._create_autocomplete_service_dependency()
        self.validate_session_id = self._create_session_validator()
        self.get_user_id = self._create_user_id_extractor()
        self.get_api_key = self._create_api_key_validator()
        self.check_not_paused = self._create_pause_check()

    def _create_pause_check(self):
        """Create dependency that rejects new chat requests while the server is paused."""
        from services.pause_state import is_paused

        async def check_not_paused(request: Request):
            if await is_paused(request.app.state):
                raise HTTPException(status_code=503, detail="Server is paused")
        return check_not_paused

    def _create_chat_service_dependency(self):
        """Create chat service dependency."""
        async def get_chat_service(request: Request):
            if not hasattr(request.app.state, 'chat_service'):
                # Chat service should always be initialized by ServiceFactory
                # If it's missing, there's a configuration issue
                raise RuntimeError("Chat service not initialized. Please check server initialization.")
            return request.app.state.chat_service
        return get_chat_service
    
    def _create_health_service_dependency(self):
        """Create health service dependency."""
        async def build(request: Request):
            from services.health_service import HealthService
            return HealthService(
                config=request.app.state.config,
                datasource_client=getattr(request.app.state, 'datasource_client', None),
                llm_client=request.app.state.llm_client
            )
        return self._create_lazy_service_dependency('health_service', build)

    def _resolve_api_key(self, request: Request) -> Optional[str]:
        """Return the raw API key from X-API-Key or Authorization: Bearer (in that order)."""
        return resolve_api_key(request, self.config, allow_bearer_fallback=True)

    @staticmethod
    def _adapter_manager(request: Request):
        return (
            getattr(request.app.state, 'fault_tolerant_adapter_manager', None)
            or getattr(request.app.state, 'adapter_manager', None)
        )

    @classmethod
    def _adapter_config(cls, request: Request, adapter_name: str) -> dict[str, Any] | None:
        adapter_manager = cls._adapter_manager(request)
        return adapter_manager.get_adapter_config(adapter_name) if adapter_manager else None

    @classmethod
    def _skill_adapter_config(cls, request: Request, skill: str | None) -> dict[str, Any] | None:
        """The config of the adapter a skill routes to, or None when it routes nowhere."""
        if not skill:
            return None
        adapter_manager = cls._adapter_manager(request)
        if not adapter_manager or not hasattr(adapter_manager, 'get_skill_adapter'):
            return None
        skill_adapter = adapter_manager.get_skill_adapter(skill)
        return adapter_manager.get_adapter_config(skill_adapter) if skill_adapter else None

    @classmethod
    async def _authenticated_for_skill(
        cls, request: Request, skill: str | None, caller_adapter: str | None = None
    ) -> bool:
        """
        Return whether the caller is an authenticated user, refusing (401) a request
        whose explicit skill routes to an adapter that requires one when it is not.

        get_api_key enforced requires_authenticated_user only for the key's own
        adapter (GHSA-2gwv-mqj8-v8gj). Checking here answers a stream with a 401
        instead of an error event; build_context checks again, which also covers
        auto-detected skills.

        With caller_adapter (the chat routes), only a skill in that adapter's
        available_skills is checked: build_context refuses any other skill as
        unavailable before routing, and a login cannot change that.
        """
        if await resolve_authenticated_user(request):
            return True
        if skill and caller_adapter is not None:
            caller_config = cls._adapter_config(request, caller_adapter) or {}
            if skill not in (caller_config.get('capabilities') or {}).get('available_skills', []):
                return False
        skill_config = cls._skill_adapter_config(request, skill)
        if skill_config is not None and is_authenticated_user_required(request.app.state.config, skill_config):
            raise HTTPException(
                status_code=401,
                detail=str(AuthenticatedUserRequiredError()),
                headers={"WWW-Authenticate": 'Bearer realm="orbit"'},
            )
        return False

    def _create_api_key_service_dependency(self):
        """Create API key service dependency."""
        async def get_api_key_service(request: Request):
            return request.app.state.api_key_service
        return get_api_key_service

    def _create_prompt_service_dependency(self):
        """Create prompt service dependency."""
        async def get_prompt_service(request: Request):
            return request.app.state.prompt_service
        return get_prompt_service

    def _create_lazy_service_dependency(self, attr_name: str, build):
        """Create a dependency that lazily constructs and caches a service on app.state.

        `build` is an async factory receiving the request and returning an
        initialized service instance.
        """
        async def get_service(request: Request):
            if not hasattr(request.app.state, attr_name):
                service = await build(request)
                if hasattr(service, 'initialize'):
                    await service.initialize()
                setattr(request.app.state, attr_name, service)
            return getattr(request.app.state, attr_name)
        return get_service

    def _create_thread_service_dependency(self):
        """Create thread service dependency."""
        async def build(request: Request):
            from services.thread_service import ThreadService
            # Use shared thread_dataset_service if available
            thread_dataset_service = getattr(request.app.state, 'thread_dataset_service', None)
            database_service = getattr(request.app.state, 'database_service', None)
            return ThreadService(
                request.app.state.config,
                database_service=database_service,
                dataset_service=thread_dataset_service
            )
        return self._create_lazy_service_dependency('thread_service', build)

    def _create_feedback_service_dependency(self):
        """Create feedback service dependency."""
        async def build(request: Request):
            from services.feedback_service import FeedbackService
            database_service = getattr(request.app.state, 'database_service', None)
            return FeedbackService(
                request.app.state.config,
                database_service=database_service
            )
        return self._create_lazy_service_dependency('feedback_service', build)

    def _create_autocomplete_service_dependency(self):
        """Create autocomplete service dependency."""
        async def build(request: Request):
            from services.autocomplete_service import AutocompleteService
            adapter_manager = getattr(request.app.state, 'adapter_manager', None)
            cache_service = getattr(request.app.state, 'cache_service', None)
            return AutocompleteService(
                request.app.state.config,
                adapter_manager=adapter_manager,
                cache_service=cache_service
            )
        return self._create_lazy_service_dependency('autocomplete_service', build)
    
    def _create_session_validator(self):
        """Create session ID validation dependency."""
        async def validate_session_id(request: Request) -> Optional[str]:
            """
            Validate the session ID from the request header.
            Requires clients to provide their own session ID if session_id.enabled is true.
            
            Args:
                request: The incoming request
                
            Returns:
                The validated session ID or None if session validation is disabled
            
            Raises:
                HTTPException: If session ID is missing or empty when session validation is enabled
            """
            # Check if session ID validation is enabled
            session_enabled = is_true_value(request.app.state.config.get('general', {}).get('session_id', {}).get('required', False))
            
            if not session_enabled:
                # Check if chat history requires session ID
                chat_history_config = request.app.state.config.get('chat_history', {})
                chat_history_enabled = is_true_value(chat_history_config.get('enabled', True))
                session_required = chat_history_config.get('session', {}).get('required', True)
                
                if chat_history_enabled and session_required:
                    # Get session ID header name from chat history config
                    session_header = chat_history_config['session']['header_name']
                    session_id = request.headers.get(session_header)
                    
                    if not session_id or not session_id.strip():
                        # Check if auto-generate is enabled
                        if chat_history_config.get('session', {}).get('auto_generate', True):
                            session_id = str(uuid.uuid4())
                            # Marked so the chat routes can keep the request stateless
                            # while chat history is unavailable (see _history_session_id).
                            request.state.session_id_generated = True
                            logger.debug("Auto-generated session ID: %s", session_id)
                        else:
                            raise HTTPException(
                                status_code=400,
                                detail=f"Session ID is required. Please provide a non-empty string in the {session_header} header."
                            )
                    
                    return session_id.strip()
                else:
                    return None
            
            # Get session ID header name from config
            session_header = request.app.state.config['general']['session_id']['header_name']
            session_id = request.headers.get(session_header)
            
            if not session_id or not session_id.strip():
                raise HTTPException(
                    status_code=400,
                    detail=f"Session ID is required. Please provide a non-empty string in the {session_header} header."
                )
            
            return session_id.strip()
        return validate_session_id
    
    def _create_user_id_extractor(self):
        """Create user ID extraction dependency."""
        async def get_user_id(request: Request) -> Optional[str]:
            """
            Extract the authenticated user ID, falling back to the user header.

            Args:
                request: The incoming request

            Returns:
                The authenticated/user header ID if provided, None otherwise
            """
            auth_user_id = await resolve_authenticated_user_id(request)
            if auth_user_id:
                return auth_user_id

            # Get user header configuration from chat history config
            chat_history_config = request.app.state.config.get('chat_history', {})
            user_config = chat_history_config.get('user', {})

            if not user_config:
                return None

            user_header = user_config.get('header_name', 'X-User-ID')
            user_required = user_config.get('required', False)

            # Once a deployment requires an authenticated user, X-User-ID is
            # unverified/spoofable and must not be trusted as an identity
            # source — the bearer identity (or its absence) is authoritative.
            if is_true_value(request.app.state.config.get('auth', {}).get('require_authenticated_user', False)):
                if user_required:
                    raise HTTPException(
                        status_code=401,
                        detail="Authentication required. Send Authorization: Bearer <user-token>.",
                        headers={"WWW-Authenticate": 'Bearer realm="orbit"'},
                    )
                return None

            user_id = request.headers.get(user_header)

            if user_required and not user_id:
                raise HTTPException(
                    status_code=400,
                    detail=f"User ID is required. Please provide a non-empty string in the {user_header} header."
                )

            return user_id.strip() if user_id else None
        return get_user_id
    
    def _create_api_key_validator(self):
        """Create API key validation dependency."""
        async def get_api_key(request: Request) -> tuple[Optional[str], Optional[ObjectId]]:
            """
            Extract API key from request headers and validate it.

            When auth.require_authenticated_user is set (globally, or via an
            adapter's capabilities.requires_authenticated_user override), a
            valid Authorization: Bearer <user-token> becomes mandatory and
            that header is no longer read as an API key fallback — it's
            reserved for identity. /health stays reachable without
            credentials so liveness probes keep working; every other bypass
            path (missing api_key_service, api_keys.enabled=false, an empty
            key resolving via allow_default) still enforces the requirement,
            since silently exempting a bypass lane from an "enforcement"
            flag defeats its purpose.

            Args:
                request: The incoming request

            Returns:
                Tuple of (adapter_name, system_prompt_id) associated with the API key
            """
            config = request.app.state.config
            is_health = request.url.path == "/health"
            require_for_health = is_true_value(config.get('api_keys', {}).get('require_for_health', False))

            # Phase A: resolve identity before touching the API key, so it's
            # available both for the per-key allowlist below and for the
            # requirement check once the adapter is known. This also caches
            # the token validation so get_user_id doesn't repeat it.
            global_strict = is_true_value(config.get('auth', {}).get('require_authenticated_user', False))
            current_user = await resolve_authenticated_user(request)
            current_user_id = current_user.get("id") if current_user else None
            current_user_email = current_user.get("email") if current_user else None

            # Get API key from X-API-Key or Authorization: Bearer for OpenAI-compatible
            # clients. In strict mode, Authorization: Bearer is reserved for the user
            # token and must never be re-read as an API key, valid or not.
            api_key = resolve_api_key(request, config, allow_bearer_fallback=not global_strict)

            if is_health and not require_for_health:
                return "default", None

            def _enforce_identity(adapter_config: Optional[dict[str, Any]]) -> None:
                if current_user or not is_authenticated_user_required(config, adapter_config):
                    return
                raise HTTPException(
                    status_code=401,
                    detail=(
                        "Invalid or expired authentication token."
                        if request.headers.get("Authorization")
                        else "Authentication required. This deployment requires an authenticated user: "
                             "send Authorization: Bearer <user-token> and put the API key in the "
                             "X-API-Key header."
                    ),
                    headers={"WWW-Authenticate": 'Bearer realm="orbit"'},
                )

            # Check if API key service is available
            if not hasattr(request.app.state, 'api_key_service') or request.app.state.api_key_service is None:
                # If no API key service is available, allow access with default collection
                # This handles the case where API keys are disabled in config
                api_keys_enabled = is_true_value(config.get('api_keys', {}).get('enabled', True))
                if not api_keys_enabled:
                    _enforce_identity(None)
                    return "default", None
                raise HTTPException(status_code=503, detail="API key service is not available")

            # Validate API key and get adapter name and system prompt ID
            try:
                # Get adapter manager from app state to check live configs (respects hot-reload)
                adapter_manager = getattr(request.app.state, 'adapter_manager', None)
                adapter_name, system_prompt_id = await request.app.state.api_key_service.get_adapter_for_api_key(
                    api_key, adapter_manager, current_user_id=current_user_id,
                    current_user_email=current_user_email
                )
                adapter_config = (
                    adapter_manager.get_adapter_config(adapter_name)
                    if adapter_manager and adapter_name else None
                )
                _enforce_identity(adapter_config)
                # capabilities.requires_api_key: this adapter is never served through
                # the keyless allow_default lane; no effect with api_keys.enabled: false.
                # A skill can route the request to another adapter later; that one is
                # checked again (RequestContextBuilder.build_context, autocomplete).
                if refuses_keyless(config, api_key, adapter_config):
                    raise HTTPException(status_code=401, detail=str(ApiKeyRequiredError()))
                return adapter_name, system_prompt_id
            except HTTPException as e:
                # Allow health check without API key if configured
                if is_health and not require_for_health:
                    return "default", None
                raise e
        return get_api_key
    
    def _configure_basic_endpoints(self, app: FastAPI) -> None:
        """Configure basic utility endpoints."""
        # Add favicon.ico handler to return 204 No Content
        @app.get("/favicon.ico")
        async def favicon():
            return Response(status_code=204)
    
    def _configure_chat_endpoint(self, app: FastAPI) -> None:
        """Configure the main chat endpoint."""
        class ChatRequest(BaseModel):
            messages: list[dict[str, str]]
            stream: bool = False
            model: Optional[str] = None  # Optional runtime model override (must be in adapter's allowed_models)
            effort: Optional[str] = None  # Optional thinking-effort level (must be in the model's allowed_efforts)
            skill: Optional[str] = None  # Optional skill name to invoke (must be in adapter's available_skills)
            file_ids: Optional[list[str]] = None  # Optional list of file IDs for file context
            thread_id: Optional[str] = None  # Optional thread ID for follow-up questions
            # Audio input parameters (for STT)
            audio_input: Optional[str] = None  # Base64-encoded audio data for STT
            audio_format: Optional[str] = None  # Audio format (mp3, wav, etc.)
            language: Optional[str] = None  # Language code for STT (e.g., "en-US")
            # Audio output parameters (for TTS)
            return_audio: Optional[bool] = None  # Whether to return audio response (TTS)
            tts_voice: Optional[str] = None  # Voice for TTS (e.g., "alloy", "echo" for OpenAI)
            source_language: Optional[str] = None  # Source language for translation
            target_language: Optional[str] = None  # Target language for translation
            # Optional id of an existing assistant message to overwrite in place
            # (regenerate or edit+regenerate), instead of storing this request as a new turn.
            # The paired user turn is resolved and updated server-side (see
            # ChatHistoryService.add_conversation_turn), so no separate user message id
            # needs to be tracked or sent by the client.
            regenerate_of_message_id: Optional[str] = None

        class OpenAIChatCompletionRequest(BaseModel):
            model: Optional[str] = None
            messages: list[dict[str, Any]]
            stream: bool = False
            temperature: Optional[float] = None
            max_tokens: Optional[int] = None
            top_p: Optional[float] = None
            user: Optional[str] = None
            reasoning_effort: Optional[str] = None  # OpenAI's name for effort
            effort: Optional[str] = None  # ORBIT's name; wins over reasoning_effort

            model_config = ConfigDict(extra="allow")

        def _prepare_chat_parameters(chat_request: Any) -> tuple[str, dict[str, Any]]:
            """Extract the last user message and shared kwargs for chat processing."""
            messages = getattr(chat_request, "messages", None) or []
            user_messages = [m for m in messages if m.get("role") == "user"]
            if not user_messages:
                raise HTTPException(status_code=400, detail="No user message found in request")

            last_user_message = user_messages[-1].get("content", "")

            payload = {
                "file_ids": getattr(chat_request, "file_ids", None) or [],
                "thread_id": getattr(chat_request, "thread_id", None),
                "audio_input": getattr(chat_request, "audio_input", None),
                "audio_format": getattr(chat_request, "audio_format", None),
                "language": getattr(chat_request, "language", None),
                "return_audio": getattr(chat_request, "return_audio", None),
                "tts_voice": getattr(chat_request, "tts_voice", None),
                "source_language": getattr(chat_request, "source_language", None),
                "target_language": getattr(chat_request, "target_language", None),
                "requested_model": getattr(chat_request, "model", None),
                "requested_effort": (
                    getattr(chat_request, "effort", None)
                    or getattr(chat_request, "reasoning_effort", None)
                ),
                "skill": getattr(chat_request, "skill", None),
                "regenerate_of_message_id": getattr(chat_request, "regenerate_of_message_id", None),
            }

            return last_user_message, payload

        @app.post("/v1/chat", operation_id="chat")
        async def chat_endpoint(
            chat_request: ChatRequest,
            request: Request,
            _paused_check: None = Depends(self.check_not_paused),
            chat_service = Depends(self.get_chat_service),
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key),
            session_id: str = Depends(self.validate_session_id),
            user_id: Optional[str] = Depends(self.get_user_id)
        ):
            """
            Process a chat request and return a response.
            This endpoint is now a standard RESTful endpoint.
            The fastmcp library will expose it as an MCP tool.
            """
            adapter_name, system_prompt_id = api_key_result
            client_ip, ip_metadata = extract_ip(
                request,
                trust_proxy=self._rate_limit_cfg.get("trust_proxy_headers", False),
                trusted_networks=parse_trusted_networks(self._rate_limit_cfg.get("trusted_proxies", [])),
            )
            if ip_metadata.get("type") == "local":
                # extract_ip() normalizes loopback to the string "localhost", which
                # downstream audit/log storage (e.g. Elasticsearch ip-mapped fields)
                # rejects. Store the numeric loopback address instead.
                client_ip = ip_metadata.get("originalValue", client_ip)
            api_key = self._resolve_api_key(request)

            last_user_message, payload_kwargs = _prepare_chat_parameters(chat_request)

            session_id = self._history_session_id(request, session_id)

            # Authorize the sessions this request will read BEFORE any context
            # retrieval. Raises 403 on a foreign or markerless session. Must happen
            # here rather than inside process_chat_stream: that is an async generator,
            # so a rejection there would surface after the response has begun.
            await chat_service.authorize_session_access(
                session_id=session_id,
                api_key=api_key,
                thread_id=payload_kwargs.get("thread_id"),
            )
            authenticated_user = await self._authenticated_for_skill(
                request, payload_kwargs.get("skill"), adapter_name
            )

            return_audio = payload_kwargs.get("return_audio")
            tts_voice = payload_kwargs.get("tts_voice")

            # Debug logging for tts_voice
            if return_audio and tts_voice:
                logger.info(f"API Request received tts_voice: {tts_voice} for adapter: {adapter_name}")

            if chat_request.stream:
                # Generate unique request_id for this stream
                request_id = str(uuid.uuid4())

                # Register the stream and get cancellation event
                cancel_event = await stream_registry.register(
                    session_id=session_id,
                    request_id=request_id,
                    adapter_name=adapter_name
                )

                async def stream_generator():
                    try:
                        # Send request_id as first chunk so client can use it for cancellation
                        yield f"data: {json.dumps({'request_id': request_id})}\n\n"

                        async for chunk in chat_service.process_chat_stream(
                            message=last_user_message,
                            client_ip=client_ip,
                            adapter_name=adapter_name,
                            system_prompt_id=system_prompt_id,
                            api_key=api_key,
                            session_id=session_id,
                            user_id=user_id,
                            cancel_event=cancel_event,
                            authenticated_user=authenticated_user,
                            **payload_kwargs
                        ):
                            # Check for cancellation before yielding each chunk
                            if cancel_event.is_set():
                                logger.debug(f"[CHAT_STREAM] >>> CANCELLATION DETECTED in stream loop <<< session={session_id}, request={request_id}")
                                break
                            yield chunk
                    finally:
                        # Always unregister when stream ends
                        await stream_registry.unregister(session_id, request_id)

                # Return StreamingResponse with headers to prevent buffering
                return StreamingResponse(
                    stream_generator(),
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",  # Disable nginx buffering if behind proxy
                        "X-Request-ID": request_id,  # Include request_id in headers
                    }
                )
            else:
                result = await chat_service.process_chat(
                    message=last_user_message,
                    client_ip=client_ip,
                    adapter_name=adapter_name,
                    system_prompt_id=system_prompt_id,
                    api_key=api_key,
                    session_id=session_id,
                    user_id=user_id,
                    authenticated_user=authenticated_user,
                    **payload_kwargs
                )
                return result

        @app.post("/v1/chat/completions", operation_id="chat_completions")
        async def openai_chat_completions(
            chat_request: OpenAIChatCompletionRequest,
            request: Request,
            _paused_check: None = Depends(self.check_not_paused),
            chat_service = Depends(self.get_chat_service),
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key),
            session_id: str = Depends(self.validate_session_id),
            user_id: Optional[str] = Depends(self.get_user_id)
        ):
            """
            OpenAI-compatible chat completions endpoint so the official OpenAI
            Python SDK (and other compatible clients) can talk to ORBIT.
            """
            adapter_name, system_prompt_id = api_key_result
            client_ip, ip_metadata = extract_ip(
                request,
                trust_proxy=self._rate_limit_cfg.get("trust_proxy_headers", False),
                trusted_networks=parse_trusted_networks(self._rate_limit_cfg.get("trusted_proxies", [])),
            )
            if ip_metadata.get("type") == "local":
                # extract_ip() normalizes loopback to the string "localhost", which
                # downstream audit/log storage (e.g. Elasticsearch ip-mapped fields)
                # rejects. Store the numeric loopback address instead.
                client_ip = ip_metadata.get("originalValue", client_ip)
            api_key = self._resolve_api_key(request)

            last_user_message, payload_kwargs = _prepare_chat_parameters(chat_request)

            session_id = self._history_session_id(request, session_id)

            # See the note on the /v1/chat endpoint: authorize before context reads.
            await chat_service.authorize_session_access(
                session_id=session_id,
                api_key=api_key,
                thread_id=payload_kwargs.get("thread_id"),
            )
            authenticated_user = await self._authenticated_for_skill(
                request, payload_kwargs.get("skill"), adapter_name
            )

            formatter = OpenAIResponseFormatter(
                model=chat_request.model,
                provider=adapter_name
            )

            if chat_request.stream:
                async def openai_stream_generator():
                    stream_started = False
                    async for event in chat_service.process_chat_stream_events(
                        message=last_user_message,
                        client_ip=client_ip,
                        adapter_name=adapter_name,
                        system_prompt_id=system_prompt_id,
                        api_key=api_key,
                        session_id=session_id,
                        user_id=user_id,
                        authenticated_user=authenticated_user,
                        **payload_kwargs
                    ):
                        if isinstance(event, RawEvent):
                            # Unparseable pipeline chunk — nothing structured to relay.
                            continue

                        if isinstance(event, ErrorEvent):
                            error_chunk = formatter.build_stream_chunk(
                                finish_reason="error",
                                orbit_extension={"error": event.error}
                            )
                            yield f"data: {json.dumps(error_chunk)}\n\n"
                            yield "data: [DONE]\n\n"
                            return

                        if isinstance(event, DoneEvent):
                            extra = {}
                            if event.total_audio_chunks is not None:
                                extra["total_audio_chunks"] = event.total_audio_chunks
                            if event.decision is not None:
                                extra["decision"] = event.decision
                            if event.auto_selected_model is not None:
                                extra["auto_selected_model"] = event.auto_selected_model
                            orbit_extension = formatter.build_orbit_extension(
                                sources=event.sources,
                                metadata=event.metadata,
                                audio=event.audio,
                                audio_format=event.audio_format,
                                threading=event.threading,
                                extra=extra or None
                            )
                            final_chunk = formatter.build_stream_chunk(
                                finish_reason="stop",
                                orbit_extension=orbit_extension
                            )
                            yield f"data: {json.dumps(final_chunk)}\n\n"
                            yield "data: [DONE]\n\n"
                            return

                        if isinstance(event, AudioChunkEvent):
                            orbit_extension = formatter.build_orbit_extension(
                                extra={
                                    "audio_chunk": event.audio_chunk,
                                    "audioFormat": event.audio_format
                                }
                            )
                            chunk_dict = formatter.build_stream_chunk(orbit_extension=orbit_extension)
                            yield f"data: {json.dumps(chunk_dict)}\n\n"
                        elif isinstance(event, ResponseEvent):
                            chunk_dict = formatter.build_stream_chunk(
                                content=event.text,
                                role="assistant" if not stream_started else None,
                            )
                            stream_started = True
                            yield f"data: {json.dumps(chunk_dict)}\n\n"

                    # If the upstream generator exits without emitting a done chunk,
                    # still terminate the SSE stream so clients do not hang forever.
                    yield "data: [DONE]\n\n"

                return StreamingResponse(
                    openai_stream_generator(),
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    }
                )

            result = await chat_service.process_chat(
                message=last_user_message,
                client_ip=client_ip,
                adapter_name=adapter_name,
                system_prompt_id=system_prompt_id,
                api_key=api_key,
                session_id=session_id,
                user_id=user_id,
                authenticated_user=authenticated_user,
                **payload_kwargs
            )

            if "error" in result:
                raise HTTPException(status_code=500, detail=result["error"])

            return formatter.build_completion_response(
                content=result.get("response", "") or "",
                metadata=result.get("metadata"),
                sources=result.get("sources", []),
                audio=result.get("audio"),
                audio_format=result.get("audio_format"),
                threading=result.get("threading"),
                extra=(
                    {
                        **({"decision": result["decision"]} if result.get("decision") is not None else {}),
                        **(
                            {"auto_selected_model": result["auto_selected_model"]}
                            if result.get("auto_selected_model") is not None
                            else {}
                        ),
                    } or None
                )
            )

    def _configure_stop_endpoint(self, app: FastAPI) -> None:
        """Configure the stop streaming endpoint."""

        class StopStreamRequest(BaseModel):
            """Request model for stopping a stream."""
            session_id: str
            request_id: str

        @app.post("/v1/chat/stop", operation_id="stop_chat")
        async def stop_chat_stream(
            request: Request,
            stop_request: StopStreamRequest,
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key)
        ) -> dict[str, Any]:
            """
            Stop an active streaming request.

            Args:
                stop_request: Contains session_id and request_id to identify the stream

            Returns:
                Status indicating whether the stream was found and cancelled
            """
            logger.debug(f"[STOP_ENDPOINT] Received stop request: session={stop_request.session_id}, request={stop_request.request_id}")

            success = await stream_registry.cancel(
                session_id=stop_request.session_id,
                request_id=stop_request.request_id
            )

            if success:
                logger.debug(f"[STOP_ENDPOINT] >>> STOP SUCCESS <<< session={stop_request.session_id}, request={stop_request.request_id}")
                return {
                    "status": "cancelled",
                    "message": "Stream cancellation requested",
                    "session_id": stop_request.session_id,
                    "request_id": stop_request.request_id
                }
            else:
                return {
                    "status": "not_found",
                    "message": "Stream not found or already completed",
                    "session_id": stop_request.session_id,
                    "request_id": stop_request.request_id
                }

    def _configure_autocomplete_endpoint(self, app: FastAPI) -> None:
        """Configure the autocomplete suggestions endpoint."""
        from fastapi import Query

        class AutocompleteResponse(BaseModel):
            suggestions: list[dict[str, str]]
            query: str

        @app.get("/v1/autocomplete", operation_id="autocomplete", response_model=AutocompleteResponse)
        async def autocomplete_endpoint(
            request: Request,
            q: str = Query(..., min_length=3, description="Query prefix to match"),
            limit: int = Query(5, ge=1, le=10, description="Maximum number of suggestions"),
            skill: Optional[str] = Query(None, description="Active skill name to resolve autocomplete against"),
            include_skill_examples: bool = Query(
                True,
                description="Include skill-routing example phrases (e.g. \"make a pdf\") alongside "
                            "the adapter's own nl_examples. Set false for composers where skills are "
                            "not invokable (e.g. a threading adapter's main composer)."
            ),
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key),
            autocomplete_service = Depends(self.get_autocomplete_service)
        ) -> AutocompleteResponse:
            """
            Get autocomplete suggestions based on query prefix.

            This endpoint returns query suggestions based on nl_examples from
            intent adapter templates. Useful for helping users discover
            available queries.

            Args:
                q: The query prefix to match (minimum 3 characters)
                limit: Maximum number of suggestions to return (1-10, default 5)
                skill: Optional active skill name; when provided, resolves to the
                       skill's backing adapter instead of the API key's adapter
                include_skill_examples: Whether to include skill-routing example
                       phrases alongside the adapter's own nl_examples (default true)

            Returns:
                AutocompleteResponse with list of suggestions
            """
            # Check if autocomplete is disabled at config level
            autocomplete_config = request.app.state.config.get('autocomplete', {})
            if not autocomplete_config.get('enabled', True):
                return AutocompleteResponse(suggestions=[], query=q)

            adapter_name, _ = api_key_result

            if skill:
                adapter_manager = (
                    getattr(request.app.state, 'fault_tolerant_adapter_manager', None)
                    or getattr(request.app.state, 'adapter_manager', None)
                )
                if adapter_manager and hasattr(adapter_manager, 'get_skill_adapter'):
                    skill_adapter = adapter_manager.get_skill_adapter(skill)
                    if skill_adapter:
                        adapter_name = skill_adapter
                        # The skill's adapter serves the suggestions: apply its
                        # requires_api_key too (the key's adapter was checked already).
                        # Read the key as get_api_key does: in strict mode the bearer
                        # header is a user token, never an API key.
                        app_config = request.app.state.config
                        strict = is_true_value(app_config.get('auth', {}).get('require_authenticated_user', False))
                        if refuses_keyless(
                            app_config,
                            resolve_api_key(request, app_config, allow_bearer_fallback=not strict),
                            adapter_manager.get_adapter_config(skill_adapter),
                        ):
                            raise HTTPException(status_code=401, detail=str(ApiKeyRequiredError()))
                        # ...and its requires_authenticated_user (GHSA-2gwv-mqj8-v8gj).
                        await self._authenticated_for_skill(request, skill)

            try:
                suggestions = await autocomplete_service.get_suggestions(
                    query=q,
                    adapter_name=adapter_name,
                    limit=limit,
                    include_skill_examples=include_skill_examples
                )

                return AutocompleteResponse(
                    suggestions=[{"text": s.text} for s in suggestions],
                    query=q
                )

            except Exception as e:  # noqa: BLE001 - route handler must not crash; autocomplete is non-critical, degrade to empty suggestions
                logger.warning(f"Autocomplete error: {e}")
                # Return empty suggestions rather than error - autocomplete is non-critical
                return AutocompleteResponse(suggestions=[], query=q)

    def _configure_health_endpoint(self, app: FastAPI) -> None:
        """Configure the health check endpoint."""
        @app.get("/health")
        async def health_check(
            health_service = Depends(self.get_health_service)
        ):
            """Check the health of the application and its dependencies"""
            health = await health_service.get_health_status()
            return health
    
    async def _check_session_authorized(self, chat_history_service, session_id: str, api_key: str) -> bool:
        """Return whether api_key owns session_id, or raise on a lookup failure.

        Shared by the thread (legacy fallback) and feedback authorization paths,
        which each keep their own availability check and status-code mapping
        around this call — the two disagree on how to translate a missing or
        failing chat_history_service into a status code, so that translation
        is not owned here.
        """
        return await chat_history_service.authorize_session(session_id, api_key)

    @staticmethod
    def _history_session_id(request: Request, session_id: Optional[str]) -> Optional[str]:
        """
        The session id a chat request uses for history.

        While chat history is unavailable (before the session-owner migration), a
        session id the server generated because the client sent none is dropped, so
        the request is served statelessly instead of answering 503: the client never
        asked for history. A client-supplied session id is kept, and is refused (503)
        by the authorization gate.
        """
        if not session_id or not getattr(request.state, 'session_id_generated', False):
            return session_id
        history = getattr(request.app.state, 'chat_history_service', None)
        if history is not None and getattr(history, 'unavailable_reason', None):
            return None
        return session_id

    def _configure_error_handlers(self, app: FastAPI) -> None:
        """Map service errors that any route may surface to HTTP responses."""

        # Until the session-owner migration has run (or on a pre-v2.3 SQL schema),
        # every history operation raises ChatHistoryUnavailableError: answer 503.
        async def _chat_history_unavailable(request: Request, exc: ChatHistoryUnavailableError) -> JSONResponse:
            return JSONResponse(
                status_code=503,
                content={"detail": "Chat history is unavailable until the session-owner migration has run"},
            )

        app.add_exception_handler(ChatHistoryUnavailableError, _chat_history_unavailable)

        # A skill routed a keyless request to an adapter with requires_api_key.
        async def _api_key_required(request: Request, exc: ApiKeyRequiredError) -> JSONResponse:
            return JSONResponse(status_code=401, content={"detail": str(exc)})

        app.add_exception_handler(ApiKeyRequiredError, _api_key_required)

        # A skill routed a request with no authenticated user to an adapter that
        # requires one.
        async def _authenticated_user_required(request: Request, exc: AuthenticatedUserRequiredError) -> JSONResponse:
            return JSONResponse(
                status_code=401,
                content={"detail": str(exc)},
                headers={"WWW-Authenticate": 'Bearer realm="orbit"'},
            )

        app.add_exception_handler(AuthenticatedUserRequiredError, _authenticated_user_required)

    def _configure_thread_endpoints(self, app: FastAPI) -> None:
        """Configure thread management endpoints."""
        
        class CreateThreadRequest(BaseModel):
            message_id: str
            session_id: str
        
        @app.post("/api/threads", operation_id="create_thread")
        async def create_thread(
            request_body: CreateThreadRequest,
            request: Request,
            thread_service = Depends(self.get_thread_service),
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key),
            session_id: str = Depends(self.validate_session_id)
        ):
            """
            Create a conversation thread from a parent message.
            
            This endpoint creates a thread that allows follow-up questions
            on retrieved datasets without re-querying the database.
            """
            adapter_name, _ = api_key_result
            api_key = self._resolve_api_key(request)

            chat_history_service = getattr(request.app.state, 'chat_history_service', None)
            if not chat_history_service:
                raise HTTPException(status_code=503, detail="Chat history service is not available")

            # The parent session must belong to this caller (keyed or keyless), and the
            # parent message must be visible to it. Without this, a thread could be
            # opened on another tenant's message and used to seed that tenant's
            # conversation into this caller's context on the thread's first turn.
            # Authorizing before the lookup also keeps a 404 from revealing whether a
            # message exists in someone else's session.
            if not await chat_history_service.authorize_session(request_body.session_id, api_key):
                logger.warning(
                    "Denied thread creation on session %s: caller does not own it",
                    request_body.session_id
                )
                raise HTTPException(status_code=403, detail="Access denied")
            try:
                parent_message = await chat_history_service.get_visible_message(
                    request_body.session_id, request_body.message_id, api_key
                )
            except SessionOwnershipError:
                # Ownership changed between the check above and the lookup.
                raise HTTPException(status_code=403, detail="Access denied")

            if not parent_message:
                raise HTTPException(status_code=404, detail="Parent message not found")
            
            # Check if message is from assistant
            if parent_message.get('role') != 'assistant':
                raise HTTPException(status_code=400, detail="Parent message must be from assistant")
            
            # Extract query context and raw results from message metadata
            metadata = parent_message.get('metadata', {})
            if not isinstance(metadata, dict):
                try:
                    if isinstance(metadata, str):
                        metadata = json.loads(metadata)
                    elif hasattr(metadata, '__dict__'):
                        metadata = vars(metadata)
                    else:
                        metadata = {}
                except (json.JSONDecodeError, TypeError, AttributeError):
                    metadata = {}
            
            # Get retrieved docs from metadata (stored by pipeline)
            # The metadata might be stored as metadata_json in SQLite
            if 'metadata_json' in parent_message:
                try:
                    metadata_json = json.loads(parent_message['metadata_json'])
                    metadata.update(metadata_json)
                except (json.JSONDecodeError, TypeError, AttributeError):
                    pass
            
            retrieved_docs = metadata.get('retrieved_docs', [])
            if not retrieved_docs:
                raise HTTPException(status_code=400, detail="Parent message does not contain retrieved data")
            
            # Extract query context from metadata
            query_context = {
                'original_query': metadata.get('original_query', ''),
                'adapter_name': adapter_name,
                'template_id': metadata.get('template_id'),
                'parameters': metadata.get('parameters_used', {})
            }
            
            # Create thread
            try:
                thread_info = await thread_service.create_thread(
                    parent_message_id=request_body.message_id,
                    parent_session_id=request_body.session_id,
                    adapter_name=adapter_name,
                    query_context=query_context,
                    raw_results=retrieved_docs,
                    owner_api_key_hash=hash_api_key(api_key)
                )
                return thread_info
            except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
                logger.error(f"Failed to create thread: {e}")
                raise HTTPException(status_code=500, detail=f"Failed to create thread: {e!s}")
        
        async def _authorized_thread(request: Request, thread_service, thread_id: str) -> dict[str, Any]:
            """
            Load a thread, or raise 404/403.

            A thread exposes its parent_session_id, query_context and dataset_key, and
            deleting it destroys the parent conversation's cached dataset — so both
            reading and deleting one require ownership, not just a valid key.
            """
            thread_info = await thread_service.get_thread(thread_id)
            if not thread_info:
                raise HTTPException(status_code=404, detail="Thread not found or expired")

            # api_key None is a keyless caller. It matches no owner_api_key_hash, and
            # falls through to the parent-session check for threads without one.
            api_key = self._resolve_api_key(request)

            chat_history_service = getattr(request.app.state, 'chat_history_service', None)

            async def _require_parent_visible() -> None:
                # A thread lives only as long as the message it was created from is
                # visible: once that message is deleted or hidden by an ownership
                # change the thread is gone, even before cleanup removes it.
                if chat_history_service is None or not getattr(chat_history_service, 'enabled', False):
                    return
                try:
                    visible = await chat_history_service.thread_parent_visible(thread_info, api_key)
                except ChatHistoryUnavailableError:
                    raise
                except Exception as e:  # noqa: BLE001 - route handler must not crash; deny access on unexpected check failure
                    logger.error("Parent visibility check failed for thread %s: %s", thread_id, e)
                    raise HTTPException(status_code=403, detail="Access denied")
                if not visible:
                    raise HTTPException(status_code=404, detail="Thread not found or expired")

            owner_hash = thread_info.get('owner_api_key_hash')
            if owner_hash:
                if owner_hash != hash_api_key(api_key):
                    logger.warning("Denied thread access for thread %s", thread_id)
                    raise HTTPException(status_code=403, detail="Access denied")
                await _require_parent_visible()
                return thread_info

            # Threads created before owner_api_key_hash existed carry no binding, so
            # authorize against the parent session instead. This path must fail closed:
            # the thread carries no proof of ownership of its own, so anything that
            # prevents the parent check from running is a denial, not a pass. Absent
            # history service, a missing parent id, or a lookup that raises all mean
            # ownership could not be established.
            parent_session_id = thread_info.get('parent_session_id')
            if not chat_history_service or not parent_session_id:
                logger.warning(
                    "Denied legacy thread %s: ownership unverifiable "
                    "(chat_history_service=%s, parent_session_id=%r)",
                    thread_id, bool(chat_history_service), parent_session_id
                )
                raise HTTPException(status_code=403, detail="Access denied")

            try:
                authorized = await self._check_session_authorized(chat_history_service, parent_session_id, api_key)
            except ChatHistoryUnavailableError:
                raise
            except Exception as e:  # noqa: BLE001 - route handler must not crash; deny access on unexpected ownership-check failure
                logger.error(
                    "Ownership check failed for legacy thread %s via parent session %s: %s",
                    thread_id, parent_session_id, e
                )
                raise HTTPException(status_code=403, detail="Access denied")

            if not authorized:
                logger.warning(
                    "Denied thread access for legacy thread %s via parent session %s",
                    thread_id, parent_session_id
                )
                raise HTTPException(status_code=403, detail="Access denied")

            await _require_parent_visible()
            return thread_info

        @app.get("/api/threads/{thread_id}", operation_id="get_thread")
        async def get_thread(
            thread_id: str,
            request: Request,
            thread_service = Depends(self.get_thread_service),
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key)
        ):
            """Get thread information by thread ID."""
            thread_info = await _authorized_thread(request, thread_service, thread_id)
            # The owner fingerprint is an internal authorization value, not client-facing.
            return {k: v for k, v in thread_info.items() if k != 'owner_api_key_hash'}

        @app.delete("/api/threads/{thread_id}", operation_id="delete_thread")
        async def delete_thread(
            thread_id: str,
            request: Request,
            thread_service = Depends(self.get_thread_service),
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key)
        ):
            """Delete a thread and its associated dataset."""
            await _authorized_thread(request, thread_service, thread_id)
            result = await thread_service.delete_thread(thread_id)
            if not result:
                raise HTTPException(status_code=404, detail="Thread not found")
            return {"status": "success", "message": "Thread deleted", "thread_id": thread_id}
    
    def _configure_feedback_endpoints(self, app: FastAPI) -> None:
        """Configure feedback endpoints."""

        from services.feedback_service import MAX_COMMENT_LENGTH

        class FeedbackRequest(BaseModel):
            message_id: str
            session_id: str = Field(min_length=1)
            feedback_type: str  # 'up' or 'down'
            # Optional free-text comment (thumbs-down); bounded to prevent abuse.
            comment: Optional[str] = Field(default=None, max_length=MAX_COMMENT_LENGTH)

        async def authorize_feedback_session(request: Request, session_id: str) -> None:
            api_key = self._resolve_api_key(request)
            # A valid adapter key does not authorize reading or changing another
            # tenant's feedback, including its private free-text comments, and neither
            # does the keyless lane. History is the source of session ownership.
            chat_history_service = getattr(request.app.state, 'chat_history_service', None)
            if chat_history_service is None:
                if not api_key:
                    # No history service: there are no owned sessions to protect, and
                    # standalone keyless feedback needs no history.
                    return
                raise HTTPException(status_code=503, detail="Chat history service is not available")
            try:
                authorized = await self._check_session_authorized(
                    chat_history_service, session_id, api_key
                )
            except Exception:
                logger.exception("Failed to authorize feedback session")
                raise HTTPException(status_code=503, detail="Session authorization is not available")
            if not authorized:
                raise HTTPException(status_code=403, detail="Access denied")

        @app.post("/api/feedback", operation_id="submit_feedback")
        async def submit_feedback(
            request_body: FeedbackRequest,
            request: Request,
            feedback_service = Depends(self.get_feedback_service),
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key),
            user_id: Optional[str] = Depends(self.get_user_id)
        ):
            """Submit or toggle feedback for a chat response."""
            adapter_name, _ = api_key_result

            if request_body.feedback_type not in ('up', 'down'):
                raise HTTPException(status_code=400, detail="feedback_type must be 'up' or 'down'")

            await authorize_feedback_session(request, request_body.session_id)

            # Owning the session is not enough: the message must be one the caller
            # can see there (or in one of its threads), under the same rules as reads.
            chat_history_service = getattr(request.app.state, 'chat_history_service', None)
            if chat_history_service is not None and getattr(chat_history_service, 'enabled', False):
                try:
                    visible = await chat_history_service.feedback_message_visible(
                        request_body.session_id, request_body.message_id, self._resolve_api_key(request)
                    )
                except SessionOwnershipError:
                    # Ownership changed between the check above and the lookup.
                    raise HTTPException(status_code=403, detail="Access denied")
                except Exception:
                    logger.exception("Failed to check feedback message visibility")
                    raise HTTPException(status_code=503, detail="Session authorization is not available")
                if not visible:
                    raise HTTPException(status_code=404, detail="Message not found")

            try:
                result = await feedback_service.submit_feedback(
                    message_id=request_body.message_id,
                    session_id=request_body.session_id,
                    feedback_type=request_body.feedback_type,
                    user_id=user_id,
                    adapter_name=adapter_name,
                    comment=request_body.comment
                )
                return result
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
                logger.error(f"Failed to submit feedback: {e}")
                raise HTTPException(status_code=500, detail=f"Failed to submit feedback: {e!s}")

        @app.get("/api/feedback/{session_id}", operation_id="get_session_feedback")
        async def get_session_feedback(
            session_id: str,
            request: Request,
            feedback_service = Depends(self.get_feedback_service),
            api_key_result: tuple[str, Optional[ObjectId]] = Depends(self.get_api_key)
        ):
            """Get all feedback for a session."""
            await authorize_feedback_session(request, session_id)
            try:
                feedbacks = await feedback_service.get_session_feedback(session_id)
                return {"feedbacks": feedbacks}
            except Exception as e:  # noqa: BLE001 - route handler must not crash; convert to 5xx
                logger.error(f"Failed to get session feedback: {e}")
                raise HTTPException(status_code=500, detail=f"Failed to get feedback: {e!s}")

    def _include_admin_routes(self, app: FastAPI) -> None:
        """Include admin routes, auth routes, and health routes."""
        from routes.admin import admin_router
        from routes.auth_routes import auth_router
        from routes.discovery_routes import discovery_router

        # Include existing routers
        app.include_router(admin_router)
        app.include_router(discovery_router)

        # Authentication is always enabled - include auth router
        app.include_router(auth_router)
        logger.debug("Authentication routes registered")

        # Include health routes (always enabled as core functionality)
        from routes.health_routes import create_health_router
        health_router = create_health_router()
        app.include_router(health_router)
        logger.debug("Health routes registered")

        # Optional routers: registration failure must not crash app boot.
        optional_routers = [
            ("routes.metrics_routes", "create_metrics_router", "Metrics"),
            ("routes.admin_panel_routes", "create_admin_panel_router", "Admin panel"),
            ("routes.file_routes", "create_file_router", "File"),
            ("routes.voice_routes", "router", "Voice"),
            ("routes.a2a_routes", "create_a2a_router", "A2A (/.well-known/agent.json, /a2a)"),
        ]
        for module_path, attr_name, label in optional_routers:
            try:
                module = __import__(module_path, fromlist=[attr_name])
                attr = getattr(module, attr_name)
                router = attr if isinstance(attr, APIRouter) else attr()
                app.include_router(router)
                logger.debug(f"{label} routes registered")
            except Exception as e:  # noqa: BLE001 - optional router registration must not crash app boot
                logger.warning(f"Failed to register {label.lower()} routes: {e}")
    
    
