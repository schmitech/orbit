"""
Notification Transports
=======================

The `notifications.transports` section of config/notifications.yaml, and sending
through it. Webhook is the only type; another one needs settings and a `send`
method like WebhookTransport's.

A webhook request is only made to an address that was checked: private ones need
`allow_private_network`, and cloud metadata services and `security.ssrf_denylist`
are always refused. Redirects are not followed, and neither the url, the secret
nor the receiver's answer ever appears in an error or a log.
"""

import hashlib
import hmac
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any

import aiohttp
import httpx
import yarl
from aiohttp.resolver import ThreadedResolver

# Where config_manager lists the names that occur more than once under
# `notifications` in the YAML file, because the parsed mapping keeps only the last.
DUPLICATE_KEYS = "_duplicate_keys"

_WEBHOOK_KEYS = {"type", "url", "signing_secret", "timeout_seconds", "max_attempts", "allow_insecure_http", "allow_private_network"}
# Text is accepted because ${VAR} always resolves to text.
_BOOLEANS = {**dict.fromkeys(("true", "yes", "y", "1", "on"), True), **dict.fromkeys(("false", "no", "n", "0", "off"), False)}
_HOST_LABEL = re.compile(r"(?!-)[A-Za-z0-9_-]{1,63}(?<!-)")
# "2130706433", "127.1" and "0x7f.1" are other ways to write 127.0.0.1.
_NUMERIC_LABEL = re.compile(r"[0-9]+|0[xX][0-9a-fA-F]*")
_MIN_SECRET_LENGTH = 16

_Address = ipaddress.IPv4Address | ipaddress.IPv6Address
_Network = ipaddress.IPv4Network | ipaddress.IPv6Network
# Link-local, where cloud metadata services live, and the ones that live elsewhere.
_NEVER_ALLOWED = tuple(ipaddress.ip_network(network) for network in (
    "169.254.0.0/16", "fe80::/10", "100.100.100.200/32", "fd00:ec2::254/128",
))
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


@dataclass(frozen=True)
class WebhookSettings:
    id: str
    # Not in repr(), so they can't reach a log: webhook URLs often contain a token.
    url: str = field(repr=False)
    signing_secret: str = field(repr=False)
    timeout_seconds: float
    max_attempts: int
    allow_private_network: bool = False
    denylist: tuple[_Network, ...] = ()


def bounded_number(value: Any, where: str, low: int, high: int, whole: bool = False) -> float:
    """A number from low to high; text is accepted because ${VAR} always resolves to text."""
    try:
        number = Decimal("NaN" if isinstance(value, bool) else str(value).strip())
    except InvalidOperation:
        number = Decimal("NaN")
    if not number.is_finite() or not low <= number <= high or (whole and number % 1):
        raise ValueError(f"{where} must be a {'whole ' if whole else ''}number from {low} to {high}.")
    return int(number) if whole else float(number)


def _is_valid_url(url: Any, schemes: tuple[str, ...]) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parts = httpx.URL(url.strip())
    except httpx.InvalidURL:
        return False
    if parts.scheme not in schemes or (parts.port is not None and not 0 < parts.port < 65536):
        return False
    # httpx escapes characters that a host name can't have instead of refusing them.
    host = parts.raw_host.decode("ascii")
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        name = host.removesuffix(".")
        labels = name.split(".")
        return (
            len(name) <= 253
            and all(_HOST_LABEL.fullmatch(label) for label in labels)
            and not _NUMERIC_LABEL.fullmatch(labels[-1])
        )


def _parse_boolean(settings: dict[str, Any], key: str, where: str) -> bool:
    value = _BOOLEANS.get(str(settings.get(key, False)).strip().lower())
    if value is None:
        raise ValueError(f"{where}: {key} must be true or false.")
    return value


def _parse_denylist(config: dict[str, Any]) -> tuple[_Network, ...]:
    security = config.get("security", {})
    if not isinstance(security, dict):
        raise ValueError("security must be a mapping.")
    # Only a missing section or setting means no networks: `false` or an empty value is a mistake.
    entries = security.get("ssrf_denylist", [])
    try:
        # ip_network() would also take a number, as an address.
        if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
            raise ValueError
        return tuple(ipaddress.ip_network(entry, strict=False) for entry in entries)
    except ValueError:
        raise ValueError("security.ssrf_denylist must be a list of networks, e.g. [10.0.0.0/8].") from None


def _literal_address(url: str) -> _Address | None:
    """The address in a url without a host name. Parsed like aiohttp does, which connects to it."""
    try:
        return ipaddress.ip_address(yarl.URL(url).host or "")
    except ValueError:
        return None


def is_allowed_address(address: _Address, settings: WebhookSettings) -> bool:
    # An IPv6 address can carry the IPv4 address that is really reached.
    addresses = [address]
    if isinstance(address, ipaddress.IPv6Address):
        inner = address.ipv4_mapped or address.sixtofour
        if address in _NAT64:
            inner = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if inner:
            addresses.append(inner)
    for candidate in addresses:
        if any(candidate in network for network in (*_NEVER_ALLOWED, *settings.denylist)):
            return False
        if candidate.is_multicast or candidate.is_unspecified:
            return False
    # The IPv4 address decides when there is one: ::ffff:8.8.8.8 is public.
    return settings.allow_private_network or addresses[-1].is_global


