"""
Notification Transports
=======================

Settings of the `notifications.transports` section of config/notifications.yaml.
Webhook is the only type. Sending is not built yet; see
docs/roadmap/cost-alerts-and-notifications.md.
"""

import ipaddress
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

# Where config_manager lists the names that occur more than once under
# `notifications` in the YAML file, because the parsed mapping keeps only the last.
DUPLICATE_KEYS = "_duplicate_keys"

_WEBHOOK_KEYS = {"type", "url", "signing_secret", "timeout_seconds", "max_attempts", "allow_insecure_http"}
# Text is accepted because ${VAR} always resolves to text.
_BOOLEANS = {**dict.fromkeys(("true", "yes", "y", "1", "on"), True), **dict.fromkeys(("false", "no", "n", "0", "off"), False)}
_HOST_LABEL = re.compile(r"(?!-)[A-Za-z0-9_-]{1,63}(?<!-)")


@dataclass(frozen=True)
class WebhookSettings:
    id: str
    # Not in repr(), so they can't reach a log: webhook URLs often contain a token.
    url: str = field(repr=False)
    signing_secret: str = field(repr=False)
    timeout_seconds: float
    max_attempts: int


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
        return len(name) <= 253 and all(_HOST_LABEL.fullmatch(label) for label in name.split("."))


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

    insecure = _BOOLEANS.get(str(settings.get("allow_insecure_http", False)).strip().lower())
    if insecure is None:
        raise ValueError(f"{where}: allow_insecure_http must be true or false.")
    url = settings.get("url")
    if not _is_valid_url(url, ("https", "http") if insecure else ("https",)):
        raise ValueError(
            f"{where}: url must be a complete https:// address"
            + (" or http:// address." if insecure else ". Set allow_insecure_http: true to allow http://.")
        )
    secret = settings.get("signing_secret")
    if not isinstance(secret, str) or not secret.strip():
        raise ValueError(f"{where}: signing_secret must be non-empty text. Check that its environment variable is set.")

    return WebhookSettings(
        id=transport_id,
        url=url.strip(),
        signing_secret=secret,
        timeout_seconds=bounded_number(settings.get("timeout_seconds", 10), f"{where}: timeout_seconds", 1, 60),
        max_attempts=bounded_number(settings.get("max_attempts", 5), f"{where}: max_attempts", 1, 20, whole=True),
    )
