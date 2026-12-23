"""
Session ownership, stage 4: backfill migration, cutover gate, post-cutover
legacy-write detection, allow_default warning.

See docs/roadmap/complete/session-ownership-keyless-lanes.md ("Backfill and cutover").
"""

import logging
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pytest_asyncio import fixture

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.append(str(SERVER_DIR))
sys.path.append(str(SERVER_DIR.parent))  # for bin.orbit

import migrate_main
from routes.routes_configurator import RouteConfigurator
from services.api_key_service import ApiKeyService
from services.chat_history_service import (
    SESSION_OWNERS_COLLECTION,
    ChatHistoryService,
    ChatHistoryUnavailableError,
    SessionOwnershipError,
)
from services.pipeline_chat_service import PipelineChatService
from services.session_owner_migration import (
    MIGRATION_MARKER_ID,
    SYSTEM_STATE_COLLECTION,
    ChatHistorySchemaOutdatedError,
    classify_session,
    migrate_session_owners,
)
from services.sqlite_service import SQLiteService
from utils.text_utils import hash_api_key, mask_api_key

KEY_A = "api_tenantAAAAAAAAAAAAAAAAAAAAAAA"
KEY_B = "api_tenantBBBBBBBBBBBBBBBBBBBBBBB"
HASH_A, HASH_B = hash_api_key(KEY_A), hash_api_key(KEY_B)
MASK_A, MASK_B = (mask_api_key(k, show_last=True, num_chars=6) for k in (KEY_A, KEY_B))


def _config(db_path):
    return {
        'internal_services': {'backend': {'type': 'sqlite', 'sqlite': {'database_path': db_path}}},
        'chat_history': {'enabled': True},
    }


@fixture
async def db_path():
    temp_dir = tempfile.mkdtemp()
    yield os.path.join(temp_dir, "orbit.db")
    SQLiteService.clear_cache()
    shutil.rmtree(temp_dir, ignore_errors=True)


async def _open_db(path):
    SQLiteService.clear_cache()
    db = SQLiteService(_config(path))
    await db.initialize()
    return db


async def _open_history(db, path):
    history = ChatHistoryService(_config(path), database_service=db)
    await history.initialize()
    return history


_clock = [datetime.now(UTC) - timedelta(hours=1)]


async def _legacy_row(db, session_id, api_key_hash=None, api_key=None, content="old", timestamp=None):
    """A row as a pre-v2.3 server wrote it: no owner stamp."""
    _clock[0] += timedelta(seconds=1)
    await db.insert_one('chat_history', {
        'session_id': session_id,
        'role': 'user',
        'content': content,
        'timestamp': timestamp or _clock[0],
        'api_key_hash': api_key_hash,
        'api_key': api_key,
    })


async def _contents(history, session_id, api_key):
    return [m['content'] for m in await history.get_conversation_history(session_id, api_key=api_key)]


# --- Mapping table -------------------------------------------------------------

def _rows(*specs):
    """spec: 'h:<hash>' keyed row, 'm:<masked>' legacy-masked row, 'u' unmarked row."""
    rows = []
    for spec in specs:
        if spec.startswith("h:"):
            rows.append({'api_key_hash': spec[2:], 'api_key': '...masked'})
        elif spec.startswith("m:"):
            rows.append({'api_key_hash': None, 'api_key': spec[2:]})
        else:
            rows.append({'api_key_hash': None, 'api_key': None})
    return rows


@pytest.mark.parametrize("specs, owner", [
    (("h:A", "h:A"), "key:A"),
    (("h:A", "u"), "denied"),                    # one hash plus unmarked rows
    (("h:A", "m:...AAAAAA"), "denied"),          # one hash plus legacy-masked rows
    (("h:A", "h:B"), "denied"),                  # several hashes
    (("m:...AAAAAA", "m:...AAAAAA"), "legacy:...AAAAAA"),
    (("m:...AAAAAA", "u"), "denied"),            # masked mixed with unmarked
    (("m:...AAAAAA", "m:...BBBBBB"), "denied"),  # several masked keys
    (("u", "u"), "keyless"),
])
def test_backfill_mapping(specs, owner):
    assert classify_session(_rows(*specs)) == owner


# --- Cutover gate ----------------------------------------------------------------

async def test_new_database_needs_no_migration(db_path):
    db = await _open_db(db_path)
    history = await _open_history(db, db_path)
    assert history.unavailable_reason is None
    assert await db.find_one(SYSTEM_STATE_COLLECTION, {'_id': MIGRATION_MARKER_ID})
    await history.add_conversation_turn(session_id="s1", user_message="q", assistant_response="a", api_key=KEY_A)
    assert await _contents(history, "s1", KEY_A) == ["q", "a"]
    await history.close()
    db.close()


