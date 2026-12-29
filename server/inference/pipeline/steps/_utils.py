"""Shared utilities for pipeline steps."""
from __future__ import annotations

import logging
from typing import Any, Optional

from utils.generation_memory import generation_memory_key
from adapters.capabilities import AdapterCapabilities

logger = logging.getLogger(__name__)


def get_mcp_manager(container):
    """Get (or lazily initialize) the MCPClientManager from config.

    Shared by LLMInferenceStep (opportunistic mcp_tools) and MCPAgentStep
    (the "mcp_agent" skill) — both resolve the same process-wide manager.
    """
    config = container.get_or_none('config') or {}
    from services.mcp_client_service import get_mcp_client_manager
    return get_mcp_client_manager(config)


def get_tool_skill_registry(container):
    """Get (or lazily initialize) the ToolSkillRegistry from config.

    Shared by LLMInferenceStep and MCPAgentStep — see `get_mcp_manager`.
    """
    config = container.get_or_none('config') or {}
    from services.tool_skill_service import get_tool_skill_registry as _get_tool_skill_registry
    return _get_tool_skill_registry(config)


def add_usage_component(
    context,
    usage_sink: Optional[dict[str, Any]],
    source: str,
) -> None:
    """Attach independently priceable usage to the current request."""
    if not usage_sink:
        return
    if source == "reranking" and not usage_sink.get("attempted"):
        return
    if not usage_sink.get("reported") and source != "reranking":
        return
    component = dict(usage_sink)
    component["source"] = source
    context.metadata.setdefault("_usage_components", []).append(component)


def summarize_embedding_usage(
    usage_sink: Optional[dict[str, Any]],
    pricing_service=None,
) -> Optional[dict[str, Any]]:
    """Build an embedding-only audit usage payload from a tracked sink."""
    if not usage_sink or not usage_sink.get("reported"):
        return None

    items = [dict(item) for item in (usage_sink.get("line_items") or [usage_sink])]
    prompt_tokens = sum(item.get("prompt_tokens") or 0 for item in items)
    last = items[-1]
    usage: dict[str, Any] = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "reasoning_tokens": None,
        "embedding_prompt_tokens": prompt_tokens,
        "provider": usage_sink.get("provider") or last.get("provider"),
        "model": usage_sink.get("model") or last.get("model"),
        "cost_usd": None,
        "input_rate_per_1m": None,
        "output_rate_per_1m": None,
        "pricing_source": "unpriced",
        "reported": True,
    }

    if not pricing_service:
        return usage

    try:
        estimates = [
            pricing_service.estimate(
                item.get("provider"),
                item.get("model"),
                item.get("prompt_tokens") or 0,
                item.get("completion_tokens") or 0,
            )
            for item in items
        ]
        priced = [estimate.cost_usd for estimate in estimates if estimate.cost_usd is not None]
        if priced:
            usage["cost_usd"] = round(sum(priced), 6)
        if estimates and all(estimate.cost_usd is not None for estimate in estimates):
            usage["embedding_cost_usd"] = round(sum(priced), 6)

        sources = {estimate.pricing_source for estimate in estimates}
        all_priced = len(priced) == len(estimates)
        if len(estimates) == 1:
            usage["pricing_source"] = estimates[0].pricing_source
            usage["input_rate_per_1m"] = estimates[0].input_rate_per_1m
            usage["output_rate_per_1m"] = estimates[0].output_rate_per_1m
        elif not priced:
            usage["pricing_source"] = "unpriced"
        elif not all_priced:
            usage["pricing_source"] = "partial"
        else:
            usage["pricing_source"] = sources.pop() if len(sources) == 1 else "mixed"
    except Exception:
        logger.debug("Embedding usage pricing failed", exc_info=True)

    return usage


