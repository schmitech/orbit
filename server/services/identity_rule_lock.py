"""Cross-worker lock for changes to identity (blacklist/allowlist) rules.

Whether a caller may change a rule depends on the other rules: two requests that
each remove one of the two rules clearing the same account are fine alone, but
not together. The check and the write must therefore not interleave with another
writer's, on this worker or any other.

``DatabaseService.execute_transaction`` cannot provide that on every backend, so
the lock is one row, claimed with an atomic conditional update.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta

from services.database_service import (
    DatabaseDuplicateKeyError,
    DatabaseOperationError,
    DatabaseService,
    LockClaim,
)
from services.user_allowlist_service import UserAllowlistService
from services.user_blacklist_service import UserBlacklistService

logger = logging.getLogger(__name__)

COLLECTION = "identity_rule_locks"
LOCK_ID = "identity_rules"
RULE_COLLECTIONS = (UserBlacklistService.COLLECTION, UserAllowlistService.COLLECTION)

# How long a lock left behind by a crashed worker blocks other writers. A
# live holder that takes longer loses the lock, and its write is refused.
LEASE_SECONDS = 60
WAIT_SECONDS = 5
RETRY_SECONDS = 0.05

RELEASED = datetime(1970, 1, 1, tzinfo=UTC)


class IdentityRuleLockTimeout(Exception):
    """Another writer held the lock for the whole wait."""


@asynccontextmanager
async def identity_rule_lock(database: DatabaseService) -> AsyncIterator[LockClaim]:
    """Hold the only right to change identity rules.

    The lease can expire while its holder is stalled, so holding the lock is not
    enough: write rules with ``database.write_with_lock`` and the yielded claim.
    """
    deadline = time.monotonic() + WAIT_SECONDS
    while (claim := await _try_acquire(database)) is None:
        if time.monotonic() >= deadline:
            raise IdentityRuleLockTimeout
        await asyncio.sleep(RETRY_SECONDS)
    try:
        for collection in RULE_COLLECTIONS:
            await database.fence_collection(claim, collection)
        yield claim
    finally:
        try:
            await database.find_one_and_update(
                COLLECTION, {"_id": LOCK_ID, "token": claim.token}, {"$set": {"expires_at": RELEASED}}
            )
        except DatabaseOperationError as e:
            # The change itself is done; the lease expires on its own.
            logger.warning(f"Failed to release the identity rule lock: {e!s}")


async def _try_acquire(database: DatabaseService) -> LockClaim | None:
    now = datetime.now(UTC)
    try:
        row = await database.find_one_and_update(
            COLLECTION,
            {"_id": LOCK_ID, "expires_at": {"$lt": now}},
            {"$set": {"expires_at": now + timedelta(seconds=LEASE_SECONDS)}, "$inc": {"token": 1}},
        )
    except DatabaseOperationError:
        return None
    if row:
        return LockClaim(COLLECTION, LOCK_ID, row["token"])

    # Held by another writer, or never used on this database: create the row,
    # released, for the next attempt. Only first use inserts, so waiting writers
    # don't repeat failing inserts, which leave a SQLite transaction open.
    if not await database.find_one(COLLECTION, {"_id": LOCK_ID}):
        with suppress(DatabaseDuplicateKeyError):
            await database.insert_one(COLLECTION, {"_id": LOCK_ID, "token": 0, "expires_at": RELEASED})
    return None