async def test_history_is_refused_until_the_migration_has_run(db_path):
    db = await _open_db(db_path)
    await _legacy_row(db, "old", api_key_hash=HASH_A, api_key=MASK_A)
    history = await _open_history(db, db_path)

    assert "orbit migrate session-owners" in history.unavailable_reason
    with pytest.raises(ChatHistoryUnavailableError):
        await history.authorize_session("old", KEY_A)
    with pytest.raises(ChatHistoryUnavailableError):
        await history.authorize_session("new", None)
    with pytest.raises(ChatHistoryUnavailableError):
        await history.add_conversation_turn(session_id="new", user_message="q", assistant_response="a", api_key=KEY_A)
    with pytest.raises(ChatHistoryUnavailableError):
        await history.get_context_messages("old", api_key=KEY_A)
    with pytest.raises(ChatHistoryUnavailableError):
        await history.clear_conversation_history(
            "old", api_key=KEY_A,
            api_key_service=SimpleNamespace(validate_api_key=AsyncMock(return_value=(True, "demo", None))),
        )
    assert await db.find_one(SESSION_OWNERS_COLLECTION, {'session_id': 'new'}) is None

    # The chat, voice and A2A gate answers 503.
    chat = PipelineChatService.__new__(PipelineChatService)
    chat.chat_history_service = history
    with pytest.raises(HTTPException) as denied:
        await chat.authorize_session_access(session_id="old", api_key=KEY_A)
    assert denied.value.status_code == 503

    # Other history routes answer 503 through the app's error handler.
    app = FastAPI()
    configurator = RouteConfigurator({}, logging.getLogger(__name__))

    async def get_thread_service(request: Request):
        return MagicMock()

    async def get_api_key(request: Request):
        return ("demo-adapter", None)

    async def validate_session_id(request: Request):
        return "old"

    configurator.get_thread_service = get_thread_service
    configurator.get_api_key = get_api_key
    configurator.validate_session_id = validate_session_id
    configurator._configure_error_handlers(app)
    configurator._configure_thread_endpoints(app)
    app.state.chat_history_service = history
    response = TestClient(app).post(
        "/api/threads", json={"message_id": "m1", "session_id": "old"}, headers={"X-API-Key": KEY_A}
    )
    assert response.status_code == 503

    await history.close()

    report = await migrate_session_owners(db)
    assert report["marker_written"] is True
    history = await _open_history(db, db_path)
    assert history.unavailable_reason is None
    assert await _contents(history, "old", KEY_A) == ["old"]
    await chat_gate_passes(history)
    await history.close()
    db.close()


async def chat_gate_passes(history):
    chat = PipelineChatService.__new__(PipelineChatService)
    chat.chat_history_service = history
    await chat.authorize_session_access(session_id="old", api_key=KEY_A)


async def test_pre_v23_sql_schema_is_refused_with_a_recreate_message(db_path):
    # A pre-v2.3 SQLite file: chat_history without the ownership columns.
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE chat_history (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL, "
        "content TEXT NOT NULL, timestamp TEXT NOT NULL, user_id TEXT, api_key TEXT, api_key_hash TEXT, "
        "metadata_json TEXT, message_hash TEXT, token_count INTEGER)"
    )
    conn.commit()
    conn.close()
    db = await _open_db(db_path)
    history = await _open_history(db, db_path)

    assert "recreate the database" in history.unavailable_reason
    with pytest.raises(ChatHistoryUnavailableError):
        await history.authorize_session("s1", KEY_A)
    with pytest.raises(ChatHistorySchemaOutdatedError):
        await migrate_session_owners(db)
    await history.close()
    db.close()


# --- Migration -------------------------------------------------------------------

