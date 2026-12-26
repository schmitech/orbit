"""
Stored costs and the `user_id` filter of aggregate_usage, on all four audit
backends.

TestStoredUsageContract and TestUserFilterContract store the same rows in each
backend and ask the same questions. SQLite always runs. PostgreSQL, MongoDB
and Elasticsearch run when their INTERNAL_SERVICES_* environment variables
(see env.example) point to a live server, and are skipped otherwise; each test
uses a table, collection or index of its own and drops it afterwards.

TestUserFilterQueryShape needs no server: it checks what each backend sends.

AuditService.aggregate_usage answers with zeros when a backend fails, so every
test that expects "nothing" also checks a number that must not be zero.
"""

import os
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_asyncio import fixture

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.insert(0, str(SERVER_DIR))

from services.audit import AuditRecord, AuditService

MINIMAL_CONFIG = {"internal_services": {"audit": {}}}
WINDOW = {"since": "2026-01-05T00:00:00", "until": "2026-01-12T00:00:00"}
KEY_A, KEY_B = "...aaa111", "...bbb222"

# $100 in one week, $40 of it by alice, $50 by bob, $10 without a user.
#   user, day, model, key, cost
HUNDRED_DOLLARS = [
    ("alice", 5, "large", KEY_A, 20.0),
    ("alice", 6, "large", KEY_B, 10.0),
    ("alice", 6, "small", KEY_A, 10.0),
    ("bob", 5, "large", KEY_A, 35.0),
    ("bob", 7, "mini", KEY_B, 15.0),
    (None, 7, "large", KEY_A, 10.0),
]

# Each name has a neighbour that a pattern, a case-insensitive or trimmed
# comparison, or a badly quoted query would confuse it with.
AWKWARD_NAMES = [
    "alice", "Alice", "alice ", "alic", "al_ce", "al%ce", "%", "al*", ".*",
    "o'brien", "o''brien", 'say "hi"', "' OR '1'='1", "x'; DROP TABLE audit_logs; --",
    "back\\slash", "$user_id", '{"$ne": null}', "<img src=x onerror=alert(1)>",
    "(unknown)", "null", "007", "7", "Zoë", "李雷", "u" * 500, "u" * 501,
]


def _config(backend, tmp_path):
    env = os.environ.get
    audit = {"enabled": True, "storage_backend": backend, "collection_name": "audit_logs"}
    services = {"audit": audit, "backend": {"type": backend}}
    if backend == "sqlite":
        services["backend"]["sqlite"] = {"database_path": str(tmp_path / "audit.db")}
        return {"internal_services": services}

    audit["collection_name"] = f"test_user_filter_{uuid.uuid4().hex[:12]}"
    required = {
        "postgres": ("INTERNAL_SERVICES_POSTGRES_HOST", "INTERNAL_SERVICES_POSTGRES_USERNAME"),
        "mongodb": ("INTERNAL_SERVICES_MONGODB_HOST",),
        "elasticsearch": (
            "INTERNAL_SERVICES_ELASTICSEARCH_NODE",
            "INTERNAL_SERVICES_ELASTICSEARCH_USERNAME",
            "INTERNAL_SERVICES_ELASTICSEARCH_PASSWORD",
        ),
    }[backend]
    missing = [name for name in required if not env(name)]
    if missing:
        pytest.skip(f"Missing required environment variables: {', '.join(missing)}")

    if backend == "postgres":
        services["backend"]["postgres"] = {
            "host": env("INTERNAL_SERVICES_POSTGRES_HOST"),
            "port": int(env("INTERNAL_SERVICES_POSTGRES_PORT") or 5432),
            "database": env("INTERNAL_SERVICES_POSTGRES_DB") or "test_db",
            "username": env("INTERNAL_SERVICES_POSTGRES_USERNAME"),
            "password": env("INTERNAL_SERVICES_POSTGRES_PASSWORD") or "",
            "sslmode": env("INTERNAL_SERVICES_POSTGRES_SSLMODE") or "prefer",
        }
    elif backend == "mongodb":
        services["mongodb"] = {
            "host": env("INTERNAL_SERVICES_MONGODB_HOST"),
            "port": int(env("INTERNAL_SERVICES_MONGODB_PORT") or 27017),
            "database": env("INTERNAL_SERVICES_MONGODB_DB") or "test_db",
            "username": env("INTERNAL_SERVICES_MONGODB_USERNAME") or "",
            "password": env("INTERNAL_SERVICES_MONGODB_PASSWORD") or "",
        }
    else:
        services["elasticsearch"] = {"enabled": True, "node": env("INTERNAL_SERVICES_ELASTICSEARCH_NODE")}
    return {"internal_services": services}


