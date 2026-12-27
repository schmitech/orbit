"""
Stored cost alerts on SQLite, PostgreSQL and MongoDB. SQLite always runs; the
others run when their INTERNAL_SERVICES_* environment variables point to a live
server, in a table of their own that is dropped afterwards.
"""

import asyncio
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pytest_asyncio import fixture

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.insert(0, str(SERVER_DIR))

from services import alert_delivery_store
from services.alert_delivery_store import AlertDeliveryStore, delivery_id
from services.database_service import DatabaseOperationError
from services.mongodb_service import MongoDBService
from services.postgres_service import PostgresService
from services.sqlite_service import SQLiteService

NOVEMBER = datetime(2026, 11, 1, 4, tzinfo=UTC)
DECEMBER = datetime(2026, 12, 1, 5, tzinfo=UTC)
NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
LEASE = timedelta(seconds=30)
SERVICES = {"sqlite": SQLiteService, "postgres": PostgresService, "mongodb": MongoDBService}


def _config(backend, tmp_path):
    env = os.environ.get
    if backend == "sqlite":
        return {"backend": {"type": backend, "sqlite": {"database_path": str(tmp_path / "orbit.db")}}}
    prefix = f"INTERNAL_SERVICES_{backend.upper()}_"
    if not env(prefix + "HOST"):
        pytest.skip(f"Missing required environment variable: {prefix}HOST")
    settings = {
        "host": env(prefix + "HOST"), "port": int(env(prefix + "PORT") or {"postgres": 5432, "mongodb": 27017}[backend]),
        "database": env(prefix + "DB") or "test_db",
        "username": env(prefix + "USERNAME") or "", "password": env(prefix + "PASSWORD") or "",
    }
    if backend == "postgres":
        return {"backend": {"type": backend, "postgres": {**settings, "sslmode": env(prefix + "SSLMODE") or "prefer"}}}
    return {"backend": {"type": backend}, "mongodb": settings}


@fixture(params=list(SERVICES))
async def databases(request, tmp_path, monkeypatch):
    """Two connections to one database, like two workers have."""
    backend, service = request.param, SERVICES[request.param]
    config = {"internal_services": _config(backend, tmp_path)}
    opened = []
    for _ in range(2):
        service._instances.clear()  # clear_cache() would close the first one
        opened.append(service(config))
        await opened[-1].initialize()
    assert opened[0] is not opened[1]

    table = alert_delivery_store.COLLECTION
    if backend != "sqlite":
        table = f"test_alerts_{uuid.uuid4().hex[:12]}"
        monkeypatch.setattr(alert_delivery_store, "COLLECTION", table)
    if backend == "postgres":
        opened[0]._execute_sql(opened[0]._schema["cost_alert_deliveries"].replace("cost_alert_deliveries", table), ())

    yield opened

    if backend == "postgres":
        opened[0]._execute_sql(f'DROP TABLE "{table}"', ())
    elif backend == "mongodb":
        await opened[0].get_collection(table).drop()
    for database in opened:
        database.close()
    service.clear_cache()


async def _pass(store, *thresholds, start=NOVEMBER, transport="operations", rule="total", now=NOW):
    thresholds = [Decimal(threshold) for threshold in thresholds]
    return await store.enqueue(rule, "month", start, thresholds, transport, {"spend_usd": 1.5}, now)


async def _rows(database):
    rows = await database.find_many(alert_delivery_store.COLLECTION, {}, limit=None)
    return sorted((row["threshold_percent"], row["state"], row["attempts"]) for row in rows)


@pytest.mark.asyncio
async def test_each_threshold_alerts_once(databases):
    store = AlertDeliveryStore(databases[0])
    assert await _pass(store, "80") is True
    assert await _pass(store, "80") is False
    assert await _pass(store, "80", "100") is True
    # After a restart, and with the number written another way.
    assert await _pass(AlertDeliveryStore(databases[1]), "80.0", "100.00") is False
    assert await _rows(databases[0]) == [(80, "pending", 0), (100, "pending", 0)]

    # A new period, another transport and another rule each alert again.
    assert await _pass(store, "80", start=DECEMBER) is True
    assert await _pass(store, "80", transport="finance") is True
    assert await _pass(store, "80", rule="team") is True


