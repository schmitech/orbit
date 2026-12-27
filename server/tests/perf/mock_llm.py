#!/usr/bin/env python3
"""
Mock OpenAI-compatible LLM server for load testing ORBIT.

Replies with filler text at a fixed latency and token rate, so load tests are
free and repeatable and measure ORBIT rather than the LLM provider.

The default port matches ORBIT's `lmstudio` provider (config/inference.yaml).
To use it, enable that provider in the test server's config and point an
adapter at it with `inference_provider: "lmstudio"`.

Usage:
    python mock_llm.py
    python mock_llm.py --ttft 0.5 --tokens-per-second 40 --tokens 200
    python mock_llm.py --error-rate 0.05
"""

import argparse
import asyncio
import json
import random
import time

from aiohttp import web

WORDS = ["load ", "test ", "filler ", "text ", "from ", "the ", "mock ", "model "]


def create_app(ttft: float = 0.2, tokens_per_second: float = 50.0, tokens: int = 100,
               error_rate: float = 0.0) -> web.Application:
    async def list_models(_request: web.Request) -> web.Response:
        return web.json_response({"object": "list", "data": [{"id": "mock-llm", "object": "model"}]})

    async def chat_completions(request: web.Request) -> web.StreamResponse:
        start = time.monotonic()
        body = await request.json()

        async def wait_for_token(index: int):
            # Pace against the request start, so sleep overhead doesn't add up.
            await asyncio.sleep(max(0.0, start + ttft + index / tokens_per_second - time.monotonic()))

        if random.random() < error_rate:
            return web.json_response({"error": {"message": "Simulated failure", "type": "server_error"}}, status=500)

        prompt_tokens = sum(len(str(m.get("content", "")).split()) for m in body.get("messages", []))
        usage = {"prompt_tokens": prompt_tokens, "completion_tokens": tokens, "total_tokens": prompt_tokens + tokens}
        base = {"id": f"chatcmpl-mock-{time.time_ns()}", "created": int(time.time()),
                "model": body.get("model", "mock-llm")}

        if not body.get("stream"):
            await wait_for_token(tokens - 1)
            content = "".join(WORDS[i % len(WORDS)] for i in range(tokens))
            return web.json_response({
                **base, "object": "chat.completion", "usage": usage,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                             "finish_reason": "stop"}],
            })

        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
        await response.prepare(request)

        async def send(**fields):
            chunk = {**base, "object": "chat.completion.chunk", **fields}
            await response.write(f"data: {json.dumps(chunk)}\n\n".encode())

        for i in range(tokens):
            await wait_for_token(i)
            await send(choices=[{"index": 0, "delta": {"role": "assistant", "content": WORDS[i % len(WORDS)]},
                                 "finish_reason": None}])
        await send(choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])
        if (body.get("stream_options") or {}).get("include_usage"):
            await send(choices=[], usage=usage)
        await response.write(b"data: [DONE]\n\n")
        return response

    app = web.Application()
    app.router.add_get("/v1/models", list_models)
    app.router.add_post("/v1/chat/completions", chat_completions)
    return app


def main():
    parser = argparse.ArgumentParser(description="Mock OpenAI-compatible LLM server for load testing")
    parser.add_argument("--host", default="127.0.0.1", help="Address to listen on")
    parser.add_argument("--port", type=int, default=1234, help="Port to listen on")
    parser.add_argument("--ttft", type=float, default=0.2, help="Seconds before the first token")
    parser.add_argument("--tokens-per-second", type=float, default=50.0, help="Token rate after the first token")
    parser.add_argument("--tokens", type=int, default=100, help="Tokens per reply")
    parser.add_argument("--error-rate", type=float, default=0.0, help="Fraction of requests that return HTTP 500 (0-1)")
    args = parser.parse_args()
    if args.tokens_per_second <= 0 or args.tokens < 1:
        parser.error("--tokens-per-second must be above 0 and --tokens at least 1")

    print(f"Expected reply time: {args.ttft + (args.tokens - 1) / args.tokens_per_second:.2f}s "
          f"(first token at {args.ttft:.2f}s)")
    web.run_app(create_app(args.ttft, args.tokens_per_second, args.tokens, args.error_rate),
                host=args.host, port=args.port)


if __name__ == "__main__":
    main()
