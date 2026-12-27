"""
Cost Alert Scheduler
====================

The background tasks of cost alerts: one compares the budgets with their spend
and stores an alert for every threshold passed, the other sends stored alerts.
They are separate so that a slow webhook never delays the comparison, and a long
evaluation interval never delays a retry.

Every worker process runs both. AlertDeliveryStore makes sure that each alert is
stored once and sent by one worker at a time.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from services.alert_delivery_store import AlertDeliveryStore
from services.alert_dispatcher import AlertDispatcher
from services.cost_alert_service import CostAlertService, CostBudget, alert_payload, budget_period
from services.metrics_service import get_metrics_service_instance

logger = logging.getLogger(__name__)

# Shorter than the first retry delay, so that retries are not much later than planned.
_SEND_INTERVAL_SECONDS = 15


class CostAlertScheduler:

    def __init__(
        self,
        service: CostAlertService,
        store: AlertDeliveryStore,
        dispatcher: AlertDispatcher,
        evaluation_interval_seconds: float,
        send_interval_seconds: float = _SEND_INTERVAL_SECONDS,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._service = service
        self._store = store
        self._dispatcher = dispatcher
        self._evaluation_interval = evaluation_interval_seconds
        self._send_interval = send_interval_seconds
        self._now = now
        # By budget id: the start of the current period, and of ended ones still to be checked.
        self._current: dict[str, datetime] = {}
        self._ended: dict[str, list[datetime]] = {}
        self._tasks: list[asyncio.Task] = []

    def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._repeat(self.evaluate, self._evaluation_interval)),
            asyncio.create_task(self._repeat(self._dispatcher.send_due, self._send_interval)),
        ]

    async def stop(self) -> None:
        """Stop both tasks. An alert being sent is released, so that it is sent again soon."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    @staticmethod
    async def _repeat(action: Callable[[], Awaitable[object]], seconds: float) -> None:
        while True:
            try:
                await action()
            except Exception:
                logger.exception("Cost alerts: a background check failed; trying again in %s seconds", seconds)
            await asyncio.sleep(seconds)

    async def evaluate(self) -> None:
        """Store an alert for every threshold that was passed and not alerted on yet."""
        for budget in self._service.budgets:
            if not budget.transports:
                continue
            now = self._now()
            current, _ = budget_period(budget, now)
            # A period that ended since the last check is checked once more, because
            # its last requests were not seen yet. It stays in the list until that worked.
            ended = self._ended.setdefault(budget.id, [])
            start = self._current.get(budget.id, current)
            while start < current:
                ended.append(start)
                _, start = budget_period(budget, start)
            self._current[budget.id] = current

            await self._check(budget, current, now)
            for start in list(ended):
                if await self._check(budget, start, now):
                    ended.remove(start)

    async def _check(self, budget: CostBudget, start: datetime, now: datetime) -> bool:
        succeeded = await self._store_alerts(budget, start, now)
        if metrics := get_metrics_service_instance():
            metrics.record_cost_budget_evaluation("ok" if succeeded else "error")
        return succeeded

    async def _store_alerts(self, budget: CostBudget, start: datetime, now: datetime) -> bool:
        """Store the alerts of the period that begins at `start`; return False when that failed."""
        try:
            result = await self._service.evaluate_budget(budget, start)
            if result["status"] != "ok":
                return False  # already logged
            passed = [limit for limit in budget.thresholds_percent if float(limit) in result["thresholds_passed"]]
            if not passed:
                return True
            payload = alert_payload(result, now.isoformat())
            for transport in budget.transports:
                if await self._store.enqueue(budget.id, budget.period, start, passed, transport, payload, now):
                    logger.info(
                        "Cost budget '%s' passed %s%% of its %s budget; alert stored for '%s'",
                        budget.id, passed[-1], budget.period, transport,
                    )
            return True
        except Exception:
            logger.exception("Could not store the alerts of cost budget '%s'", budget.id)
            return False
