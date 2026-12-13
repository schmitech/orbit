"""
Session owner backfill and cutover (v2.3).

Sessions written before v2.3 have history rows but no owner record, so v2.3
refuses them for every caller until `orbit migrate session-owners` has created
their records (see docs/roadmap/complete/session-ownership-keyless-lanes.md, "Backfill and
cutover"). This module holds that migration and the startup check that gates
chat history on it.

The cutover is stop-the-world: every pre-v2.3 server and worker must be stopped
before the migration runs, and kept out of service afterwards.

SQL backends (SQLite, Postgres) get no in-place upgrade: a pre-v2.3 SQL database
lacks the new chat_history columns and must be recreated. The migration itself is
backend-agnostic; on SQL it only ever finds rows that a current-schema database
somehow holds unstamped.
"""

import logging
from datetime import UTC, datetime
from typing import Any, Optional

from services.database_service import DatabaseDuplicateKeyError, DatabaseError

logger = logging.getLogger(__name__)

SYSTEM_STATE_COLLECTION = "system_state"
MIGRATION_MARKER_ID = "chat_session_owners_migrated"
BACKFILL_SOURCE = "backfill"

# Columns v2.3 added to chat_history. A pre-v2.3 SQL database lacks them.
_V23_COLUMNS = ("owner_epoch", "owner_seq", "message_key", "edit_id", "edit_keys")
_PAGE_SIZE = 5000


class ChatHistorySchemaOutdatedError(Exception):
    """The chat_history table predates v2.3 (SQL backends): recreate the database."""


class MigrationIncompleteError(Exception):
    """
    A write or read of the backfill did not take effect. The completion marker is not
    written, so the next run resumes where this one stopped.
    """


SCHEMA_OUTDATED_MESSAGE = (
    "The chat_history table predates ORBIT v2.3 (it lacks the session-ownership "
    "columns). SQLite and Postgres databases cannot be upgraded in place: recreate "
    "the database (API keys and prompts can be carried over with "
    "utils/scripts/sync_auth_backends.py). See docs/sqlite-schema.md, v2.3."
)
MIGRATION_REQUIRED_MESSAGE = (
    "Chat history holds {count} row(s) written before session ownership (ORBIT v2.3). "
    "Stop every ORBIT server and worker, then run `orbit migrate session-owners`."
)


async def probe_schema(db: Any, collection: str) -> None:
    """
    Raise ChatHistorySchemaOutdatedError when chat_history lacks the v2.3 columns (a
    pre-v2.3 SQL database). MongoDB is schemaless and always passes.
    """
    columns = await db.table_columns(collection)
    if columns is not None and not set(_V23_COLUMNS) <= columns:
        raise ChatHistorySchemaOutdatedError(SCHEMA_OUTDATED_MESSAGE)


async def count_unstamped_rows(db: Any, collection: str) -> int:
    """Count chat_history rows without an owner stamp (owner_epoch missing)."""
    await probe_schema(db, collection)
    return await db.count_strict(collection, {"owner_epoch": None})


async def get_marker(db: Any) -> Optional[dict[str, Any]]:
    """The completion marker, or None if the migration has not completed."""
    return await db.find_one_strict(SYSTEM_STATE_COLLECTION, {"_id": MIGRATION_MARKER_ID})


def marker_time(marker: dict[str, Any]) -> Optional[datetime]:
    value = marker.get("value_text")
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def write_marker(db: Any) -> Optional[dict[str, Any]]:
    """
    Record that every pre-v2.3 session has an owner record (idempotent), and return
    the marker as read back: None if it did not persist (some backends report a
    failed insert by returning None rather than raising).
    """
    try:
        await db.insert_one(
            SYSTEM_STATE_COLLECTION,
            {"_id": MIGRATION_MARKER_ID, "value_text": datetime.now(UTC).isoformat()},
        )
    except DatabaseDuplicateKeyError:
        pass  # another worker or run wrote it first
    return await get_marker(db)


