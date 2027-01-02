"""A retried Ollama request must be the same request as the first one."""
import os
import sys

from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from ai_services.implementations.inference.ollama_inference_service import OllamaInferenceService


async def test_retry_sends_the_same_chat_request():
    requests = []

    async def handle(request):
        requests.append((request.path, await request.json()))
        if len(requests) == 1:
            return web.Response(status=503, text="Service Unavailable")
        return web.json_response({"message": {"content": "ok"}, "response": "ok", "done": True})

    app = web.Application()
    app.router.add_post("/api/{endpoint}", handle)
    server = TestServer(app)
    await server.start_server()
    service = OllamaInferenceService({"inference": {"ollama": {
        "base_url": str(server.make_url("")).rstrip("/"), "model": "m", "retry": {"initial_wait_ms": 1},
    }}})
    service.initialized = True  # skip the warm-up
    messages = [{"role": "system", "content": "Be brief"}, {"role": "user", "content": "hi"}]
    try:
        await service.generate("hi", messages=messages, temperature=0.9)
    finally:
        await service.close()
        await server.close()

    assert len(requests) == 2
    assert requests[1] == requests[0]
    assert requests[1][0] == "/api/chat"
    assert requests[1][1]["messages"] == messages
