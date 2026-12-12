"""
Applies X-Forwarded-Proto from trusted proxies to the request scheme.

ORBIT's launcher runs Uvicorn with proxy_headers=False so request.client
stays the real socket peer (see InferenceServer.run). That also turns off
Uvicorn's X-Forwarded-Proto handling, which TLS-terminating proxies rely on
for request.url.scheme / request.base_url (Secure admin cookies, SSO
redirect URIs). This restores only the scheme, never the client address.

Trusted peers are loopback (what Uvicorn trusted by default) plus
security.rate_limiting.trusted_proxies when trust_proxy_headers is on.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send
from utils.ip_utils import parse_ip, parse_trusted_networks

_VALID_PROTOS = {"http", "https", "ws", "wss"}


class ForwardedProtoMiddleware:
    def __init__(self, app: ASGIApp, trust_proxy: bool = False, trusted_proxies: Iterable[str] | None = None):
        self.app = app
        self._trusted: list[Any] = parse_trusted_networks(list(trusted_proxies or [])) if trust_proxy else []

    def _peer_is_trusted(self, scope: Scope) -> bool:
        client = scope.get("client")
        if not client:
            return False
        addr = parse_ip(client[0])
        if addr is None:
            return False
        return addr.is_loopback or any(addr in net for net in self._trusted)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and self._peer_is_trusted(scope):
            for name, value in scope["headers"]:
                if name == b"x-forwarded-proto":
                    proto = value.decode("latin1").split(",")[-1].strip().lower()
                    if proto in _VALID_PROTOS:
                        scope["scheme"] = proto.replace("http", "ws") if scope["type"] == "websocket" else proto
                    break
        await self.app(scope, receive, send)
