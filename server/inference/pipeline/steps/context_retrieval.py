"""
Context Retrieval Step

This step retrieves relevant context documents for RAG processing.
Refactored to use capability-based architecture instead of hardcoded adapter checks.

Enhanced with language-aware retrieval:
- Boosts documents matching the detected user language
- Filters or de-prioritizes documents in non-matching languages when confidence is high
"""

from __future__ import annotations

import logging
from typing import Any, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from ..service_container import ServiceContainer
from ..base import PipelineStep, ProcessingContext
from adapters.capabilities import (
    AdapterCapabilities,
    get_capability_registry,
)
from ._context_formatting import format_context, get_truncation_info, normalize_legacy_bundles
from ._utils import add_usage_component, finalize_usage_components
from .language_detection import UNKNOWN_LANGUAGE, normalize_language_code
from .intent_query_rewrite import maybe_rewrite_followup_query
from services.intent_clarification_state import has_pending

logger = logging.getLogger(__name__)

class ContextRetrievalStep(PipelineStep):
    """
    Retrieve relevant context documents.

    This step performs RAG (Retrieval-Augmented Generation) by
    searching for relevant documents based on the user's query.

    Uses capability-based architecture to determine adapter behavior
    without hardcoded type checks.
    """

    def __init__(self, container: 'ServiceContainer'):
        """Initialize the step and load adapter capabilities."""
        super().__init__(container)
        self._capability_registry = get_capability_registry()

        self._initialize_capabilities()

    def _initialize_capabilities(self) -> None:
        """
        Initialize adapter capabilities from configuration.

        This runs once at startup to register all adapter capabilities
        from the configuration, avoiding repeated config parsing.
        """
        if not self.container.has('adapter_manager'):
            logger.debug(
                "Adapter manager not available, skipping capability initialization. "
                "Adapters without registered capabilities will skip retrieval."
            )
            return

        adapter_manager = self.container.get('adapter_manager')

        if not (hasattr(adapter_manager, 'get_available_adapters') and
                hasattr(adapter_manager, 'get_adapter_config')):
            logger.debug(
                "Adapter manager lacks get_available_adapters/get_adapter_config, "
                "skipping capability initialization."
            )
            return

        adapter_names = adapter_manager.get_available_adapters()
        for adapter_name in adapter_names:
            adapter_config = adapter_manager.get_adapter_config(adapter_name)
            if not adapter_config:
                continue
            if 'capabilities' in adapter_config:
                self._capability_registry.register_from_config(adapter_name, adapter_config)
            else:
                logger.warning(
                    f"Adapter '{adapter_name}' has no capabilities configuration; "
                    "context retrieval will be skipped for this adapter."
                )

        logger.info(
            f"Initialized capabilities for {len(adapter_names)} adapters"
        )

    def _get_capabilities(self, adapter_name: str) -> Optional[AdapterCapabilities]:
        """
        Get capabilities for an adapter.

        Args:
            adapter_name: Name of the adapter

        Returns:
            AdapterCapabilities or None if not found
        """
        capabilities = self._capability_registry.get(adapter_name)

        if not capabilities:
            if self.container.has('adapter_manager'):
                adapter_manager = self.container.get('adapter_manager')
                adapter_config = adapter_manager.get_adapter_config(adapter_name)

                if adapter_config:
                    try:
                        if 'capabilities' in adapter_config:
                            self._capability_registry.register_from_config(adapter_name, adapter_config)
                            capabilities = self._capability_registry.get(adapter_name)
                            logger.debug(
                                f"Registered capabilities for adapter: {adapter_name}"
                            )
                        else:
                            logger.warning(
                                f"Adapter '{adapter_name}' has no capabilities configuration."
                            )
                    except Exception as e:  # noqa: BLE001 - pluggable adapter config boundary; capabilities remain unavailable rather than crashing the pipeline
                        logger.warning(
                            f"Failed to register capabilities for adapter '{adapter_name}': {e}."
                        )
                else:
                    logger.warning(
                        f"Adapter configuration not found for '{adapter_name}'. "
                        "Capabilities are unavailable."
                    )

        return capabilities

    def should_execute(self, context: ProcessingContext) -> bool:
        """
        Determine if this step should execute.

        Uses capability-based decision making instead of hardcoded checks.

        Returns:
            True if adapter manager is available and retrieval should occur
        """
        if context.is_blocked:
            return False

        if not (self.container.has('adapter_manager') or self.container.has('retriever')):
            return False

        if not context.adapter_name:
            return False

        # Follow-up threads ALWAYS need context retrieval to load the stored dataset,
        # even if the adapter otherwise has retrieval disabled (e.g. skills or passthrough).
        if context.thread_id:
            return True

        # Get adapter capabilities
        capabilities = self._get_capabilities(context.adapter_name)

        if capabilities and capabilities.should_retrieve(context):
            return True

        if not capabilities:
            logger.warning(
                f"No capabilities found for adapter '{context.adapter_name}'. "
                "Checking original adapter fallback before skipping context retrieval."
            )

        # Skill routing swaps context.adapter_name to the skill adapter (e.g.
        # pdf-generator) before this step runs. Skill adapters typically declare
        # retrieval_behavior: none / supports_file_ids: false, or may have no registered
        # capabilities at all, so a file uploaded under the original (file-capable) adapter
        # in the same turn would otherwise never be retrieved for the skill. If the original
        # adapter would retrieve given the same file_ids, still run so skills can see
        # uploaded file content — this must be checked regardless of whether the current
        # adapter has capabilities registered.
        return self._original_adapter_would_retrieve(context)

    def _original_adapter_would_retrieve(self, context: ProcessingContext) -> bool:
        if not context.original_adapter_name or context.original_adapter_name == context.adapter_name:
            return False
        original_capabilities = self._get_capabilities(context.original_adapter_name)
        return bool(original_capabilities and original_capabilities.should_retrieve(context))

    def _resolve_retrieval_adapter(
        self, context: ProcessingContext
    ) -> "tuple[str, Optional[AdapterCapabilities]]":
        """Pick which adapter's capabilities/retriever to use for this retrieval.

        Prefers the current (possibly skill-swapped) adapter when it would retrieve;
        falls back to the original pre-swap adapter when only it would (see
        `_original_adapter_would_retrieve`), so uploaded file content reaches skills like
        document/image/video generation.
        """
        capabilities = self._get_capabilities(context.adapter_name)
        if capabilities and capabilities.should_retrieve(context):
            return context.adapter_name, capabilities
        if self._original_adapter_would_retrieve(context):
            return context.original_adapter_name, self._get_capabilities(context.original_adapter_name)
        return context.adapter_name, capabilities

    async def process(self, context: ProcessingContext) -> ProcessingContext:
        """
        Process the context and retrieve relevant documents.

        Args:
            context: The processing context

        Returns:
            The modified context with retrieved documents
        """
        if context.is_blocked:
            return context

        if context.is_cancelled():
            logger.debug(f"Context retrieval cancelled before starting for adapter: {context.adapter_name}")
            return context

        logger.debug(f"Retrieving context for adapter: {context.adapter_name}")

        # Check if this is a thread follow-up (use stored dataset instead of retrieval)
        if context.thread_id:
            try:
                # Get thread service from container
                if self.container.has('thread_service'):
                    thread_service = self.container.get('thread_service')
                else:
                    # Create thread service if not in container, using shared services
                    from services.thread_service import ThreadService
                    config = self.container.get('config')
                    # Get shared services from container to avoid creating duplicates
                    database_service = self.container.get('database_service') if self.container.has('database_service') else None
                    thread_dataset_service = self.container.get('thread_dataset_service') if self.container.has('thread_dataset_service') else None
                    thread_service = ThreadService(
                        config,
                        database_service=database_service,
                        dataset_service=thread_dataset_service
                    )
                    await thread_service.initialize()
                
                # Get stored dataset from thread
                dataset = await thread_service.get_thread_dataset(context.thread_id)
                
                if dataset:
                    query_context, raw_results = dataset
                    # Convert raw results to retrieved_docs format
                    docs = normalize_legacy_bundles(raw_results) if isinstance(raw_results, list) else []

                    # Update session_id to thread session_id for conversation history
                    thread_info = await thread_service.get_thread(context.thread_id)
                    if thread_info:
                        context.session_id = thread_info.get('thread_session_id', context.session_id)
                    
                    context.retrieved_docs = docs

                    logger.debug(f"Loaded {len(docs)} documents from thread {context.thread_id}")

                    # Format context for LLM.
                    # When serving a skill request, use the original adapter's capabilities
                    # so the data is formatted the same way it was at retrieval time
                    # (e.g. toon/table format, numeric precision) rather than the skill
                    # adapter's passthrough defaults.
                    formatting_adapter = context.original_adapter_name or context.adapter_name
                    capabilities = self._get_capabilities(formatting_adapter)
                    truncation_info = self._get_truncation_info(docs)
                    context.formatted_context = self._format_context(
                        docs,
                        capabilities,
                        truncation_info
                    )
                    self._record_formatting(context, formatting_adapter, truncation_info)

                    return context
                else:
                    logger.warning(f"Thread {context.thread_id} dataset not found or expired, falling back to normal retrieval")
            except Exception as e:  # noqa: BLE001 - cached thread-dataset boundary; falls back to normal retrieval instead of crashing
                logger.error(f"Error loading thread dataset: {e}, falling back to normal retrieval")

        # Get adapter capabilities — may fall back to the original (pre-skill-swap)
        # adapter when the current one wouldn't retrieve but the original would (see
        # _resolve_retrieval_adapter), so uploaded file content reaches skill outputs.
        retrieval_adapter_name, capabilities = self._resolve_retrieval_adapter(context)
        if retrieval_adapter_name != context.adapter_name:
            logger.debug(
                f"Retrieving via original adapter '{retrieval_adapter_name}' "
                f"for skill-swapped adapter '{context.adapter_name}'"
            )

        embedding_usage: dict[str, Any] = {}
        reranking_usage: dict[str, Any] = {}
        try:
            # Get retriever instance
            retriever = await self._get_retriever(context, retrieval_adapter_name)

            if not retriever:
                context.set_error("Retriever not available")
                return context

            # Build retriever kwargs based on capabilities
            retriever_kwargs = self._build_retriever_kwargs(context, capabilities)
            retriever_kwargs["usage_sink"] = embedding_usage
            retriever_kwargs["reranking_usage_sink"] = reranking_usage

            # Intent clarification (Phase 5) and follow-up query rewriting both need
            # session_id — to resume a pending disambiguation/slot-fill question, or to
            # look up the prior turn's resolved query/parameters — independent of the
            # adapter's `supports_session_tracking` capability (a different, opt-in
            # concern — every shipped intent adapter config currently leaves it false).
            if (
                'session_id' not in retriever_kwargs
                and context.session_id
                and (
                    getattr(retriever, 'clarification_enabled', False)
                    or getattr(capabilities, 'supports_followup_rewrite', False)
                )
            ):
                retriever_kwargs['session_id'] = context.session_id

            # Pass cancel_event so retrievers can check for cancellation
            if context.cancel_event:
                retriever_kwargs['cancel_event'] = context.cancel_event

            # Follow-up query rewriting: rewrite a follow-up like "what about Ottawa"
            # into a standalone question using the previous turn's resolved query,
            # before template matching. Skipped while a clarification is pending for
            # this (adapter, session) — an answer like "the second one" must resolve
            # the clarification directly, not be rewritten against stale prior context.
            retrieval_query = context.message
            if getattr(capabilities, 'supports_followup_rewrite', False) and context.session_id:
                adapter_key = getattr(retriever, 'audit_adapter_name', None) or retriever.__class__.__name__
                if not has_pending(adapter_key, context.session_id):
                    rewrite_usage: dict[str, Any] = {}
                    retrieval_query = await maybe_rewrite_followup_query(
                        self.container, retrieval_adapter_name, context.session_id,
                        context.message, usage_sink=rewrite_usage,
                        state_key=adapter_key,
                    )
                    add_usage_component(context, rewrite_usage, "intent_rewrite")

            # Get relevant documents
            try:
                docs = await retriever.get_relevant_context(
                    query=retrieval_query,
                    collection_name=None,
                    **retriever_kwargs
                )
            finally:
                # A successful embedding call can still be billable when the
                # subsequent vector/template lookup fails.
                add_usage_component(context, embedding_usage, "embedding")
                add_usage_component(context, reranking_usage, "reranking")

            # Check cancellation after retrieval completes
            if context.is_cancelled():
                logger.debug(f"Context retrieval cancelled after completing for adapter: {context.adapter_name}")
                finalize_usage_components(self.container, context)
                context.set_error("Request cancelled after context retrieval", block=True)
                return context

            # Apply language-aware boosting/filtering only for a language the
            # current message decided; _apply_language_boost enforces
            # retrieval_min_confidence.
            detected_language = getattr(context, 'detected_language', None)
            language_confidence = context.metadata.get('last_detected_language_confidence', 0.0)
            detection_meta = getattr(context, 'language_detection_meta', None) or {}

            if detected_language and detected_language != UNKNOWN_LANGUAGE and detection_meta.get('accepted'):
                docs = self._apply_language_boost(docs, detected_language, language_confidence)

            context.retrieved_docs = docs

            # Check if results were truncated
            truncation_info = self._get_truncation_info(docs)

            if truncation_info:
                for source in truncation_info['sources']:
                    logger.debug(
                        f"Retrieved {source['shown']} results from {source['label'] or 'source'} "
                        f"(truncated from {source['total']} total)"
                    )
            else:
                logger.debug(f"Retrieved {len(docs)} documents")

            # Format context for LLM using capabilities
            context.formatted_context = self._format_context(
                docs,
                capabilities,
                truncation_info
            )
            self._record_formatting(context, retrieval_adapter_name, truncation_info)

        except Exception as e:  # noqa: BLE001 - pluggable retriever boundary; pipeline step must degrade to a set_error instead of crashing
            logger.error(f"Error during context retrieval: {e!s}")
            finalize_usage_components(self.container, context)
            context.set_error(f"Failed to retrieve context: {e!s}")

        return context

    async def _get_retriever(self, context: ProcessingContext, adapter_name: Optional[str] = None) -> Any:
        """
        Get retriever instance for the adapter.

        Args:
            context: Processing context
            adapter_name: Adapter to resolve the retriever for; defaults to
                context.adapter_name (pass the resolved retrieval adapter from
                _resolve_retrieval_adapter when it differs, e.g. skill routing).

        Returns:
            Retriever instance or None
        """
        adapter_name = adapter_name or context.adapter_name
        # Try to get adapter from adapter manager first (dynamic loading)
        if self.container.has('adapter_manager'):
            adapter_manager = self.container.get('adapter_manager')
            retriever = await adapter_manager.get_adapter(adapter_name)
            logger.debug(f"Using dynamic adapter: {adapter_name}")
            return retriever
        else:
            # Fall back to static retriever
            retriever = self.container.get('retriever')
            logger.debug(
                f"Using static retriever with adapter_name: {adapter_name}"
            )
            return retriever

    def _build_retriever_kwargs(
        self,
        context: ProcessingContext,
        capabilities: Optional[AdapterCapabilities]
    ) -> dict[str, Any]:
        """
        Build kwargs for get_relevant_context() based on capabilities.

        Args:
            context: Processing context
            capabilities: Adapter capabilities

        Returns:
            Dictionary of kwargs
        """
        if capabilities:
            return capabilities.build_retriever_kwargs(context)

        return {}

    def _apply_language_boost(
        self,
        docs: list[dict[str, Any]],
        detected_language: str,
        language_confidence: float
    ) -> list[dict[str, Any]]:
        """
        Apply language-aware boosting to retrieved documents.

        Documents matching the detected user language get a confidence boost,
        while non-matching documents may be de-prioritized when language
        confidence is high.

        Args:
            docs: List of retrieved documents
            detected_language: Detected user language code (e.g., 'en', 'es', 'fr')
            language_confidence: Confidence of language detection (0.0 to 1.0)

        Returns:
            Re-sorted list of documents with adjusted confidence scores
        """
        if not docs or not detected_language:
            return docs

        # Get config for language boost settings
        config = self.container.get('config') if self.container.has('config') else {}
        lang_config = config.get('language_detection', {})

        # Language boost settings (configurable)
        match_boost = lang_config.get('retrieval_match_boost', 0.1)
        mismatch_penalty = lang_config.get('retrieval_mismatch_penalty', 0.05)
        min_confidence_for_boost = lang_config.get('retrieval_min_confidence', 0.7)

        # Only apply significant adjustments when language confidence is high
        if language_confidence < min_confidence_for_boost:
            return docs

        boosted_docs = []
        for doc in docs:
            doc_copy = doc.copy()
            metadata = doc_copy.get('metadata', {})
            doc_language = metadata.get('language') or metadata.get('lang')

            # Get current confidence/relevance score
            current_score = doc_copy.get('confidence', doc_copy.get('relevance', 0.5))

            if doc_language:
                # Normalize document language code
                doc_lang_normalized = normalize_language_code(doc_language)
                user_lang_normalized = normalize_language_code(detected_language)

                if doc_lang_normalized == UNKNOWN_LANGUAGE:
                    # Unrecognized document language tag: neither boost nor penalize
                    pass
                elif doc_lang_normalized == user_lang_normalized:
                    # Boost matching language documents
                    new_score = min(1.0, current_score + (match_boost * language_confidence))
                    doc_copy['confidence'] = new_score
                    doc_copy['relevance'] = new_score
                    metadata['language_matched'] = True
                else:
                    # Slight penalty for non-matching (but don't exclude)
                    new_score = max(0.0, current_score - (mismatch_penalty * language_confidence))
                    doc_copy['confidence'] = new_score
                    doc_copy['relevance'] = new_score
                    metadata['language_matched'] = False

            doc_copy['metadata'] = metadata
            boosted_docs.append(doc_copy)

        # Re-sort by adjusted confidence
        boosted_docs.sort(
            key=lambda d: d.get('confidence', d.get('relevance', 0.0)),
            reverse=True
        )

        logger.debug(
            f"Applied language boost for '{detected_language}' "
            f"(confidence: {language_confidence:.2f}) to {len(boosted_docs)} documents"
        )

        return boosted_docs

    def _get_truncation_info(self, docs: list) -> Optional[dict[str, Any]]:
        """Truncation info ('shown'/'total') for retrieved documents, or None."""
        return get_truncation_info(docs)

    def _format_context(
        self,
        documents: list,
        capabilities: Optional[AdapterCapabilities],
        truncation_info: Optional[dict[str, Any]] = None
    ) -> str:
        """Format documents for the LLM (shared with DocumentRerankingStep)."""
        return format_context(documents, capabilities, truncation_info)

    def _record_formatting(
        self,
        context: ProcessingContext,
        formatting_adapter_name: Optional[str],
        truncation_info: Optional[dict[str, Any]],
    ) -> None:
        """Remember how context was formatted so reranking can reformat it the same way."""
        context.formatting_adapter_name = formatting_adapter_name
        context.truncation_info = truncation_info