def _clear_service_cache(backend):
    if backend == "sqlite":
        from services.sqlite_service import SQLiteService
        SQLiteService.clear_cache()
    elif backend == "postgres":
        from services.postgres_service import PostgresService
        PostgresService.clear_cache()
    elif backend == "mongodb":
        from services.mongodb_service import MongoDBService
        MongoDBService.clear_cache()


async def _drop_storage(backend, strategy):
    if backend == "postgres":
        service = strategy._database_service
        with service._db_lock:
            service.connection.cursor().execute(f'DROP TABLE IF EXISTS "{strategy._collection_name}"')
            service.connection.commit()
    elif backend == "mongodb":
        await strategy._database_service.get_collection(strategy._collection_name).drop()
    elif backend == "elasticsearch":
        await strategy._es_client.indices.delete(index=strategy._index_name)


_unreachable = set()


@fixture(params=["sqlite", "postgres", "mongodb", "elasticsearch"])
async def audit_service(request, tmp_path):
    backend = request.param
    if backend in _unreachable:
        pytest.skip(f"Failed to connect to {backend}")
    config = _config(backend, tmp_path)
    _clear_service_cache(backend)
    service = AuditService(config)
    await service.initialize()
    if not service._strategy.is_initialized():
        assert backend != "sqlite"
        _unreachable.add(backend)
        pytest.skip(f"Failed to connect to {backend}")

    yield service

    await _drop_storage(backend, service._strategy)
    await service.close()
    _clear_service_cache(backend)


async def _store(service, user_id, day, model, key, cost):
    record = AuditRecord(
        timestamp=datetime(2026, 1, day, 10, 0, 0), query="q", response="r",
        provider="openai", blocked=False, ip="127.0.0.1",
        user_id=user_id, model=model, adapter_name="chat", call_type="chat",
        api_key={"key": key, "timestamp": "2026-01-05T10:00:00"},
        prompt_tokens=80, completion_tokens=20, total_tokens=100, cost_usd=cost,
    )
    assert await service._strategy.store(record)


async def _store_hundred_dollars(service):
    for row in HUNDRED_DOLLARS:
        await _store(service, *row)


async def _usage(service, group_by="model", since=WINDOW["since"], until=WINDOW["until"], **filters):
    result = await service.aggregate_usage(
        since=since, until=until, bucket="day", group_by=group_by, filters=filters, limit_groups=100,
    )
    return {
        "cost": pytest.approx(result["totals"]["cost_usd"]),
        "requests": result["totals"]["requests"],
        "days": {entry["bucket"][:10]: entry["cost_usd"] for entry in result["series"]},
        "groups": {group["key"]: group["cost_usd"] for group in result["groups"]},
    }


USAGE_FIELDS = (
    "prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens", "cached_prompt_tokens",
    "cost_usd", "input_rate_per_1m", "output_rate_per_1m", "pricing_source", "usage_unit", "usage_quantity",
)