async def test_migration_backfills_every_mapping_and_owners_see_their_rows(db_path):
    db = await _open_db(db_path)
    await _legacy_row(db, "keyed", api_key_hash=HASH_A, api_key=MASK_A, content="k1")
    await _legacy_row(db, "keyed", api_key_hash=HASH_A, api_key=MASK_A, content="k2")
    await _legacy_row(db, "legacy", api_key=MASK_B, content="l1")
    await _legacy_row(db, "keyless", content="n1")
    await _legacy_row(db, "mixed", api_key_hash=HASH_A, api_key=MASK_A, content="x1")
    await _legacy_row(db, "mixed", content="x2")

    report = await migrate_session_owners(db)
    assert report["sessions"] == {"key": 1, "legacy": 1, "keyless": 1, "denied": 1}
    assert report["rows_stamped"] == 6
    owners = {r['session_id']: r for r in await db.find_many(SESSION_OWNERS_COLLECTION, {}, limit=None)}
    assert owners["keyed"]["owner"] == f"key:{HASH_A}"
    assert owners["legacy"]["owner"] == f"legacy:{MASK_B}"
    assert owners["keyless"]["owner"] == "keyless"
    assert owners["mixed"]["owner"] == "denied"
    assert {(r['epoch'], r['seq'], r['source']) for r in owners.values()} == {(0, 0, "backfill")}

    history = await _open_history(db, db_path)
    assert await _contents(history, "keyed", KEY_A) == ["k1", "k2"]
    assert await _contents(history, "legacy", KEY_B) == ["l1"]
    assert await _contents(history, "keyless", None) == ["n1"]
    for session_id, caller in (("keyed", KEY_B), ("keyed", None), ("legacy", KEY_A), ("keyless", KEY_A)):
        with pytest.raises(SessionOwnershipError):
            await history.get_conversation_history(session_id, api_key=caller)
    for caller in (KEY_A, None):
        with pytest.raises(SessionOwnershipError):
            await history.get_conversation_history("mixed", api_key=caller)

    # A backfilled owner continues its session in epoch 0.
    await history.add_conversation_turn(session_id="keyed", user_message="q", assistant_response="a", api_key=KEY_A)
    assert await _contents(history, "keyed", KEY_A) == ["k1", "k2", "q", "a"]
    await history.close()
    db.close()


async def test_dry_run_changes_nothing(db_path):
    db = await _open_db(db_path)
    await _legacy_row(db, "keyed", api_key_hash=HASH_A, api_key=MASK_A)
    report = await migrate_session_owners(db, dry_run=True)
    assert report["sessions"]["key"] == 1
    assert report["marker_written"] is False
    assert await db.find_many(SESSION_OWNERS_COLLECTION, {}, limit=None) == []
    assert await db.find_one(SYSTEM_STATE_COLLECTION, {'_id': MIGRATION_MARKER_ID}) is None
    assert (await db.find_one('chat_history', {'session_id': 'keyed'}))['owner_epoch'] is None
    db.close()


async def test_interrupted_migration_resumes(db_path):
    db = await _open_db(db_path)
    await _legacy_row(db, "keyed", api_key_hash=HASH_A, api_key=MASK_A, content="k1")
    await _legacy_row(db, "keyed", api_key_hash=HASH_A, api_key=MASK_A, content="k2")
    # A run stopped after creating the record and stamping one row.
    await db.insert_one(SESSION_OWNERS_COLLECTION, {
        'session_id': 'keyed', 'owner': f"key:{HASH_A}", 'epoch': 0, 'seq': 0,
        'inherited': [], 'source': 'backfill', 'changed_at': datetime.now(UTC),
    })
    first = await db.find_one('chat_history', {'content': 'k1'})
    await db.update_one('chat_history', {'_id': first['_id']}, {'$set': {'owner_epoch': 0, 'owner_seq': 0}})

    report = await migrate_session_owners(db)
    assert report["resumed_sessions"] == 1
    assert report["rows_stamped"] == 1
    history = await _open_history(db, db_path)
    assert await _contents(history, "keyed", KEY_A) == ["k1", "k2"]
    await history.close()
    db.close()


async def test_rows_an_old_worker_wrote_into_a_claimed_session_stay_invisible(db_path):
    db = await _open_db(db_path)
    await db.insert_one(SESSION_OWNERS_COLLECTION, {
        'session_id': 's1', 'owner': f"key:{HASH_A}", 'epoch': 1, 'seq': 0,
        'inherited': [], 'source': 'claim', 'changed_at': datetime.now(UTC),
    })
    await _legacy_row(db, "s1", api_key_hash=HASH_B, api_key=MASK_B, content="intruder")

    report = await migrate_session_owners(db)
    assert report["skipped_sessions"] == ["s1"]
    history = await _open_history(db, db_path)
    assert await _contents(history, "s1", KEY_A) == []
    await history.close()
    db.close()


async def test_second_run_is_a_no_op(db_path):
    db = await _open_db(db_path)
    await _legacy_row(db, "keyed", api_key_hash=HASH_A, api_key=MASK_A)
    await migrate_session_owners(db)
    report = await migrate_session_owners(db)
    assert report["already_migrated"] is True
    assert report["rows_stamped"] == 0
    db.close()