def extract_reranking_usage(container, context) -> Optional[dict[str, Any]]:
    """Detach reranking usage into its own audit event."""
    components = context.metadata.get("_usage_components", [])
    reranking = [item for item in components if item and item.get("source") == "reranking"]
    remaining = [item for item in components if item not in reranking]
    if remaining:
        context.metadata["_usage_components"] = remaining
    else:
        context.metadata.pop("_usage_components", None)
    if not reranking:
        return None

    items = [
        dict(line)
        for component in reranking
        for line in (component.get("line_items") or [component])
    ]
    last = items[-1]
    reported_items = [item for item in items if item.get("reported")]
    token_items = [item for item in reported_items if item.get("usage_unit") is None]
    unit_items = [item for item in reported_items if item.get("usage_unit") is not None]
    reported = bool(reported_items)
    units = {item.get("usage_unit") for item in unit_items}
    usage: dict[str, Any] = {
        "provider": last.get("provider"), "model": last.get("model"),
        "prompt_tokens": sum(item.get("prompt_tokens") or 0 for item in token_items) if token_items else None,
        "completion_tokens": sum(item.get("completion_tokens") or 0 for item in token_items) if token_items else None,
        "total_tokens": sum(item.get("total_tokens") or 0 for item in token_items) if token_items else None,
        "reasoning_tokens": None, "cost_usd": None,
        "input_rate_per_1m": None, "output_rate_per_1m": None,
        "usage_unit": units.pop() if len(units) == 1 else None,
        "usage_quantity": sum(item.get("usage_quantity") or 0 for item in unit_items) if unit_items else None,
        "pricing_source": "unpriced" if reported else "unreported",
        "reported": reported, "call_type": "reranking",
    }
    if reported and container.has("pricing_service"):
        try:
            pricing_service = container.get("pricing_service")
            token_estimates = [pricing_service.estimate(
                item.get("provider"), item.get("model"),
                item.get("prompt_tokens") or 0, item.get("completion_tokens") or 0,
            ) for item in token_items]
            unit_estimates = [pricing_service.estimate_media(
                item.get("provider"), item.get("model"),
                item.get("usage_unit"), item.get("usage_quantity"),
            ) for item in unit_items]
            estimates = token_estimates + unit_estimates
            priced = [estimate.cost_usd for estimate in estimates if estimate.cost_usd is not None]
            if priced:
                usage["cost_usd"] = round(sum(priced), 6)
            sources = {estimate.pricing_source for estimate in estimates}
            if not priced:
                usage["pricing_source"] = "unpriced"
            elif len(priced) < len(estimates):
                usage["pricing_source"] = "partial"
            else:
                usage["pricing_source"] = sources.pop() if len(sources) == 1 else "mixed"
        except Exception:
            logger.debug("Reranking usage pricing failed", exc_info=True)
    context.metadata["reranking_usage"] = usage
    return usage


def extract_embedding_usage(container, context) -> Optional[dict[str, Any]]:
    """Detach tracked embedding components and prepare their audit event.

    Embeddings are independently billable API calls.  Keep them separate from
    the surrounding inference/media event so audit totals do not count the
    same spend twice, while the request can still be attributed as a whole.
    """
    components = context.metadata.get("_usage_components", [])
    embedding_items = []
    remaining_components = []
    for component in components:
        if component and component.get("reported") and component.get("source") == "embedding":
            embedding_items.extend(
                dict(item) for item in (component.get("line_items") or [component])
            )
        else:
            remaining_components.append(component)

    if remaining_components:
        context.metadata["_usage_components"] = remaining_components
    else:
        context.metadata.pop("_usage_components", None)

    if not embedding_items:
        return None

    raw_usage = {
        "reported": True,
        "line_items": embedding_items,
        "provider": embedding_items[-1].get("provider"),
        "model": embedding_items[-1].get("model"),
    }
    pricing_service = container.get("pricing_service") if container.has("pricing_service") else None
    usage = summarize_embedding_usage(raw_usage, pricing_service)
    if usage:
        usage["call_type"] = "embedding"
        context.metadata["embedding_usage"] = usage
    return usage