@pytest.mark.asyncio
async def test_thresholds_passed_together_send_only_the_highest(databases):
    store = AlertDeliveryStore(databases[0])
    assert await _pass(store, "100", "80", "120") is True
    assert await _rows(databases[0]) == [(80, "coalesced", 0), (100, "coalesced", 0), (120, "pending", 0)]
    message = json.loads((await store.claim(NOW, LEASE)).payload)
    assert (message["threshold_percent"], message["spend_usd"]) == (120, 1.5)
    assert await store.claim(NOW, LEASE) is None

    # A lower threshold that is added to the rule later doesn't alert after the higher one.
    assert await _pass(store, "50", "80", "100", "120") is False


@pytest.mark.asyncio
async def test_workers_do_not_share_an_alert(databases):
    stores = [AlertDeliveryStore(database) for database in databases]
    added = await asyncio.gather(*(_pass(stores[n % 2], "80", "100", rule=f"rule {n // 4}") for n in range(20)))
    assert added.count(True) == 5

    claimed = []
    async def work(store):
        # A claim can lose a race to another worker, so an empty answer is asked again.
        for _ in range(12):
            if delivery := await store.claim(NOW, LEASE):
                claimed.append(delivery.id)
    await asyncio.gather(*(work(store) for store in stores * 2))
    assert len(claimed) == len(set(claimed)) == 5


@pytest.mark.asyncio
async def test_retry_waits_and_then_gives_up(databases):
    store = AlertDeliveryStore(databases[0])
    await _pass(store, "80")
    first = await store.claim(NOW, LEASE)
    later = NOW + timedelta(seconds=5, microseconds=1)
    assert await store.mark_failed(first, "x" * 900, NOW, response_status=503, retry_at=later) is True
    [row] = await databases[0].find_many(alert_delivery_store.COLLECTION, {})
    assert (row["state"], row["response_status"], len(row["error"])) == ("retry", 503, 500)

    assert await store.claim(NOW + timedelta(seconds=5), LEASE) is None
    second = await store.claim(later, LEASE)
    assert (second.id, second.attempt, second.payload) == (first.id, 2, first.payload)
    assert await store.mark_failed(second, "gone", later, response_status=410) is True
    assert await store.claim(NOW + timedelta(days=30), LEASE) is None
    assert await _rows(databases[0]) == [(80, "dead", 2)]
    assert await _pass(store, "80") is False


@pytest.mark.asyncio
async def test_alert_of_a_crashed_worker_is_taken_over(databases):
    slow, other = (AlertDeliveryStore(database) for database in databases)
    await _pass(slow, "80")
    stalled = await slow.claim(NOW, LEASE)
    assert await other.claim(NOW + LEASE - timedelta(seconds=1), LEASE) is None
    taken = await other.claim(NOW + LEASE, LEASE)
    assert (taken.id, taken.attempt) == (stalled.id, 2)

    # The first worker wakes up; it must not overwrite the state of the second.
    assert await slow.mark_failed(stalled, "timeout", NOW + LEASE) is False
    assert await other.mark_delivered(taken, 204, NOW + LEASE) is True
    assert await slow.mark_delivered(stalled, 200, NOW + LEASE) is False
    [row] = await databases[0].find_many(alert_delivery_store.COLLECTION, {})
    assert (row["state"], row["response_status"], row["error"]) == ("delivered", 204, None)
    assert await other.claim(NOW + timedelta(days=30), LEASE) is None


@pytest.mark.asyncio
async def test_alert_that_can_not_be_stored_is_an_error(databases, monkeypatch):
    async def fails(*args):
        return None
    monkeypatch.setattr(databases[0], "insert_one", fails)
    with pytest.raises(DatabaseOperationError, match="cost budget 'total'"):
        await _pass(AlertDeliveryStore(databases[0]), "80")


@pytest.mark.unit
def test_id_depends_on_the_moment_and_not_on_its_time_zone():
    new_york = NOVEMBER.astimezone(timezone(timedelta(hours=-4)))
    ids = [delivery_id("r", "month", start, Decimal(80), "t") for start in (NOVEMBER, new_york, DECEMBER)]
    assert ids[0] == ids[1] != ids[2]
    # Parts can't run into each other.
    assert delivery_id("a", "b", NOVEMBER, Decimal(1), "c") != delivery_id("ab", "", NOVEMBER, Decimal(1), "c")