def parse_transport(config: dict[str, Any], transport_id: str) -> WebhookSettings:
    """Return the settings of one transport.

    Raises ValueError, naming the transport and the setting but never the value
    of its url or secret.
    """
    section = config.get("notifications") or {}
    transports = (section.get("transports") or {}) if isinstance(section, dict) else None
    if not isinstance(transports, dict):
        raise ValueError("notifications.transports must be a mapping of names to transports.")
    where = f"notification transport '{transport_id}'"
    if section.get(DUPLICATE_KEYS):
        raise ValueError(f"notifications: defined more than once: {', '.join(section[DUPLICATE_KEYS])}.")
    if transport_id not in transports:
        raise ValueError(f"{where} is not defined in notifications.transports.")
    settings = transports[transport_id]
    if not isinstance(settings, dict):
        raise ValueError(f"{where} must be a mapping.")

    if settings.get("type") != "webhook":
        raise ValueError(f"{where}: type must be webhook.")
    for key in settings:
        if key not in _WEBHOOK_KEYS:
            raise ValueError(f"{where}: unknown setting '{key}'. Use: {', '.join(sorted(_WEBHOOK_KEYS))}.")

    insecure = _parse_boolean(settings, "allow_insecure_http", where)
    url = settings.get("url")
    if not _is_valid_url(url, ("https", "http") if insecure else ("https",)):
        raise ValueError(
            f"{where}: url must be a complete https:// address"
            + (" or http:// address." if insecure else ". Set allow_insecure_http: true to allow http://.")
        )
    secret = settings.get("signing_secret")
    if not isinstance(secret, str) or not secret.strip():
        raise ValueError(f"{where}: signing_secret must be non-empty text. Check that its environment variable is set.")
    if len(secret) < _MIN_SECRET_LENGTH:
        raise ValueError(f"{where}: signing_secret must have at least {_MIN_SECRET_LENGTH} characters.")

    webhook = WebhookSettings(
        id=transport_id,
        url=url.strip(),
        signing_secret=secret,
        timeout_seconds=bounded_number(settings.get("timeout_seconds", 10), f"{where}: timeout_seconds", 1, 60),
        max_attempts=bounded_number(settings.get("max_attempts", 5), f"{where}: max_attempts", 1, 20, whole=True),
        allow_private_network=_parse_boolean(settings, "allow_private_network", where),
        denylist=_parse_denylist(config),
    )
    # A host name is checked when it is used, because its address can change.
    address = _literal_address(webhook.url)
    if address and not is_allowed_address(address, webhook):
        raise ValueError(
            f"{where}: url has an address that is not allowed. Private addresses need allow_private_network: true; "
            "cloud metadata addresses and security.ssrf_denylist are always refused."
        )
    return webhook


class AddressNotAllowed(Exception):
    """The host name resolved to an address that must not be contacted."""


class _CheckedResolver(ThreadedResolver):
    """Checks the very addresses that aiohttp connects to next, so a DNS answer
    can't change between the check and the connection."""

    def __init__(self, settings: WebhookSettings):
        super().__init__()
        self._settings = settings

    async def resolve(self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET) -> list[Any]:
        results = await super().resolve(host, port, family)
        if not all(is_allowed_address(ipaddress.ip_address(result["host"]), self._settings) for result in results):
            raise AddressNotAllowed
        return results


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """The time is signed too, so a receiver can refuse an old request that is sent again."""
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class SendResult:
    """`error` is None on success. It is safe to store and log."""
    status: int | None = None
    error: str | None = None
    can_retry: bool = False
    retry_after_seconds: float = 0


def _retry_after(value: str | None, now: datetime) -> float:
    """Seconds from a Retry-After header: a whole number or a date. 0 when absent or invalid."""
    if not value:
        return 0
    if re.fullmatch(r"[0-9]{1,9}", value.strip()):
        return int(value)
    try:
        moment = parsedate_to_datetime(value)
        return max(0.0, (moment.replace(tzinfo=moment.tzinfo or UTC) - now).total_seconds())
    except (ValueError, OverflowError):
        return 0


class WebhookTransport:

    def __init__(self, settings: WebhookSettings):
        self.settings = settings

    async def send(self, delivery_id: str, payload: str, now: datetime) -> SendResult:
        """POST the payload once. Never raises for a network problem."""
        settings = self.settings
        address = _literal_address(settings.url)
        if address and not is_allowed_address(address, settings):
            return SendResult(error="address not allowed")
        body = payload.encode()
        timestamp = str(int(now.timestamp()))
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "ORBIT-Webhook",
            "Idempotency-Key": delivery_id,
            "X-Orbit-Timestamp": timestamp,
            "X-Orbit-Signature": sign(settings.signing_secret, timestamp, body),
        }
        try:
            # A session per request: no cookies, connections or DNS answers are kept.
            # trust_env=False, so that no proxy connects to an unchecked address.
            async with (
                aiohttp.ClientSession(
                    connector=aiohttp.TCPConnector(resolver=_CheckedResolver(settings), use_dns_cache=False),
                    timeout=aiohttp.ClientTimeout(total=settings.timeout_seconds),
                    cookie_jar=aiohttp.DummyCookieJar(),
                    trust_env=False,
                ) as session,
                session.post(settings.url, data=body, headers=headers, allow_redirects=False) as response,
            ):
                # The body is not read: it could be endless, and an error page could repeat the url.
                status = response.status
                retry_after = _retry_after(response.headers.get("Retry-After"), now)
        except AddressNotAllowed:
            return SendResult(error="host name resolved to an address that is not allowed", can_retry=True)
        except aiohttp.InvalidURL:
            return SendResult(error="invalid url")
        except TimeoutError:
            return SendResult(error="timeout", can_retry=True)
        except (aiohttp.ClientError, OSError, ValueError) as e:
            # Only the type: the message can contain the host or the url.
            return SendResult(error=f"request failed: {type(e).__name__}", can_retry=True)
        if 200 <= status < 300:
            return SendResult(status=status)
        return SendResult(
            status=status, error=f"HTTP {status}",
            can_retry=status in (408, 429) or 500 <= status < 600, retry_after_seconds=retry_after,
        )
