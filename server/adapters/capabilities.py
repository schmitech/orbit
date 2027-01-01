"""
Adapter Capabilities System

This module defines a capability-based system for adapters, eliminating
hardcoded adapter type checks in pipeline steps.

Instead of checking if an adapter is "multimodal" or "file-document-qa",
pipeline steps query adapter capabilities to determine behavior.
"""

import importlib
from dataclasses import dataclass, field
from typing import Any, Optional
from collections.abc import Callable
from enum import Enum

from utils.config_utils import is_true_value

# Adapter types that never call the main inference LLM — each has its own
# dedicated pipeline step (or, for 'fetch' and the realtime voice types, bypasses it entirely).
# Canonical home for this set; inference.pipeline.steps._utils re-exports it.
NO_LLM_ADAPTER_TYPES = frozenset({
    'image_generation',
    'video_generation',
    'document_generation',
    'audio_generation',
    'mcp_agent',
    'fetch',
    'openai_realtime',
    'openai_realtime_translation',
    'gemini_live',
    'qwen_live',
    'decision_model',
})

# Adapter types that have no use for an inference_provider/rewrite_provider at all —
# unlike image/video/document generation (which still resolve an LLM via rewrite_provider),
# these never call any text-inference provider, so preload/validation should skip them
# entirely rather than falling back to the global default provider.
NO_INFERENCE_PROVIDER_ADAPTER_TYPES = frozenset({
    'fetch',
    'openai_realtime',
    'openai_realtime_translation',
    'gemini_live',
    'qwen_live',
    'decision_model',
})

REWRITABLE_GENERATION_ADAPTER_TYPES = frozenset({
    'image_generation',
    'video_generation',
    'audio_generation',
})

# Full-duplex speech-to-speech adapter types: the only ones /ws/voice serves.
REALTIME_STS_ADAPTER_TYPES = ('openai_realtime', 'openai_realtime_translation', 'gemini_live', 'qwen_live')


def adapter_requires_api_key(adapter_config: Optional[dict[str, Any]]) -> bool:
    """
    capabilities.requires_api_key: never serve this adapter through the keyless
    api_keys.allow_default lane. It has no effect when api_keys.enabled is false
    (there are no keys to present then). Unrelated to requires_api_key_validation,
    which only controls whether the key is passed to the retriever.
    """
    capabilities = (adapter_config or {}).get('capabilities') or {}
    return is_true_value(capabilities.get('requires_api_key', False))


class ApiKeyRequiredError(ValueError):
    """A keyless caller reached an adapter with capabilities.requires_api_key (HTTP 401)."""

    def __init__(self, message: str = "API key required for this adapter"):
        super().__init__(message)


class AuthenticatedUserRequiredError(ValueError):
    """
    A skill routed a request with no authenticated user to an adapter whose
    effective requires_authenticated_user is true (HTTP 401).
    """

    def __init__(self, message: str = "Authentication required: the adapter serving this skill "
                                      "requires an authenticated user"):
        super().__init__(message)


def refuses_keyless(config: Optional[dict[str, Any]], api_key: Optional[str],
                    adapter_config: Optional[dict[str, Any]]) -> bool:
    """
    Whether a request must be refused under capabilities.requires_api_key: it has no
    API key, keys are enabled (so it came through api_keys.allow_default), and the
    adapter serving it sets the flag. Checked on the adapter the key resolves to and
    again on the adapter a skill routes to, since that one actually serves the request.
    """
    if api_key:
        return False
    keys_enabled = is_true_value(((config or {}).get('api_keys') or {}).get('enabled', True))
    return keys_enabled and adapter_requires_api_key(adapter_config)


def uses_deprecated_voice_key_alias(adapter_config: Optional[dict[str, Any]]) -> bool:
    """
    Whether a /ws/voice adapter still relies on requires_api_key_validation: true
    to refuse keyless callers. The voice route honors that for one release, with
    its old meaning (keyless refused whether or not keys are enabled), and warns at
    startup; requires_api_key replaces it.
    """
    config = adapter_config or {}
    capabilities = config.get('capabilities') or {}
    return (
        config.get('type') in REALTIME_STS_ADAPTER_TYPES
        and is_true_value(capabilities.get('requires_api_key_validation', False))
    )


