"""
Request Context Builder

Builds ProcessingContext objects from request parameters,
eliminating duplication between streaming and non-streaming paths.
"""

import asyncio
import logging
from typing import Any, Optional

from bson import ObjectId

from adapters.capabilities import ApiKeyRequiredError, AuthenticatedUserRequiredError, refuses_keyless
from inference.pipeline import ProcessingContext
from routes.auth_helpers import is_authenticated_user_required
from utils.effort import resolve_requested_effort

logger = logging.getLogger(__name__)


class RequestContextBuilder:
    """Builds ProcessingContext objects from request parameters."""

    def __init__(
        self,
        config: dict[str, Any],
        adapter_manager=None
    ):
        """
        Initialize the request context builder.

        Args:
            config: Application configuration
            adapter_manager: Optional adapter manager for getting adapter settings
        """
        self.config = config
        self.adapter_manager = adapter_manager

    def get_adapter_config(self, adapter_name: str) -> dict[str, Any]:
        """
        Get configuration for a specific adapter.

        Args:
            adapter_name: The adapter name

        Returns:
            Adapter configuration dictionary
        """
        if adapter_name and self.adapter_manager:
            adapter_config = self.adapter_manager.get_adapter_config(adapter_name)
            if adapter_config:
                return adapter_config
        return {}

    def get_inference_provider(self, adapter_name: str) -> Optional[str]:
        """
        Get the inference provider override for an adapter.

        Args:
            adapter_name: The adapter name

        Returns:
            Inference provider name or None
        """
        adapter_config = self.get_adapter_config(adapter_name)
        provider = adapter_config.get('inference_provider')

        if provider:
            logger.debug(
                f"Using adapter-specific inference provider: {provider} for adapter: {adapter_name}"
            )

        return provider

    def get_timezone(self, adapter_name: str) -> Optional[str]:
        """
        Get the timezone setting for an adapter.

        Args:
            adapter_name: The adapter name

        Returns:
            Timezone string or None
        """
        adapter_config = self.get_adapter_config(adapter_name)
        custom_config = adapter_config.get('config') or {}
        return custom_config.get('timezone')

    def resolve_runtime_model_override(
        self,
        adapter_name: str,
        requested_model: Optional[str],
    ) -> tuple[Optional[str], Optional[str], Optional[dict[str, Any]]]:
        """
        Resolve a client-requested model name against the adapter's allowed_models list.

        Callable ahead of build_context() (e.g. so the conversation-history token
        budget can reflect the runtime model choice before context messages are
        fetched), and reused by build_context() itself so both call sites agree.

        Args:
            adapter_name: The adapter name
            requested_model: Optional model name from the request body

        Returns:
            Tuple of (runtime_provider, runtime_model_name, runtime_param_overrides).
            All None when requested_model is falsy or the adapter has no allowed_models.

        Raises:
            ValueError: If requested_model doesn't match any allowed_models entry
                (except the adapter-name echo from OpenAI-compatible clients, which
                is silently treated as "no override").
        """
        if not requested_model:
            return None, None, None

        adapter_config = self.get_adapter_config(adapter_name)
        allowed = adapter_config.get('allowed_models') or []
        if not allowed:
            # No allowed_models list — silently ignore the override
            return None, None, None

        if requested_model == "auto":
            # Always a no-op override here, regardless of whether auto_model_selection
            # is actually enabled for this adapter (or this branch excludes it, e.g. a
            # skill with its own LLM — see build_context()). Whether ModelSelectionStep
            # runs is controlled separately by auto_select_requested; this function must
            # never reject "auto" as an unrecognized name, or a disabled/ineligible
            # adapter would raise instead of silently falling back to its default model.
            return None, None, None

        match = next((m for m in allowed if m.get('name') == requested_model), None)
        if match is None:
            # OpenAI-compatible clients (e.g. LiteLLM) echo the adapter name back as
            # the model field. Treat that specific case as "no override" so they work
            # out of the box. Any other unrecognized value is a real validation error.
            if requested_model == adapter_name:
                logger.debug(
                    f"Ignoring model echo '{requested_model}' from OpenAI-compatible client "
                    f"for adapter '{adapter_name}' — using adapter default"
                )
                return None, None, None
            allowed_names = [m['name'] for m in allowed if m.get('name')]
            raise ValueError(
                f"Model '{requested_model}' is not allowed for adapter '{adapter_name}'. "
                f"Allowed models: {allowed_names}"
            )

        runtime_provider = match.get('provider')
        runtime_model_name = match.get('model')
        if not runtime_provider or not runtime_model_name:
            raise ValueError(
                f"Adapter '{adapter_name}' has an invalid allowed_models entry for "
                f"'{requested_model}'. Each entry must include 'name', 'provider', and 'model'."
            )

        runtime_param_overrides = {
            key: match[key]
            for key in ('temperature', 'max_tokens', 'context_window', 'effort')
            if key in match and match[key] is not None
        } or None

        logger.debug(
            f"Runtime model override: '{requested_model}' → "
            f"{runtime_provider}/{runtime_model_name} for adapter '{adapter_name}'"
            + (f" (params: {runtime_param_overrides})" if runtime_param_overrides else "")
        )
        return runtime_provider, runtime_model_name, runtime_param_overrides

    def resolve_image_model_override(
        self,
        adapter_name: str,
        requested_model: Optional[str],
    ) -> tuple[Optional[str], Optional[str], Optional[dict[str, Any]]]:
        """
        Resolve a client-requested model name against the adapter's allowed_image_models list.

        Mirrors resolve_runtime_model_override(), but for image-generation adapters.
        Image params (size/quality/aspect_ratio/output_format/...) vary by provider, so
        every key on the matched entry other than 'name'/'provider'/'model' is passed
        through as a generic param override, rather than a fixed LLM-shaped key set.

        Args:
            adapter_name: The adapter name
            requested_model: Optional model name from the request body

        Returns:
            Tuple of (runtime_provider, runtime_model_name, runtime_param_overrides).
            All None when requested_model is falsy or the adapter has no allowed_image_models.

        Raises:
            ValueError: If requested_model doesn't match any allowed_image_models entry.
        """
        if not requested_model:
            return None, None, None

        adapter_config = self.get_adapter_config(adapter_name)
        allowed = adapter_config.get('allowed_image_models') or []
        if not allowed:
            return None, None, None

        match = next((m for m in allowed if m.get('name') == requested_model), None)
        if match is None:
            allowed_names = [m['name'] for m in allowed if m.get('name')]
            raise ValueError(
                f"Image model '{requested_model}' is not allowed for adapter '{adapter_name}'. "
                f"Allowed image models: {allowed_names}"
            )

        runtime_provider = match.get('provider')
        runtime_model_name = match.get('model')
        if not runtime_provider or not runtime_model_name:
            raise ValueError(
                f"Adapter '{adapter_name}' has an invalid allowed_image_models entry for "
                f"'{requested_model}'. Each entry must include 'name', 'provider', and 'model'."
            )

        runtime_param_overrides = {
            key: value
            for key, value in match.items()
            if key not in ('name', 'provider', 'model') and value is not None
        } or None

        logger.debug(
            f"Runtime image model override: '{requested_model}' → "
            f"{runtime_provider}/{runtime_model_name} for adapter '{adapter_name}'"
            + (f" (params: {runtime_param_overrides})" if runtime_param_overrides else "")
        )
        return runtime_provider, runtime_model_name, runtime_param_overrides

    def resolve_video_model_override(
        self,
        adapter_name: str,
        requested_model: Optional[str],
    ) -> tuple[Optional[str], Optional[str], Optional[dict[str, Any]]]:
        """
        Resolve a client-requested model name against the adapter's allowed_video_models list.

        Mirrors resolve_image_model_override(), but for video-generation adapters.
        Video params (aspect_ratio/resolution/duration/...) vary by provider, so
        every key on the matched entry other than 'name'/'provider'/'model' is passed
        through as a generic param override.

        Args:
            adapter_name: The adapter name
            requested_model: Optional model name from the request body

        Returns:
            Tuple of (runtime_provider, runtime_model_name, runtime_param_overrides).
            All None when requested_model is falsy or the adapter has no allowed_video_models.

        Raises:
            ValueError: If requested_model doesn't match any allowed_video_models entry.
        """
        if not requested_model:
            return None, None, None

        adapter_config = self.get_adapter_config(adapter_name)
        allowed = adapter_config.get('allowed_video_models') or []
        if not allowed:
            return None, None, None

        match = next((m for m in allowed if m.get('name') == requested_model), None)
        if match is None:
            allowed_names = [m['name'] for m in allowed if m.get('name')]
            raise ValueError(
                f"Video model '{requested_model}' is not allowed for adapter '{adapter_name}'. "
                f"Allowed video models: {allowed_names}"
            )

        runtime_provider = match.get('provider')
        runtime_model_name = match.get('model')
        if not runtime_provider or not runtime_model_name:
            raise ValueError(
                f"Adapter '{adapter_name}' has an invalid allowed_video_models entry for "
                f"'{requested_model}'. Each entry must include 'name', 'provider', and 'model'."
            )

        runtime_param_overrides = {
            key: value
            for key, value in match.items()
            if key not in ('name', 'provider', 'model') and value is not None
        } or None

        logger.debug(
            f"Runtime video model override: '{requested_model}' → "
            f"{runtime_provider}/{runtime_model_name} for adapter '{adapter_name}'"
            + (f" (params: {runtime_param_overrides})" if runtime_param_overrides else "")
        )
        return runtime_provider, runtime_model_name, runtime_param_overrides

    def resolve_audio_model_override(
        self,
        adapter_name: str,
        requested_model: Optional[str],
    ) -> tuple[Optional[str], Optional[str], Optional[dict[str, Any]]]:
        """
        Resolve a client-requested model name against the adapter's allowed_audio_models list.

        Mirrors resolve_image_model_override()/resolve_video_model_override(), but for
        audio-generation (TTS) adapters. Audio params (voice/format/...) vary by provider, so
        every key on the matched entry other than 'name'/'provider'/'model' is passed
        through as a generic param override.

        Args:
            adapter_name: The adapter name
            requested_model: Optional model name from the request body

        Returns:
            Tuple of (runtime_provider, runtime_model_name, runtime_param_overrides).
            All None when requested_model is falsy or the adapter has no allowed_audio_models.

        Raises:
            ValueError: If requested_model doesn't match any allowed_audio_models entry.
        """
        if not requested_model:
            return None, None, None

        adapter_config = self.get_adapter_config(adapter_name)
        allowed = adapter_config.get('allowed_audio_models') or []
        if not allowed:
            return None, None, None

        match = next((m for m in allowed if m.get('name') == requested_model), None)
        if match is None:
            allowed_names = [m['name'] for m in allowed if m.get('name')]
            raise ValueError(
                f"Audio model '{requested_model}' is not allowed for adapter '{adapter_name}'. "
                f"Allowed audio models: {allowed_names}"
            )

        runtime_provider = match.get('provider')
        runtime_model_name = match.get('model')
        if not runtime_provider or not runtime_model_name:
            raise ValueError(
                f"Adapter '{adapter_name}' has an invalid allowed_audio_models entry for "
                f"'{requested_model}'. Each entry must include 'name', 'provider', and 'model'."
            )

        runtime_param_overrides = {
            key: value
            for key, value in match.items()
            if key not in ('name', 'provider', 'model') and value is not None
        } or None

        logger.debug(
            f"Runtime audio model override: '{requested_model}' → "
            f"{runtime_provider}/{runtime_model_name} for adapter '{adapter_name}'"
            + (f" (params: {runtime_param_overrides})" if runtime_param_overrides else "")
        )
        return runtime_provider, runtime_model_name, runtime_param_overrides

    def resolve_search_provider_override(
        self,
        adapter_name: str,
        requested_provider: Optional[str],
    ) -> Optional[dict[str, Any]]:
        """
        Resolve a client-requested search backend name against the adapter's
        allowed_search_providers list.

        Mirrors resolve_image_model_override()/resolve_video_model_override()/
        resolve_audio_model_override(), but for web-search adapters (type
        'web-search'). Unlike those, there's no separate LLM-shaped 'model' concept
        here — the selectable thing IS the search backend, so the matched entry's
        full config (provider/result_count/filter_list/api_key/...) is returned as-is
        for WebSearchStep to use in place of the adapter's static 'web_search' block.

        Args:
            adapter_name: The adapter name
            requested_provider: Optional search-provider name from the request's
                'model' field

        Returns:
            The matched allowed_search_providers entry (minus 'name'), or None when
            requested_provider is falsy or the adapter has no allowed_search_providers.

        Raises:
            ValueError: If requested_provider doesn't match any allowed_search_providers entry.
        """
        if not requested_provider:
            return None

        adapter_config = self.get_adapter_config(adapter_name)
        allowed = adapter_config.get('allowed_search_providers') or []
        if not allowed:
            return None

        match = next((m for m in allowed if m.get('name') == requested_provider), None)
        if match is None:
            # OpenAI-compatible clients (e.g. LiteLLM) echo the adapter name back as
            # the model field. Treat that specific case as "no override" so they keep
            # using the adapter's static web_search config, same as resolve_runtime_model_override.
            if requested_provider == adapter_name:
                logger.debug(
                    f"Ignoring model echo '{requested_provider}' from OpenAI-compatible client "
                    f"for adapter '{adapter_name}' — using adapter default"
                )
                return None
            allowed_names = [m['name'] for m in allowed if m.get('name')]
            raise ValueError(
                f"Search provider '{requested_provider}' is not allowed for adapter "
                f"'{adapter_name}'. Allowed search providers: {allowed_names}"
            )

        if not match.get('provider'):
            raise ValueError(
                f"Adapter '{adapter_name}' has an invalid allowed_search_providers entry for "
                f"'{requested_provider}'. Each entry must include 'name' and 'provider'."
            )

        overrides = {key: value for key, value in match.items() if key != 'name' and value is not None}

        logger.debug(
            f"Runtime search provider override: '{requested_provider}' → "
            f"{overrides.get('provider')} for adapter '{adapter_name}'"
        )
        return overrides

    def get_time_format(self, adapter_name: str) -> Optional[str]:
        """
        Get the time format setting for an adapter.

        This allows per-adapter customization of the time format
        used in the clock service timestamp injection.

        Args:
            adapter_name: The adapter name

        Returns:
            Time format string (strftime format) or None to use global default
        """
        adapter_config = self.get_adapter_config(adapter_name)
        custom_config = adapter_config.get('config') or {}
        return custom_config.get('time_format')

    def build_context(
        self,
        message: str,
        adapter_name: str,
        context_messages: list[dict[str, str]],
        system_prompt_id: Optional[ObjectId] = None,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        api_key: Optional[str] = None,
        file_ids: Optional[list[str]] = None,
        thread_id: Optional[str] = None,
        audio_input: Optional[str] = None,
        audio_format: Optional[str] = None,
        language: Optional[str] = None,
        return_audio: Optional[bool] = None,
        tts_voice: Optional[str] = None,
        source_language: Optional[str] = None,
        target_language: Optional[str] = None,
        cancel_event: Optional[asyncio.Event] = None,
        requested_model: Optional[str] = None,
        requested_effort: Optional[str] = None,
        skill: Optional[str] = None,
        skill_auto_detected: bool = False,
        authenticated_user: bool = False,
    ) -> ProcessingContext:
        """
        Build a ProcessingContext from request parameters.

        Args:
            message: The chat message
            adapter_name: Adapter name to use
            context_messages: Previous conversation messages
            system_prompt_id: Optional system prompt ID
            user_id: Optional user identifier
            session_id: Optional session identifier
            api_key: Optional API key
            file_ids: Optional list of file IDs
            audio_input: Optional base64 audio input
            audio_format: Optional audio format
            language: Optional language code
            return_audio: Whether to return audio
            tts_voice: Optional TTS voice
            source_language: Optional source language for translation
            target_language: Optional target language for translation
            cancel_event: Optional asyncio.Event for stream cancellation
            requested_model: Optional model name from the request body (must match
                             a allowed_models entry in the adapter config)
            requested_effort: Optional thinking-effort level from the request body
                             (must be in the resolved model's allowed_efforts;
                             ignored when that model has no such list)
            authenticated_user: Whether the caller presented a valid user token. A
                             skill routing to an adapter that requires an
                             authenticated user is refused without one.

        Returns:
            ProcessingContext instance
        """
        # Get adapter-specific settings
        inference_provider = self.get_inference_provider(adapter_name)
        timezone = self.get_timezone(adapter_name)
        time_format = self.get_time_format(adapter_name)

        # Get tts_voice from adapter config if not provided in request
        if tts_voice is None:
            adapter_config = self.get_adapter_config(adapter_name)
            custom_config = adapter_config.get('config') or {}
            tts_voice = custom_config.get('tts_voice')
            if tts_voice:
                logger.debug(f"Using adapter config tts_voice: {tts_voice} for adapter: {adapter_name}")

        # Resolve skill invocation first: validate allowlist and swap adapter_name to
        # the skill's backing adapter. Model-override resolution (below) depends on
        # knowing the FINAL adapter — allowed_models/allowed_image_models must be
        # validated against whichever adapter actually generates the response, not
        # the caller adapter a skill may swap away from.
        original_adapter_name = None
        requested_skill = None
        if skill:
            adapter_config = self.get_adapter_config(adapter_name)
            capabilities_cfg = adapter_config.get('capabilities', {})
            available_skills = capabilities_cfg.get('available_skills', [])
            # An auto-detected skill is validated against auto_routable_skills
            # (falling back to available_skills) — this lets ORBIT auto-route to
            # skills users may not invoke explicitly. An explicit skill from the
            # request is always restricted to available_skills.
            if skill_auto_detected:
                permitted_skills = capabilities_cfg.get('auto_routable_skills') or available_skills
            else:
                permitted_skills = available_skills
            if skill not in permitted_skills:
                raise ValueError(
                    f"Skill '{skill}' is not available for adapter '{adapter_name}'. "
                    f"Available skills: {permitted_skills}"
                )
            skill_adapter_name = (
                self.adapter_manager.get_skill_adapter(skill)
                if self.adapter_manager and hasattr(self.adapter_manager, 'get_skill_adapter')
                else None
            )
            if not skill_adapter_name:
                raise ValueError(f"No adapter is registered for skill '{skill}'")
            original_adapter_name = adapter_name
            requested_skill = skill
            adapter_name = skill_adapter_name
            # The skill's adapter serves this request, so its requires_api_key
            # applies too (get_api_key only checked the key's own adapter).
            skill_adapter_config = self.get_adapter_config(adapter_name)
            if refuses_keyless(self.config, api_key, skill_adapter_config):
                raise ApiKeyRequiredError()
            # Likewise its requires_authenticated_user (or the global
            # auth.require_authenticated_user it inherits): get_api_key only
            # enforced identity for the key's adapter (GHSA-2gwv-mqj8-v8gj).
            if not authenticated_user and is_authenticated_user_required(self.config, skill_adapter_config):
                raise AuthenticatedUserRequiredError()
            logger.debug(
                f"Skill routing: '{requested_skill}' → adapter '{adapter_name}' "
                f"(original: '{original_adapter_name}')"
            )

        final_cfg = self.get_adapter_config(adapter_name)
        runtime_image_param_overrides = None
        runtime_video_param_overrides = None
        runtime_audio_param_overrides = None
        runtime_search_provider_overrides = None
        # Auto model selection only applies to the chat-style branch below
        # (see docs/adapters/auto-model-selection.md) — image/video/audio/
        # search adapters have their own allowed_*_models lists and no
        # "auto" concept.
        auto_select_requested = False
        model_routing_adapter_name = None

        if final_cfg.get('type') == 'image_generation':
            # Image-generation adapters have their own allowed_image_models list
            # (different param shape than allowed_models), validated against the
            # final adapter — never the calling adapter's allowed_models.
            try:
                runtime_provider, runtime_model_name, runtime_image_param_overrides = (
                    self.resolve_image_model_override(adapter_name, requested_model)
                )
            except ValueError:
                # requested_model wasn't necessarily meant for this adapter — e.g. an
                # auto-detected skill carries along the calling adapter's previously
                # selected LLM model name, which has no meaning here. Only an explicit,
                # user-driven route (direct call or explicit skill=) should reject an
                # unrecognized name.
                if not skill or not skill_auto_detected:
                    raise
                runtime_provider, runtime_model_name = None, None
            runtime_param_overrides = None
        elif final_cfg.get('type') == 'video_generation':
            # Video-generation adapters have their own allowed_video_models list,
            # validated against the final adapter — same leniency as images.
            try:
                runtime_provider, runtime_model_name, runtime_video_param_overrides = (
                    self.resolve_video_model_override(adapter_name, requested_model)
                )
            except ValueError:
                if not skill or not skill_auto_detected:
                    raise
                runtime_provider, runtime_model_name = None, None
            runtime_param_overrides = None
        elif final_cfg.get('type') == 'audio_generation':
            # Audio-generation (TTS) adapters have their own allowed_audio_models list,
            # validated against the final adapter — same leniency as images/videos.
            try:
                runtime_provider, runtime_model_name, runtime_audio_param_overrides = (
                    self.resolve_audio_model_override(adapter_name, requested_model)
                )
            except ValueError:
                if not skill or not skill_auto_detected:
                    raise
                runtime_provider, runtime_model_name = None, None
            runtime_param_overrides = None
        elif final_cfg.get('type') == 'web-search':
            # External-search-provider adapters have their own allowed_search_providers
            # list — the selectable thing is the search backend itself (duckduckgo/
            # brave/serper/...), not an LLM, so this bypasses the generic allowed_models
            # resolution below the same way image/video/audio do.
            try:
                runtime_search_provider_overrides = (
                    self.resolve_search_provider_override(adapter_name, requested_model)
                )
            except ValueError:
                if not skill or not skill_auto_detected:
                    raise
                runtime_search_provider_overrides = None
            runtime_provider, runtime_model_name, runtime_param_overrides = None, None, None
            if skill:
                skill_inference_provider = self.get_inference_provider(adapter_name)
                if skill_inference_provider:
                    # Skill has its own fixed synthesis LLM — use it, not the caller's.
                    inference_provider = skill_inference_provider
        else:
            skill_inference_provider = self.get_inference_provider(adapter_name) if skill else None
            if skill and skill_inference_provider:
                # Skill has its own fixed LLM (e.g. web-search) with its own allowed_models —
                # validate requested_model against ITS list, not the caller's. Same
                # auto-detected-skill leniency as the image/video/audio/web-search branches:
                # an unrecognized name from an auto-routed skill is silently ignored rather
                # than rejected, since it may just be the caller's previously selected model.
                try:
                    runtime_provider, runtime_model_name, runtime_param_overrides = (
                        self.resolve_runtime_model_override(adapter_name, requested_model)
                    )
                except ValueError:
                    if not skill_auto_detected:
                        raise
                    runtime_provider, runtime_model_name, runtime_param_overrides = None, None, None
                inference_provider = skill_inference_provider
                # Auto model selection (see docs/adapters/auto-model-selection.md) is
                # excluded for a skill with its own LLM in v1: conversation history for
                # this turn was already fetched against the CALLING adapter, before skill
                # detection ever ran, so there's no static baseline the config-load-time
                # budget guard (AdapterConfigManager) could have validated this skill
                # adapter's allowed_models tiers against. Always degrade silently to the
                # skill's normal default model rather than route.
                auto_select_requested = False
                model_routing_adapter_name = None
            else:
                # Resolve runtime model override from the adapter's allowed_models. For a
                # skill with no LLM of its own (e.g. fetch), this stays the CALLING
                # adapter's override, since that adapter's LLM processes the result.
                model_routing_adapter_name = original_adapter_name or adapter_name
                runtime_provider, runtime_model_name, runtime_param_overrides = (
                    self.resolve_runtime_model_override(
                        model_routing_adapter_name, requested_model
                    )
                )
                routing_cfg = self.get_adapter_config(model_routing_adapter_name)
                auto_select_requested = (
                    requested_model == "auto"
                    and bool(
                        routing_cfg.get('capabilities', {})
                        .get('auto_model_selection', {})
                        .get('enabled')
                    )
                )

            # Resolve the effort override against whichever model was just chosen:
            # the matched allowed_models entry, else the default model of the adapter
            # whose LLM answers. With model="auto" the pick isn't known yet, so this
            # only covers the fallback to the default model (leniently);
            # ModelSelectionStep re-checks requested_effort against its own pick.
            effort_adapter_name = model_routing_adapter_name or adapter_name
            effort_cfg = self.get_adapter_config(effort_adapter_name)
            effort_label = f"adapter '{effort_adapter_name}'"
            if runtime_model_name:
                effort_cfg = next(
                    m for m in effort_cfg['allowed_models'] if m.get('name') == requested_model
                )
                effort_label = f"model '{requested_model}'"
            effort = resolve_requested_effort(
                effort_cfg, requested_effort, effort_label,
                strict=not skill_auto_detected and requested_model != "auto",
            )
            if effort:
                runtime_param_overrides = {**(runtime_param_overrides or {}), 'effort': effort}

        web_search = bool(final_cfg.get('capabilities', {}).get('web_search', False))

        # Resolve opportunistic MCP tool-calling capability the same way.
        mcp_tools = bool(final_cfg.get('capabilities', {}).get('mcp_tools', False))
        mcp_servers_allowlist = final_cfg.get('capabilities', {}).get('mcp_servers')

        # Create and return processing context
        return ProcessingContext(
            message=message,
            adapter_name=adapter_name,
            system_prompt_id=str(system_prompt_id) if system_prompt_id else None,
            inference_provider=inference_provider,
            context_messages=context_messages,
            user_id=user_id,
            session_id=session_id,
            api_key=api_key,
            timezone=timezone,
            time_format=time_format,
            file_ids=file_ids or [],
            thread_id=thread_id,
            audio_input=audio_input,
            audio_format=audio_format,
            language=language,
            return_audio=return_audio,
            tts_voice=tts_voice,
            source_language=source_language,
            target_language=target_language,
            cancel_event=cancel_event,
            runtime_provider=runtime_provider,
            runtime_model_name=runtime_model_name,
            runtime_param_overrides=runtime_param_overrides,
            runtime_image_param_overrides=runtime_image_param_overrides,
            runtime_video_param_overrides=runtime_video_param_overrides,
            runtime_audio_param_overrides=runtime_audio_param_overrides,
            runtime_search_provider_overrides=runtime_search_provider_overrides,
            requested_skill=requested_skill,
            original_adapter_name=original_adapter_name,
            auto_select_requested=auto_select_requested,
            requested_effort=requested_effort,
            model_routing_adapter_name=model_routing_adapter_name,
            web_search=web_search,
            mcp_tools=mcp_tools,
            mcp_servers_allowlist=mcp_servers_allowlist,
        )
