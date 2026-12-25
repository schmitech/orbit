"""The chat endpoints, and the MCP tool generated from them, accept an effort level."""

import pytest
from fastapi.testclient import TestClient
from fastmcp import FastMCP

from tests.test_routes.test_chat_client_ip import _build_app


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("path, fields, expected", [
    ("/v1/chat", {"effort": "high"}, "high"),
    ("/v1/chat", {}, None),
    ("/v1/chat/completions", {"reasoning_effort": "low"}, "low"),
    ("/v1/chat/completions", {"effort": "high"}, "high"),
    ("/v1/chat/completions", {"effort": "high", "reasoning_effort": "low"}, "high"),
    ("/v1/chat/completions", {}, None),
])
def test_effort_reaches_the_chat_service(path, fields, expected, stream):
    app, chat_service = _build_app({})
    calls = []

    async def _no_events(**kwargs):
        calls.append(kwargs)
        return
        yield

    chat_service.process_chat_stream = chat_service.process_chat_stream_events = _no_events
    response = TestClient(app).post(
        path, json={"messages": [{"role": "user", "content": "hi"}], "stream": stream, **fields}
    )

    assert response.status_code == 200
    kwargs = calls[0] if stream else chat_service.process_chat.await_args.kwargs
    assert kwargs["requested_effort"] == expected


@pytest.mark.asyncio
async def test_mcp_chat_tool_exposes_effort():
    app, _ = _build_app({})
    tools = await FastMCP.from_fastapi(app, name="ORBIT").list_tools()
    chat = next(t for t in tools if t.name == "chat")
    assert "effort" in chat.parameters["properties"]
    assert "effort" not in chat.parameters.get("required", [])