async def check_cutover(db: Any, collection: str) -> tuple[Optional[str], Optional[datetime]]:
    """
    Decide at startup whether chat history may be served.

    Returns (reason, marker time): reason is None when history may be served, else
    the message to refuse it with. When the marker is absent and no row lacks an
    owner stamp (a new or recreated database), the marker is written here: there is
    nothing to migrate. History stays refused unless the marker is read back, and
    when the check itself fails on a database error.
    """
    try:
        marker = await get_marker(db)
        if marker:
            # Probe the schema even with a marker: a SQL table can be replaced.
            await probe_schema(db, collection)
            return None, marker_time(marker)
        unstamped = await count_unstamped_rows(db, collection)
        if unstamped:
            return MIGRATION_REQUIRED_MESSAGE.format(count=unstamped), None
        marker = await write_marker(db)
    except ChatHistorySchemaOutdatedError as e:
        return str(e), None
    except DatabaseError as e:
        return f"Could not check the session-owner cutover ({e}); restart to retry.", None
    if not marker:
        return "Could not record the session-owner cutover marker; restart to retry.", None
    return None, marker_time(marker)


async def find_post_cutover_legacy_writes(
    db: Any, collection: str, since: datetime, limit: int = 20
) -> list[str]:
    """
    Sessions holding unstamped rows written after the cutover: rows from a pre-v2.3
    worker still running against this database. They are invisible to every caller
    (and a session created that way fails closed), but they mean an old worker is
    still in service.
    """
    rows = await db.find_many(
        collection,
        {"owner_epoch": None, "timestamp": {"$gt": since}},
        projection=["session_id"],
        limit=None,
    )
    sessions: list[str] = []
    for row in rows:
        session_id = row.get("session_id")
        if session_id and session_id not in sessions:
            sessions.append(session_id)
            if len(sessions) >= limit:
                break
    return sessions


def classify_session(rows: list[dict[str, Any]]) -> str:
    """
    The owner a pre-v2.3 session is backfilled with, from its rows' api_key_hash and
    (masked) api_key. "Unmarked" rows carry neither.

    | Rows                                                   | Owner            |
    |--------------------------------------------------------|------------------|
    | one distinct hash, no NULL-hash rows                   | key:<hash>       |
    | one distinct hash plus any NULL-hash rows              | denied           |
    | several distinct hashes                                | denied           |
    | all NULL-hash, one masked key, no unmarked rows        | legacy:<masked>  |
    | all NULL-hash, masked keys mixed with unmarked, or     | denied           |
    | several masked keys                                    |                  |
    | all unmarked                                           | keyless          |
    """
    tally = _new_tally()
    for row in rows:
        _add_row(tally, row)
    return _owner_from(tally)


def _new_tally() -> dict[str, Any]:
    return {"rows": 0, "hashes": set(), "masked": set(), "null_hash": 0, "unmarked": 0}


def _add_row(tally: dict[str, Any], row: dict[str, Any]) -> None:
    tally["rows"] += 1
    key_hash = row.get("api_key_hash")
    if key_hash:
        tally["hashes"].add(key_hash)
        return
    tally["null_hash"] += 1
    if row.get("api_key"):
        tally["masked"].add(row["api_key"])
    else:
        tally["unmarked"] += 1


def _owner_from(tally: dict[str, Any]) -> str:
    hashes, masked = tally["hashes"], tally["masked"]
    if hashes:
        if len(hashes) == 1 and not tally["null_hash"]:
            return f"key:{next(iter(hashes))}"
        return "denied"
    if len(masked) == 1 and not tally["unmarked"]:
        return f"legacy:{next(iter(masked))}"
    if not masked:
        return "keyless"
    return "denied"


def _owner_kind(owner: str) -> str:
    return owner.split(":", 1)[0]


