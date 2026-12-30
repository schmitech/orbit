"""
Tests for GeminiLiveWebSocketHandler.
"""

import os
import sys
import importlib.util
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

_server_dir = os.path.join(os.path.dirname(__file__), '..', '..')
sys.path.insert(0, _server_dir)

_module_path = os.path.join(_server_dir, 'services', 'chat_handlers', 'gemini_live_websocket_handler.py')
_spec = importlib.util.spec_from_file_location('test_gemini_live_websocket_handler_module', _module_path)
_module = importlib.util.module_from_spec(_spec)
assert _spec is not None and _spec.loader is not None
_spec.loader.exec_module(_module)
GeminiLiveWebSocketHandler = _module.GeminiLiveWebSocketHandler
_resample_pcm16 = _module._resample_pcm16


@pytest.mark.asyncio
async def test_live_config_uses_prompt_service_instructions():
    websocket = MagicMock()
    prompt_service = AsyncMock()
    prompt_service.get_prompt_by_id.return_value = {"prompt": "You are a calm travel concierge."}

    handler = GeminiLiveWebSocketHandler(
        websocket=websocket,
        adapter_name="gemini-live-voice-chat",
        adapter_config={
            "config": {
                "realtime_model": "gemini-3.1-flash-live-preview",
                "realtime_voice": "Puck",
            }
        },
        config={},
        prompt_service=prompt_service,
        system_prompt_id="prompt-456",
    )

    live_config = await handler._build_live_config()
    instructions = live_config.system_instruction.parts[0].text

    assert "You are a calm travel concierge." in instructions
    prompt_service.get_prompt_by_id.assert_awaited_once_with("prompt-456")
    assert live_config.tools is None


@pytest.mark.asyncio
async def test_live_config_falls_back_when_prompt_missing():
    websocket = MagicMock()
    prompt_service = AsyncMock()
    prompt_service.get_prompt_by_id.return_value = None

    handler = GeminiLiveWebSocketHandler(
        websocket=websocket,
        adapter_name="gemini-live-voice-chat",
        adapter_config={"config": {}},
        config={},
        prompt_service=prompt_service,
        system_prompt_id="missing-prompt",
    )

    live_config = await handler._build_live_config()

    assert "You are a helpful assistant." in live_config.system_instruction.parts[0].text


@pytest.mark.asyncio
async def test_live_config_includes_tool_when_grounded():
    websocket = MagicMock()

    handler = GeminiLiveWebSocketHandler(
        websocket=websocket,
        adapter_name="qa-gemini-realtime-voice",
        adapter_config={
            "config": {
                "grounding_adapter": "qa-sql",
                "grounding_tool_name": "lookup_answer",
                "grounding_tool_description": "Look up an answer.",
            }
        },
        config={},
    )

    live_config = await handler._build_live_config()

    assert live_config.tools is not None
    declarations = live_config.tools[0].function_declarations
    assert len(declarations) == 1
    assert declarations[0].name == "lookup_answer"
    assert declarations[0].description == "Look up an answer."


def test_resample_pcm16_scales_length():
    samples = np.zeros(1600, dtype="<i2")
    data = samples.tobytes()

    resampled = _resample_pcm16(data, 24000, 16000)

    resampled_samples = np.frombuffer(resampled, dtype="<i2")
    expected_count = round(1600 * 16000 / 24000)
    assert resampled_samples.size == expected_count


def test_resample_pcm16_noop_when_rates_match():
    data = np.arange(100, dtype="<i2").tobytes()
    assert _resample_pcm16(data, 24000, 24000) == data


