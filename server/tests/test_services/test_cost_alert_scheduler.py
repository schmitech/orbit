"""
The background check of cost alerts, with alerts stored in a real SQLite file.
Sending over HTTP is covered by test_webhook_alerts.py; here a transport only
records what it is given.
"""

import asyncio
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from prometheus_client import generate_latest
from pytest_asyncio import fixture

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.insert(0, str(SERVER_DIR))

from inference_server import InferenceServer
from services.alert_delivery_store import COLLECTION, AlertDeliveryStore
from services.alert_dispatcher import AlertDispatcher
from services.cost_alert_scheduler import CostAlertScheduler
from services.cost_alert_service import CostAlertService, _to_audit_time, parse_cost_budgets
from services.metrics_service import MetricsService, set_metrics_service_instance
from services.notification_transports import SendResult
from services.service_factory import ServiceFactory
from services.sqlite_service import SQLiteService

NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)


class Audit:
    """The spend at each moment; reading fails when `broken`, or for a period that contains a moment of `broken_at`."""

    def __init__(self):
        self.spend, self.broken, self.broken_at = {}, False, []

    async def aggregate_usage_strict(self, since, until, **query):
        if self.broken or any(since <= _to_audit_time(moment) < until for moment in self.broken_at):
            raise RuntimeError("audit log is down")
        total = sum(cost for moment, cost in self.spend.items() if since <= _to_audit_time(moment) < until)
        return {"totals": {"cost_usd": total, "requests": 1}, "requests_without_price": 0}


class Transport:
    settings = SimpleNamespace(timeout_seconds=5, max_attempts=3)

    def __init__(self):
        self.sent, self.hang = [], False

    async def send(self, delivery_id, payload, now):
        if self.hang:
            self.hang = False
            self.started.set()
            await asyncio.sleep(60)
        self.sent.append(json.loads(payload))
        return SendResult(status=200)


@fixture
async def world(tmp_path):
    SQLiteService.clear_cache()
    database = SQLiteService({"internal_services": {"backend": {
        "type": "sqlite", "sqlite": {"database_path": str(tmp_path / "orbit.db")},
    }}})
    await database.initialize()
    result = SimpleNamespace(audit=Audit(), transport=Transport(), store=AlertDeliveryStore(database), now=NOW, database=database)
    result.transport.started = asyncio.Event()

    def scheduler(*rules, **options):
        rules = rules or ({},)
        budgets = parse_cost_budgets({
            "cost_alerts": {"enabled": True, "rules": [{
                "id": "daily", "period": "day", "budget_usd": 100, "thresholds_percent": [80, 100, 120],
                "transports": ["operations"], **rule,
            } for rule in rules]},
            "notifications": {"transports": {"operations": {
                "type": "webhook", "url": "https://hooks.example.com/", "signing_secret": "x" * 16,
            }}},
        })
        dispatcher = AlertDispatcher(result.store, {"operations": result.transport}, now=lambda: result.now)
        return CostAlertScheduler(
            CostAlertService(budgets, result.audit), result.store, dispatcher,
            **{"evaluation_interval_seconds": 60, "now": lambda: result.now, **options},
        )

    async def check(*schedulers):
        """One round of every scheduler; return (day, threshold) of the alerts sent."""
        result.transport.sent.clear()
        await asyncio.gather(*(one.evaluate() for one in schedulers))
        await asyncio.gather(*(one._dispatcher.send_due() for one in schedulers))
        return [(sent["period_start"][:10], sent["threshold_percent"]) for sent in result.transport.sent]

    result.scheduler, result.check = scheduler, check
    yield result
    SQLiteService.clear_cache()


@pytest.mark.asyncio
async def test_one_alert_per_threshold_and_period(world):
    workers = world.scheduler(), world.scheduler()
    assert await world.check(*workers) == []
    world.audit.spend[NOW] = 85
    assert await world.check(*workers) == [("2026-11-20", 80)]
    assert await world.check(*workers) == []
    world.audit.spend[NOW] = 125
    assert await world.check(*workers) == [("2026-11-20", 120)]
    assert world.transport.sent[0]["thresholds_passed"] == [80, 100, 120]
    # A restart doesn't repeat them.
    assert await world.check(world.scheduler()) == []
    world.now += timedelta(days=1)
    assert await world.check(*workers) == []
    world.audit.spend[world.now] = 80
    assert await world.check(*workers) == [("2026-11-21", 80)]