class RetrievalBehavior(Enum):
    """Defines how an adapter retrieves context"""
    NONE = "none"  # No retrieval (pure passthrough)
    ALWAYS = "always"  # Always retrieves context
    CONDITIONAL = "conditional"  # Retrieves based on conditions (e.g., file_ids present)


class FormattingStyle(Enum):
    """Defines how retrieved documents should be formatted"""
    STANDARD = "standard"  # Standard format with citations and confidence
    CLEAN = "clean"  # Clean format without citations (for file/multimodal)
    CUSTOM = "custom"  # Adapter provides custom formatting


@dataclass
class AdapterCapabilities:
    """
    Defines the capabilities and behavioral characteristics of an adapter.

    This allows pipeline steps to query adapter behavior without hardcoded
    type checks or string matching.
    """

    # Core behavior
    retrieval_behavior: RetrievalBehavior = RetrievalBehavior.ALWAYS
    formatting_style: FormattingStyle = FormattingStyle.STANDARD

    # Context retrieval features
    supports_file_ids: bool = False  # Can filter by file_ids
    supports_session_tracking: bool = False  # Needs session_id
    requires_api_key_validation: bool = False  # Needs api_key for ownership validation
    requires_api_key: bool = False  # Refuse keyless callers in the api_keys.allow_default lane
    # Tri-state override of auth.require_authenticated_user for this adapter only.
    # True/False wins over the global flag; None (unset) defers to it.
    requires_authenticated_user: Optional[bool] = None
    requires_encryption: bool = False  # Files must be encrypted at rest (files.encryption.enabled must be true)
    supports_threading: bool = False  # Supports conversation threading on retrieved datasets
    supports_language_filtering: bool = False  # Can filter/boost by detected language
    supports_autocomplete: bool = False  # Provides autocomplete suggestions from nl_examples
    supports_charts: bool = False  # Emits chart-formatting instructions (see prompt_builder.build_chart_instruction)
    supports_followup_rewrite: bool = False  # Rewrites follow-up queries against the prior intent turn (see intent_query_rewrite.py)

    # Routing/behavior flags (docs/roadmap/pipeline-steps-cleanup.md Phase 2) —
    # replace ad hoc adapter-type string checks scattered across pipeline
    # steps and adapter preload/validation. Defaults are computed in
    # from_config() from the adapter's 'type', matching the hand-maintained
    # frozensets in inference.pipeline.steps._utils exactly, so existing
    # adapters behave identically unless a config explicitly overrides one.
    calls_main_llm: bool = True  # Whether LLMInferenceStep should run for this adapter type
    needs_text_inference_provider: bool = True  # Whether preload/validation should resolve a text-inference provider at all
    uses_native_chat_format: bool = False  # Whether the adapter sends a structured messages array (vs. a flat prompt string)
    prompt_rewrite_enabled: bool = True  # Whether an image/video/audio/document generation adapter rewrites its prompt via an LLM first — distinct from supports_followup_rewrite (a different feature: rewriting a follow-up *retrieval query*, not a *generation prompt*)

    # Additional parameters to pass to get_relevant_context()
    required_parameters: list[str] = field(default_factory=list)
    optional_parameters: list[str] = field(default_factory=list)

    # Execution conditions
    skip_when_no_files: bool = False  # Skip retrieval when file_ids is empty

    # Context formatting options
    context_format: Optional[str] = None  # "markdown_table", "toon", "csv", or None (pipe-separated default)
    context_max_tokens: Optional[int] = None  # Token budget for context trimming
    numeric_precision: dict[str, Any] = field(default_factory=dict)  # e.g. {"decimal_places": 2}

    # Skills available to this adapter (skill names that can be invoked via skill= in requests)
    available_skills: list[str] = field(default_factory=list)

    # Skills ORBIT may AUTO-route to via intent detection, independent of
    # available_skills. Lets you allow auto-routing while forbidding explicit
    # user invocation (set available_skills: [] and list them here instead).
    # When empty/absent, the router falls back to available_skills.
    # See docs/adapters/auto-skill-intent-detection.md
    auto_routable_skills: list[str] = field(default_factory=list)

    # Web search: when True, the adapter's inference call enables the provider's
    # native web search (Gemini google_search grounding, OpenAI web search)
    web_search: bool = False

    # Opportunistic MCP tool calling: when True, the adapter's inference call
    # runs a bounded native tool-calling loop against configured MCP servers
    # on every turn, without requiring the client to request the "mcp-agent"
    # skill. Each server must also set allow_opportunistic: true (per
    # server, or via the mcp_clients-level default).
    mcp_tools: bool = False
    # Allowlist of MCP server names exposed to this adapter's tool-calling
    # loop. Shared by both mcp_tools (opportunistic) and the "mcp-agent"
    # skill adapter. None/absent = all enabled servers.
    mcp_servers: Optional[list[str]] = None

    # Allowlist of tool-skill names (SKILL.md documents, see
    # services/tool_skill_service.py) this adapter may surface/load. None/absent
    # = every skill matching a tool this adapter can already reach (same
    # default convention as mcp_servers). SECURITY-SENSITIVE default: a newly
    # authored skill becomes visible to every adapter that can reach its bound
    # tools the moment it's saved, with no adapter-side opt-in required — the
    # right default for a trusted single-tenant deployment, a wider blast
    # radius in a multi-tenant one where the skill author and adapter owner
    # may not share a trust boundary (docs/roadmap/mcp-tool-skills.md §2.7).
    tool_skills: Optional[list[str]] = None

    # Skill exposure: when True, this adapter is published as an invokable skill
    expose_as_skill: bool = False
    skill_name: Optional[str] = None  # Public skill name (defaults to adapter name when unset)
    skill_description: str = ""

    # Automatic skill intent detection: when True, ORBIT infers which skill
    # (from available_skills) a plain natural-language turn wants and routes to
    # it, without the client sending skill=. Gated globally by
    # skill_routing.auto_detect. Set on a *consumer* adapter (e.g. simple-chat-with-files).
    # See docs/adapters/auto-skill-intent-detection.md
    auto_skill_routing: bool = False
    # Optional phrase overrides used by the skill-intent embedding pre-filter.
    # Only meaningful on a *skill* adapter (expose_as_skill: true); augments the
    # skill_description when matching a query against this skill.
    routing_examples: list[str] = field(default_factory=list)

    # Custom behavior hooks (for advanced use cases)
    custom_should_execute: Optional[Callable[[Any], bool]] = None
    custom_format_context: Optional[Callable[[list, Optional[dict]], str]] = None

    # Auto model selection ("auto" routing): a decision model picks which
    # allowed_models entry (by routing_tier) handles the turn. See
    # docs/adapters/auto-model-selection.md. Shape:
    # {enabled, decision_provider?, decision_model?, instructions, criteria,
    #  min_confidence?, state_key?, context_messages?}
    auto_model_selection: Optional[dict[str, Any]] = None

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> 'AdapterCapabilities':
        """
        Create capabilities from adapter configuration.

        If the 'capabilities' section is missing or incomplete, defaults
        will be used for unspecified values.

        Args:
            config: Adapter configuration dictionary (from adapters.yaml)
                Should contain a 'capabilities' key with capability settings.
                If missing, all capabilities will use defaults.

        Returns:
            AdapterCapabilities instance with values from config or defaults
        """
        capabilities_config = config.get('capabilities', {})
        adapter_type = config.get('type')
        # Effective rewrite setting: an explicit capabilities.prompt_rewrite_enabled
        # override wins over the top-level rewrite_prompt key — same precedence
        # used for the prompt_rewrite_enabled field itself below, so the two never
        # disagree with each other.
        prompt_rewrite_enabled = capabilities_config.get(
            'prompt_rewrite_enabled', bool(config.get('rewrite_prompt', True))
        )
        # An adapter of a rewritable generation type with prompt rewriting disabled has no
        # dependency on a text-inference provider at all — same rule as the pre-existing
        # adapter_bypasses_rewrite_provider() helper this default replaces.
        bypasses_rewrite_provider = (
            adapter_type in REWRITABLE_GENERATION_ADAPTER_TYPES and not prompt_rewrite_enabled
        )

        return cls(
            retrieval_behavior=RetrievalBehavior(
                capabilities_config.get('retrieval_behavior', 'always')
            ),
            formatting_style=FormattingStyle(
                capabilities_config.get('formatting_style', 'standard')
            ),
            supports_file_ids=capabilities_config.get('supports_file_ids', False),
            supports_session_tracking=capabilities_config.get('supports_session_tracking', False),
            requires_api_key_validation=capabilities_config.get('requires_api_key_validation', False),
            requires_api_key=adapter_requires_api_key(config),
            requires_authenticated_user=capabilities_config.get('requires_authenticated_user'),
            requires_encryption=capabilities_config.get('requires_encryption', False),
            supports_threading=capabilities_config.get('supports_threading', False),
            supports_language_filtering=capabilities_config.get('supports_language_filtering', False),
            supports_autocomplete=capabilities_config.get('supports_autocomplete', False),
            supports_charts=capabilities_config.get('supports_charts', False),
            supports_followup_rewrite=capabilities_config.get('supports_followup_rewrite', False),
            required_parameters=capabilities_config.get('required_parameters', []),
            optional_parameters=capabilities_config.get('optional_parameters', []),
            skip_when_no_files=capabilities_config.get('skip_when_no_files', False),
            context_format=capabilities_config.get('context_format'),
            context_max_tokens=capabilities_config.get('context_max_tokens'),
            numeric_precision=capabilities_config.get('numeric_precision', {}),
            available_skills=capabilities_config.get('available_skills', []),
            auto_routable_skills=capabilities_config.get('auto_routable_skills', []),
            web_search=capabilities_config.get('web_search', False),
            mcp_tools=capabilities_config.get('mcp_tools', False),
            mcp_servers=capabilities_config.get('mcp_servers'),
            tool_skills=capabilities_config.get('tool_skills'),
            # Skill exposure lives under capabilities.
            expose_as_skill=capabilities_config.get('expose_as_skill', False),
            skill_name=capabilities_config.get('skill_name'),
            skill_description=capabilities_config.get('skill_description', ''),
            auto_skill_routing=capabilities_config.get('auto_skill_routing', False),
            routing_examples=capabilities_config.get('routing_examples', []),
            auto_model_selection=capabilities_config.get('auto_model_selection'),
            calls_main_llm=capabilities_config.get(
                'calls_main_llm', adapter_type not in NO_LLM_ADAPTER_TYPES
            ),
            needs_text_inference_provider=capabilities_config.get(
                'needs_text_inference_provider',
                adapter_type not in NO_INFERENCE_PROVIDER_ADAPTER_TYPES and not bypasses_rewrite_provider,
            ),
            uses_native_chat_format=capabilities_config.get(
                'uses_native_chat_format', adapter_type == 'passthrough'
            ),
            prompt_rewrite_enabled=prompt_rewrite_enabled,
        )

    @classmethod
    def for_passthrough(cls, supports_file_retrieval: bool = False) -> 'AdapterCapabilities':
        """
        Create capabilities for passthrough adapters.

        Args:
            supports_file_retrieval: Whether this passthrough supports file retrieval

        Returns:
            AdapterCapabilities instance
        """
        if supports_file_retrieval:
            # Multimodal-style: retrieves files conditionally
            return cls(
                retrieval_behavior=RetrievalBehavior.CONDITIONAL,
                formatting_style=FormattingStyle.CLEAN,
                supports_file_ids=True,
                supports_session_tracking=True,
                requires_api_key_validation=True,
                skip_when_no_files=True,
            )
        else:
            # Pure passthrough: no retrieval
            return cls(
                retrieval_behavior=RetrievalBehavior.NONE,
                formatting_style=FormattingStyle.STANDARD,
            )

    @classmethod
    def for_file_adapter(cls) -> 'AdapterCapabilities':
        """Create capabilities for file-based adapters."""
        return cls(
            retrieval_behavior=RetrievalBehavior.ALWAYS,
            formatting_style=FormattingStyle.CLEAN,
            supports_file_ids=True,
            requires_api_key_validation=True,
            optional_parameters=['file_ids', 'api_key'],
        )

    @classmethod
    def for_standard_retriever(
        cls,
        supports_threading: bool = False,
        supports_autocomplete: bool = False,
    ) -> 'AdapterCapabilities':
        """
        Create capabilities for standard retriever adapters (QA, Intent, etc.).

        Args:
            supports_threading: Whether this retriever supports conversation threading.
            supports_autocomplete: Whether this retriever provides autocomplete suggestions.
        """
        return cls(
            retrieval_behavior=RetrievalBehavior.ALWAYS,
            formatting_style=FormattingStyle.STANDARD,
            supports_file_ids=False,
            supports_threading=supports_threading,
            supports_autocomplete=supports_autocomplete,
            optional_parameters=['api_key'],
        )

    def should_retrieve(self, context: Any) -> bool:
        """
        Determine if retrieval should occur based on capabilities and context.

        Args:
            context: ProcessingContext instance

        Returns:
            True if retrieval should execute
        """
        # Check retrieval behavior
        if self.retrieval_behavior == RetrievalBehavior.NONE:
            return False

        if self.retrieval_behavior == RetrievalBehavior.ALWAYS:
            return True

        # CONDITIONAL: retrieve unless files are required but absent
        if self.skip_when_no_files and not getattr(context, 'file_ids', None):
            return False
        return True

    def build_retriever_kwargs(self, context: Any) -> dict[str, Any]:
        """
        Build keyword arguments for get_relevant_context() based on capabilities.

        Args:
            context: ProcessingContext instance

        Returns:
            Dictionary of kwargs to pass to retriever
        """
        kwargs = {}

        # Add file_ids if supported and present
        file_ids = getattr(context, 'file_ids', None)
        if self.supports_file_ids and file_ids:
            kwargs['file_ids'] = file_ids

        # Add api_key if needed for validation
        api_key = getattr(context, 'api_key', None)
        if self.requires_api_key_validation and api_key:
            kwargs['api_key'] = api_key

        # Add session_id if supported
        session_id = getattr(context, 'session_id', None)
        if self.supports_session_tracking and session_id:
            kwargs['session_id'] = session_id

        # Add detected_language if language filtering is supported
        if self.supports_language_filtering:
            detected_lang = getattr(context, 'detected_language', None)
            # 'unknown' means detection abstained; it is not a language to filter on
            if detected_lang and detected_lang != 'unknown':
                kwargs['detected_language'] = detected_lang

        # Add any required/optional parameters from context
        for param in self.required_parameters + self.optional_parameters:
            value = getattr(context, param, None)
            if value is not None:
                kwargs[param] = value

        return kwargs


