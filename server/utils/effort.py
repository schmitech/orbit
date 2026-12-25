"""Validation of client-requested thinking-effort levels."""

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


def resolve_requested_effort(
    model_config: dict[str, Any],
    requested_effort: Optional[str],
    label: str,
    strict: bool = True,
) -> Optional[str]:
    """
    Resolve a client-requested effort level against a model's allowed_efforts list.

    Args:
        model_config: The matched allowed_models entry, or the adapter config when
            the adapter's default model handles the request
        requested_effort: Optional effort level from the request
        label: Name of the model or adapter, used in messages
        strict: Raise on a level that isn't allowed instead of ignoring it

    Returns:
        The level as spelled in allowed_efforts, or None for "no override": nothing
        was requested, or the model has no allowed_efforts list.

    Raises:
        ValueError: If strict and requested_effort isn't in allowed_efforts.
    """
    effort = (requested_effort or '').strip()
    if not effort:
        return None

    allowed = model_config.get('allowed_efforts') or []
    if not allowed:
        logger.debug(f"Ignoring requested effort '{effort}': no allowed_efforts for {label}")
        return None

    match = next((level for level in allowed if level.lower() == effort.lower()), None)
    if match is None:
        if strict:
            raise ValueError(f"Effort '{effort}' is not allowed for {label}. Allowed efforts: {allowed}")
        logger.debug(f"Ignoring requested effort '{effort}': not allowed for {label}")
    return match