@pytest.mark.asyncio
async def test_spend_just_before_the_period_ended_is_not_missed(world):
    scheduler = world.scheduler()
    world.now = datetime(2026, 11, 20, 23, 59, 30, tzinfo=UTC)
    assert await world.check(scheduler) == []
    world.audit.spend[datetime(2026, 11, 20, 23, 59, 50, tzinfo=UTC)] = 100
    world.now += timedelta(seconds=60)
    # The audit log can't be read right then, so the old day is checked next time.
    world.audit.broken = True
    assert await world.check(scheduler) == []
    world.audit.broken = False
    world.now += timedelta(seconds=60)
    assert await world.check(scheduler) == [("2026-11-20", 100)]
    assert await world.check(scheduler) == []


@pytest.mark.asyncio
async def test_unreadable_spend_and_budgets_without_transports_store_nothing(world):
    world.audit.spend[NOW] = 500
    assert await world.check(world.scheduler({"transports": []})) == []
    world.audit.broken = True
    assert await world.check(world.scheduler()) == []
    assert await world.database.find_many(COLLECTION, {}) == []


@pytest.mark.asyncio
async def test_a_budget_that_fails_does_not_stop_the_others_or_the_task(world, monkeypatch, caplog):
    world.audit.spend[NOW] = 80
    real = world.store.enqueue
    calls = []

    async def enqueue(rule_id, *args):
        calls.append(rule_id)
        if calls.count(rule_id) == 1 and rule_id == "first":
            raise RuntimeError("database is locked")
        return await real(rule_id, *args)

    monkeypatch.setattr(world.store, "enqueue", enqueue)
    scheduler = world.scheduler({"id": "first"}, {"id": "second"}, evaluation_interval_seconds=0.01, send_interval_seconds=0.01)
    scheduler.start()
    async with asyncio.timeout(5):
        while len(world.transport.sent) < 2:
            await asyncio.sleep(0.01)
    await scheduler.stop()
    assert [sent["rule_id"] for sent in world.transport.sent] == ["second", "first"]
    assert "Could not store the alerts of cost budget 'first'" in caplog.text


@pytest.mark.asyncio
async def test_task_survives_a_failing_round(world, monkeypatch):
    rounds = []

    async def send_due():
        rounds.append(1)
        raise RuntimeError("database is down")

    scheduler = world.scheduler(send_interval_seconds=0.01)
    monkeypatch.setattr(scheduler._dispatcher, "send_due", send_due)
    scheduler.start()
    async with asyncio.timeout(5):
        while len(rounds) < 3:
            await asyncio.sleep(0.01)
    await scheduler.stop()


@pytest.mark.asyncio
async def test_shutdown_releases_the_alert_being_sent(world):
    """Another worker, or the restarted server, sends it at once, not when the lease ends."""
    world.audit.spend[NOW] = 80
    world.transport.hang = True
    before = asyncio.all_tasks()
    scheduler = world.scheduler(send_interval_seconds=0.01)
    scheduler.start()
    async with asyncio.timeout(5):
        await world.transport.started.wait()
        server = InferenceServer.__new__(InferenceServer)
        server.service_factory = None
        await server._shutdown_services(SimpleNamespace(state=SimpleNamespace(cost_alert_scheduler=scheduler)))
    assert asyncio.all_tasks() == before
    [row] = await world.database.find_many(COLLECTION, {})
    assert (row["state"], row["error"]) == ("retry", "interrupted by shutdown")
    assert await world.check(world.scheduler()) == [("2026-11-20", 80)]


@pytest.mark.asyncio
async def test_unreadable_old_period_does_not_hold_back_the_current_one(world):
    scheduler, old = world.scheduler(), NOW
    assert await world.check(scheduler) == []
    world.audit.spend[old] = 100
    world.audit.broken_at = [old]
    world.now += timedelta(days=1)
    world.audit.spend[world.now] = 80
    assert await world.check(scheduler) == [("2026-11-21", 80)]
    world.audit.spend[world.now] = 120
    assert await world.check(scheduler) == [("2026-11-21", 120)]
    world.audit.broken_at = []
    assert await world.check(scheduler) == [("2026-11-20", 100)]
    assert await world.check(scheduler) == []


@pytest.mark.asyncio
async def test_every_period_between_two_checks_is_checked(world):
    scheduler = world.scheduler()
    assert await world.check(scheduler) == []
    for day in range(4):
        world.audit.spend[NOW + timedelta(days=day)] = 100
    world.audit.broken = True
    world.now += timedelta(days=2)
    assert await world.check(scheduler) == []
    world.audit.broken = False
    world.now += timedelta(days=1)
    assert sorted(await world.check(scheduler)) == [(f"2026-11-{day}", 100) for day in (20, 21, 22, 23)]