def finalize_usage_components(container, context) -> None:
    """Materialize component-only usage when no generation step will run."""
    components = [
        component
        for component in context.metadata.get("_usage_components", [])
        if component and component.get("reported")
    ]
    if not components:
        return
    last = components[-1]
    last_items = last.get("line_items") or [last]
    provider = last.get("provider") or last_items[-1].get("provider")
    model = last.get("model") or last_items[-1].get("model")
    record_usage(container, context, {}, provider, model, has_generation=False)


def get_adapter_type(container, adapter_name: str) -> Optional[str]:
    """Return the adapter's 'type' field, or None if unavailable."""
    if not adapter_name or not container.has('adapter_manager'):
        return None
    try:
        adapter_manager = container.get('adapter_manager')
        adapter_config = adapter_manager.get_adapter_config(adapter_name)
        if adapter_config:
            return adapter_config.get('type')
    except Exception:  # noqa: BLE001 - best-effort adapter-type lookup, must not block generation on adapter_manager errors
        pass
    return None


def is_prompt_rewrite_enabled(container, adapter_name: str) -> bool:
    """Return whether prompt rewriting is enabled for this generation adapter.

    Controlled by the adapter config's `rewrite_prompt` key (default True), or
    `capabilities.prompt_rewrite_enabled` directly — see
    `AdapterCapabilities.prompt_rewrite_enabled`. Set `rewrite_prompt: false`
    on an image/video/audio/document generation adapter to bypass
    rewriters-prompts.yaml entirely and send the raw user message straight to
    the generation provider.
    """
    if not adapter_name or not container.has('adapter_manager'):
        return True
    try:
        adapter_manager = container.get('adapter_manager')
        adapter_config = adapter_manager.get_adapter_config(adapter_name)
        if adapter_config is not None:
            return AdapterCapabilities.from_config(adapter_config).prompt_rewrite_enabled
    except Exception:  # noqa: BLE001 - best-effort lookup, defaults to enabled on error
        pass
    return True


def resolve_media_provider(
    container, context, config: dict[str, Any], adapter_override_key: str, config_section: str,
) -> Optional[str]:
    """Return the media-generation provider name for this request.

    Resolution order shared by image/video/audio generation steps:
    1. A runtime override already resolved onto the context (e.g. from
       allowed_image_models/allowed_video_models/allowed_audio_models).
    2. The adapter config's `adapter_override_key` (e.g. 'image_provider').
    3. The global default under config[config_section]['provider'].
    """
    if context.runtime_provider:
        return context.runtime_provider

    if context.adapter_name and container.has('adapter_manager'):
        try:
            adapter_manager = container.get('adapter_manager')
            adapter_config = adapter_manager.get_adapter_config(context.adapter_name)
            if adapter_config:
                provider = adapter_config.get(adapter_override_key)
                if provider:
                    return provider
        except Exception:  # noqa: BLE001 - provider override lookup is best-effort, falls back to config default
            pass

    return config.get(config_section, {}).get('provider')


async def resolve_rewrite_provider(container, context, *, model_override: Optional[str] = None):
    """Resolve the LLM provider used to rewrite a generation prompt (image/video/audio).

    Priority:
    1. Explicit `rewrite_provider` field on the skill adapter config (with
       `rewrite_model`, if set, passed through as an explicit model override —
       only audio_generation currently sets `rewrite_model`; image/video never
       pass one, so `model_override` is a no-op for them).
    2. Original (retrieval) adapter's inference provider (e.g. openai on customer-orders).
    3. Skill adapter's inference_provider.
    4. Global llm_provider fallback.
    """
    if container.has('adapter_manager'):
        adapter_manager = container.get('adapter_manager')

        if context.adapter_name:
            skill_config = adapter_manager.get_adapter_config(context.adapter_name)
            if skill_config:
                rewrite_provider_name = skill_config.get('rewrite_provider')
                if rewrite_provider_name:
                    try:
                        provider = await adapter_manager.get_overridden_provider(
                            rewrite_provider_name, context.adapter_name,
                            explicit_model_override=model_override,
                        )
                        if provider:
                            logger.debug(
                                "Using rewrite_provider '%s' (model=%r) for prompt rewrite",
                                rewrite_provider_name, model_override,
                            )
                            return provider
                    except Exception as e:  # noqa: BLE001 - prompt-rewrite provider resolution is best-effort, falls back to default
                        logger.debug(
                            "Could not resolve rewrite_provider '%s': %s",
                            rewrite_provider_name, e,
                        )

        for adapter_name in (context.original_adapter_name, context.adapter_name):
            if not adapter_name:
                continue
            adapter_config = adapter_manager.get_adapter_config(adapter_name)
            if not adapter_config:
                continue
            inference_provider = adapter_config.get('inference_provider')
            if inference_provider:
                try:
                    provider = await adapter_manager.get_overridden_provider(
                        inference_provider, adapter_name
                    )
                    if provider:
                        logger.debug(
                            "Using inference provider '%s' (adapter '%s') for prompt rewrite",
                            inference_provider, adapter_name,
                        )
                        return provider
                except Exception as e:  # noqa: BLE001 - prompt-rewrite provider resolution is best-effort, falls back to default
                    logger.debug("Could not resolve provider for '%s': %s", adapter_name, e)

    return container.get_or_none('llm_provider')