class AdapterCapabilityRegistry:
    """
    Registry for adapter capabilities.

    This registry maps adapter names to their capabilities, allowing
    pipeline steps to query capabilities dynamically.
    """

    def __init__(self):
        self._capabilities: dict[str, AdapterCapabilities] = {}

    def register(self, adapter_name: str, capabilities: AdapterCapabilities) -> None:
        """Register capabilities for an adapter."""
        self._capabilities[adapter_name] = capabilities

    def get(self, adapter_name: str) -> Optional[AdapterCapabilities]:
        """Get capabilities for an adapter."""
        return self._capabilities.get(adapter_name)

    def register_from_config(self, adapter_name: str, config: dict[str, Any]) -> None:
        """Register capabilities from adapter configuration."""
        capabilities = AdapterCapabilities.from_config(config)
        self.register(adapter_name, capabilities)

    def has_adapter(self, adapter_name: str) -> bool:
        """Check if adapter is registered."""
        return adapter_name in self._capabilities

    def unregister(self, adapter_name: str) -> None:
        """Unregister capabilities for an adapter."""
        self._capabilities.pop(adapter_name, None)

    def clear(self) -> None:
        """
        Clear all registered capabilities.

        This is useful for testing or when reloading all adapter configurations.
        """
        self._capabilities.clear()

    def get_all_adapter_names(self) -> list[str]:
        """Get list of all registered adapter names."""
        return list(self._capabilities.keys())


