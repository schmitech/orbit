"""
Tests for the usage and cost AudioGenerationStep records
(server/inference/pipeline/steps/audio_generation.py).

The OpenAI cases run the real audio service on a fake Realtime connection, the
real step and the shipped config/pricing.yaml. Expected costs are worked out by
hand from OpenAI's published rates (developers.openai.com/api/docs/pricing).
"""

from base64 import b64encode
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from ai_services.implementations.audio.openai_audio_service import OpenAIAudioService
from inference.pipeline.base import ProcessingContext
from inference.pipeline.steps.audio_generation import AudioGenerationStep
from openai.types.realtime import RealtimeResponseUsage
from services.pricing_service import PricingService

PRICING = yaml.safe_load((Path(__file__).parents[3] / "config" / "pricing.yaml").read_text())

# One minute of speech is 1,200 audio tokens (OpenAI: 1 token per 50 ms). The
# text counts are made up; the shape is the one OpenAI documents for response.done.
SPEECH_USAGE = {
    "total_tokens": 1720, "input_tokens": 300, "output_tokens": 1420,
    "input_token_details": {
        "text_tokens": 300, "audio_tokens": 0, "cached_tokens": 128,
        "cached_tokens_details": {"text_tokens": 128, "audio_tokens": 0},
    },
    "output_token_details": {"text_tokens": 220, "audio_tokens": 1200},
}
# (300-128)*0.60 + 128*0.06 + 220*2.40 + 1200*20.00
#  = 103.2 + 7.68 + 528 + 24000 = 24638.88 per 1M
SPEECH_COST = 0.024639


def _openai_service(usage):
    service = OpenAIAudioService({"tts_providers": {"openai": {"api_key": "test-key"}}})
    service.client = MagicMock()
    service.client.audio.speech.create = AsyncMock(return_value=SimpleNamespace(content=b"\x01\x00"))
    service.initialized = True
    connection = service.client.realtime.connect.return_value.__aenter__.return_value
    connection.send = AsyncMock()
    connection.recv = AsyncMock(side_effect=[
        SimpleNamespace(type="response.output_audio.delta", delta=b64encode(b"\x01\x00").decode()),
        SimpleNamespace(type="response.done", response=SimpleNamespace(
            status="completed", usage=RealtimeResponseUsage.model_validate(usage) if usage else None,
        )),
    ])
    return service


async def _record(service, provider="openai", model=None, message="Hello, world!"):
    adapter_manager = MagicMock()
    adapter_manager.get_adapter_config.return_value = {
        "type": "audio_generation", "tts_provider": provider, "rewrite_prompt": False,
    }
    adapter_manager.get_overridden_audio = AsyncMock(return_value=service)
    known = {"adapter_manager": adapter_manager, "config": {}, "pricing_service": PricingService(PRICING)}
    container = MagicMock()
    container.has.side_effect = lambda key: key in known
    container.get.side_effect = known.get
    container.get_or_none.side_effect = known.get
    context = ProcessingContext(
        adapter_name="audio-generator", message=message, runtime_model_name=model,
        runtime_audio_param_overrides={"format": "pcm"},
    )
    await AudioGenerationStep(container).process(context)
    assert context.error is None
    return context


@pytest.mark.unit
@pytest.mark.asyncio
class TestSpeechCost:
    async def test_default_openai_model_is_priced_by_its_tokens(self):
        context = await _record(_openai_service(SPEECH_USAGE))
        usage = context.metadata["usage"]
        assert usage["cost_usd"] == SPEECH_COST
        assert usage["pricing_source"] == "pattern"
        assert context.runtime_model_name == "gpt-realtime-2.1-mini"
        # Same row as a realtime voice session: text tokens, with the audio as usage quantity.
        assert (usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"]) == (300, 220, 520)
        assert usage["cached_prompt_tokens"] == 128
        assert (usage["usage_unit"], usage["usage_quantity"]) == ("audio_tokens", 1200)

    async def test_retired_model_is_recorded_as_the_model_that_was_called(self):
        """The service calls the default model instead of tts-1-hd, so tts-1-hd's price is wrong."""
        context = await _record(_openai_service(SPEECH_USAGE), model="tts-1-hd")
        assert context.runtime_model_name == "gpt-realtime-2.1-mini"
        assert context.metadata["usage"]["cost_usd"] == SPEECH_COST

    @pytest.mark.parametrize("usage", [
        None,
        # Without the audio count the speech would be priced at the text rate.
        {"total_tokens": 1720, "input_tokens": 300, "output_tokens": 1420},
    ])
    async def test_missing_token_counts_stay_unpriced(self, usage):
        usage = (await _record(_openai_service(usage))).metadata["usage"]
        assert usage["cost_usd"] is None
        assert usage["pricing_source"] == "unpriced"
        assert (usage["usage_unit"], usage["usage_quantity"]) == ("characters", 13)

    async def test_openai_speech_endpoint_is_still_priced_per_character(self):
        service = _openai_service(None)
        service._resolve_tts_model = lambda model: model  # as on an OpenAI-compatible server
        usage = (await _record(service, model="tts-1", message="a" * 1000)).metadata["usage"]
        assert usage["cost_usd"] == 0.015  # 1,000 * $15 per 1M characters
        assert "usage_sink" not in service.client.audio.speech.create.call_args.kwargs

    async def test_other_provider_gets_no_new_argument(self):
        class Strict:
            tts_model = "eleven_multilingual_v2"

            async def text_to_speech(self, text, voice=None, format=None):
                return b"\x01\x00"

        usage = (await _record(Strict(), provider="elevenlabs", message="a" * 1000)).metadata["usage"]
        assert usage["cost_usd"] == 0.03  # 1,000 * $30 per 1M characters
        assert usage["usage_unit"] == "characters"
