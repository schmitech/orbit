"""Tests for ForwardedProtoMiddleware: X-Forwarded-Proto honored only from trusted peers."""

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from middleware.forwarded_proto_middleware import ForwardedProtoMiddleware


def _client(peer, **kwargs):
    app = FastAPI()
    app.add_middleware(ForwardedProtoMiddleware, **kwargs)

    @app.get("/scheme")
    async def scheme(request: Request):
        return {"scheme": request.url.scheme, "base_url": str(request.base_url), "client": request.client.host}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json({"scheme": websocket.url.scheme})
        await websocket.close()

    return TestClient(app, client=(peer, 50000))


def test_loopback_proxy_sets_https_and_keeps_socket_peer():
    with _client("127.0.0.1") as client:
        body = client.get("/scheme", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.9"}).json()

    assert body["scheme"] == "https"
    assert body["base_url"].startswith("https://")
    assert body["client"] == "127.0.0.1"


def test_untrusted_peer_cannot_set_scheme():
    with _client("203.0.113.7") as client:
        body = client.get("/scheme", headers={"X-Forwarded-Proto": "https"}).json()

    assert body["scheme"] == "http"


@pytest.mark.parametrize("trust_proxy,expected", [(True, "https"), (False, "http")])
def test_configured_trusted_proxy(trust_proxy, expected):
    with _client("10.0.0.1", trust_proxy=trust_proxy, trusted_proxies=["10.0.0.0/8"]) as client:
        body = client.get("/scheme", headers={"X-Forwarded-Proto": "https"}).json()

    assert body["scheme"] == expected


def test_invalid_value_ignored():
    with _client("127.0.0.1") as client:
        body = client.get("/scheme", headers={"X-Forwarded-Proto": "javascript"}).json()

    assert body["scheme"] == "http"


def test_websocket_maps_https_to_wss():
    with _client("127.0.0.1") as client, client.websocket_connect("/ws", headers={"X-Forwarded-Proto": "https"}) as ws:
        assert ws.receive_json()["scheme"] == "wss"


def test_mapped_ipv6_trusted_proxy_sets_scheme():
    with _client("::ffff:10.0.0.1", trust_proxy=True, trusted_proxies=["10.0.0.0/8"]) as client:
        body = client.get("/scheme", headers={"X-Forwarded-Proto": "https"}).json()

    assert body["scheme"] == "https"
