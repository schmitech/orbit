"""
Pipeline-based Chat Service

This module provides a chat service implementation using the pipeline architecture
with clean, direct provider implementations. Delegates to specialized handlers
for better maintainability and single responsibility.
"""

import asyncio
import hashlib
import json
import logging
import time
from typing import Any

from adapters.capabilities import ApiKeyRequiredError, AuthenticatedUserRequiredError
from bson import ObjectId
from fastapi import HTTPException
from inference.pipeline import ProcessingContext
from inference.pipeline.steps.language_detection import language_evidence
from inference.pipeline_factory import PipelineFactory
from utils.text_utils import hash_api_key

from .chat_handlers import (
    AudioHandler,
    ConversationHistoryHandler,
    RequestContextBuilder,
    ResponseProcessor,
    StreamingHandler,
    StreamingState,
)
from .chat_handlers.streaming_events import (
    DoneEvent,
    ErrorEvent,
    ResponseEvent,
    format_stream_event,
)

logger = logging.getLogger(__name__)


class PipelineChatService:
    """
    Pipeline-based chat service for processing chat messages.

    This service uses the pipeline architecture with clean
    provider implementations and delegates to specialized handlers
    for conversation history, audio generation, and streaming.
    """

    def __init__(self, config: dict[str, Any], logger_service,
                 chat_history_service=None, moderator_service=None,
                 retriever=None, reranker_service=None, prompt_service=None, clock_service=None,
                 cache_service=None, adapter_manager=None, audit_service=None,
                 database_service=None, thread_dataset_service=None,
                 file_processing_service=None, pricing_service=None):
        """
        Initialize the pipeline chat service.

        Args:
            config: Application configuration
            logger_service: Logger service
            chat_history_service: Optional chat history service
            moderator_service: Optional moderator service
            retriever: Optional retriever service
            reranker_service: Optional reranker service
            prompt_service: Optional prompt service
            clock_service: Optional clock service
            cache_service: Optional cache provider (Redis, Memcached, ...) for session persistence
            adapter_manager: Optional shared adapter manager (uses app.state.adapter_manager).
            audit_service: Optional audit service for audit trail storage.
            database_service: Optional database service (SQLite/MongoDB) for thread operations.
            thread_dataset_service: Optional thread dataset service for conversation threading.
        """
        self.config = config

        self.logger_service = logger_service
        self.chat_history_service = chat_history_service
        self.moderator_service = moderator_service
        self.clock_service = clock_service
        self.cache_service = cache_service
        self.audit_service = audit_service
        self.file_processing_service = file_processing_service

        self.pipeline_factory = PipelineFactory(config)

        if adapter_manager is not None:
            # For FaultTolerantAdapterManager, use base_adapter_manager for handlers
            if hasattr(adapter_manager, 'base_adapter_manager'):
                adapter_manager = adapter_manager.base_adapter_manager
            logger.debug("Using shared adapter manager for pipeline chat service")
        else:
            from services.dynamic_adapter_manager import DynamicAdapterManager
            adapter_manager = DynamicAdapterManager(config)
            logger.debug("Created local adapter manager for pipeline chat service")

        self.pipeline = self.pipeline_factory.create_pipeline_with_services(
            retriever=retriever,
            reranker_service=reranker_service,
            prompt_service=prompt_service,
            moderator_service=moderator_service,
            chat_history_service=chat_history_service,
            logger_service=logger_service,
            adapter_manager=adapter_manager,
            clock_service=self.clock_service,
            cache_service=self.cache_service,
            database_service=database_service,
            thread_dataset_service=thread_dataset_service,
            pricing_service=pricing_service
        )

        self._init_handlers(adapter_manager)

        from services.skill_intent_router import SkillIntentRouter
        self.skill_router = SkillIntentRouter(config, adapter_manager)

        self._pipeline_initialized = False

        query_cache_config = config.get('internal_services', {}).get('cache', {}).get('query_cache', {})
        self._query_cache_enabled = query_cache_config.get('enabled', False)
        self._query_cache_ttl = int(query_cache_config.get('ttl', 30))
        self._query_cache_max_memory = int(query_cache_config.get('max_memory_entries', 100))
        self._memory_cache: dict[str, tuple[dict[str, Any], float]] = {}

        logger.debug("Pipeline-based chat service initialized with clean providers")

    def _init_handlers(self, adapter_manager) -> None:
        """Initialize all specialized handlers."""
        self.conversation_handler = ConversationHistoryHandler(
            config=self.config,
            chat_history_service=self.chat_history_service,
            adapter_manager=adapter_manager
        )
        self.audio_handler = AudioHandler(
            config=self.config,
            adapter_manager=adapter_manager
        )
        self.context_builder = RequestContextBuilder(
            config=self.config,
            adapter_manager=adapter_manager
        )
        self.streaming_handler = StreamingHandler(
            config=self.config,
            audio_handler=self.audio_handler
        )
        self.response_processor = ResponseProcessor(
            config=self.config,
            conversation_handler=self.conversation_handler,
            logger_service=self.logger_service,
            audit_service=self.audit_service
        )

    def _auto_skill_routing_enabled(self, adapter_name: str) -> bool:
        """True when both the global gate and the adapter opt-in are set."""
        if not (self.config.get('skill_routing') or {}).get('auto_detect', False):
            return False
        cfg = self.context_builder.get_adapter_config(adapter_name) or {}
        return bool((cfg.get('capabilities', {}) or {}).get('auto_skill_routing', False))

    async def _audit_usage_only_request(
        self,
        context,
        message: str,
        client_ip: str,
        adapter_name: str,
        api_key: str | None,
        user_id: str | None,
    ) -> None:
        """Persist billable usage when a request exits before normal response handling."""
        await self._audit_embedding_usage(
            context, message, client_ip, adapter_name, api_key, user_id
        )
        await self._audit_reranking_usage(
            context, message, client_ip, adapter_name, api_key, user_id
        )
        usage = context.metadata.get("usage") if context.metadata else None
        if not usage:
            return
        if usage.get("call_type") in {"embedding", "reranking"}:
            return
        backend = usage.get("provider") or self._determine_inference_backend(context)
        model = usage.get("model") or self._determine_inference_model(context)
        await self.response_processor.log_conversation(
            query=message,
            response=context.error or "",
            client_ip=client_ip,
            backend=backend,
            api_key=api_key,
            session_id=context.session_id,
            user_id=user_id,
            adapter_name=context.adapter_name or adapter_name,
            model=model,
            usage=usage,
        )

    async def _audit_embedding_usage(
        self,
        context,
        message: str,
        client_ip: str,
        adapter_name: str,
        api_key: str | None,
        user_id: str | None,
    ) -> None:
        """Write the independently billable embedding event for this request once."""
        metadata = context.metadata or {}
        usage = metadata.get("embedding_usage")
        if not usage or metadata.get("_embedding_usage_audited"):
            return
        metadata["_embedding_usage_audited"] = True
        await self.response_processor.log_conversation(
            query=message,
            response="[embedding request]",
            client_ip=client_ip,
            backend=usage.get("provider") or self._determine_inference_backend(context),
            api_key=api_key,
            session_id=context.session_id,
            user_id=user_id,
            adapter_name=context.adapter_name or adapter_name,
            model=usage.get("model"),
            usage=usage,
        )

    async def _audit_reranking_usage(
        self, context, message: str, client_ip: str, adapter_name: str,
        api_key: str | None, user_id: str | None,
    ) -> None:
        """Write the independently billable reranking event for this request once."""
        metadata = context.metadata or {}
        usage = metadata.get("reranking_usage")
        if not usage or metadata.get("_reranking_usage_audited"):
            return
        metadata["_reranking_usage_audited"] = True
        await self.response_processor.log_conversation(
            query=message, response="[reranking request]", client_ip=client_ip,
            backend=usage.get("provider") or self._determine_inference_backend(context),
            api_key=api_key, session_id=context.session_id, user_id=user_id,
            adapter_name=context.adapter_name or adapter_name,
            model=usage.get("model"), usage=usage,
        )

    async def _maybe_detect_skill(
        self,
        skill: str | None,
        message: str,
        context_messages,
        adapter_name: str,
        usage_sink: dict[str, Any] | None = None,
    ) -> tuple[str | None, bool]:
        """Return ``(skill, was_auto_detected)``.

        An explicit ``skill`` (from the ``/`` picker) always wins — detection only
        runs when ``skill`` is None and the adapter opts in. Never raises. The
        boolean lets ``build_context`` validate an auto-detected skill against
        ``auto_routable_skills`` rather than the user-facing ``available_skills``.
        """
        if skill is not None or not self._auto_skill_routing_enabled(adapter_name):
            return skill, False
        try:
            detected = await self.skill_router.detect(
                message,
                context_messages,
                adapter_name,
                usage_sink=usage_sink,
            )
            if detected:
                logger.debug(f"Auto-detected skill '{detected}' for adapter '{adapter_name}'")
                return detected, True
        except Exception as e:  # noqa: BLE001 - best-effort skill detection; falls back to no auto-detected skill
            logger.warning(f"Skill intent detection failed: {e}")
        return skill, False

    async def initialize(self):
        """Initialize the pipeline provider."""
        if not self._pipeline_initialized:
            await self.pipeline_factory.initialize_provider(self.pipeline.container)
            self._pipeline_initialized = True
            logger.info("Pipeline provider initialized")

    # -------------------------------------------------------------------------
    # Image persistence
    # -------------------------------------------------------------------------

    @staticmethod
    def _can_persist_artifact(context: ProcessingContext) -> bool:
        """
        Generated artifacts are stored only for keyed callers, owned by their key.

        A keyless caller has no credential that could later authorize
        /api/files/{id}/content, and storing under a shared placeholder owner let
        anyone holding the placeholder read every keyless artifact. Keyless
        responses still carry the artifact inline; they just get no download URL.
        """
        return bool(context.api_key)

    async def _persist_generated_image(self, context: ProcessingContext) -> None:
        """Save generated image bytes to filesystem and set context.image_url."""
        if not context.image or not self.file_processing_service or not self._can_persist_artifact(context):
            return
        import base64 as _base64
        import uuid
        try:
            file_id = str(uuid.uuid4())
            fmt = context.image_format or "png"
            filename = f"generated_{file_id}.{fmt}"
            mime_type = f"image/{fmt}"
            image_bytes = _base64.b64decode(context.image)
            api_key = context.api_key
            storage_key = f"{self.file_processing_service._storage_key_namespace(api_key)}/{file_id}/{filename}"

            await self.file_processing_service.storage.put_file(
                file_data=image_bytes,
                key=storage_key,
                metadata={"filename": filename, "mime_type": mime_type,
                          "file_size": len(image_bytes), "generated": True}
            )
            await self.file_processing_service.metadata_store.record_file_upload(
                file_id=file_id, api_key=api_key, filename=filename,
                mime_type=mime_type, file_size=len(image_bytes),
                storage_key=storage_key, storage_type="raw",
                metadata={"generated": True, "format": fmt, "session_id": context.session_id or ""}
            )
            await self.file_processing_service.metadata_store.update_processing_status(
                file_id=file_id, status="completed"
            )
            context.image_url = f"/api/files/{file_id}/content"
        except Exception as e:  # noqa: BLE001 - best-effort metadata persistence; must not fail the chat response
            logger.warning(f"Failed to persist generated image: {e}")

    async def _persist_generated_video(self, context: ProcessingContext) -> None:
        """Save generated video bytes to filesystem and set context.video_url."""
        if not context.video or not self.file_processing_service or not self._can_persist_artifact(context):
            return
        import base64 as _base64
        import uuid
        try:
            file_id = str(uuid.uuid4())
            fmt = context.video_format or "mp4"
            filename = f"generated_{file_id}.{fmt}"
            mime_type = f"video/{fmt}"
            video_bytes = _base64.b64decode(context.video)
            api_key = context.api_key
            storage_key = f"{self.file_processing_service._storage_key_namespace(api_key)}/{file_id}/{filename}"

            await self.file_processing_service.storage.put_file(
                file_data=video_bytes,
                key=storage_key,
                metadata={"filename": filename, "mime_type": mime_type,
                          "file_size": len(video_bytes), "generated": True}
            )
            await self.file_processing_service.metadata_store.record_file_upload(
                file_id=file_id, api_key=api_key, filename=filename,
                mime_type=mime_type, file_size=len(video_bytes),
                storage_key=storage_key, storage_type="raw",
                metadata={"generated": True, "format": fmt, "session_id": context.session_id or ""}
            )
            await self.file_processing_service.metadata_store.update_processing_status(
                file_id=file_id, status="completed"
            )
            context.video_url = f"/api/files/{file_id}/content"
        except Exception as e:  # noqa: BLE001 - best-effort metadata persistence; must not fail the chat response
            logger.warning(f"Failed to persist generated video: {e}")

    async def _persist_generated_document(self, context: ProcessingContext) -> None:
        """Save generated document bytes to filesystem and set context.document_url."""
        if not context.document or not self.file_processing_service or not self._can_persist_artifact(context):
            return
        import base64 as _base64
        import uuid

        from ai_services.services.document_generation_service import MIME_TYPES
        try:
            file_id = str(uuid.uuid4())
            fmt = context.document_format or "pdf"
            filename = f"generated_{file_id}.{fmt}"
            mime_type = MIME_TYPES.get(fmt, "application/octet-stream")
            document_bytes = _base64.b64decode(context.document)
            api_key = context.api_key
            storage_key = f"{self.file_processing_service._storage_key_namespace(api_key)}/{file_id}/{filename}"

            await self.file_processing_service.storage.put_file(
                file_data=document_bytes,
                key=storage_key,
                metadata={"filename": filename, "mime_type": mime_type,
                          "file_size": len(document_bytes), "generated": True}
            )
            await self.file_processing_service.metadata_store.record_file_upload(
                file_id=file_id, api_key=api_key, filename=filename,
                mime_type=mime_type, file_size=len(document_bytes),
                storage_key=storage_key, storage_type="raw",
                metadata={"generated": True, "format": fmt, "session_id": context.session_id or ""}
            )
            await self.file_processing_service.metadata_store.update_processing_status(
                file_id=file_id, status="completed"
            )
            context.document_url = f"/api/files/{file_id}/content"
        except Exception as e:  # noqa: BLE001 - best-effort metadata persistence; must not fail the chat response
            logger.warning(f"Failed to persist generated document: {e}")

    async def _persist_generated_audio(self, context: ProcessingContext) -> None:
        """Save generated audio bytes to filesystem and set context.generated_audio_url."""
        if not context.generated_audio or not self.file_processing_service or not self._can_persist_artifact(context):
            return
        import base64 as _base64
        import uuid
        try:
            file_id = str(uuid.uuid4())
            fmt = context.generated_audio_format or "mp3"
            filename = f"generated_{file_id}.{fmt}"
            mime_type = f"audio/{fmt}"
            audio_bytes = _base64.b64decode(context.generated_audio)
            api_key = context.api_key
            storage_key = f"{self.file_processing_service._storage_key_namespace(api_key)}/{file_id}/{filename}"

            await self.file_processing_service.storage.put_file(
                file_data=audio_bytes,
                key=storage_key,
                metadata={"filename": filename, "mime_type": mime_type,
                          "file_size": len(audio_bytes), "generated": True}
            )
            await self.file_processing_service.metadata_store.record_file_upload(
                file_id=file_id, api_key=api_key, filename=filename,
                mime_type=mime_type, file_size=len(audio_bytes),
                storage_key=storage_key, storage_type="raw",
                metadata={"generated": True, "format": fmt, "session_id": context.session_id or ""}
            )
            await self.file_processing_service.metadata_store.update_processing_status(
                file_id=file_id, status="completed"
            )
            context.generated_audio_url = f"/api/files/{file_id}/content"
        except Exception as e:  # noqa: BLE001 - best-effort metadata persistence; must not fail the chat response
            logger.warning(f"Failed to persist generated audio: {e}")

    # -------------------------------------------------------------------------
    # Query burst cache helpers
    # -------------------------------------------------------------------------

    def _build_query_cache_key(
        self,
        message: str,
        adapter_name: str,
        thread_id: str | None = None,
        file_ids: list[str] | None = None,
        system_prompt_id: ObjectId | None = None,
        requested_model: str | None = None,
        requested_effort: str | None = None,
        skill: str | None = None,
        *,
        api_key: str | None,
        user_id: str | None,
        session_id: str | None,
        authenticated: bool,
        stream: bool,
        language: str | None,
        source_language: str | None,
        target_language: str | None,
    ) -> str:
        """
        Build a deterministic cache key for query burst deduplication. An entry is
        only ever reused by the same API key, user and session: the cache is read
        before history loading, retrieval and skill routing, and a reply can depend
        on all three (GHSA-7wgm-pv9g-hm9x).

        user_id may be an unverified header, so requests with and without an
        authenticated user are also kept apart (requires_authenticated_user).
        Streamed entries hold only the response and sources, so they are not
        shared with non-streaming requests.
        """
        key_data = json.dumps({
            'msg': message.strip().lower(),
            'adapter': adapter_name,
            'tid': thread_id or '',
            'fids': sorted(file_ids) if file_ids else [],
            'pid': str(system_prompt_id) if system_prompt_id else '',
            'model': requested_model or '',
            'effort': (requested_effort or '').strip().lower(),
            'skill': skill or '',
            'key': api_key or '',
            'user': user_id or '',
            'sid': session_id or '',
            'authed': authenticated,
            'stream': stream,
            'lang': language or '',
            'src_lang': source_language or '',
            'tgt_lang': target_language or '',
        }, sort_keys=True)
        return f"qcache:{hashlib.sha256(key_data.encode()).hexdigest()[:32]}"

    async def _get_cached_response(self, cache_key: str) -> dict[str, Any] | None:
        """Return cached query result from the cache service or in-memory fallback."""
        if not self._query_cache_enabled:
            return None

        if self.cache_service:
            try:
                cached = await self.cache_service.get_json(cache_key)
                if cached:
                    logger.debug(f"Query cache HIT (cache service): {cache_key[:20]}")
                    return cached
            except Exception:
                logger.debug("Failed to read query cache from cache service", exc_info=True)

        entry = self._memory_cache.get(cache_key)
        if entry:
            result, expire_at = entry
            if time.monotonic() < expire_at:
                logger.debug(f"Query cache HIT (memory): {cache_key[:20]}")
                return result
            del self._memory_cache[cache_key]

        return None

    async def _store_cached_response(self, cache_key: str, result: dict[str, Any]) -> None:
        """Store query result in the cache service and in-memory cache."""
        if not self._query_cache_enabled or 'error' in result:
            return

        if self.cache_service:
            try:
                await self.cache_service.store_json(cache_key, result, ttl=self._query_cache_ttl)
            except Exception:
                logger.debug("Failed to store query cache in cache service", exc_info=True)

        now = time.monotonic()
        if len(self._memory_cache) >= self._query_cache_max_memory:
            expired = [k for k, (_, exp) in self._memory_cache.items() if now >= exp]
            for k in expired:
                del self._memory_cache[k]
            if len(self._memory_cache) >= self._query_cache_max_memory:
                del self._memory_cache[next(iter(self._memory_cache))]

        self._memory_cache[cache_key] = (result, now + self._query_cache_ttl)

    async def clear_prompt_cache(self, prompt_id: str | None = None) -> dict[str, int]:
        """Clear prompt-dependent runtime caches after persona mutations."""
        prompt_entries = 0
        if hasattr(self.pipeline, "clear_prompt_cache"):
            prompt_entries = self.pipeline.clear_prompt_cache(str(prompt_id) if prompt_id else None)

        memory_query_entries = len(self._memory_cache)
        self._memory_cache.clear()

        cache_query_entries = 0
        if self.cache_service:
            try:
                cache_query_entries = await self.cache_service.clear_by_pattern(
                    "qcache:*",
                    "query burst cache",
                )
            except Exception:
                logger.debug("Failed to clear query cache after prompt cache invalidation", exc_info=True)

        return {
            "prompt_entries": prompt_entries,
            "memory_query_entries": memory_query_entries,
            "cache_query_entries": cache_query_entries,
        }

    # -------------------------------------------------------------------------
    # Thread context resolution
    # -------------------------------------------------------------------------

    async def authorize_session_access(
        self,
        session_id: str | None,
        api_key: str | None,
        thread_id: str | None = None,
    ) -> None:
        """
        Authorize this key for the sessions the request will read, before any read.

        Raises HTTPException(403/404), or HTTPException(503) while chat history is
        unavailable (before the session-owner migration): the chat, voice and A2A
        routes all gate on this call. See _authorize_session_access().
        """
        from services.chat_history_service import ChatHistoryUnavailableError

        try:
            await self._authorize_session_access(session_id, api_key, thread_id)
        except ChatHistoryUnavailableError:
            raise HTTPException(
                status_code=503,
                detail="Chat history is unavailable until the session-owner migration has run",
            ) from None

    async def _authorize_session_access(
        self,
        session_id: str | None,
        api_key: str | None,
        thread_id: str | None = None,
    ) -> None:
        """
        Authorize this key for the sessions the request will read, before any read.

        Raises HTTPException(403) on failure rather than returning empty context:
        session_id is client-supplied, so silently yielding no history would hide the
        authorization failure and still let a caller operate against another tenant's
        session id.

        Call this from the route, before dispatching. process_chat_stream is an async
        generator, so raising inside it would surface mid-stream once the response has
        already begun — too late for a 403.
        """
        # api_key None is a keyless caller (keys disabled, or the allow_default lane).
        # It is authorized like any other caller: keyless callers may use only
        # keyless sessions.
        chat_history_service = getattr(self, 'chat_history_service', None) or (
            self.conversation_handler.chat_history_service
            if self.conversation_handler else None
        )
        if not chat_history_service:
            return

        async def _require(target_session_id: str | None) -> None:
            if not target_session_id:
                return
            if not await chat_history_service.authorize_session(target_session_id, api_key):
                logger.warning(
                    "Denied session access for session %s (thread=%s)", target_session_id, thread_id
                )
                raise HTTPException(status_code=403, detail="Access denied")

        if not thread_id:
            await _require(session_id)
            return

        container = self.pipeline.container if self.pipeline else None
        thread_info = None
        if container is not None and container.has('thread_service'):
            thread_info = await container.get('thread_service').get_thread(thread_id)

        if not thread_info:
            # Unknown thread falls back to plain session context downstream.
            await _require(session_id)
            return

        # A thread is bound to the key that owned its parent session at creation.
        # Prefer that record: it authorizes turn 1, when the thread session is still
        # empty and therefore has no owner rows of its own to check.
        owner_hash = thread_info.get('owner_api_key_hash')
        if owner_hash:
            if owner_hash != hash_api_key(api_key):
                logger.warning("Denied thread access for thread %s", thread_id)
                raise HTTPException(status_code=403, detail="Access denied")
        else:
            # Threads created before owner_api_key_hash existed carry no binding, so
            # fall back to authorizing the sessions the read will actually touch.
            await _require(thread_info.get('thread_session_id'))
            await _require(thread_info.get('parent_session_id') or session_id)

        # A thread lives only as long as the message it was created from is visible:
        # once that message is deleted or hidden by an ownership change, the thread,
        # its dataset and its session are gone, even before cleanup removes them.
        if getattr(chat_history_service, 'enabled', True) and not await chat_history_service.thread_parent_visible(
            thread_info, api_key
        ):
            logger.warning("Denied thread %s: its parent message is no longer visible", thread_id)
            raise HTTPException(status_code=404, detail="Thread not found or expired")

    async def _resolve_context_for_thread(
        self,
        thread_id: str,
        session_id: str | None,
        adapter_name: str,
        runtime_param_overrides: dict[str, Any] | None = None,
        runtime_provider: str | None = None,
        api_key: str | None = None,
    ) -> tuple[list[dict[str, str]], str | None]:
        """
        Return (context_messages, effective_session_id) for a thread request.

        Turn 1 (thread session empty): seeds from the parent session so the LLM
        sees the exchange that spawned this thread.
        Turn 2+: uses the thread session's own accumulated history.
        """
        assert thread_id, "thread_id must not be empty"

        container = self.pipeline.container
        if not container.has('thread_service'):
            return await self.conversation_handler.get_context(
                session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
            ), session_id

        thread_service = container.get('thread_service')
        thread_info = await thread_service.get_thread(thread_id)
        if not thread_info:
            logger.warning(f"Thread {thread_id} not found; falling back to session context")
            return await self.conversation_handler.get_context(
                session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
            ), session_id

        thread_session_id = thread_info.get('thread_session_id', session_id)

        thread_messages = await self.conversation_handler.get_context(
            thread_session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
        )
        if thread_messages:
            return thread_messages, thread_session_id

        # First turn: thread session is empty — seed with parent context so the LLM
        # retains the conversation that led to this thread being created.
        parent_session_id = thread_info.get('parent_session_id', session_id)
        parent_messages = await self.conversation_handler.get_context(
            parent_session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
        )
        return parent_messages, thread_session_id

    # -------------------------------------------------------------------------
    # Pure computation helpers (no I/O, no side effects)
    # -------------------------------------------------------------------------

    def _determine_inference_backend(self, context: ProcessingContext) -> str:
        """Return the inference provider name for logging."""
        return (
            context.runtime_provider
            or context.inference_provider
            or self.config.get('general', {}).get('inference_provider', 'unknown')
        )

    def _determine_inference_model(self, context: ProcessingContext) -> str | None:
        """Return the actual model name used for audit/display metadata."""
        if context.runtime_model_name:
            return context.runtime_model_name

        adapter_config = {}
        # Same adapter the LLM steps resolve the provider from
        adapter_name = context.model_routing_adapter_name or context.adapter_name
        if adapter_name and self.context_builder:
            adapter_config = self.context_builder.get_adapter_config(adapter_name) or {}

        adapter_model = adapter_config.get('model')
        if adapter_model:
            return adapter_model

        provider = (
            context.inference_provider
            or self.config.get('general', {}).get('inference_provider', 'unknown')
        )
        provider_config = self.config.get('inference', {}).get(provider, {}) or {}
        return provider_config.get('model') or provider_config.get('use_preset')

    def _build_threading_metadata(
        self,
        context: ProcessingContext,
        adapter_name: str,
        assistant_message_id: str | None,
        session_id: str | None,
        accumulated_text: str,
    ) -> dict[str, Any] | None:
        """Return threading metadata for the done chunk, or None if threading is not applicable."""
        if not (assistant_message_id and session_id and adapter_name):
            return None
        if not self.response_processor._adapter_supports_threading(adapter_name):
            logger.debug(f"Adapter {adapter_name} does not support threading")
            return None
        has_results = self.response_processor._has_meaningful_results(
            sources=context.retrieved_docs or [],
            response=accumulated_text,
        )
        if not has_results:
            total_docs = len(context.retrieved_docs) if context.retrieved_docs else 0
            logger.debug(
                f"Adapter {adapter_name} supports threading but no meaningful results "
                f"(total_docs={total_docs}) - threading disabled"
            )
            return None
        logger.debug(
            f"Adding threading metadata: adapter={adapter_name}, "
            f"message_id={assistant_message_id}, session_id={session_id}"
        )
        return {
            "supports_threading": True,
            "message_id": assistant_message_id,
            "session_id": session_id,
        }

    # -------------------------------------------------------------------------
    # Audio helpers
    # -------------------------------------------------------------------------

    async def _maybe_generate_full_audio(
        self,
        response_text: str,
        final_state: StreamingState | None,
        adapter_name: str,
        tts_voice: str | None,
        language: str | None,
        return_audio: bool | None,
    ) -> tuple[bytes | None, str | None]:
        """
        Generate a full audio blob when not using incremental sentence streaming.
        Returns (audio_data, audio_format) or (None, None) if audio is unavailable.
        """
        if not return_audio or not response_text:
            return None, None
        if final_state and final_state.sentence_detector and final_state.audio_chunks_sent > 0:
            return None, None  # already delivered incrementally during streaming
        try:
            result = await self.audio_handler.generate_audio(
                text=response_text,
                adapter_name=adapter_name,
                tts_voice=tts_voice,
                language=language,
            )
            if result is not None:
                return result
        except Exception as e:
            logger.warning(f"Failed to generate audio: {e}", exc_info=True)
        return None, None

    async def _maybe_yield_remaining_audio_event(
        self,
        final_state: StreamingState,
        adapter_name: str,
        tts_voice: str | None,
        language: str | None,
    ):
        """
        Return an AudioChunkEvent for any sentence-streaming audio remainder,
        or None. Only applies when audio was already sent incrementally
        during streaming. Canonical producer — `_maybe_yield_remaining_audio_chunk`
        is a thin SSE-formatting wrapper around this.
        """
        if not (final_state.sentence_detector and final_state.audio_chunks_sent > 0):
            return None
        remaining_text = final_state.sentence_detector.get_remaining_text()
        if not remaining_text or not remaining_text.strip():
            return None
        return await self.streaming_handler.generate_remaining_audio_event(
            state=final_state,
            adapter_name=adapter_name,
            tts_voice=tts_voice,
            language=language,
        )

    async def _maybe_yield_remaining_audio_chunk(
        self,
        final_state: StreamingState,
        adapter_name: str,
        tts_voice: str | None,
        language: str | None,
    ) -> str | None:
        """
        Return a streaming chunk for any sentence-streaming audio remainder, or
        None. Thin SSE-formatting wrapper around `_maybe_yield_remaining_audio_event`.
        """
        event = await self._maybe_yield_remaining_audio_event(
            final_state, adapter_name, tts_voice, language
        )
        return format_stream_event(event) if event else None

    # -------------------------------------------------------------------------
    # Pipeline stream consumer
    # -------------------------------------------------------------------------

    async def _consume_pipeline_stream_events(
        self,
        context: ProcessingContext,
        adapter_name: str,
        tts_voice: str | None,
        language: str | None,
        return_audio: bool,
        cancel_event: asyncio.Event | None,
    ):
        """
        Yield (StreamEvent, StreamingState) pairs from the pipeline stream.
        Canonical producer — used by both `process_chat_stream_events` and,
        via its SSE-formatting wrapper, `process_chat_stream`.
        Raises RuntimeError if the pipeline returns no stream.
        """
        pipeline_stream = self.pipeline.process_stream(context)
        if pipeline_stream is None:
            raise RuntimeError("pipeline.process_stream returned None")

        async for item in self.streaming_handler.process_stream_events(
            pipeline_stream=pipeline_stream,
            adapter_name=adapter_name,
            tts_voice=tts_voice,
            language=language,
            return_audio=return_audio,
        ):
            if cancel_event and cancel_event.is_set():
                logger.debug(f"Stream cancelled for adapter={adapter_name}")
                return
            if not isinstance(item, tuple) or len(item) != 2:
                logger.error(f"Invalid stream item from streaming_handler: type={type(item)}")
                continue
            yield item

    # -------------------------------------------------------------------------
    # Public interface
    # -------------------------------------------------------------------------

    async def process_chat(
        self,
        message: str,
        client_ip: str,
        adapter_name: str,
        system_prompt_id: ObjectId | None = None,
        api_key: str | None = None,
        session_id: str | None = None,
        user_id: str | None = None,
        file_ids: list[str] | None = None,
        thread_id: str | None = None,
        audio_input: str | None = None,
        audio_format: str | None = None,
        language: str | None = None,
        return_audio: bool | None = None,
        tts_voice: str | None = None,
        source_language: str | None = None,
        target_language: str | None = None,
        requested_model: str | None = None,
        requested_effort: str | None = None,
        skill: str | None = None,
        regenerate_of_message_id: str | None = None,
        authenticated_user: bool = False,
    ) -> dict[str, Any]:
        """
        Process a chat message using the pipeline architecture.

        Returns a dictionary containing response and metadata, or {"error": ...}
        on failure.
        """
        if not message or not message.strip():
            return {"error": "message must not be empty"}
        if not adapter_name:
            return {"error": "adapter_name must not be empty"}

        try:
            await self.initialize()

            cache_key = None
            if self._query_cache_enabled and not audio_input and not return_audio:
                cache_key = self._build_query_cache_key(
                    message, adapter_name, thread_id, file_ids, system_prompt_id,
                    requested_model, requested_effort, skill, api_key=api_key, user_id=user_id,
                    session_id=session_id, authenticated=authenticated_user, stream=False,
                    language=language, source_language=source_language, target_language=target_language,
                )
                # Regenerating asks for a new reply; it then replaces the cached one.
                cached = None if regenerate_of_message_id else await self._get_cached_response(cache_key)
                if cached:
                    return cached

            await self.response_processor.log_request_details(
                message, client_ip, adapter_name,
                str(system_prompt_id) if system_prompt_id else None,
                api_key, session_id, user_id,
            )

            # Resolve the runtime model override ahead of context fetching so the
            # conversation-history token budget can reflect the client's chosen
            # allowed_models entry (e.g. a bigger context_window, or simply a
            # different provider with different context/output defaults) for this
            # turn. build_context() below re-resolves the same thing from
            # requested_model.
            #
            # This is validated against the ADAPTER AS GIVEN, before any skill
            # routing/auto-detection happens below — requested_model may actually
            # be meant for a skill's backing adapter (e.g. an image model name for
            # the "Image" skill), which isn't resolved until build_context() runs
            # post-swap. So a mismatch here is not necessarily invalid — swallow it
            # and let build_context's post-routing resolution be authoritative
            # (it still raises for genuinely invalid models).
            try:
                runtime_provider, _, runtime_param_overrides = self.context_builder.resolve_runtime_model_override(
                    adapter_name, requested_model
                )
            except ValueError:
                runtime_provider, runtime_param_overrides = None, None

            if thread_id:
                context_messages, effective_session_id = await self._resolve_context_for_thread(
                    thread_id, session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
                )
            else:
                context_messages = await self.conversation_handler.get_context(
                    session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
                )
                effective_session_id = session_id

            embedding_usage = {}
            skill, skill_auto_detected = await self._maybe_detect_skill(
                skill,
                message,
                context_messages,
                adapter_name,
                usage_sink=embedding_usage,
            )

            try:
                context = self.context_builder.build_context(
                    message=message,
                    adapter_name=adapter_name,
                    context_messages=context_messages,
                    system_prompt_id=system_prompt_id,
                    user_id=user_id,
                    session_id=effective_session_id,
                    api_key=api_key,
                    file_ids=file_ids,
                    thread_id=thread_id,
                    audio_input=audio_input,
                    audio_format=audio_format,
                    language=language,
                    return_audio=return_audio,
                    tts_voice=tts_voice,
                    source_language=source_language,
                    target_language=target_language,
                    requested_model=requested_model,
                    requested_effort=requested_effort,
                    skill=skill,
                    skill_auto_detected=skill_auto_detected,
                    authenticated_user=authenticated_user,
                )
            except (ApiKeyRequiredError, AuthenticatedUserRequiredError):
                # a skill routed the request to an adapter that refuses it: 401
                raise
            except ValueError as e:
                # Invalid client-supplied input (e.g. requested_model not in
                # allowed_models) — a normal validation failure, not a server fault.
                logger.warning(f"Invalid chat request for adapter '{adapter_name}': {e}")
                return {"error": str(e)}
            from inference.pipeline.steps._utils import add_usage_component
            add_usage_component(context, embedding_usage, "embedding")

            result = await self.pipeline.process(context)

            # IntentClarificationStep/IntentNoMatchStep block the pipeline to short-circuit
            # LLM inference, but a clarifying question or "no match" message is a legitimate
            # chat response, not a failure — unlike streaming (which already special-cases
            # is_blocked), the non-streaming path otherwise treats any blocked context as an
            # error and returns HTTP 500.
            is_clarification = result.is_blocked and bool(
                (result.metadata or {}).get("intent_clarification")
                or (result.metadata or {}).get("intent_no_match")
            )

            if result.has_error() and not is_clarification:
                error_msg = result.error or "Pipeline processing failed"
                logger.error(f"Pipeline error: {error_msg}")
                await self._audit_usage_only_request(
                    context, message, client_ip, adapter_name, api_key, user_id
                )
                return {"error": error_msg}

            backend = self._determine_inference_backend(context)
            model = self._determine_inference_model(context)

            await self._audit_embedding_usage(
                context, message, client_ip, adapter_name, api_key, user_id
            )
            await self._audit_reranking_usage(
                context, message, client_ip, adapter_name, api_key, user_id
            )

            processed_response, assistant_message_id = await self.response_processor.process_response(
                response=result.response,
                message=message,
                client_ip=client_ip,
                adapter_name=adapter_name,
                session_id=context.session_id,
                user_id=user_id,
                api_key=api_key,
                backend=backend,
                processing_time=result.processing_time,
                retrieved_docs=result.retrieved_docs,
                model=model,
                regenerate_of_message_id=regenerate_of_message_id,
                runtime_param_overrides=context.runtime_param_overrides,
                runtime_provider=context.runtime_provider,
                usage=result.metadata.get("usage") if result.metadata else None,
                audit_adapter_name=context.adapter_name,
                sources=result.sources,
                language_detection=language_evidence(context),
            )

            audio_data, audio_format_str = await self._maybe_generate_full_audio(
                result.response or "", None, adapter_name, tts_voice, language, return_audio
            )

            await self._persist_generated_image(context)
            await self._persist_generated_video(context)
            await self._persist_generated_document(context)
            await self._persist_generated_audio(context)

            final_result = self.response_processor.build_result(
                response=processed_response,
                sources=result.sources,
                metadata=result.metadata,
                processing_time=result.processing_time,
                audio_data=audio_data,
                audio_format=audio_format_str,
                assistant_message_id=assistant_message_id,
                session_id=context.session_id,
                adapter_name=adapter_name,
                model=model,
                image=result.image,
                image_format=result.image_format,
                image_revised_prompt=result.image_revised_prompt,
                image_url=context.image_url,
                video_url=context.video_url,
                video_format=context.video_format,
                video_revised_prompt=context.video_revised_prompt,
                document_url=context.document_url,
                document_format=context.document_format,
                document_revised_prompt=context.document_revised_prompt,
                generated_audio_url=context.generated_audio_url,
                generated_audio_format=context.generated_audio_format,
                generated_audio_revised_prompt=context.generated_audio_revised_prompt,
                decision=context.decision,
                auto_selected_model=context.auto_selected_model,
            )

            if cache_key and not audio_data:
                await self._store_cached_response(cache_key, final_result)

            return final_result

        except (ApiKeyRequiredError, AuthenticatedUserRequiredError):
            raise
        except Exception as e:
            logger.exception("Error processing chat with pipeline")
            return {"error": str(e)}

    async def process_chat_stream_events(
        self,
        message: str,
        client_ip: str,
        adapter_name: str,
        system_prompt_id: ObjectId | None = None,
        api_key: str | None = None,
        session_id: str | None = None,
        user_id: str | None = None,
        file_ids: list[str] | None = None,
        thread_id: str | None = None,
        audio_input: str | None = None,
        audio_format: str | None = None,
        language: str | None = None,
        return_audio: bool | None = None,
        tts_voice: str | None = None,
        source_language: str | None = None,
        target_language: str | None = None,
        cancel_event: asyncio.Event | None = None,
        requested_model: str | None = None,
        requested_effort: str | None = None,
        skill: str | None = None,
        regenerate_of_message_id: str | None = None,
        authenticated_user: bool = False,
    ):
        """
        Process a chat message with streaming response using the pipeline
        architecture. Canonical producer — `process_chat_stream` is a thin
        SSE-formatting wrapper around this.

        Yields StreamEvents, ending with a DoneEvent (except on cancellation
        — see docs/roadmap/pipeline-streaming-structured-events.md).
        """
        if not message or not message.strip():
            yield ErrorEvent(error="message must not be empty", extra={"done": True})
            return
        if not adapter_name:
            yield ErrorEvent(error="adapter_name must not be empty", extra={"done": True})
            return

        try:
            logger.debug(
                f"[PIPELINE_CHAT_SERVICE] Starting stream: adapter={adapter_name}, "
                f"session={session_id}, has_cancel_event={cancel_event is not None}"
            )
            await self.initialize()

            if self._query_cache_enabled and not audio_input and not return_audio:
                stream_cache_key = self._build_query_cache_key(
                    message, adapter_name, thread_id, file_ids, system_prompt_id,
                    requested_model, requested_effort, skill, api_key=api_key, user_id=user_id,
                    session_id=session_id, authenticated=authenticated_user, stream=True,
                    language=language, source_language=source_language, target_language=target_language,
                )
                # Regenerating asks for a new reply; it then replaces the cached one.
                cached = None if regenerate_of_message_id else await self._get_cached_response(stream_cache_key)
                if cached:
                    yield ResponseEvent(text=cached.get('response', ''), extra={"done": False})
                    yield DoneEvent(sources=cached.get("sources") or None, metadata=cached.get("metadata") or None)
                    return

            await self.response_processor.log_request_details(
                message, client_ip, adapter_name,
                str(system_prompt_id) if system_prompt_id else None,
                api_key, session_id, user_id,
            )

            # Resolve the runtime model override ahead of context fetching so the
            # conversation-history token budget can reflect the client's chosen
            # allowed_models entry (e.g. a bigger context_window, or simply a
            # different provider with different context/output defaults) for this
            # turn. build_context() below re-resolves the same thing from
            # requested_model.
            #
            # This is validated against the ADAPTER AS GIVEN, before any skill
            # routing/auto-detection happens below — requested_model may actually
            # be meant for a skill's backing adapter (e.g. an image model name for
            # the "Image" skill), which isn't resolved until build_context() runs
            # post-swap. So a mismatch here is not necessarily invalid — swallow it
            # and let build_context's post-routing resolution be authoritative
            # (it still raises for genuinely invalid models).
            try:
                runtime_provider, _, runtime_param_overrides = self.context_builder.resolve_runtime_model_override(
                    adapter_name, requested_model
                )
            except ValueError:
                runtime_provider, runtime_param_overrides = None, None

            if thread_id:
                context_messages, effective_session_id = await self._resolve_context_for_thread(
                    thread_id, session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
                )
            else:
                context_messages = await self.conversation_handler.get_context(
                    session_id, adapter_name, runtime_param_overrides, runtime_provider, api_key
                )
                effective_session_id = session_id

            embedding_usage = {}
            skill, skill_auto_detected = await self._maybe_detect_skill(
                skill,
                message,
                context_messages,
                adapter_name,
                usage_sink=embedding_usage,
            )

            try:
                context = self.context_builder.build_context(
                    message=message,
                    adapter_name=adapter_name,
                    context_messages=context_messages,
                    system_prompt_id=system_prompt_id,
                    user_id=user_id,
                    session_id=effective_session_id,
                    api_key=api_key,
                    file_ids=file_ids,
                    thread_id=thread_id,
                    audio_input=audio_input,
                    audio_format=audio_format,
                    language=language,
                    return_audio=return_audio,
                    tts_voice=tts_voice,
                    source_language=source_language,
                    target_language=target_language,
                    cancel_event=cancel_event,
                    requested_model=requested_model,
                    requested_effort=requested_effort,
                    skill=skill,
                    skill_auto_detected=skill_auto_detected,
                    authenticated_user=authenticated_user,
                )
            except ValueError as e:
                # Invalid client-supplied input (e.g. requested_model not in
                # allowed_models) — a normal validation failure, not a server fault.
                logger.warning(f"Invalid chat stream request for adapter '{adapter_name}': {e}")
                yield ErrorEvent(error=str(e), extra={"done": True})
                return
            from inference.pipeline.steps._utils import add_usage_component
            add_usage_component(context, embedding_usage, "embedding")

            final_state = None

            try:
                async for event, state in self._consume_pipeline_stream_events(
                    context, adapter_name, tts_voice, language,
                    return_audio or False, cancel_event,
                ):
                    yield event
                    final_state = state
            except Exception as stream_error:
                logger.exception("Error in pipeline streaming")
                await self._audit_usage_only_request(
                    context, message, client_ip, adapter_name, api_key, user_id
                )
                yield ErrorEvent(error=str(stream_error), extra={"done": True})
                return

            # A blocked context (safety-filter refusal, FetchStep failure, or
            # IntentClarificationStep's clarifying question) is handled below —
            # it has a legitimate response to stream, not a failure. Only a
            # genuine error (has_error() true but is_blocked false) short-circuits here.
            if context.has_error() and not context.is_blocked:
                await self._audit_usage_only_request(
                    context, message, client_ip, adapter_name, api_key, user_id
                )
                return

            # Safety filter block: the pipeline emits a single {"response": "...", "done": true} chunk.
            # streaming_handler accumulates it internally but yields nothing, so final_state is None.
            # Emit the refusal message directly without storing it in conversation history.
            if final_state is None and context.is_blocked:
                refusal = context.error or "Message blocked by content moderator"
                await self._audit_usage_only_request(
                    context, message, client_ip, adapter_name, api_key, user_id
                )
                yield ResponseEvent(text=refusal, extra={"done": False})
                yield DoneEvent()
                return

            # Image/video/document generation: the pipeline emits a single {"done":true,...} chunk.
            # streaming_handler consumes it internally (accumulates text, sets stream_completed)
            # but yields zero items, so final_state is never assigned above.
            # Synthesise a minimal state so _process_post_stream runs and sends the done chunk.
            if final_state is None and (context.image or context.video or context.document):
                final_state = StreamingState()
                final_state.accumulated_text = context.response or ""
                final_state.stream_completed = True

            # Non-binary skill steps (e.g. fetch): same pattern — the pipeline emits a single
            # {"response": "...", "done": true} chunk; streaming_handler accumulates text but
            # yields nothing, leaving final_state None.  Synthesise a state and send the
            # response text as a chunk so the client receives it before the done marker.
            if final_state is None and context.response:
                final_state = StreamingState()
                final_state.accumulated_text = context.response
                final_state.stream_completed = True
                yield ResponseEvent(text=context.response, extra={"done": False})

            if not (final_state and final_state.stream_completed
                    and (final_state.accumulated_text or context.image or context.video
                         or context.document)):
                return

            # A stop request may arrive after the generation has already finished
            # naturally (stream_completed=True) but before the client stops reading.
            # Persisting this turn would let it leak into the next request's context
            # via get_context(session_id, ...), so skip storage entirely once cancelled.
            if cancel_event and cancel_event.is_set():
                logger.debug(
                    f"[PIPELINE_CHAT_SERVICE] Skipping post-stream persistence for "
                    f"cancelled request: session={session_id}"
                )
                await self._audit_usage_only_request(
                    context, message, client_ip, adapter_name, api_key, user_id
                )
                return

            async for event in self._process_post_stream_events(
                final_state=final_state,
                context=context,
                message=message,
                client_ip=client_ip,
                adapter_name=adapter_name,
                session_id=context.session_id,
                user_id=user_id,
                api_key=api_key,
                return_audio=return_audio,
                tts_voice=tts_voice,
                language=language,
                regenerate_of_message_id=regenerate_of_message_id,
            ):
                yield event

            if (
                self._query_cache_enabled and not audio_input and not return_audio
                and final_state.accumulated_text
            ):
                try:
                    cache_result = {
                        "response": final_state.accumulated_text,
                        "sources": context.sources if context.sources else [],
                    }
                    await self._store_cached_response(stream_cache_key, cache_result)
                except Exception:
                    logger.debug("Failed to cache streamed response", exc_info=True)

        except Exception as e:
            logger.exception("Error processing chat stream with pipeline")
            yield ErrorEvent(error=str(e), extra={"done": True})

    async def process_chat_stream(
        self,
        message: str,
        client_ip: str,
        adapter_name: str,
        system_prompt_id: ObjectId | None = None,
        api_key: str | None = None,
        session_id: str | None = None,
        user_id: str | None = None,
        file_ids: list[str] | None = None,
        thread_id: str | None = None,
        audio_input: str | None = None,
        audio_format: str | None = None,
        language: str | None = None,
        return_audio: bool | None = None,
        tts_voice: str | None = None,
        source_language: str | None = None,
        target_language: str | None = None,
        cancel_event: asyncio.Event | None = None,
        requested_model: str | None = None,
        requested_effort: str | None = None,
        skill: str | None = None,
        regenerate_of_message_id: str | None = None,
        authenticated_user: bool = False,
    ):
        """
        Process a chat message with streaming response using the pipeline
        architecture. Thin SSE-formatting wrapper around
        `process_chat_stream_events`.

        Yields SSE-formatted data chunks, ending with a done chunk.
        """
        async for event in self.process_chat_stream_events(
            message=message,
            client_ip=client_ip,
            adapter_name=adapter_name,
            system_prompt_id=system_prompt_id,
            api_key=api_key,
            session_id=session_id,
            user_id=user_id,
            file_ids=file_ids,
            thread_id=thread_id,
            audio_input=audio_input,
            audio_format=audio_format,
            language=language,
            return_audio=return_audio,
            tts_voice=tts_voice,
            source_language=source_language,
            target_language=target_language,
            cancel_event=cancel_event,
            requested_model=requested_model,
            requested_effort=requested_effort,
            skill=skill,
            regenerate_of_message_id=regenerate_of_message_id,
            authenticated_user=authenticated_user,
        ):
            yield format_stream_event(event)

    # -------------------------------------------------------------------------
    # Post-stream finalization
    # -------------------------------------------------------------------------

    async def _process_post_stream_events(
        self,
        final_state: StreamingState,
        context: ProcessingContext,
        message: str,
        client_ip: str,
        adapter_name: str,
        session_id: str | None,
        user_id: str | None,
        api_key: str | None,
        return_audio: bool | None,
        tts_voice: str | None,
        language: str | None,
        regenerate_of_message_id: str | None = None,
    ):
        """
        Finalize a completed stream: store the response, emit optional warning and
        audio events, then yield the done event with threading metadata.
        Canonical producer — `_process_post_stream` is a thin SSE-formatting
        wrapper around this.
        """
        backend = self._determine_inference_backend(context)
        model = self._determine_inference_model(context)

        await self._audit_embedding_usage(
            context, message, client_ip, adapter_name, api_key, user_id
        )
        await self._audit_reranking_usage(
            context, message, client_ip, adapter_name, api_key, user_id
        )

        final_response, assistant_message_id = await self.response_processor.process_response(
            response=final_state.accumulated_text,
            message=message,
            client_ip=client_ip,
            adapter_name=adapter_name,
            session_id=session_id,
            user_id=user_id,
            api_key=api_key,
            backend=backend,
            processing_time=context.processing_time,
            retrieved_docs=context.retrieved_docs,
            model=model,
            regenerate_of_message_id=regenerate_of_message_id,
            runtime_param_overrides=context.runtime_param_overrides,
            runtime_provider=context.runtime_provider,
            usage=context.metadata.get("usage") if context.metadata else None,
            audit_adapter_name=context.adapter_name,
            sources=context.sources,
            language_detection=language_evidence(context),
        )

        warning = await self.conversation_handler.check_limit_warning(
            session_id, adapter_name, context.runtime_param_overrides, context.runtime_provider, api_key
        )
        if warning:
            yield ResponseEvent(
                text=f"{chr(10)}{chr(10)}---{chr(10)}{warning}",
                extra={"done": False},
            )

        remaining_event = await self._maybe_yield_remaining_audio_event(
            final_state, adapter_name, tts_voice, language
        )
        if remaining_event:
            yield remaining_event

        audio_data, audio_format_str = await self._maybe_generate_full_audio(
            final_response, final_state, adapter_name, tts_voice, language, return_audio
        )

        threading_metadata = self._build_threading_metadata(
            context=context,
            adapter_name=adapter_name,
            assistant_message_id=assistant_message_id,
            session_id=session_id,
            accumulated_text=final_state.accumulated_text if final_state else "",
        )

        await self._persist_generated_image(context)
        await self._persist_generated_video(context)
        await self._persist_generated_document(context)
        await self._persist_generated_audio(context)

        yield self.streaming_handler.build_done_event(
            state=final_state,
            audio_data=audio_data,
            audio_format_str=audio_format_str,
            threading_metadata=threading_metadata,
            assistant_message_id=assistant_message_id,
            model=model,
            image=context.image,
            image_format=context.image_format,
            image_revised_prompt=context.image_revised_prompt,
            image_url=context.image_url,
            video_url=context.video_url,
            video_format=context.video_format,
            video_revised_prompt=context.video_revised_prompt,
            document_url=context.document_url,
            document_format=context.document_format,
            document_revised_prompt=context.document_revised_prompt,
            generated_audio_url=context.generated_audio_url,
            generated_audio_format=context.generated_audio_format,
            generated_audio_revised_prompt=context.generated_audio_revised_prompt,
            decision=context.decision,
            auto_selected_model=context.auto_selected_model,
        )

    async def _process_post_stream(
        self,
        final_state: StreamingState,
        context: ProcessingContext,
        message: str,
        client_ip: str,
        adapter_name: str,
        session_id: str | None,
        user_id: str | None,
        api_key: str | None,
        return_audio: bool | None,
        tts_voice: str | None,
        language: str | None,
        regenerate_of_message_id: str | None = None,
    ):
        """
        Finalize a completed stream: store the response, emit optional warning and
        audio chunks, then yield the done chunk with threading metadata. Thin
        SSE-formatting wrapper around `_process_post_stream_events`.
        """
        async for event in self._process_post_stream_events(
            final_state=final_state,
            context=context,
            message=message,
            client_ip=client_ip,
            adapter_name=adapter_name,
            session_id=session_id,
            user_id=user_id,
            api_key=api_key,
            return_audio=return_audio,
            tts_voice=tts_voice,
            language=language,
            regenerate_of_message_id=regenerate_of_message_id,
        ):
            yield format_stream_event(event)