@pytest.mark.asyncio
async def test_handle_tool_call_invokes_grounding_and_sends_response():
    websocket = MagicMock()
    adapter_manager = AsyncMock()
    retriever = AsyncMock()
    retriever.get_relevant_context.return_value = [{"answer": "Twenty dollars."}]
    adapter_manager.get_adapter.return_value = retriever

    handler = GeminiLiveWebSocketHandler(
        websocket=websocket,
        adapter_name="qa-gemini-realtime-voice",
        adapter_config={
            "config": {
                "grounding_adapter": "qa-sql",
                "grounding_tool_name": "lookup_answer",
            }
        },
        config={},
        adapter_manager=adapter_manager,
        api_key="test-key",
    )

    session = AsyncMock()
    handler._session = session

    function_call = MagicMock()
    function_call.name = "lookup_answer"
    function_call.id = "call-1"
    function_call.args = {"query": "How much is the birth certificate?"}

    tool_call = MagicMock()
    tool_call.function_calls = [function_call]

    await handler._handle_tool_call(tool_call)

    adapter_manager.get_adapter.assert_awaited_once_with("qa-sql")
    retriever.get_relevant_context.assert_awaited_once()
    session.send_tool_response.assert_awaited_once()
    _, kwargs = session.send_tool_response.call_args
    responses = kwargs["function_responses"]
    assert len(responses) == 1
    assert responses[0].id == "call-1"
    assert responses[0].name == "lookup_answer"
    assert responses[0].response == {"result": "Twenty dollars."}


@pytest.mark.asyncio
async def test_handle_tool_call_ignores_unknown_tool_name():
    websocket = MagicMock()
    adapter_manager = AsyncMock()

    handler = GeminiLiveWebSocketHandler(
        websocket=websocket,
        adapter_name="qa-gemini-realtime-voice",
        adapter_config={
            "config": {
                "grounding_adapter": "qa-sql",
                "grounding_tool_name": "lookup_answer",
            }
        },
        config={},
        adapter_manager=adapter_manager,
    )

    session = AsyncMock()
    handler._session = session

    function_call = MagicMock()
    function_call.name = "some_other_tool"
    function_call.id = "call-2"
    function_call.args = {}

    tool_call = MagicMock()
    tool_call.function_calls = [function_call]

    await handler._handle_tool_call(tool_call)

    adapter_manager.get_adapter.assert_not_awaited()
    session.send_tool_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_persist_turn_writes_accumulated_transcript_to_chat_history():
    websocket = MagicMock()
    chat_history_service = AsyncMock()

    handler = GeminiLiveWebSocketHandler(
        websocket=websocket,
        adapter_name="gemini-live-voice-chat",
        adapter_config={"config": {}},
        config={},
        session_id="session-1",
        user_id="user-1",
        api_key="test-key",
        chat_history_service=chat_history_service,
    )
    handler._pending_user_message = "How much is the birth certificate?"
    handler._pending_assistant_text = "It's twenty dollars."

    await handler._persist_turn()

    chat_history_service.add_conversation_turn.assert_awaited_once_with(
        session_id="session-1",
        user_message="How much is the birth certificate?",
        assistant_response="It's twenty dollars.",
        user_id="user-1",
        api_key="test-key",
        adapter_name="gemini-live-voice-chat",
    )
    assert handler._pending_user_message == ""
    assert handler._pending_assistant_text == ""


@pytest.mark.asyncio
async def test_persist_turn_skips_when_no_chat_history_service():
    websocket = MagicMock()
    handler = GeminiLiveWebSocketHandler(
        websocket=websocket,
        adapter_name="gemini-live-voice-chat",
        adapter_config={"config": {}},
        config={},
    )
    handler._pending_user_message = "hello"

    await handler._persist_turn()  # should not raise
    assert handler._pending_user_message == "hello"  # no-op, not "cleared"


@pytest.mark.asyncio
async def test_persist_turn_skips_when_turn_is_empty():
    websocket = MagicMock()
    chat_history_service = AsyncMock()
    handler = GeminiLiveWebSocketHandler(
        websocket=websocket,
        adapter_name="gemini-live-voice-chat",
        adapter_config={"config": {}},
        config={},
        chat_history_service=chat_history_service,
    )

    await handler._persist_turn()

    chat_history_service.add_conversation_turn.assert_not_awaited()


# ---------------------------------------------------------------------------
# Cost of a voice session
# ---------------------------------------------------------------------------

def _usage(text_in=200, audio_in=15_000, audio_out=7_500, thoughts=None, details=True):
    from google.genai import types

    def split(**counts):
        return [types.ModalityTokenCount(modality=m, token_count=n) for m, n in counts.items()] if details else None

    return types.UsageMetadata(
        prompt_token_count=text_in + audio_in, response_token_count=audio_out, thoughts_token_count=thoughts,
        prompt_tokens_details=split(TEXT=text_in, AUDIO=audio_in), response_tokens_details=split(AUDIO=audio_out),
    )