# Global registry instance
_global_registry = AdapterCapabilityRegistry()


def get_capability_registry() -> AdapterCapabilityRegistry:
    """Get the global capability registry."""
    return _global_registry


# Packages an adapter's `implementation` class may come from. Adapter configs
# are editable by non-admin roles (adapters.manage), so the import path must
# not reach arbitrary modules — e.g. `subprocess.Popen` would turn an adapter
# edit into code execution (GHSA-w4cx-pc8q-3cf3).
ALLOWED_IMPLEMENTATION_PREFIXES = ("retrievers.implementations.", "implementations.")


def is_allowed_implementation_path(implementation_path: Any) -> bool:
    """Whether an `implementation` string names a module inside an allowed package."""
    return (
        isinstance(implementation_path, str)
        and implementation_path.startswith(ALLOWED_IMPLEMENTATION_PREFIXES)
        and '.' in implementation_path
    )


def load_implementation_class(implementation_path: Any) -> type:
    """Import an adapter's `implementation` class, restricted to allowed packages.

    Raises ValueError when the path is outside the allowlist or doesn't name
    a class defined inside it (a re-exported stdlib callable such as an
    `os` import in an allowed module is rejected too).
    """
    if not is_allowed_implementation_path(implementation_path):
        raise ValueError(
            f"Adapter implementation '{implementation_path}' is not allowed; it must be a class under "
            f"{' or '.join(ALLOWED_IMPLEMENTATION_PREFIXES)}"
        )
    module_path, class_name = implementation_path.rsplit('.', 1)
    module = importlib.import_module(module_path)
    cls = getattr(module, class_name)
    if not isinstance(cls, type) or not cls.__module__.startswith(ALLOWED_IMPLEMENTATION_PREFIXES):
        raise ValueError(f"Adapter implementation '{implementation_path}' is not an allowed adapter class")
    return cls