def get_rewrite_prompt_config(container, kind: str) -> dict[str, Any]:
    """Return the externalized rewrite-prompt config for a generation kind.

    Loaded once at server startup from config/rewriters-prompts.yaml (imported by
    config.yaml) and cached for the process lifetime as part of the main config
    dict — same caching model as every other imported config file (tts.yaml,
    image.yaml, etc.). `kind` is one of: 'image', 'video', 'audio', 'document'.
    """
    config = container.get_or_none('config') or {}
    return config.get('rewriters', {}).get(kind, {}) or {}


async def _generation_memory_thread_id(
    container, adapter_name: str, session_id: str, api_key: Optional[str]
) -> Optional[str]:
    """The ThreadDatasetService thread id holding this caller's generation memory,
    or None if the caller may not access the session. With chat history, memory is
    scoped to the session's owner and epoch (see
    ChatHistoryService.generation_memory_scope), so a delete or ownership change
    makes it unreachable at once."""
    history = container.get('chat_history_service') if container.has('chat_history_service') else None
    if history is None or not getattr(history, 'enabled', False):
        return generation_memory_key(adapter_name, session_id)
    scope = await history.generation_memory_scope(session_id, api_key)
    if scope is None:
        return None
    return generation_memory_key(adapter_name, session_id, scope)


async def get_generation_memory(
    container, adapter_name: str, session_id: Optional[str], api_key: Optional[str] = None
) -> Optional[dict[str, Any]]:
    """Return the last stored generation memory (effective prompt/spec) for this
    adapter+session, so a follow-up like "add another dog" can be merged with
    what was actually generated last turn instead of re-running the rewrite LLM
    on the raw message alone.

    Reuses ThreadDatasetService (see conversation_threading config) as a generic
    session-scoped KV cache — independent of the client-driven /threads flow that
    intent-SQL retrieval uses, since generation follow-ups shouldn't require an
    extra round trip to opt in.
    """
    if not session_id or not adapter_name or not container.has('thread_dataset_service'):
        return None
    dataset_service = container.get('thread_dataset_service')
    if not dataset_service or not getattr(dataset_service, 'enabled', False):
        return None
    try:
        thread_id = await _generation_memory_thread_id(container, adapter_name, session_id, api_key)
        if thread_id is None:
            return None
        # store_dataset() transforms thread_id -> dataset_key internally (cache-key
        # prefixing / db-key formatting) before storing; get_dataset() expects that
        # already-transformed key, so recompute the same deterministic transform here.
        dataset_key = dataset_service._generate_dataset_key(thread_id)
        result = await dataset_service.get_dataset(dataset_key)
        return result[0] if result else None
    except Exception as e:  # noqa: BLE001 - best-effort generation-memory cache read, must degrade to no memory
        logger.debug("Could not fetch generation memory for '%s': %s", adapter_name, e)
        return None