def _message(usage=None, **content):
    from google.genai import types

    return types.LiveServerMessage(
        usage_metadata=usage, server_content=types.LiveServerContent(**content) if content else None,
    )


def _shipped_pricing(folder="config"):
    import yaml

    with open(os.path.join(_server_dir, '..', folder, 'pricing.yaml'), encoding='utf-8') as f:
        return yaml.safe_load(f)


async def _session_usage(messages, model="gemini-3.1-flash-live-preview"):
    """Run the receive loop over real SDK messages and return the audit row's usage."""
    from services.pricing_service import PricingService

    websocket, audit = MagicMock(), MagicMock(chat_events_enabled=True, log_conversation=AsyncMock())
    websocket.send_text, websocket.send_json = AsyncMock(), AsyncMock()
    handler = GeminiLiveWebSocketHandler(
        websocket=websocket, adapter_name="gemini-live-voice-chat",
        adapter_config={"config": {"realtime_model": model}}, config={},
        audit_service=audit, pricing_service=PricingService(_shipped_pricing()),
    )

    async def receive():
        for message in messages:
            yield message
        handler.is_connected = False

    handler._session = MagicMock(receive=receive)
    handler.is_connected = True
    await handler._gemini_loop()
    await handler.cleanup()
    audit.log_conversation.assert_awaited_once()
    return audit.log_conversation.call_args.kwargs["usage"]


# 200 text and 15,000 audio tokens in, 7,500 audio tokens out
@pytest.mark.asyncio
@pytest.mark.parametrize("model, cost", [
    ("gemini-3.1-flash-live-preview", 0.13515),
    ("gemini-3.8-live", 0.13515),
    ("gemini-3.8-live-extended-thinking", 0.13515),
    ("gemini-2.5-flash-native-audio-preview-12-2025", 0.1351),
    ("gemini-live-1", 0.13515),
    ("gemini-4-live", 0.13515),
])
async def test_voice_session_prices_audio_at_the_audio_rate(model, cost):
    usage = await _session_usage([_message(_usage(), turn_complete=True)], model)
    assert usage["cost_usd"] == pytest.approx(cost)
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (200, 0)
    assert (usage["usage_unit"], usage["usage_quantity"], usage["call_type"]) == ("audio_tokens", 22_500, "audio")


@pytest.mark.parametrize("model", ["gemini-live-duplex-1", "gemini-4-live-translate"])
def test_live_models_with_other_prices_do_not_get_the_voice_rates(model):
    """Duplex is billed by the minute and translation has higher audio rates."""
    from services.pricing_service import PricingService

    assert PricingService(_shipped_pricing()).resolve("gemini", model) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [{"turn_complete": True}, {"interrupted": True}, {}])
async def test_every_turn_counts_once_however_it_ends(ending):
    """Usage grows during a turn; an empty ending is a caller who hangs up."""
    messages = [_message(_usage(), turn_complete=True), _message(_usage(audio_out=100))]
    messages += [_message(_usage(audio_out=2_500), **ending)]
    usage = await _session_usage(messages)
    assert (usage["prompt_tokens"], usage["usage_quantity"]) == (400, 30_000 + 10_000)
    assert usage["cost_usd"] == pytest.approx(0.13515 + 0.07515)


@pytest.mark.asyncio
async def test_thinking_tokens_are_text_output():
    usage = await _session_usage([_message(_usage(thoughts=1_000), turn_complete=True)])
    assert usage["completion_tokens"] == 1_000
    assert usage["cost_usd"] == pytest.approx(0.13515 + 0.0045)


@pytest.mark.asyncio
async def test_usage_without_the_split_stays_text():
    usage = await _session_usage([_message(_usage(details=False), turn_complete=True)])
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (15_200, 7_500)
    assert "usage_unit" not in usage


def test_both_pricing_files_have_the_same_live_rates():
    rates = []
    for folder in ("config", os.path.join("install", "default-config")):
        gemini = _shipped_pricing(folder)["pricing"]["providers"]["gemini"]
        rates.append({k: v for k, v in gemini.items() if "live" in k or "native-audio" in k})
    assert rates[0] == rates[1] and len(rates[0]) == 5
