"""
Base classes for the pipeline architecture.

This module defines the core interfaces and data structures used throughout
the pipeline-based inference system.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional, TYPE_CHECKING
from collections.abc import AsyncGenerator

if TYPE_CHECKING:
    from .service_container import ServiceContainer
from dataclasses import dataclass, field
import asyncio
import logging

@dataclass
class ProcessingContext:
    """
    Shared context passed through pipeline steps.
    
    This context carries all the data needed for processing a request
    through the pipeline, including input, intermediate results, and output.
    """
    # Input data
    message: str = ""
    adapter_name: str = ""
    system_prompt_id: Optional[str] = None
    inference_provider: Optional[str] = None
    context_messages: list[dict[str, str]] = field(default_factory=list)
    
    # Processing data
    retrieved_docs: list[dict[str, Any]] = field(default_factory=list)
    formatted_context: str = ""
    full_prompt: str = ""
    messages: Optional[list[dict[str, str]]] = None  # For message-based prompt format
    
    # Output data
    response: str = ""
    sources: list[dict[str, Any]] = field(default_factory=list)
    processing_time: float = 0.0
    
    # Control flow
    is_blocked: bool = False
    error: Optional[str] = None
    
    # Metadata
    metadata: dict[str, Any] = field(default_factory=dict)
    config: dict[str, Any] = field(default_factory=dict)
    
    # Security tracking
    user_id: Optional[str] = None
    session_id: Optional[str] = None
    api_key: Optional[str] = None
    timezone: Optional[str] = None
    time_format: Optional[str] = None  # Per-adapter time format override
    
    # File context
    file_ids: list[str] = field(default_factory=list)  # Optional list of file IDs for file context
    
    # Thread context
    thread_id: Optional[str] = None  # Optional thread ID for follow-up questions on stored datasets
    
    # Audio input parameters (for STT)
    audio_input: Optional[str] = None  # Base64-encoded audio data for STT
    audio_format: Optional[str] = None  # Audio format (mp3, wav, etc.)
    language: Optional[str] = None  # Language code for STT (e.g., "en-US")
    
    # Audio output parameters (for TTS)
    return_audio: Optional[bool] = None  # Whether to return audio response (TTS)
    tts_voice: Optional[str] = None  # Voice for TTS (e.g., "alloy", "echo" for OpenAI)
    source_language: Optional[str] = None  # Source language for translation
    target_language: Optional[str] = None  # Target language for translation
    
    # Stream cancellation
    cancel_event: Optional[asyncio.Event] = None  # Event to signal stream cancellation

    # Runtime model override (resolved from adapter's allowed_models at request time)
    runtime_provider: Optional[str] = None
    runtime_model_name: Optional[str] = None
    # Optional temperature/max_tokens/context_window/effort overrides from the matched
    # allowed_models entry (or, for effort, the request), layered on top of the
    # adapter's own overrides
    runtime_param_overrides: Optional[dict[str, Any]] = None
    # Optional provider-specific overrides (size/quality/aspect_ratio/...) from the
    # matched allowed_image_models entry, for image_generation adapters
    runtime_image_param_overrides: Optional[dict[str, Any]] = None
    # Optional provider-specific overrides (aspect_ratio/resolution/duration/...) from the
    # matched allowed_video_models entry, for video_generation adapters
    runtime_video_param_overrides: Optional[dict[str, Any]] = None
    # Optional provider-specific overrides (voice/format/...) from the
    # matched allowed_audio_models entry, for audio_generation adapters
    runtime_audio_param_overrides: Optional[dict[str, Any]] = None
    # Search backend override (provider/result_count/filter_list/...) from the
    # matched allowed_search_providers entry, for web-search adapters
    runtime_search_provider_overrides: Optional[dict[str, Any]] = None

    # Skill invocation (set when client sends skill= in request)
    requested_skill: Optional[str] = None
    original_adapter_name: Optional[str] = None

    # How ContextRetrievalStep formatted formatted_context (the adapter whose
    # capabilities it used, and the source truncation info), so later steps
    # such as reranking reformat the same way.
    formatting_adapter_name: Optional[str] = None
    truncation_info: Optional[dict[str, Any]] = None

    # Length of the cacheable (turn-invariant) prefix of the system message,
    # set by PromptInstructionBuilder.build_system_message(). Providers that
    # support prompt caching (SUPPORTS_PROMPT_CACHING) use this to place a
    # cache breakpoint right after the static system prompt/chart-instruction
    # block and before the per-turn tail (language/time/RAG context).
    cacheable_prefix_len: Optional[int] = None

    # Web search: enables the provider's native web search on the inference call
    web_search: bool = False

    # Opportunistic MCP tools: enables an inline bounded tool-calling loop on
    # the inference call for adapters that are NOT type == "mcp_agent".
    mcp_tools: bool = False
    mcp_servers_allowlist: Optional[list[str]] = None  # None = all enabled servers

    # Image generation output
    image: Optional[str] = None               # base64-encoded generated image
    image_format: Optional[str] = None        # "png", "jpeg", or "webp"
    image_revised_prompt: Optional[str] = None  # provider-rewritten prompt (e.g. DALL-E 3)
    image_url: Optional[str] = None           # persistent server-side URL after storage

    # Video generation output
    video: Optional[str] = None               # base64-encoded generated video
    video_format: Optional[str] = None        # "mp4"
    video_revised_prompt: Optional[str] = None  # provider-rewritten prompt
    video_url: Optional[str] = None           # reserved for future persistence

    # Document generation output
    document: Optional[str] = None            # base64-encoded generated document
    document_format: Optional[str] = None     # "pdf", "docx", "xlsx", "pptx"
    document_revised_prompt: Optional[str] = None  # title / final prompt used
    document_url: Optional[str] = None        # persistent server-side URL after storage

    # Audio generation output (TTS-as-skill; distinct from return_audio/tts_voice inline chat TTS)
    generated_audio: Optional[str] = None            # base64-encoded generated speech audio
    generated_audio_format: Optional[str] = None     # "mp3", "wav", etc.
    generated_audio_revised_prompt: Optional[str] = None  # text that was spoken
    generated_audio_url: Optional[str] = None        # persistent server-side URL after storage

    # Decision model output: {model, answers, usage} from a decision_model adapter
    decision: Optional[dict[str, Any]] = None

    # Auto model selection ("auto" routing, see docs/adapters/auto-model-selection.md).
    # True only when the client requested model="auto" AND the adapter whose
    # allowed_models was resolved (model_routing_adapter_name) has
    # capabilities.auto_model_selection.enabled.
    auto_select_requested: bool = False
    # Effort level as sent by the client, for ModelSelectionStep to check against
    # the model it picks. The accepted level is in runtime_param_overrides.
    requested_effort: Optional[str] = None
    # The adapter whose allowed_models/auto_model_selection config govern routing
    # for this request — may differ from adapter_name for a skill with no LLM of
    # its own (see request_context_builder.build_context()). None when auto
    # selection isn't applicable for this request's branch (e.g. a skill with its
    # own LLM, excluded in v1).
    model_routing_adapter_name: Optional[str] = None
    # The allowed_models 'name' ModelSelectionStep actually picked, or None if
    # routing didn't run or fell through to the adapter's normal default model.
    auto_selected_model: Optional[str] = None

    def has_error(self) -> bool:
        """Check if the context has an error."""
        return self.is_blocked or self.error is not None
    
    def set_error(self, error: str, block: bool = True) -> None:
        """
        Set an error on the context.

        Args:
            error: The error message
            block: Whether to block further processing
        """
        self.error = error
        if block:
            self.is_blocked = True

    def is_cancelled(self) -> bool:
        """Check if stream cancellation was requested."""
        return self.cancel_event is not None and self.cancel_event.is_set()


class PipelineStep(ABC):
    """
    Base interface for pipeline steps.
    
    Each step in the pipeline implements this interface to process
    the context and optionally modify it.
    """
    
    def __init__(self, container: 'ServiceContainer'):
        """
        Initialize the pipeline step.
        
        Args:
            container: The service container for dependency injection
        """
        self.container = container
        self.logger = logging.getLogger(self.__class__.__name__)
    
    @abstractmethod
    async def process(self, context: ProcessingContext) -> ProcessingContext:
        """
        Process the context and return modified context.
        
        Args:
            context: The processing context
            
        Returns:
            The modified context
        """
        pass
    
    @abstractmethod
    def should_execute(self, context: ProcessingContext) -> bool:
        """
        Determine if this step should execute based on context.
        
        Args:
            context: The processing context
            
        Returns:
            True if the step should execute, False otherwise
        """
        pass
    
    def get_name(self) -> str:
        """Get the name of this step."""
        return self.__class__.__name__
    
    async def pre_process(self, context: ProcessingContext) -> None:
        """
        Hook called before processing.
        
        Override this method to add pre-processing logic.
        
        Args:
            context: The processing context
        """
        pass
    
    async def post_process(self, context: ProcessingContext) -> None:
        """
        Hook called after processing.
        
        Override this method to add post-processing logic.
        
        Args:
            context: The processing context
        """
        pass
    
    def supports_streaming(self) -> bool:
        """
        Check if this step supports streaming responses.
        
        Returns:
            True if the step can handle streaming, False otherwise
        """
        return False
    
    async def process_stream(self, context: ProcessingContext) -> AsyncGenerator[str, None]:
        """
        Process the context for streaming response.
        
        This method should be implemented by steps that support streaming.
        By default, it raises NotImplementedError.
        
        Args:
            context: The processing context
            
        Yields:
            Response chunks as they are generated
        """
        raise NotImplementedError(f"{self.get_name()} does not support streaming") 