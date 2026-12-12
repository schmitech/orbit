import ipaddress
import logging
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from utils.ip_utils import extract_ip, parse_ip, parse_trusted_networks

logger = logging.getLogger(__name__)

_LOCALHOST_NAMES = {"localhost", "127.0.0.1", "::1"}


def _host_is_allowed(value: str, extra_hosts: set) -> bool:
    if not value:
        return False
    host = value.split(":", 1)[0].strip("[]")
    if host in _LOCALHOST_NAMES:
        return True
    try:
        if ipaddress.ip_address(host).is_loopback:
            return True
    except ValueError:
        pass
    return host in extra_hosts


def _client_ip_is_allowed(ip: str, allowed_networks: list[Any]) -> bool:
    if ip == "localhost":  # extract_ip's normalized form of any loopback address
        return True
    addr = parse_ip(ip)
    if addr is None:
        return False
    return addr.is_loopback or any(addr in net for net in allowed_networks)


_FORWARDING_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")


class MCPHostValidationMiddleware(BaseHTTPMiddleware):
    """
    Restricts the /mcp mount by client IP and validates its Host/Origin headers.

    The client IP check is the access control: only loopback callers, or
    callers inside security.mcp.allowed_client_networks, may reach /mcp. The
    Host header is client-controlled, so it can never stand in for this check
    (GHSA-4jqg-h6hg-7wgv). The client IP is resolved the same way as the rate
    limiter and admin IP allowlist, so proxy headers are honored only from
    security.rate_limiting.trusted_proxies. A request that carries forwarding
    headers is rejected unless a trusted proxy supplied a usable client address
    in them: otherwise it was relayed by a proxy (often on loopback) whose
    original caller cannot be verified, and the peer address would stand in
    for that caller.

    The Host/Origin check below is the DNS rebinding defence, which the IP
    check alone cannot provide because a rebinding browser connects from loopback.

    The /mcp mount bypasses ORBIT's normal API-key auth, so without this check
    a malicious webpage could use DNS rebinding (pointing a public hostname at
    127.0.0.1) to drive a user's locally-running ORBIT instance through their
    browser. See: https://github.com/modelcontextprotocol/typescript-sdk/security/advisories/GHSA-w48q-cv73-mx4w
    """

    def __init__(
        self,
        app,
        allowed_hosts: Iterable[str] | None = None,
        allowed_client_networks: Iterable[str] | None = None,
        trust_proxy: bool = False,
        trusted_proxies: Iterable[str] | None = None,
    ):
        super().__init__(app)
        self._extra_hosts = {h.split(":", 1)[0] for h in (allowed_hosts or []) if h and h != "*"}
        self._allowed_networks = parse_trusted_networks(list(allowed_client_networks or []))
        self._trust_proxy = trust_proxy
        self._trusted_proxies = parse_trusted_networks(list(trusted_proxies or []))

    async def dispatch(self, request: Request, call_next):
        if not request.url.path.startswith("/mcp"):
            return await call_next(request)

        ip, ip_metadata = extract_ip(request, trust_proxy=self._trust_proxy, trusted_networks=self._trusted_proxies)
        if any(h in request.headers for h in _FORWARDING_HEADERS) and ip_metadata["source"] != "proxy":
            logger.warning("Rejected /mcp request relayed without a verifiable client address (peer %s)", request.client)
            return PlainTextResponse("Forbidden", status_code=403)

        if not _client_ip_is_allowed(ip, self._allowed_networks):
            logger.warning("Rejected /mcp request from disallowed client IP %s", ip)
            return PlainTextResponse("Forbidden", status_code=403)

        if not _host_is_allowed(request.headers.get("host", ""), self._extra_hosts):
            return PlainTextResponse("Invalid Host header", status_code=400)

        origin = request.headers.get("origin")
        if origin:
            origin_host = urlparse(origin).hostname or ""
            if not _host_is_allowed(origin_host, self._extra_hosts):
                return PlainTextResponse("Invalid Origin header", status_code=400)

        return await call_next(request)
