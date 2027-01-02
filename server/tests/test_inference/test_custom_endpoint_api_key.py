"""
Test which API key an OpenAI-compatible provider uses with a custom endpoint.
"""

import os
import sys

import pytest

server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(server_dir)

from ai_services.implementations.audio.openai_audio_service import OpenAIAudioService
from ai_services.implementations.inference.openai_inference_service import OpenAIInferenceService
from ai_services.implementations.inference.sglang_inference_service import SGLangInferenceService

CUSTOM_URL = "https://gateway.example/v1"
OPENAI_URL = "https://api.openai.com/v1"


def _inference(**provider_config) -> OpenAIInferenceService:
    return OpenAIInferenceService({"inference": {"openai": {"model": "test-model", **provider_config}}})


@pytest.fixture(autouse=True)
def openai_env_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "env-key")


@pytest.mark.parametrize("url_key", ["base_url", "api_base"])
def test_custom_endpoint_uses_its_configured_key(url_key):
    service = _inference(api_key="custom-key", **{url_key: CUSTOM_URL})

    assert service.client.api_key == "custom-key"
    assert str(service.client.base_url).rstrip("/") == CUSTOM_URL


def test_custom_endpoint_resolves_a_template_key(monkeypatch):
    monkeypatch.setenv("GATEWAY_API_KEY", "custom-key")

    assert _inference(api_key="${GATEWAY_API_KEY}", base_url=CUSTOM_URL).client.api_key == "custom-key"


@pytest.mark.parametrize("api_key", [None, "", "${UNSET_GATEWAY_API_KEY}"])
def test_custom_endpoint_without_a_key_falls_back_to_the_environment(monkeypatch, api_key):
    monkeypatch.delenv("UNSET_GATEWAY_API_KEY", raising=False)

    assert _inference(api_key=api_key, base_url=CUSTOM_URL).client.api_key == "env-key"


@pytest.mark.parametrize("url_config", [{}, {"api_base": OPENAI_URL}, {"base_url": f"{OPENAI_URL}/"}])
def test_default_endpoint_still_prefers_the_environment(url_config):
    assert _inference(api_key="config-key", **url_config).client.api_key == "env-key"


def test_audio_service_uses_the_custom_endpoint_key():
    provider_config = {"api_key": "custom-key", "api_base": CUSTOM_URL}
    service = OpenAIAudioService({
        "stt_providers": {"openai": provider_config},
        "tts_providers": {"openai": provider_config},
    })

    assert service.client.api_key == "custom-key"


def test_sglang_on_another_host_uses_its_configured_key(monkeypatch):
    monkeypatch.setenv("SGLANG_API_KEY", "env-key")
    service = SGLangInferenceService({
        "inference": {"sglang": {"model": "test-model", "host": "gpu.example", "api_key": "custom-key"}}
    })

    assert service.client.api_key == "custom-key"
