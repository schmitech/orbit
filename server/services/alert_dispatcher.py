"""
Alert Dispatcher
================

Sends the stored alerts that are due and records what happened.
CostAlertScheduler calls it regularly.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from services.alert_delivery_store import AlertDeliveryStore, Delivery
from services.metrics_service import get_metrics_service_instance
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

        When cancelled, only a request to a receiver is cut short. Claiming and
        storing a result are completed first: otherwise the attempt would count
        without having been made, and the last one would be lost.
        """
        claimed = 0
        while delivery := await self._claim():
            claimed += 1
            await self._send(delivery)
        return claimed

    async def _claim(self) -> Delivery | None:
        claiming = asyncio.ensure_future(self._store.claim(self._now(), self._lease))
        try:
            return await asyncio.shield(claiming)
        except asyncio.CancelledError:
            if delivery := await self._finish(claiming):
                await self._finish(self._store.release(delivery, self._now()))
            raise

    @staticmethod
    async def _finish(work: Awaitable[Any]) -> Any:
        """Complete database work while being cancelled. An error is only logged:
        raised, it would replace the cancellation and the server would not stop."""
        try:
            return await work
        except Exception:
            logger.exception("Cost alerts: the database failed during shutdown; the alert is sent again later if needed")
            return None

    async def _send(self, delivery: Delivery) -> None:
        transport = self._transports.get(delivery.transport)
        if transport is None:
            result = SendResult(error="transport is no longer configured")
        elif delivery.attempt > transport.settings.max_attempts:
            # Only when the worker of the last attempt crashed.
            result = SendResult(error="no attempts left")
        else:
            try:
                result = await transport.send(delivery.id, delivery.payload, self._now())
            except asyncio.CancelledError:
                # The server is stopping: release the alert instead of waiting for the lease to end.
                await self._finish(self._store.release(delivery, self._now()))
                raise

        recording = asyncio.ensure_future(self._record(delivery, transport, result))
        try:
            await asyncio.shield(recording)
        except asyncio.CancelledError:
            await self._finish(recording)
            raise

    async def _record(self, delivery: Delivery, transport: WebhookTransport | None, result: SendResult) -> None:
        now = self._now()
        if result.error is None:
            if not await self._store.mark_delivered(delivery, result.status, now):
                self._log_lost_lease(delivery, "delivered")
                return
            self._count(delivery, "delivered")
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
        self._count(delivery, "retry" if retry_at else "dead")
        logger.log(
            logging.WARNING if retry_at else logging.ERROR,
            "Cost alert %s through '%s' failed on attempt %d (%s); %s",
            delivery.id, delivery.transport, delivery.attempt, result.error,
            f"next attempt at {retry_at.isoformat()}" if retry_at else "giving up",
        )

    @staticmethod
    def _count(delivery: Delivery, status: str) -> None:
        if metrics := get_metrics_service_instance():
            metrics.record_cost_alert_delivery(delivery.transport, status)

    def _log_lost_lease(self, delivery: Delivery, result: str) -> None:
        self._count(delivery, "lease_lost")
        logger.warning(
            "Cost alert %s through '%s': the lease of attempt %d ended before its result (%s) was stored; "
            "another worker has taken it over",
            delivery.id, delivery.transport, delivery.attempt, result,
        )