async def migrate_session_owners(
    db: Any,
    collection: str = "chat_history",
    owners_collection: str = "chat_session_owners",
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Backfill owner records for every session whose rows predate session ownership.

    Run only with every ORBIT server and worker stopped. For each session with
    unstamped rows it creates an owner record (epoch 0, seq 0, source "backfill")
    from the mapping in classify_session(), then stamps those rows (0, 0) so the
    owner sees them; finally it writes the completion marker that lets upgraded
    servers serve history. A run that was interrupted resumes: a session whose
    backfill record exists has its remaining rows stamped. A session with unstamped
    rows whose record was not made by the backfill (rows a pre-v2.3 worker wrote
    into a session a v2.3 server owns) is left alone and reported: those rows stay
    invisible.

    Returns a report: sessions per owner kind, rows stamped, sessions skipped,
    whether the marker was (or already had been) written. dry_run classifies and
    reports without writing anything.

    Every step is verified with failure-propagating reads before the marker is
    written: some backends (MongoDB) report a failed read or write by returning an
    empty result, None or False instead of raising. Any shortfall raises
    MigrationIncompleteError with no marker written, and the next run resumes.

    Raises ChatHistorySchemaOutdatedError on a pre-v2.3 SQL database.
    """
    report: dict[str, Any] = {
        "already_migrated": False,
        "sessions": {"key": 0, "legacy": 0, "keyless": 0, "denied": 0},
        "resumed_sessions": 0,
        "rows_stamped": 0,
        "skipped_sessions": [],
        "rows_without_session": 0,
        "marker_written": False,
        "dry_run": dry_run,
    }
    unstamped = await count_unstamped_rows(db, collection)
    if await get_marker(db):
        report["already_migrated"] = True
        report["unstamped_rows"] = unstamped
        return report

    # Pass 1 (read-only): tally every unstamped row per session. Nothing writes
    # meanwhile (stop-the-world), so offset paging is stable.
    tallies: dict[str, dict[str, Any]] = {}
    skip = 0
    while True:
        page = await db.find_many(
            collection,
            {"owner_epoch": None},
            projection=["session_id", "api_key_hash", "api_key"],
            sort=[("_id", 1)],
            skip=skip,
            limit=_PAGE_SIZE,
        )
        for row in page:
            session_id = row.get("session_id")
            if session_id:
                _add_row(tallies.setdefault(session_id, _new_tally()), row)
            else:
                report["rows_without_session"] += 1  # unreadable by any caller; left as is
        if len(page) < _PAGE_SIZE:
            break
        skip += _PAGE_SIZE
    tallied = sum(t["rows"] for t in tallies.values()) + report["rows_without_session"]
    if tallied != unstamped:
        raise MigrationIncompleteError(
            f"Read {tallied} of {unstamped} unstamped row(s); a page read failed. Nothing was written."
        )

    # Pass 2: create each session's record, then stamp its rows.
    for session_id, tally in tallies.items():
        record = await db.find_one_strict(owners_collection, {"session_id": session_id})
        if record and record.get("source") != BACKFILL_SOURCE:
            report["skipped_sessions"].append(session_id)
            continue
        if record:
            report["resumed_sessions"] += 1
        else:
            owner = _owner_from(tally)
            report["sessions"][_owner_kind(owner)] += 1
            if not dry_run:
                await db.insert_one(owners_collection, {
                    "session_id": session_id,
                    "owner": owner,
                    "epoch": 0,
                    "seq": 0,
                    "inherited": [],
                    "source": BACKFILL_SOURCE,
                    "changed_at": datetime.now(UTC),
                    "changed_by": "orbit migrate session-owners",
                })
                record = await db.find_one_strict(owners_collection, {"session_id": session_id})
                if not record or record.get("source") != BACKFILL_SOURCE:
                    raise MigrationIncompleteError(f"The owner record of session {session_id} was not stored.")
        if dry_run:
            continue
        rows = await db.find_many(
            collection,
            {"session_id": session_id, "owner_epoch": None},
            projection=["session_id"],
            limit=None,
        )
        for row in rows:
            if await db.update_one(collection, {"_id": row["_id"]}, {"$set": {"owner_epoch": 0, "owner_seq": 0}}):
                report["rows_stamped"] += 1
        if await db.count_strict(collection, {"session_id": session_id, "owner_epoch": None}):
            raise MigrationIncompleteError(f"Rows of session {session_id} were not all stamped.")

    if report["skipped_sessions"]:
        logger.error(
            "Left %d session(s) alone: they hold rows written before session ownership "
            "but are owned by a v2.3 server (a pre-v2.3 worker wrote into them). Those "
            "rows stay invisible. Sessions: %s",
            len(report["skipped_sessions"]),
            ", ".join(report["skipped_sessions"][:20]),
        )
    if not dry_run:
        # Cutover invariant: the only unstamped rows left are those of skipped sessions.
        left = await db.count_strict(collection, {"owner_epoch": None})
        skipped = report["rows_without_session"]
        for session_id in report["skipped_sessions"]:
            skipped += await db.count_strict(collection, {"session_id": session_id, "owner_epoch": None})
        if left != skipped:
            raise MigrationIncompleteError(
                f"{left - skipped} unstamped row(s) remain outside skipped sessions."
            )
        if not await write_marker(db):
            raise MigrationIncompleteError("The completion marker was not stored.")
        report["marker_written"] = True
    return report
