"""Shared request IP extraction helpers."""

from __future__ import annotations

import ipaddress
import logging
from typing import Any, Optional

from fastapi import Request

logger = logging.getLogger(__name__)


def _get_header(request: Request, name: str) -> Optional[str]:
    headers = request.headers
    value = headers.get(name)
    if value is not None:
        return value
    return headers.get(name.title())


def _get_forwarded_for(request: Request) -> str | None:
    """Every X-Forwarded-For field, joined in wire order into one chain.

    A proxy may append its own field rather than extend the caller's, so
    reading only the first field would miss the trusted end of the chain.
    """
    getlist = getattr(request.headers, "getlist", None)
    if getlist is None:  # plain mapping (e.g. tests' mock requests)
        return _get_header(request, "x-forwarded-for")
    fields = getlist("x-forwarded-for")
    return ", ".join(fields) if fields else None


def parse_ip(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IP, mapping IPv4-mapped IPv6 (::ffff:a.b.c.d) to IPv4; None if malformed.

    Use for every trust/allow comparison, so an address matches the same
    networks whichever form a dual-stack socket or proxy reported it in.
    """
    try:
        addr = ipaddress.ip_address(value or "")
    except ValueError:
        return None
    return getattr(addr, "ipv4_mapped", None) or addr


def parse_trusted_networks(proxies: list[str]) -> list[Any]:
    """Parse IP/CIDR strings into network objects for proxy trust validation."""
    networks = []
    for proxy in proxies:
        try:
            network = ipaddress.ip_network(proxy, strict=False)
        except ValueError as e:
            logger.warning(f"Invalid trusted proxy address '{proxy}': {e}")
            continue
        # Addresses are compared in IPv4 form (see parse_ip), so a CIDR inside
        # ::ffff:0:0/96 must be too, or it would never match.
        mapped = getattr(network.network_address, "ipv4_mapped", None)
        if mapped is not None and network.prefixlen >= 96:
            network = ipaddress.IPv4Network(f"{mapped}/{network.prefixlen - 96}")
        networks.append(network)
    return networks


def is_local_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
        return addr.is_private or addr.is_loopback
    except ValueError:
        return False


def _client_from_forwarded_chain(chain: str, trusted_networks: list[Any]) -> str:
    """Return the rightmost X-Forwarded-For entry that is not a trusted proxy.

    Proxies append to the chain, so only the entries on the right were added by
    infrastructure ORBIT trusts; anything to the left of the first untrusted
    hop is caller-supplied and must not be believed. Returns "" (unresolved)
    when every hop is trusted, since the leftmost entry may then be the
    caller's own value too.
    """
    entries = [e.strip() for e in chain.split(",") if e.strip()]
    for entry in reversed(entries):
        addr = parse_ip(entry)
        if addr is None:
            return entry
        if not any(addr in net for net in trusted_networks):
            return entry
    return ""


def extract_ip(
    request: Request,
    trust_proxy: bool = False,
    trusted_networks: Optional[list[Any]] = None,
) -> tuple[str, dict[str, Any]]:
    """Return (ip_address, ip_metadata) for a request.

    Proxy headers are only honored when trust_proxy=True and the direct
    connection is from a configured trusted network. Empty trusted networks
    deny proxy headers by default to prevent IP spoofing. X-Forwarded-For is
    read from the right, skipping trusted proxies, so a value the caller
    prepended is never taken as the client address.
    """
    direct_ip = request.client.host if request.client else None
    trusted_networks = trusted_networks or []

    forwarded = _get_forwarded_for(request)
    real_ip = _get_header(request, "x-real-ip")
    use_proxy_header = False
    proxy_header_value = forwarded or real_ip
    if proxy_header_value and trust_proxy and trusted_networks:
        addr = parse_ip(direct_ip)
        use_proxy_header = addr is not None and any(addr in net for net in trusted_networks)

    if use_proxy_header:
        raw = proxy_header_value
        if forwarded:
            clean = _client_from_forwarded_chain(forwarded, trusted_networks)
        else:
            clean = real_ip.strip()
        source = "proxy"
        # Header values are caller-influenced: only a well-formed IP may be used.
        if parse_ip(clean) is None:
            clean = ""
    else:
        clean = direct_ip or "unknown"
        raw = clean
        source = "direct"

    if not clean or clean == "unknown":
        return "unknown", {
            "address": "unknown",
            "type": "unknown",
            "isLocal": False,
            "source": "unknown",
            "originalValue": raw,
        }

    addr = parse_ip(clean)
    if addr is not None and addr.is_loopback:
        return "localhost", {
            "address": "localhost",
            "type": "local",
            "isLocal": True,
            "source": source,
            "originalValue": clean,
        }

    if addr is not None:
        # Serialize the parsed address: mapped IPv6 in any notation becomes IPv4.
        clean = str(addr)
        ip_type = f"ipv{addr.version}"
    else:  # non-IP socket peer (e.g. a test client name), passed through as-is
        ip_type = "ipv6" if ":" in clean else "ipv4"

    return clean, {
        "address": clean,
        "type": ip_type,
        "isLocal": is_local_ip(clean),
        "source": source,
        "originalValue": raw,
    }