@pytest.mark.asyncio
async def test_daily_check_across_a_23_hour_day(world):
    """24 hours after 23:30 on the day before the clocks change is 00:30, two days later."""
    scheduler = world.scheduler({"timezone": "America/New_York"})
    world.now = datetime(2026, 3, 8, 4, 30, tzinfo=UTC)
    assert await world.check(scheduler) == []
    world.audit.spend[datetime(2026, 3, 8, 16, tzinfo=UTC)] = 100
    world.now += timedelta(days=1)
    assert await world.check(scheduler) == [("2026-03-08", 100)]


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["claim", "send", "mark_delivered"])
async def test_shutdown_during_the_only_attempt_does_not_lose_the_alert(world, monkeypatch, step):
    world.transport.settings = SimpleNamespace(timeout_seconds=5, max_attempts=1)
    world.audit.spend[NOW] = 80
    scheduler = world.scheduler(send_interval_seconds=60)
    await scheduler.evaluate()
    if step == "send":
        world.transport.hang = True
    else:
        real = getattr(world.store, step)

        async def slow(*args):
            result = await real(*args) if step == "claim" else None
            world.transport.started.set()
            await asyncio.sleep(0.05)
            return result if step == "claim" else await real(*args)

        monkeypatch.setattr(world.store, step, slow)
    sending = asyncio.create_task(scheduler._dispatcher.send_due())
    async with asyncio.timeout(5):
        await world.transport.started.wait()
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending
    monkeypatch.undo()

    [row] = await world.database.find_many(COLLECTION, {})
    was_sent = step == "mark_delivered"
    assert (row["state"], row["attempts"]) == (("delivered", 1) if was_sent else ("retry", 0))
    assert await world.check(world.scheduler()) == ([] if was_sent else [("2026-11-20", 80)])
    [row] = await world.database.find_many(COLLECTION, {})
    assert (row["state"], row["attempts"]) == ("delivered", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["claim", "release after claim", "release after send", "mark_delivered", "mark_failed"])
async def test_shutdown_ends_when_the_database_fails_meanwhile(world, monkeypatch, caplog, step):
    """The error must not replace the cancellation, or the task would go on with its next round."""
    world.audit.spend[NOW] = 80
    scheduler = world.scheduler(evaluation_interval_seconds=60, send_interval_seconds=0.01)
    await scheduler.evaluate()
    real_claim = world.store.claim

    async def fail(*args, **kwargs):
        world.transport.started.set()
        await asyncio.sleep(0.05)
        raise RuntimeError("database is down")

    async def slow_claim(*args):
        delivery = await real_claim(*args)
        world.transport.started.set()
        await asyncio.sleep(0.05)
        return delivery

    async def refused(*args):
        return SendResult(status=403, error="HTTP 403")

    if step.startswith("release"):
        monkeypatch.setattr(world.store, "release", fail)
        if step == "release after claim":
            monkeypatch.setattr(world.store, "claim", slow_claim)
        else:
            world.transport.hang = True
    else:
        monkeypatch.setattr(world.store, step, fail)
        if step == "mark_failed":
            monkeypatch.setattr(world.transport, "send", refused)

    before = asyncio.all_tasks()
    scheduler.start()
    tasks = list(scheduler._tasks)
    try:
        async with asyncio.timeout(5):
            await world.transport.started.wait()
        stopping = asyncio.create_task(scheduler.stop())
        await asyncio.wait([stopping], timeout=1)
        assert stopping.done() and all(task.cancelled() for task in tasks)
        assert asyncio.all_tasks() - before <= {stopping}
        assert "database is down" in caplog.text
    finally:
        while not all(task.done() for task in tasks):  # only when the test fails
            for task in tasks:
                task.cancel()
            await asyncio.sleep(0.005)


@fixture
async def metrics():
    service = MetricsService({})
    set_metrics_service_instance(service)

    def values():
        """What Prometheus reads, without the series that are 0."""
        found = {}
        for counter in (service.cost_budget_evaluations, service.cost_alert_deliveries):
            for sample in counter.collect()[0].samples:
                if sample.name.endswith("_total") and sample.value:
                    found[tuple(sample.labels.values())] = sample.value
        return found

    yield values
    set_metrics_service_instance(None)


