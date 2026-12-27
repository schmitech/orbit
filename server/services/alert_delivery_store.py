"""
Alert Delivery Store
====================

Remembers which budget thresholds were already alerted on, and which alerts are
still to be sent, in one table shared by all workers.

There is one row per rule, period, threshold and transport. Its id is derived
from those four, so inserting it is what makes a threshold alert happen once,
whichever worker or restart gets there first.

States: pending -> delivering -> delivered, retry (then delivering again) or
dead. A threshold passed together with a higher one is stored as coalesced: it
is never sent, because the alert of the higher one lists it.
"""

import hashlib
import json
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from services.database_service import DatabaseDuplicateKeyError, DatabaseOperationError, DatabaseService

COLLECTION = "cost_alert_deliveries"
_ERROR_LENGTH = 500


@dataclass(frozen=True)
class Delivery:
    """An alert claimed for sending. `attempt` counts from 1."""
    id: str
    transport: str
    payload: str
    attempt: int


def _to_text(moment: datetime) -> str:
    # Always UTC with six decimals, so that comparing the text compares the times
    # on every database.
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def delivery_id(rule_id: str, period: str, period_start: datetime, threshold: Decimal, transport: str) -> str:
    parts = [rule_id, period, _to_text(period_start), format(threshold.normalize(), "f"), transport]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


class AlertDeliveryStore:

    def __init__(self, database: DatabaseService):
        self._database = database

    async def enqueue(
        self,
        rule_id: str,
        period: str,
        period_start: datetime,
        thresholds_passed: list[Decimal],
        transport: str,
        payload: dict[str, Any],
        now: datetime,
    ) -> bool:
        """Store the thresholds passed so far; return whether an alert was added.

        Only the highest one becomes an alert, and only the first time. Its
        threshold and ids are added to the payload; `event_id` is the same for
        every transport. Raises DatabaseOperationError when a row can't be stored.
        """
        added = False
        highest = max(thresholds_passed, default=None)
        for threshold in sorted(thresholds_passed):
            row_id = delivery_id(rule_id, period, period_start, threshold, transport)
            if await self._database.find_one_strict(COLLECTION, {"_id": row_id}):
                continue
            is_alert = threshold == highest
            message = {
                **payload,
                "threshold_percent": float(threshold),
                "delivery_id": row_id,
                "event_id": delivery_id(rule_id, period, period_start, threshold, ""),
            }
            row = {
                "_id": row_id,
                "rule_id": rule_id,
                "period": period,
                "period_start": _to_text(period_start),
                "threshold_percent": float(threshold),
                "transport": transport,
                "state": "pending" if is_alert else "coalesced",
                "payload": json.dumps(message, allow_nan=False) if is_alert else None,
                "attempts": 0,
                "due_at": _to_text(now) if is_alert else None,
                "response_status": None,
                "error": None,
                "changed_at": _to_text(now),
            }
            # A duplicate means that another worker stored it since the check above.
            with suppress(DatabaseDuplicateKeyError):
                if await self._database.insert_one(COLLECTION, row) is None:
                    raise DatabaseOperationError(f"Could not store an alert of cost budget '{rule_id}'")
                added = added or is_alert
        return added

    async def claim(self, now: datetime, lease: timedelta) -> Delivery | None:
        """Take one alert that is due, or None. No other worker gets it during the lease.

        The lease must be longer than one attempt can take. If the worker
        crashes, the alert is due again when the lease ends.
        """
        row = await self._database.find_one_and_update(
            COLLECTION,
            {"state": {"$in": ["pending", "retry", "delivering"]}, "due_at": {"$lte": _to_text(now)}},
            {
                "$set": {"state": "delivering", "due_at": _to_text(now + lease), "changed_at": _to_text(now)},
                "$inc": {"attempts": 1},
            },
        )
        return Delivery(row["_id"], row["transport"], row["payload"], row["attempts"]) if row else None

    async def mark_delivered(self, delivery: Delivery, response_status: int, now: datetime) -> bool:
        return await self._finish(delivery, now, state="delivered", response_status=response_status, error=None)

    async def mark_failed(
        self,
        delivery: Delivery,
        error: str,
        now: datetime,
        response_status: int | None = None,
        retry_at: datetime | None = None,
    ) -> bool:
        """Schedule another attempt, or give up when `retry_at` is None.

        `error` must not contain the transport's url or secret.
        """
        return await self._finish(
            delivery, now, state="retry" if retry_at else "dead", due_at=retry_at,
            response_status=response_status, error=error[:_ERROR_LENGTH],
        )

    async def release(self, delivery: Delivery, now: datetime) -> bool:
        """Give back an alert whose attempt was interrupted; the attempt doesn't count."""
        return await self._finish(
            delivery, now, state="retry", due_at=now, attempts=delivery.attempt - 1,
            response_status=None, error="interrupted by shutdown",
        )

    async def _finish(self, delivery: Delivery, now: datetime, due_at: datetime | None = None, **fields: Any) -> bool:
        """Return False, changing nothing, when the lease ended and the alert was claimed again."""
        row = await self._database.find_one_and_update(
            COLLECTION,
            {"_id": delivery.id, "state": "delivering", "attempts": delivery.attempt},
            {"$set": {**fields, "due_at": _to_text(due_at) if due_at else None, "changed_at": _to_text(now)}},
        )
        return row is not None