def record_usage(
    container,
    context,
    usage_sink: dict[str, Any],
    provider: Optional[str],
    model: Optional[str],
    extra: Optional[dict[str, Any]] = None,
    has_generation: bool = True,
) -> None:
    """
    Turn a raw usage_sink (filled by generate_tracked/generate_stream_tracked/
    generate_with_tools_tracked, possibly summed via accumulate_usage_sink)
    into context.metadata["usage"], adding a cost estimate from the pricing
    service when available. Never raises — usage/cost is best-effort.

    Shared by LLMInferenceStep (plain generation and the inline MCP-tools
    branch) and MCPAgentStep (explicit skill-swap tool loop), so both surfaces
    price usage identically instead of duplicating the pricing-service lookup.

    extra: additional keys merged into the usage dict as-is (e.g. `calls`,
    `source`) — set AFTER pricing so callers can't accidentally clobber the
    priced fields.

    has_generation: False only when no chat/generation call was attempted at
    all for this request (see finalize_usage_components) — then it's correct
    to fall back to a bare embedding/reranking usage record below. When a
    generation call WAS attempted (the normal LLMInferenceStep/MCPAgentStep
    path) but its provider simply didn't report token usage (e.g. a provider
    that silently ignores stream_options.include_usage), that must still be
    recorded as an unreported "chat" call_type — not misreported as
    "embedding"/"reranking" just because a routing/RAG embedding call
    happened to run earlier in the same request.
    """
    embedding_usage = extract_embedding_usage(container, context)
    reranking_usage = extract_reranking_usage(container, context)
    primary_reported = bool(usage_sink.get("reported"))
    components = [
        component
        for component in context.metadata.get("_usage_components", [])
        if component and component.get("reported")
    ]

    line_items = []
    if primary_reported:
        primary_items = usage_sink.get("line_items")
        if primary_items:
            line_items.extend(dict(item) for item in primary_items)
        else:
            line_items.append({
                "provider": provider,
                "model": model,
                "prompt_tokens": usage_sink.get("prompt_tokens") or 0,
                "completion_tokens": usage_sink.get("completion_tokens") or 0,
                "total_tokens": usage_sink.get("total_tokens") or 0,
                "reasoning_tokens": usage_sink.get("reasoning_tokens"),
                "cached_prompt_tokens": usage_sink.get("cached_prompt_tokens"),
                "reported": True,
            })

    for component in components:
        component_items = component.get("line_items")
        if component_items:
            items = [dict(item) for item in component_items]
        else:
            items = [{
                "provider": component.get("provider"),
                "model": component.get("model"),
                "prompt_tokens": component.get("prompt_tokens") or 0,
                "completion_tokens": component.get("completion_tokens") or 0,
                "total_tokens": component.get("total_tokens") or 0,
                "reasoning_tokens": component.get("reasoning_tokens"),
                "cached_prompt_tokens": component.get("cached_prompt_tokens"),
                "reported": True,
            }]
        for item in items:
            item.setdefault("source", component.get("source"))
        line_items.extend(items)

    reported = bool(line_items)
    if not reported and not has_generation and (embedding_usage or reranking_usage):
        context.metadata["usage"] = embedding_usage or reranking_usage
        return

    prompt_tokens = sum(item.get("prompt_tokens") or 0 for item in line_items) if reported else None
    completion_tokens = sum(item.get("completion_tokens") or 0 for item in line_items) if reported else None
    total_tokens = prompt_tokens + completion_tokens if reported else None
    # Informational only — the subset of completion_tokens spent on
    # reasoning/thinking, when the provider breaks it out (OpenAI
    # o-series/gpt-5, Gemini). Already folded into completion_tokens
    # above, so this never changes the cost estimate below.
    reasoning_values = [
        item.get("reasoning_tokens")
        for item in line_items
        if item.get("reasoning_tokens") is not None
    ]
    reasoning_tokens = sum(reasoning_values) if reasoning_values else None
    # Informational + priceable: the subset of prompt_tokens served from a
    # provider-side cache (e.g. Anthropic cache_control, DeepSeek/xAI
    # automatic caching). Already folded into prompt_tokens above; used
    # below to price that subset at a discount when the pricing table has
    # one configured for this provider/model.
    cached_values = [
        item.get("cached_prompt_tokens")
        for item in line_items
        if item.get("cached_prompt_tokens") is not None
    ]
    cached_prompt_tokens = sum(cached_values) if cached_values else None

    usage = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "reasoning_tokens": reasoning_tokens,
        "cached_prompt_tokens": cached_prompt_tokens,
        "provider": provider,
        "model": model,
        "cost_usd": None,
        "input_rate_per_1m": None,
        "output_rate_per_1m": None,
        "pricing_source": "unreported" if not reported else "unpriced",
        "reported": reported,
        "call_type": "chat",
    }

    # Price every line item (generation + embedding) independently against its
    # own provider/model, then sum only the ones that resolved to a real cost.
    # An unpriced embedding provider must not blank out a known generation
    # cost — same principle as record_media_generation_usage below.
    if reported and container.has('pricing_service'):
        try:
            pricing_service = container.get('pricing_service')
            priced_costs = []
            sources = set()
            unpriced_items = []
            per_item_debug = []
            for item in line_items:
                estimate = pricing_service.estimate(
                    item.get("provider"),
                    item.get("model"),
                    item.get("prompt_tokens") or 0,
                    item.get("completion_tokens") or 0,
                    cached_prompt_tokens=item.get("cached_prompt_tokens"),
                )
                per_item_debug.append({
                    "provider": item.get("provider"), "model": item.get("model"),
                    "prompt_tokens": item.get("prompt_tokens"),
                    "cached_prompt_tokens": item.get("cached_prompt_tokens"),
                    "completion_tokens": item.get("completion_tokens"),
                    "cost_usd": estimate.cost_usd, "pricing_source": estimate.pricing_source,
                })
                if estimate.cost_usd is not None:
                    priced_costs.append(estimate.cost_usd)
                    sources.add(estimate.pricing_source)
                else:
                    unpriced_items.append(item)
                if len(line_items) == 1:
                    usage["input_rate_per_1m"] = estimate.input_rate_per_1m
                    usage["output_rate_per_1m"] = estimate.output_rate_per_1m
                    usage["pricing_source"] = estimate.pricing_source
            if priced_costs:
                usage["cost_usd"] = round(sum(priced_costs), 6)
                if len(line_items) != 1:
                    all_priced = len(priced_costs) == len(line_items)
                    if not all_priced:
                        usage["pricing_source"] = "partial"
                        # The only genuinely actionable case: a line item's
                        # tokens counted toward prompt_tokens/total_tokens
                        # above but contributed $0 to cost_usd, silently
                        # undercounting the request's true cost. The audit
                        # ledger keeps no per-call breakdown, so this is the
                        # only place to see which call it was.
                        logger.warning(
                            "Request priced as 'partial' with %d/%d line items unpriced "
                            "(cost_usd is understated by their tokens): %s",
                            len(unpriced_items), len(line_items), unpriced_items,
                        )
                    else:
                        # Multiple sources that all priced fine (e.g. an
                        # inference call plus a routine embedding call for
                        # skill routing/RAG/tool selection) is completely
                        # normal, not exceptional — DEBUG only, so this
                        # doesn't drown out the WARNING case above on any
                        # adapter that combines inference with embeddings.
                        usage["pricing_source"] = sources.pop() if len(sources) == 1 else "mixed"
                        logger.debug(
                            "Multi-call request priced as '%s' (total cost_usd=%s) from %d line items: %s",
                            usage["pricing_source"], usage["cost_usd"], len(line_items), per_item_debug,
                        )
                if has_generation and not primary_reported:
                    # Only side calls are priced; what the main call cost is unknown.
                    usage["pricing_source"] = "partial"
        except Exception:
            logger.debug("Pricing estimate failed", exc_info=True)

    if extra:
        usage.update(extra)

    # Mirror token counts at the metadata top level so
    # OpenAIResponseFormatter.build_usage (which reads metadata directly)
    # also reports real numbers on the /v1/chat/completions surface.
    context.metadata["usage"] = usage
    context.metadata.pop("_usage_components", None)
    if reported:
        context.metadata["prompt_tokens"] = prompt_tokens
        context.metadata["completion_tokens"] = completion_tokens
        context.metadata["total_tokens"] = total_tokens