@pytest.mark.asyncio
async def test_counts_checks_and_deliveries(world, metrics, monkeypatch):
    answers = [SendResult(status=500, error="HTTP 500", can_retry=True), SendResult(status=403, error="HTTP 403"), SendResult(status=200)]

    async def send(*args):
        return answers.pop(0)

    monkeypatch.setattr(world.transport, "send", send)
    scheduler = world.scheduler({"id": "a"}, {"id": "b", "transports": []})
    world.audit.spend[NOW] = 80
    await world.check(scheduler)
    assert metrics() == {("ok",): 1, ("operations", "retry"): 1}
    world.now += timedelta(minutes=1)
    world.audit.broken = True
    await world.check(scheduler)
    assert metrics() == {("ok",): 1, ("error",): 1, ("operations", "retry"): 1, ("operations", "dead"): 1}
    world.audit.broken = False
    world.audit.spend[NOW] = 100
    await world.check(scheduler)
    assert metrics() == {("ok",): 2, ("error",): 1, ("operations", "retry"): 1, ("operations", "dead"): 1, ("operations", "delivered"): 1}


@pytest.mark.asyncio
async def test_counts_a_lost_lease_as_that_and_not_as_an_outcome(world, metrics, monkeypatch):
    async def stall(*args):
        assert await world.store.claim(world.now + timedelta(hours=1), timedelta(minutes=1))
        return SendResult(status=200)

    monkeypatch.setattr(world.transport, "send", stall)
    world.audit.spend[NOW] = 80
    await world.check(world.scheduler())
    assert metrics() == {("ok",): 1, ("operations", "lease_lost"): 1}


@pytest.mark.asyncio
async def test_startup_exports_every_outcome_before_the_first_check(world, metrics, monkeypatch):
    """Without the url and the secret, and with metrics set up before the tasks start."""
    order = []
    factory = ServiceFactory.__new__(ServiceFactory)
    factory.config = {}

    async def record_async(name):
        order.append(name)

    for name in dir(ServiceFactory):
        if name.startswith("_initialize_") and name != "_initialize_shared_services":
            method = getattr(ServiceFactory, name)
            stub = (lambda app, name=name: record_async(name)) if asyncio.iscoroutinefunction(method) else (lambda app, name=name: order.append(name))
            monkeypatch.setattr(factory, name, stub, raising=False)
    await factory._initialize_shared_services(SimpleNamespace(state=SimpleNamespace()))
    alerts = order.index("_initialize_cost_alert_service")
    assert max(order.index("_initialize_metrics_service"), order.index("_initialize_audit_service")) < alerts

    service = MetricsService({})
    factory = ServiceFactory.__new__(ServiceFactory)
    factory.config = {
        "cost_alerts": {"enabled": True, "rules": [{
            "id": "daily", "period": "day", "budget_usd": 1, "thresholds_percent": [80], "transports": ["operations"],
        }]},
        "notifications": {"transports": {"operations": {
            "type": "webhook", "url": "https://hooks.example.com/t0ken", "signing_secret": "s3cret-s3cret-s3cret",
        }}},
    }
    state = SimpleNamespace(audit_service=world.audit, database_service=world.database, metrics_service=service)
    factory._initialize_cost_alert_service(SimpleNamespace(state=state))
    await state.cost_alert_scheduler.stop()
    text = generate_latest(service.registry).decode()
    for status in ("delivered", "retry", "dead", "lease_lost"):
        assert f'orbit_cost_alert_deliveries_total{{status="{status}",transport="operations"}} 0.0' in text
    for status in ("ok", "error"):
        assert f'orbit_cost_budget_evaluations_total{{status="{status}"}} 0.0' in text
    assert "t0ken" not in text and "s3cret" not in text and "hooks.example" not in text


@pytest.mark.asyncio
async def test_failure_before_the_first_scrape_is_visible(world, monkeypatch):
    """A counter that is already 1 when first read shows no increase; the time of the failure does."""
    async def refused(*args):
        return SendResult(status=403, error="HTTP 403")

    service = MetricsService({})
    service.prepare_cost_alert_deliveries(["operations"])
    name = "orbit_cost_alert_last_dead_timestamp_seconds"
    labels = {"transport": "operations"}
    set_metrics_service_instance(service)
    try:
        # Absent, not 0, while nothing failed.
        assert service.registry.get_sample_value(name, labels) is None
        world.audit.spend[NOW] = 80
        await world.check(world.scheduler())
        assert service.registry.get_sample_value(name, labels) is None
        monkeypatch.setattr(world.transport, "send", refused)
        world.audit.spend[NOW] = 100
        await world.check(world.scheduler())
        assert abs(time.time() - service.registry.get_sample_value(name, labels)) < 60
    finally:
        set_metrics_service_instance(None)


@pytest.mark.unit
def test_disabled_metrics_are_ignored():
    service = MetricsService({"monitoring": {"enabled": False}})
    service.prepare_cost_alert_deliveries(["operations"])
    service.record_cost_alert_delivery("operations", "dead")
    service.record_cost_budget_evaluation("ok")