# --- Post-cutover legacy write ---------------------------------------------------

async def test_post_cutover_legacy_write_is_invisible_and_logged(db_path, caplog):
    db = await _open_db(db_path)
    history = await _open_history(db, db_path)  # new database: marker written now
    await history.add_conversation_turn(session_id="s1", user_message="q", assistant_response="a", api_key=KEY_A)
    await history.close()

    # A pre-v2.3 worker still running writes after the cutover.
    now = datetime.now(UTC) + timedelta(seconds=1)
    await _legacy_row(db, "s1", api_key_hash=HASH_A, api_key=MASK_A, content="stray", timestamp=now)
    await _legacy_row(db, "fresh", content="stray", timestamp=now)

    with caplog.at_level(logging.ERROR, logger="services.chat_history_service"):
        history = await _open_history(db, db_path)
    assert history.unavailable_reason is None
    assert "pre-v2.3 ORBIT worker is still in service" in caplog.text
    assert "s1" in caplog.text and "fresh" in caplog.text

    assert await _contents(history, "s1", KEY_A) == ["q", "a"]
    # A session created that way has history but no owner record: refused to everyone.
    for caller in (KEY_A, None):
        with pytest.raises(SessionOwnershipError):
            await history.get_conversation_history("fresh", api_key=caller)
    await history.close()
    db.close()


# --- Runner and CLI ---------------------------------------------------------------