def record_moderation_block(
    container,
    context,
    provider: Optional[str],
    model: Optional[str],
) -> None:
    """
    Record an audit event for a message/response blocked by content moderation.

    Any embedding/reranking usage already tracked for this request is detached
    into its own audit event first (same as record_media_generation_usage),
    rather than being folded into this one. If a main usage event already
    exists — e.g. response validation blocking an answer that was already
    generated — it is left untouched instead of being overwritten, so the
    generation's recorded tokens/cost aren't discarded by the block.
    """
    extract_embedding_usage(container, context)
    extract_reranking_usage(container, context)

    if context.metadata.get("usage"):
        return

    context.metadata["usage"] = {
        "prompt_tokens": None, "completion_tokens": None, "total_tokens": None,
        "reasoning_tokens": None, "provider": provider, "model": model,
        "cost_usd": None, "input_rate_per_1m": None, "output_rate_per_1m": None,
        "pricing_source": "unreported", "usage_unit": None, "usage_quantity": None,
        "call_type": "moderation", "reported": False,
    }


def record_media_generation_usage(
    container,
    context,
    provider: Optional[str],
    model: Optional[str],
    call_type: str,
    token_usage: Optional[dict[str, Any]] = None,
    media_usage: Optional[dict[str, Any]] = None,
    rewrite_sink: Optional[dict[str, Any]] = None,
) -> None:
    """
    Record usage/cost for an image/video/audio-generation pipeline step,
    combining the generation call's own usage with the (separate) rewrite
    LLM call that turned the user's message into a generation prompt — both
    are real spend for the same request and belong on one audit row.

    Exactly one of token_usage (gpt-image-1/gemini-image style, tokens) or
    media_usage ({"unit", "quantity"}, everything billed per unit) should be
    passed, matching what the generation service actually returned. Never
    raises — usage/cost is best-effort.

    Simplification: the two cost components (generation, rewrite) are priced
    independently against their own provider/model and summed; a missing/
    unpriced component contributes $0 to the total rather than blocking the
    other, consistent with cost already being labeled an estimate everywhere
    in the UI. `pricing_source` reflects the generation call, since that's
    the dominant, request-defining cost, unless only the rewrite is unpriced:
    then it is "partial".
    """
    embedding_usage = extract_embedding_usage(container, context)
    reranking_usage = extract_reranking_usage(container, context)
    pricing_service = container.get('pricing_service') if container.has('pricing_service') else None

    usage: dict[str, Any] = {
        "prompt_tokens": None, "completion_tokens": None, "total_tokens": None,
        "reasoning_tokens": None, "provider": provider, "model": model,
        "cost_usd": None, "input_rate_per_1m": None, "output_rate_per_1m": None,
        "pricing_source": "unreported", "usage_unit": None, "usage_quantity": None,
        "call_type": call_type,
        "reported": False,
    }
    total_cost = 0.0
    have_cost = False

    if token_usage and token_usage.get("reported"):
        prompt_tokens = token_usage.get("prompt_tokens") or 0
        completion_tokens = token_usage.get("completion_tokens") or 0
        audio_prompt_tokens = token_usage.get("audio_prompt_tokens")
        audio_completion_tokens = token_usage.get("audio_completion_tokens")
        cached_prompt_tokens = token_usage.get("cached_prompt_tokens")
        usage.update({
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cached_prompt_tokens": cached_prompt_tokens,
            "reported": True,
        })
        if audio_prompt_tokens or audio_completion_tokens:
            # Same row shape as a realtime voice session: text in the token columns, audio here.
            usage["usage_unit"] = "audio_tokens"
            usage["usage_quantity"] = (audio_prompt_tokens or 0) + (audio_completion_tokens or 0)
        if pricing_service:
            try:
                estimate = pricing_service.estimate(
                    provider, model, prompt_tokens, completion_tokens,
                    audio_prompt_tokens=audio_prompt_tokens, audio_completion_tokens=audio_completion_tokens,
                    cached_prompt_tokens=cached_prompt_tokens,
                    cached_audio_prompt_tokens=token_usage.get("cached_audio_prompt_tokens"),
                )
                usage["input_rate_per_1m"] = estimate.input_rate_per_1m
                usage["output_rate_per_1m"] = estimate.output_rate_per_1m
                usage["pricing_source"] = estimate.pricing_source
                if estimate.cost_usd is not None:
                    total_cost += estimate.cost_usd
                    have_cost = True
            except Exception:
                logger.debug("Pricing estimate failed for media generation", exc_info=True)
    elif media_usage:
        usage.update({
            "usage_unit": media_usage.get("unit"),
            "usage_quantity": media_usage.get("quantity"),
            "reported": True,
        })
        if pricing_service:
            try:
                estimate = pricing_service.estimate_media(
                    provider, model, media_usage.get("unit"), media_usage.get("quantity"),
                )
                usage["pricing_source"] = estimate.pricing_source
                if estimate.cost_usd is not None:
                    total_cost += estimate.cost_usd
                    have_cost = True
            except Exception:
                logger.debug("Media pricing estimate failed for media generation", exc_info=True)

    if rewrite_sink and rewrite_sink.get("reported"):
        rewrite_provider = rewrite_sink.get("provider")
        rewrite_model = rewrite_sink.get("model")
        rewrite_prompt_tokens = rewrite_sink.get("prompt_tokens") or 0
        rewrite_completion_tokens = rewrite_sink.get("completion_tokens") or 0
        usage["rewrite_prompt_tokens"] = rewrite_prompt_tokens
        usage["rewrite_completion_tokens"] = rewrite_completion_tokens
        usage["rewrite_provider"] = rewrite_provider
        usage["rewrite_model"] = rewrite_model
        if pricing_service:
            try:
                rewrite_estimate = pricing_service.estimate(
                    rewrite_provider, rewrite_model, rewrite_prompt_tokens, rewrite_completion_tokens,
                )
                if rewrite_estimate.cost_usd is not None:
                    total_cost += rewrite_estimate.cost_usd
                    have_cost = True
                elif have_cost:
                    usage["pricing_source"] = "partial"
            except Exception:
                logger.debug("Pricing estimate failed for rewrite LLM call", exc_info=True)

    if have_cost:
        usage["cost_usd"] = round(total_cost, 6)

    if not usage["reported"] and (embedding_usage or reranking_usage):
        context.metadata["usage"] = embedding_usage or reranking_usage
        return

    context.metadata["usage"] = usage
    if usage["reported"] and usage["total_tokens"] is not None:
        context.metadata["prompt_tokens"] = usage["prompt_tokens"]
        context.metadata["completion_tokens"] = usage["completion_tokens"]
        context.metadata["total_tokens"] = usage["total_tokens"]


async def store_generation_memory(
    container, adapter_name: str, session_id: Optional[str], memory: dict[str, Any],
    api_key: Optional[str] = None,
) -> None:
    """Store this turn's effective generation prompt/spec for future follow-ups."""
    if not session_id or not adapter_name or not container.has('thread_dataset_service'):
        return
    dataset_service = container.get('thread_dataset_service')
    if not dataset_service or not getattr(dataset_service, 'enabled', False):
        return
    try:
        thread_id = await _generation_memory_thread_id(container, adapter_name, session_id, api_key)
        if thread_id is None:
            return
        await dataset_service.store_dataset(
            thread_id=thread_id,
            query_context=memory,
            raw_results=[],
        )
    except Exception as e:  # noqa: BLE001 - best-effort generation-memory cache write, must not fail the primary generation
        logger.debug("Could not store generation memory for '%s': %s", adapter_name, e)
