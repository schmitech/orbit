"""
Alert Dispatcher
================

Sends the stored alerts that are due and records what happened. Nothing runs it
yet; see docs/roadmap/cost-alerts-and-notifications.md.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from services.alert_delivery_store import AlertDeliveryStore, Delivery
from services.notification_transports import SendResult, WebhookTransport

logger = logging.getLogger(__name__)

_FIRST_RETRY_SECONDS = 30
_LONGEST_RETRY_SECONDS = 3600
# Time to store the result after the longest possible attempt.
_LEASE_MARGIN = timedelta(seconds=60)


def retry_delay(attempt: int, retry_after_seconds: float) -> timedelta:
    """30 seconds, doubled after every attempt, or what the receiver asked for if longer. At most an hour."""
    seconds = max(_FIRST_RETRY_SECONDS * 2 ** (attempt - 1), retry_after_seconds)
    return timedelta(seconds=min(seconds, _LONGEST_RETRY_SECONDS))


class AlertDispatcher:

    def __init__(
        self,
        store: AlertDeliveryStore,
        transports: dict[str, WebhookTransport],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._store = store
        self._transports = transports
        self._now = now
        longest = max((transport.settings.timeout_seconds for transport in transports.values()), default=0)
        self._lease = timedelta(seconds=longest) + _LEASE_MARGIN

    async def send_due(self) -> int:
        """Send every alert that is due, one after another; return how many were claimed.

        Raises DatabaseOperationError when the store fails. An alert that was sent
        but couldn't be marked is sent again later, with the same Idempotency-Key.
        """
        claimed = 0
        while delivery := await self._store.claim(self._now(), self._lease):
            claimed += 1
            await self._send(delivery)
        return claimed

    async def _send(self, delivery: Delivery) -> None:
        transport = self._transports.get(delivery.transport)
        if transport is None:
            result = SendResult(error="transport is no longer configured")
        elif delivery.attempt > transport.settings.max_attempts:
            # Only when the worker of the last attempt crashed.
            result = SendResult(error="no attempts left")
        else:
            result = await transport.send(delivery.id, delivery.payload, self._now())

        now = self._now()
        if result.error is None:
            if not await self._store.mark_delivered(delivery, result.status, now):
                self._log_lost_lease(delivery, "delivered")
                return
            logger.info("Cost alert %s delivered through '%s'", delivery.id, delivery.transport)
            return
        retry_at = None
        if result.can_retry and delivery.attempt < transport.settings.max_attempts:
            retry_at = now + retry_delay(delivery.attempt, result.retry_after_seconds)
        if not await self._store.mark_failed(
            delivery, result.error, now, response_status=result.status, retry_at=retry_at,
        ):
            self._log_lost_lease(delivery, result.error)
            return
        logger.log(
            logging.WARNING if retry_at else logging.ERROR,
            "Cost alert %s through '%s' failed on attempt %d (%s); %s",
            delivery.id, delivery.transport, delivery.attempt, result.error,
            f"next attempt at {retry_at.isoformat()}" if retry_at else "giving up",
        )

    @staticmethod
    def _log_lost_lease(delivery: Delivery, result: str) -> None:
        logger.warning(
            "Cost alert %s through '%s': the lease of attempt %d ended before its result (%s) was stored; "
            "another worker has taken it over",
            delivery.id, delivery.transport, delivery.attempt, result,
        )
