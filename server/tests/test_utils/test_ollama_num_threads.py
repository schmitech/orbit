"""num_threads must reach Ollama (as `num_thread`) on every request to a model.

Ollama reloads a model when its thread count changes, so warm-up, chat and
vision requests all have to send the same value.
"""
import os
import sys

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from ai_services.implementations.inference.ollama_inference_service import OllamaInferenceService
from ai_services.implementations.vision.ollama_vision_service import OllamaVisionService

PNG = b"\x89PNG\r\n\x1a\n"
MESSAGES = [{"role": "user", "content": "hi"}]


@pytest.fixture
async def ollama():
    """A stand-in Ollama server that records the generation requests it gets."""
    requests = []

    async def handle(request):
        requests.append(await request.json())
        return web.json_response({"message": {"content": "ok"}, "response": "ok", "done": True})

    async def running_models(_request):
        return web.json_response({"models": []})

    app = web.Application()
    app.router.add_get("/api/ps", running_models)
    app.router.add_post("/api/chat", handle)
    app.router.add_post("/api/generate", handle)
    server = TestServer(app)
    await server.start_server()
    yield str(server.make_url("")).rstrip("/"), requests
    await server.close()


async def _exercise(base_url, extra):
    provider = {"enabled": True, "base_url": base_url, "model": "m", **extra}
    inference = OllamaInferenceService({"inference": {"ollama": dict(provider)}})
    vision = OllamaVisionService({"visions": {"ollama": dict(provider)}})
    vision._image_to_base64 = lambda _image: "aW1n"
    try:
        await inference.generate("hi")
        await inference.generate("hi", messages=MESSAGES)
        assert [c async for c in inference.generate_stream("hi")] == ["ok"]
        assert [c async for c in inference.generate_stream("hi", messages=MESSAGES)] == ["ok"]
        await inference.generate_with_tools(MESSAGES, [])
        await vision.analyze_image(PNG)
        await vision.multimodal_inference(PNG, "hi")
    finally:
        await inference.close()
        await vision.close()


@pytest.mark.asyncio
async def test_num_threads_sent_on_every_request(ollama):
    base_url, requests = ollama
    await _exercise(base_url, {"num_threads": 6})

    # 7 calls above plus one warm-up per service
    assert len(requests) == 9
    assert [r["options"].get("num_thread") for r in requests] == [6] * 9


@pytest.mark.asyncio
async def test_num_thread_omitted_when_not_configured(ollama):
    base_url, requests = ollama
    await _exercise(base_url, {})

    assert len(requests) == 9
    assert all("num_thread" not in r["options"] for r in requests)
