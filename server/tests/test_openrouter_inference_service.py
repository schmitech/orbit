"""Unit tests for OpenRouter request preparation and failure diagnostics."""

import pytest
from ai_services.implementations.inference.openrouter_inference_service import OpenRouterInferenceService


@pytest.fixture
def service():
    svc = OpenRouterInferenceService.__new__(OpenRouterInferenceService)
    svc.model = "google/gemma-test"
    svc.temperature = 0.1
    svc.max_tokens = 1024
    svc.top_p = 0.8
    return svc


@pytest.mark.unit
def test_prepare_params_drops_empty_messages(service):
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None},
        {"role": "assistant", "content": "   "},
        {"role": "assistant", "content": []},
        {"role": "user", "content": "again"},
    ]
    params = service._prepare_params("ignored", {"messages": messages})
    assert params["messages"] == [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "hi"},
        {"role": "user", "content": "again"},
    ]


@pytest.mark.unit
def test_prepare_params_keeps_multimodal_content(service):
    parts = [{"type": "text", "text": "what is this?"}, {"type": "image_url", "image_url": {"url": "x"}}]
    params = service._prepare_params("ignored", {"messages": [{"role": "user", "content": parts}]})
    assert params["messages"] == [{"role": "user", "content": parts}]


@pytest.mark.unit
def test_prepare_params_filters_empty_text_parts(service):
    image = {"type": "image_url", "image_url": {"url": "x"}}
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "  "}, image]},
        {"role": "user", "content": [{"type": "text", "text": ""}, {"type": "text"}]},
    ]
    params = service._prepare_params("ignored", {"messages": messages})
    assert params["messages"] == [{"role": "user", "content": [image]}]


@pytest.mark.unit
def test_prepare_params_falls_back_to_prompt_when_all_messages_empty(service):
    messages = [{"role": "assistant", "content": ""}, {"role": "user", "content": None}]
    params = service._prepare_params("hello", {"messages": messages})
    assert params["messages"] == [{"role": "user", "content": "hello"}]


@pytest.mark.unit
@pytest.mark.parametrize("prompt", ["", "   ", None])
def test_prepare_params_rejects_request_with_no_usable_input(service, prompt):
    with pytest.raises(ValueError):
        service._prepare_params(prompt, {"messages": [{"role": "user", "content": ""}]})


@pytest.mark.unit
def test_prepare_params_uses_prompt_when_no_messages(service):
    params = service._prepare_params("hello", {})
    assert params["messages"] == [{"role": "user", "content": "hello"}]


@pytest.mark.unit
@pytest.mark.parametrize("prompt", ["", "   ", None])
def test_prepare_params_rejects_blank_prompt_without_messages(service, prompt):
    with pytest.raises(ValueError):
        service._prepare_params(prompt, {})


@pytest.mark.unit
def test_summarize_request_omits_content(service):
    params = service._prepare_params("ignored", {
        "messages": [
            {"role": "system", "content": "secret system prompt"},
            {"role": "user", "content": [{"type": "text", "text": "secret"}, {"type": "image_url"}]},
        ],
        "web_search": True,
    })
    params["stream"] = True
    summary = service._summarize_request(params)
    assert "secret" not in summary
    assert "model=google/gemma-test max_tokens=1024" in summary
    assert "system:str[20]" in summary
    assert "user:list['text', 'image_url']" in summary
    assert "extra_params=['plugins', 'stream']" in summary


@pytest.mark.unit
def test_summarize_request_handles_missing_params(service):
    assert service._summarize_request(None) == "unavailable"