# One request of each kind; a field that is not named is unknown. The first one
# names them all, because PostgreSQL types the columns of a table that is not
# called audit_logs from its first row.
REQUESTS = {
    "priced": {
        "prompt_tokens": 800, "completion_tokens": 200, "total_tokens": 1000, "reasoning_tokens": 50,
        "cached_prompt_tokens": 300, "cost_usd": 2.75, "input_rate_per_1m": 2.5, "output_rate_per_1m": 10.0,
        "pricing_source": "exact", "usage_unit": "seconds", "usage_quantity": 1.5,
    },
    "tiny": {"prompt_tokens": 7, "completion_tokens": 0, "total_tokens": 7, "cost_usd": 0.000001},
    "free": {
        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost_usd": 0.0,
        "input_rate_per_1m": 0.0, "output_rate_per_1m": 0.0, "pricing_source": "local_zero",
    },
    "unpriced": {"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100, "pricing_source": "unpriced"},
    "image": {"cost_usd": 0.08, "pricing_source": "pattern", "usage_unit": "images", "usage_quantity": 2.0},
    "unreported": {},
}


async def _store_request(service, kind, usage, model="large"):
    assert await service._strategy.store(AuditRecord(
        timestamp=datetime(2026, 1, 5, 10, 0, 0), query="q", response="r", provider="openai", blocked=False,
        ip="127.0.0.1", session_id=kind, model=model, call_type="chat", **usage,
    ))


class TestStoredUsageContract:

    @pytest.mark.asyncio
    async def test_every_usage_field_is_read_back(self, audit_service):
        """Unknown stays unknown, and 0 and very small costs stay what they are."""
        for kind, usage in REQUESTS.items():
            await _store_request(audit_service, kind, usage)

        for kind, usage in REQUESTS.items():
            [row] = await audit_service.query_audit_logs({"session_id": kind})
            stored = {name: row[name] for name in USAGE_FIELDS if row.get(name) is not None}
            assert stored == pytest.approx(usage), kind

        # 2.75 + 0.000001 + 0 + 0.08
        totals = (await audit_service.aggregate_usage(**WINDOW))["totals"]
        assert totals["cost_usd"] == pytest.approx(2.830001, abs=5e-7)
        assert totals["requests"] == 6
        assert (totals["prompt_tokens"], totals["completion_tokens"], totals["total_tokens"]) == (877, 245, 1122)
        # The image has a cost and no tokens, so it is unreported but not unpriced.
        assert (totals["unpriced_requests"], totals["unreported_requests"]) == (1, 2)

    @pytest.mark.asyncio
    async def test_free_is_not_unpriced(self, audit_service):
        for model, kind in (("local", "free"), ("mixed", "priced"), ("mixed", "unpriced"), ("large", "priced")):
            await _store_request(audit_service, kind, REQUESTS[kind], model=model)

        result = await audit_service.aggregate_usage(**WINDOW, group_by="model")
        assert {group["key"]: (group["cost_usd"], group["unpriced"]) for group in result["groups"]} == {
            "local": (0, False), "mixed": (2.75, True), "large": (2.75, False),
        }
        assert result["totals"]["unpriced_requests"] == 1

    @pytest.mark.asyncio
    async def test_total_counts_the_requests_it_leaves_out(self, audit_service):
        """$3.00 from two requests; the other two have no price or no usage."""
        for model, usage in (
            ("large", {**REQUESTS["priced"], "user_id": "alice", "cost_usd": 2.0}),
            ("small", {"user_id": "bob", "total_tokens": 500, "cost_usd": 1.0}),
            ("new", {"user_id": "alice", "total_tokens": 100}),
            ("cancelled", {"user_id": "bob"}),
        ):
            await _store_request(audit_service, model, usage, model=model)

        async def counts(**filters):
            result = await audit_service.aggregate_usage(**WINDOW, group_by="model", filters=filters)
            totals = result["totals"]
            return (
                (totals["cost_usd"], totals["requests"], totals["unpriced_requests"], totals["unreported_requests"]),
                {group["key"]: group["unpriced"] for group in result["groups"]},
            )

        assert await counts() == ((3, 4, 1, 1), {"large": False, "small": False, "new": True, "cancelled": True})
        assert await counts(user_id="alice") == ((2, 2, 1, 0), {"large": False, "new": True})
        assert await counts(user_id="bob") == ((1, 2, 0, 1), {"small": False, "cancelled": True})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("audit_service", ["mongodb"], indirect=True)
    async def test_mongodb_absent_and_null_are_both_unknown(self, audit_service):
        """store() leaves an unknown value out; a document may also hold null."""
        costs = {"absent": {}, "null": {"cost_usd": None}, "free": {"cost_usd": 0.0}, "priced": {"cost_usd": 2.5}}
        tokens = ({}, {"total_tokens": None}, {"total_tokens": 0}, {"total_tokens": 100})
        strategy = audit_service._strategy
        await strategy._database_service.get_collection(strategy._collection_name).insert_many([
            {"timestamp": "2026-01-05T10:00:00", "model": name, **cost, **used}
            for name, cost in costs.items() for used in tokens
        ])

        result = await audit_service.aggregate_usage(**WINDOW, group_by="model")
        totals = result["totals"]
        assert (totals["requests"], totals["cost_usd"], totals["total_tokens"]) == (16, 10, 400)
        # Unpriced: 2 unknown costs x 2 known token counts. Unreported: 4 costs x 2 unknown token counts.
        assert (totals["unpriced_requests"], totals["unreported_requests"]) == (4, 8)
        assert {group["key"]: group["unpriced"] for group in result["groups"]} == {
            "absent": True, "null": True, "free": False, "priced": False,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("dynamic", ["true", "strict"])
    @pytest.mark.parametrize("audit_service", ["elasticsearch"], indirect=True)
    async def test_index_from_before_the_usage_fields(self, audit_service, dynamic):
        """Startup adds the fields to an existing index, also to one that
        rejects unknown fields, so a first cost of a whole 1 does not make the
        field an integer that would cut 0.25 to 0."""
        strategy = audit_service._strategy
        indices, name = strategy._es_client.indices, strategy._index_name
        properties = (await indices.get_mapping(index=name))[name]["mappings"]["properties"]
        old = {field: mapping for field, mapping in properties.items() if field not in USAGE_FIELDS}
        assert len(old) == len(properties) - len(USAGE_FIELDS)
        await indices.delete(index=name)
        await indices.create(index=name, mappings={"dynamic": dynamic, "properties": old})

        await strategy._setup_index()

        await _store_request(audit_service, "whole", {"total_tokens": 10, "cost_usd": 1})
        await _store_request(audit_service, "fraction", {"total_tokens": 10, "cost_usd": 0.25})
        totals = (await audit_service.aggregate_usage(**WINDOW))["totals"]
        assert (totals["requests"], totals["total_tokens"], totals["cost_usd"]) == (2, 20, 1.25)


class TestUserFilterContract:

    @pytest.mark.asyncio
    async def test_one_user_out_of_a_hundred_dollars(self, audit_service):
        await _store_hundred_dollars(audit_service)

        everybody = await _usage(audit_service)
        assert everybody["cost"] == 100 and everybody["requests"] == 6
        assert everybody["groups"] == {"large": 75, "mini": 15, "small": 10}
        assert everybody["days"] == {"2026-01-05": 55, "2026-01-06": 20, "2026-01-07": 25}

        alice = await _usage(audit_service, user_id="alice")
        assert alice["cost"] == 40 and alice["requests"] == 3
        assert alice["groups"] == {"large": 30, "small": 10}
        assert alice["days"] == {"2026-01-05": 20, "2026-01-06": 20}

    @pytest.mark.asyncio
    async def test_filter_agrees_with_the_row_it_was_opened_from(self, audit_service):
        """Spend without a user counts in the totals and has no row."""
        await _store_hundred_dollars(audit_service)

        by_user = await _usage(audit_service, group_by="user_id")
        assert by_user["cost"] == 100
        assert by_user["groups"] == {"bob": 50, "alice": 40}
        for user, cost in by_user["groups"].items():
            assert (await _usage(audit_service, user_id=user))["cost"] == cost

    @pytest.mark.asyncio
    async def test_user_and_key_narrow_together(self, audit_service):
        await _store_hundred_dollars(audit_service)

        assert (await _usage(audit_service, api_key=KEY_A))["cost"] == 75
        both = await _usage(audit_service, user_id="alice", api_key=KEY_A)
        assert both["cost"] == 30 and both["requests"] == 2
        assert both["groups"] == {"large": 20, "small": 10}
        assert (await _usage(audit_service, group_by="api_key", user_id="alice"))["groups"] == {KEY_A: 30, KEY_B: 10}

    @pytest.mark.asyncio
    async def test_user_without_rows_in_the_period(self, audit_service):
        await _store_hundred_dollars(audit_service)
        last_days = {"since": "2026-01-07T00:00:00", "until": "2026-01-12T00:00:00"}

        assert (await _usage(audit_service, **last_days))["cost"] == 25
        assert (await _usage(audit_service, user_id="bob", **last_days))["cost"] == 15
        alice = await _usage(audit_service, user_id="alice", **last_days)
        assert alice == {"cost": 0, "requests": 0, "days": {}, "groups": {}}

    @pytest.mark.asyncio
    async def test_names_match_exactly(self, audit_service):
        """Every name costs a different amount, so a wrong match shows up."""
        costs = {name: float(position) for position, name in enumerate(AWKWARD_NAMES, start=1)}
        for name, cost in costs.items():
            await _store(audit_service, name, 5, "large", KEY_A, cost)

        assert (await _usage(audit_service, group_by="user_id"))["groups"] == costs
        for name, cost in costs.items():
            one = await _usage(audit_service, group_by="user_id", user_id=name)
            assert one["groups"] == {name: cost}
            assert one["cost"] == cost and one["requests"] == 1
        for absent in ("ALICE", "_lice", "u" * 499):
            assert (await _usage(audit_service, user_id=absent))["requests"] == 0


class TestUserFilterQueryShape:
    """The value is bound or sent as data; it never becomes part of the query."""

    NAME = "o'brien%_*"

    @pytest.mark.unit
    @pytest.mark.asyncio
    @pytest.mark.parametrize("backend,placeholder", [("sqlite", "?"), ("postgres", "%s")])
    async def test_sql_backends_bind_the_name(self, backend, placeholder):
        from services.audit.postgres_audit_strategy import PostgresAuditStrategy
        from services.audit.sqlite_audit_strategy import SQLiteAuditStrategy

        cursor = MagicMock()
        cursor.fetchone.return_value = MagicMock() if backend == "postgres" else (0,) * 7
        cursor.fetchall.return_value = []
        if backend == "postgres":
            cursor.fetchone.return_value.__getitem__.return_value = 0
        database = MagicMock(executor=ThreadPoolExecutor(max_workers=1), _db_lock=threading.Lock())
        database.connection.cursor.return_value = cursor
        strategy_cls = SQLiteAuditStrategy if backend == "sqlite" else PostgresAuditStrategy
        strategy = strategy_cls(MINIMAL_CONFIG, database)
        strategy._initialized = True

        await strategy.aggregate_usage(**WINDOW, filters={"user_id": self.NAME})
        database.executor.shutdown()

        statements = [call.args for call in cursor.execute.call_args_list]
        assert len(statements) == 3  # totals, series, groups
        for sql, params in statements:
            assert f"AND user_id = {placeholder}" in sql
            assert "brien" not in sql
            assert params[:3] == [WINDOW["since"], WINDOW["until"], self.NAME]

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_mongodb_matches_the_name_in_every_pipeline(self):
        from services.audit.mongodb_audit_strategy import MongoDBDAuditStrategy

        collection = MagicMock()
        collection.aggregate.return_value.to_list = AsyncMock(return_value=[])
        database = MagicMock()
        database.get_collection.return_value = collection
        strategy = MongoDBDAuditStrategy(MINIMAL_CONFIG, database)
        strategy._initialized = True

        await strategy.aggregate_usage(**WINDOW, filters={"user_id": self.NAME})

        pipelines = [call.args[0] for call in collection.aggregate.call_args_list]
        assert len(pipelines) == 3  # totals, series, groups
        for pipeline in pipelines:
            assert {"$match": {"user_id": self.NAME}} in pipeline

    @pytest.mark.unit
    @pytest.mark.asyncio
    async def test_elasticsearch_sends_a_term_query(self):
        from services.audit.elasticsearch_audit_strategy import ElasticsearchAuditStrategy

        strategy = ElasticsearchAuditStrategy(MINIMAL_CONFIG)
        strategy._initialized = True
        strategy._es_client = AsyncMock()
        strategy._es_client.search = AsyncMock(return_value={})

        await strategy.aggregate_usage(**WINDOW, filters={"user_id": self.NAME})

        must = strategy._es_client.search.call_args.kwargs["query"]["bool"]["must"]
        assert {"term": {"user_id": self.NAME}} in must