def test_runner_refuses_non_interactively_without_yes(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert migrate_main.main(["session-owners"]) == 1
    assert "without --yes" in capsys.readouterr().err


def test_cli_builds_the_runner_command():
    from bin.orbit.commands.migrate import MigrateSessionOwnersCommand

    command = MigrateSessionOwnersCommand(formatter=MagicMock(), project_root=Path("/orbit"))
    args = SimpleNamespace(config=None, dry_run=True, yes=False)
    assert command.build_cmd(args)[1:] == ["server/migrate_main.py", "session-owners", "--dry-run"]


# --- allow_default warning --------------------------------------------------------

def _api_key_service(allow_default, count):
    service = object.__new__(ApiKeyService)
    service.config = {'api_keys': {'allow_default': allow_default}}
    service.collection_name = 'api_keys'
    service.database = SimpleNamespace(count_strict=AsyncMock(return_value=count))
    return service


async def test_allow_default_with_issued_keys_warns(caplog):
    with caplog.at_level(logging.WARNING, logger="services.api_key_service"):
        await _api_key_service(True, 2)._warn_allow_default_with_keys()
    assert "allow_default is true while 2 API key(s) are issued" in caplog.text


@pytest.mark.parametrize("allow_default, count", [(True, 0), (False, 3)])
async def test_no_allow_default_warning_otherwise(caplog, allow_default, count):
    with caplog.at_level(logging.WARNING, logger="services.api_key_service"):
        await _api_key_service(allow_default, count)._warn_allow_default_with_keys()
    assert "allow_default" not in caplog.text


# --- Review fixes: failed writes, marker persistence, side effects, stateless chat ---

class _Flaky:
    """Wraps a database service so chosen calls fail the way MongoDB reports
    failures: an empty result, None or False instead of an exception."""

    def __init__(self, db, fail):
        self._db, self._fail = db, fail

    def __getattr__(self, name):
        return getattr(self._db, name)

    async def find_many(self, collection, query, *args, **kwargs):
        if self._fail("find_many", collection, query):
            return []
        return await self._db.find_many(collection, query, *args, **kwargs)

    async def insert_one(self, collection, document):
        if self._fail("insert_one", collection, document):
            return None
        return await self._db.insert_one(collection, document)

    async def update_one(self, collection, query, update):
        if self._fail("update_one", collection, query):
            return False
        return await self._db.update_one(collection, query, update)


async def _no_marker(db):
    return await db.find_one(SYSTEM_STATE_COLLECTION, {'_id': MIGRATION_MARKER_ID}) is None


@pytest.mark.parametrize("failing", ["page read", "owner insert", "row stamp", "marker insert"])
async def test_failed_backfill_writes_no_marker_and_a_rerun_completes(db_path, failing):
    from services.session_owner_migration import MigrationIncompleteError

    db = await _open_db(db_path)
    await _legacy_row(db, "s1", api_key_hash=HASH_A, api_key=MASK_A, content="k1")
    await _legacy_row(db, "s2", content="n1")

    def fail(op, collection, arg):
        return {
            "page read": op == "find_many" and collection == "chat_history" and "session_id" not in arg,
            "owner insert": op == "insert_one" and collection == SESSION_OWNERS_COLLECTION,
            "row stamp": op == "update_one" and collection == "chat_history",
            "marker insert": op == "insert_one" and collection == SYSTEM_STATE_COLLECTION,
        }[failing]

    with pytest.raises(MigrationIncompleteError):
        await migrate_session_owners(_Flaky(db, fail))
    assert await _no_marker(db)

    report = await migrate_session_owners(db)
    assert report["marker_written"] is True
    history = await _open_history(db, db_path)
    assert await _contents(history, "s1", KEY_A) == ["k1"]
    assert await _contents(history, "s2", None) == ["n1"]
    await history.close()
    db.close()


async def test_history_stays_gated_when_the_startup_marker_does_not_persist(db_path):
    db = await _open_db(db_path)
    flaky = _Flaky(db, lambda op, collection, arg: op == "insert_one" and collection == SYSTEM_STATE_COLLECTION)
    history = ChatHistoryService(_config(db_path), database_service=flaky)
    await history.initialize()
    assert "marker" in history.unavailable_reason
    with pytest.raises(ChatHistoryUnavailableError):
        await history.authorize_session("s1", KEY_A)
    await history.close()
    db.close()


async def test_history_stays_gated_when_the_cutover_check_fails(db_path):
    from services.database_service import DatabaseOperationError

    db = await _open_db(db_path)
    history = ChatHistoryService(_config(db_path), database_service=db)
    db_find = db.find_one_strict
    db.find_one_strict = AsyncMock(side_effect=DatabaseOperationError("down"))
    await history.initialize()
    db.find_one_strict = db_find
    assert "restart to retry" in history.unavailable_reason
    await history.close()
    db.close()


async def test_conversation_delete_refuses_before_deleting_files(db_path):
    from routes.discovery_routes import discovery_router

    db = await _open_db(db_path)
    await _legacy_row(db, "old", api_key_hash=HASH_A, api_key=MASK_A)
    history = await _open_history(db, db_path)
    assert history.unavailable_reason

    files = SimpleNamespace(
        get_generated_file_ids_for_session=AsyncMock(return_value=[]),
        delete_file=AsyncMock(return_value=True),
    )
    app = FastAPI()
    app.include_router(discovery_router)
    RouteConfigurator({}, logging.getLogger(__name__))._configure_error_handlers(app)
    app.state.config = {}
    app.state.chat_history_service = history
    app.state.file_processing_service = files
    response = TestClient(app).delete("/admin/conversations/old?file_ids=f1,f2", headers={"X-API-Key": KEY_A})
    assert response.status_code == 503
    files.delete_file.assert_not_awaited()
    await history.close()
    db.close()


def test_sql_dry_run_refuses_before_touching_the_database(tmp_path, capsys):
    from config.config_manager import clear_config_cache

    missing = tmp_path / "missing.db"
    config = tmp_path / "config.yaml"
    config.write_text(
        "internal_services:\n  backend:\n    type: sqlite\n    sqlite:\n"
        f"      database_path: {missing}\n"
        "auth:\n  default_admin_password: test-only\n"
    )
    clear_config_cache()
    try:
        assert migrate_main.main(["session-owners", "--dry-run", "--config", str(config)]) == 1
    finally:
        clear_config_cache()
    assert "MongoDB only" in capsys.readouterr().err
    assert not missing.exists()


def _request(generated, unavailable_reason):
    history = SimpleNamespace(unavailable_reason=unavailable_reason)
    state = SimpleNamespace(session_id_generated=True) if generated else SimpleNamespace()
    return SimpleNamespace(state=state, app=SimpleNamespace(state=SimpleNamespace(chat_history_service=history)))


@pytest.mark.parametrize("generated, unavailable, expected", [
    (True, "gated", None),       # server-generated id while gated: stateless
    (False, "gated", "sid"),     # client-supplied id: kept, so the gate answers 503
    (True, None, "sid"),         # history available: generated id kept
])
def test_generated_session_ids_are_stateless_while_history_is_gated(generated, unavailable, expected):
    from routes.a2a_routes import _history_session_id as a2a_history_session_id

    request = _request(generated, unavailable)
    assert RouteConfigurator._history_session_id(request, "sid") == expected
    assert a2a_history_session_id(request, "sid", client_supplied=not generated) == expected