def _resolve_implementation_class(adapter_config: Optional[dict[str, Any]]):
    """Import and return an adapter's `implementation` class from config,
    without instantiating it. None if unresolvable."""
    implementation_path = (adapter_config or {}).get('implementation')
    if not implementation_path or '.' not in implementation_path:
        return None
    try:
        return load_implementation_class(implementation_path)
    except (ImportError, AttributeError, ValueError):
        return None


def supports_template_reload(adapter_instance: Any = None, adapter_config: Optional[dict[str, Any]] = None) -> bool:
    """Whether an adapter's implementation exposes reload_templates().

    Checks the live instance when given; otherwise resolves the
    implementation class from config without instantiating it, so an
    uncached adapter still reports accurately instead of always False.
    These checks are deliberately not cached on `AdapterCapabilities` —
    unlike config-declared capabilities, admin callers need an answer for
    adapters the capability registry hasn't registered yet (it's only
    populated lazily, the first time an adapter handles a chat request).
    """
    if adapter_instance is not None:
        return hasattr(adapter_instance, 'reload_templates')
    adapter_class = _resolve_implementation_class(adapter_config)
    return adapter_class is not None and hasattr(adapter_class, 'reload_templates')


def supports_test_query(adapter_instance: Any = None, adapter_config: Optional[dict[str, Any]] = None) -> bool:
    """Whether an adapter is an intent/composite retriever eligible for /test-query.

    Same cached-instance-or-resolve-from-config pattern as
    `supports_template_reload` — see its docstring for why this isn't cached
    on `AdapterCapabilities` instead.
    """
    from retrievers.base.intent_sql_base import IntentSQLRetriever
    from retrievers.base.intent_http_base import IntentHTTPRetriever
    from retrievers.base.intent_composite_base import CompositeIntentRetriever

    intent_bases = (IntentSQLRetriever, IntentHTTPRetriever, CompositeIntentRetriever)

    if adapter_instance is not None:
        return isinstance(adapter_instance, intent_bases)
    adapter_class = _resolve_implementation_class(adapter_config)
    try:
        return adapter_class is not None and issubclass(adapter_class, intent_bases)
    except TypeError:
        return False
