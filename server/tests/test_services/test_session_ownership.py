"""
Session ownership: owner records, first-owner claim and write reservation.

See docs/roadmap/complete/session-ownership-keyless-lanes.md (section 1).
"""

import asyncio
import os
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pytest_asyncio import fixture

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.append(str(SERVER_DIR))

from services.chat_history_service import (
    SESSION_OWNERS_COLLECTION,
    ChatHistoryService,
    SessionOwnershipError,
)
from services.sqlite_service import SQLiteService
from services.thread_dataset_service import ThreadDatasetService
from utils.text_utils import hash_api_key, mask_api_key

KEY_A = "api_tenantAAAAAAAAAAAAAAAAAAAAAAA"
KEY_B = "api_tenantBBBBBBBBBBBBBBBBBBBBBBB"


def _config(db_path):
    return {
        'internal_services': {'backend': {'type': 'sqlite', 'sqlite': {'database_path': db_path}}},
        'conversation_threading': {'enabled': True, 'storage_backend': 'database'},
        'chat_history': {'enabled': True},
    }


@fixture
async def services():
    temp_dir = tempfile.mkdtemp()
    config = _config(os.path.join(temp_dir, "orbit.db"))
    db = SQLiteService(config)
    await db.initialize()
    datasets = ThreadDatasetService(config)
    await datasets.initialize()
    history = ChatHistoryService(config, database_service=db, thread_dataset_service=datasets)
    await history.initialize()

    yield history, db

    await history.close()
    await datasets.close()
    db.close()
    SQLiteService.clear_cache()
    shutil.rmtree(temp_dir, ignore_errors=True)


async def _owner(db, session_id):
    return await db.find_one(SESSION_OWNERS_COLLECTION, {'session_id': session_id})


async def _rows(db, session_id):
    return await db.find_many('chat_history', {'session_id': session_id}, sort=[('owner_seq', 1)])


async def test_first_write_claims_session_and_stamps_rows(services):
    history, db = services

    await history.add_conversation_turn(
        session_id="s1", user_message="q", assistant_response="a", api_key=KEY_A
    )

    owner = await _owner(db, "s1")
    assert owner['owner'] == f"key:{hash_api_key(KEY_A)}"
    assert owner['epoch'] == 1
    assert owner['seq'] == 2
    assert owner['inherited'] == []
    assert owner['source'] == 'claim'

    rows = await _rows(db, "s1")
    assert [(r['owner_epoch'], r['owner_seq']) for r in rows] == [(1, 1), (1, 2)]
    assert all(r.get('message_key') is None for r in rows)


async def test_keyless_caller_cannot_write_to_keyed_session(services):
    history, db = services
    await history.add_message(session_id="s1", role="user", content="mine", api_key=KEY_A)

    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="s1", role="user", content="injected")

    assert [r['content'] for r in await _rows(db, "s1")] == ["mine"]
    # The owner is not locked out and continues the session.
    await history.add_message(session_id="s1", role="assistant", content="still mine", api_key=KEY_A)
    assert len(await _rows(db, "s1")) == 2


async def test_keyed_caller_cannot_write_to_keyless_session(services):
    history, db = services
    await history.add_message(session_id="s1", role="user", content="anon")

    owner = await _owner(db, "s1")
    assert owner['owner'] == "keyless"

    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="s1", role="user", content="x", api_key=KEY_A)

    # Keyless callers keep sharing the keyless session.
    await history.add_message(session_id="s1", role="assistant", content="anon reply")
    assert len(await _rows(db, "s1")) == 2


@pytest.mark.parametrize("first_key,second_key", [(KEY_A, None), (KEY_A, KEY_B)])
async def test_concurrent_first_writes_have_exactly_one_winner(services, first_key, second_key):
    history, db = services

    # Hold both writers at the "is there history?" check, so both have seen no owner
    # record and both attempt the claim insert.
    barrier = asyncio.Barrier(2)
    real_count_strict = db.count_strict

    async def count_strict(collection, query):
        result = await real_count_strict(collection, query)
        if collection == 'chat_history':
            await barrier.wait()
        return result

    db.count_strict = count_strict

    results = await asyncio.gather(
        history.add_message(session_id="race", role="user", content="first", api_key=first_key),
        history.add_message(session_id="race", role="user", content="second", api_key=second_key),
        return_exceptions=True,
    )

    errors = [r for r in results if isinstance(r, SessionOwnershipError)]
    assert len(errors) == 1, results
    assert sum(1 for r in results if isinstance(r, str)) == 1, results

    owner = (await _owner(db, "race"))['owner']
    rows = await _rows(db, "race")
    assert len(rows) == 1
    winner_key = first_key if owner == f"key:{hash_api_key(first_key)}" else second_key
    assert rows[0]['api_key_hash'] == (hash_api_key(winner_key) if winner_key else None)


async def test_claim_stands_when_message_insert_fails(services):
    history, db = services
    real_insert = db.insert_one

    async def failing_message_insert(collection, document):
        if collection == 'chat_history':
            return None  # backend reports a failed (non-duplicate) insert
        return await real_insert(collection, document)

    db.insert_one = failing_message_insert
    assert await history.add_message(session_id="s1", role="user", content="lost", api_key=KEY_A) is None
    db.insert_one = real_insert

    assert (await _owner(db, "s1"))['owner'] == f"key:{hash_api_key(KEY_A)}"
    assert await _rows(db, "s1") == []

    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="s1", role="user", content="x", api_key=KEY_B)
    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="s1", role="user", content="x")

    # The owner retries; the reserved-but-unwritten seq is just a gap.
    await history.add_message(session_id="s1", role="user", content="retry", api_key=KEY_A)
    rows = await _rows(db, "s1")
    assert [(r['content'], r['owner_seq']) for r in rows] == [("retry", 2)]


@pytest.mark.parametrize("second_key,allowed", [(KEY_A, True), (KEY_B, False)])
async def test_claim_and_first_row_landing_before_history_count_is_not_orphaned(services, second_key, allowed):
    """A concurrent first write can claim and write its row between this writer's
    owner lookup and its history count; that history is not orphaned."""
    history, db = services
    real_count_strict = db.count_strict
    interleaved = False

    async def count_strict(collection, query):
        nonlocal interleaved
        if collection == 'chat_history' and not interleaved:
            interleaved = True
            await history.add_message(session_id="s1", role="user", content="first", api_key=KEY_A)
        return await real_count_strict(collection, query)

    db.count_strict = count_strict

    if allowed:
        await history.add_message(session_id="s1", role="user", content="second", api_key=second_key)
        assert [r['content'] for r in await _rows(db, "s1")] == ["first", "second"]
    else:
        with pytest.raises(SessionOwnershipError):
            await history.add_message(session_id="s1", role="user", content="second", api_key=second_key)
        assert [r['content'] for r in await _rows(db, "s1")] == ["first"]
    assert interleaved


@pytest.mark.parametrize("api_key", [KEY_A, None])
async def test_history_without_owner_record_fails_closed(services, api_key):
    history, db = services
    await db.insert_one('chat_history', {
        'session_id': 'orphan',
        'role': 'user',
        'content': 'pre-upgrade row',
        'timestamp': datetime.now(UTC),
        'api_key': mask_api_key(KEY_A, show_last=True, num_chars=6),
        'api_key_hash': hash_api_key(KEY_A),
    })

    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="orphan", role="user", content="x", api_key=api_key)

    assert await _owner(db, "orphan") is None
    assert len(await _rows(db, "orphan")) == 1


async def test_legacy_owner_accepts_matching_masked_key(services):
    history, db = services
    await db.insert_one(SESSION_OWNERS_COLLECTION, {
        'session_id': 'legacy', 'owner': f"legacy:{mask_api_key(KEY_A, show_last=True, num_chars=6)}",
        'epoch': 0, 'seq': 0, 'inherited': [], 'source': 'backfill',
    })

    await history.add_message(session_id="legacy", role="user", content="ok", api_key=KEY_A)
    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="legacy", role="user", content="x", api_key=KEY_B)
    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="legacy", role="user", content="x")

    assert [(r['owner_epoch'], r['owner_seq']) for r in await _rows(db, "legacy")] == [(0, 1)]


@pytest.mark.parametrize("api_key", [KEY_A, None])
async def test_denied_session_refuses_everyone(services, api_key):
    history, db = services
    await db.insert_one(SESSION_OWNERS_COLLECTION, {
        'session_id': 'mixed', 'owner': 'denied', 'epoch': 0, 'seq': 0, 'inherited': [], 'source': 'backfill',
    })

    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="mixed", role="user", content="x", api_key=api_key)
    assert await _rows(db, "mixed") == []


async def test_reservation_fails_after_owner_change(services):
    """A writer authorized before an ownership change cannot reserve after it."""
    history, db = services
    await history.add_message(session_id="s1", role="user", content="mine", api_key=KEY_A)
    record = await history._get_owner_record("s1")

    # An admin change lands between the caller's authorization and its reservation.
    await db.update_one(
        SESSION_OWNERS_COLLECTION, {'session_id': 's1'}, {'$set': {'owner': 'keyless', 'epoch': 2, 'seq': 0}}
    )

    with pytest.raises(SessionOwnershipError):
        await history._reserve_seq("s1", record, KEY_A)
    assert (await _owner(db, "s1"))['seq'] == 0


async def test_reservation_fails_after_epoch_bump_with_same_owner(services):
    """A write authorized before a delete's epoch bump cannot reserve in the new epoch."""
    history, db = services
    await history.add_message(session_id="s1", role="user", content="mine", api_key=KEY_A)
    record = await history._get_owner_record("s1")

    # The owner's own delete lands: same owner, new epoch.
    await db.update_one(SESSION_OWNERS_COLLECTION, {'session_id': 's1'}, {'$set': {'epoch': 2, 'seq': 0}})

    with pytest.raises(SessionOwnershipError):
        await history._reserve_seq("s1", record, KEY_A)
    assert (await _owner(db, "s1"))['seq'] == 0

    # A fresh write after the delete reserves in the new epoch.
    await history.add_message(session_id="s1", role="user", content="after", api_key=KEY_A)
    assert (await _rows(db, "s1"))[-1]['owner_epoch'] == 2


async def test_find_one_and_update_is_atomic_post_image(services):
    _, db = services
    await db.insert_one(SESSION_OWNERS_COLLECTION, {
        'session_id': 's', 'owner': 'keyless', 'epoch': 1, 'seq': 0, 'inherited': [{'epoch': 0, 'max_seq': 3}],
    })

    first, second = await asyncio.gather(
        db.find_one_and_update(SESSION_OWNERS_COLLECTION, {'session_id': 's', 'owner': 'keyless'}, {'$inc': {'seq': 1}}),
        db.find_one_and_update(SESSION_OWNERS_COLLECTION, {'session_id': 's', 'owner': 'keyless'}, {'$inc': {'seq': 1}}),
    )
    assert sorted([first['seq'], second['seq']]) == [1, 2]
    assert first['inherited'] == [{'epoch': 0, 'max_seq': 3}]

    updated = await db.find_one_and_update(
        SESSION_OWNERS_COLLECTION, {'session_id': 's'}, {'$set': {'owner': 'denied', 'inherited': []}, '$inc': {'epoch': 1}}
    )
    assert (updated['owner'], updated['epoch'], updated['seq'], updated['inherited']) == ('denied', 2, 2, [])

    assert await db.find_one_and_update(
        SESSION_OWNERS_COLLECTION, {'session_id': 's', 'owner': 'keyless'}, {'$inc': {'seq': 1}}
    ) is None


async def test_reserve_seq_refuses_without_touching_storage_when_owner_mismatches(services):
    history, db = services
    db.find_one_and_update = AsyncMock()
    with pytest.raises(SessionOwnershipError):
        await history._reserve_seq("s", {'owner': f"key:{hash_api_key(KEY_A)}", 'epoch': 1}, KEY_B)
    db.find_one_and_update.assert_not_called()


# --- Stage 2: ownership enforced on reads ------------------------------------

def _seq_rows(rows):
    return [(r['owner_epoch'], r['owner_seq']) for r in rows]


async def _set_owner(db, session_id, **fields):
    await db.update_one(SESSION_OWNERS_COLLECTION, {'session_id': session_id}, {'$set': fields})


async def _contents(history, session_id, api_key):
    messages = await history.get_conversation_history(session_id, api_key=api_key)
    return [m['content'] for m in messages]


@pytest.mark.parametrize("reader", ["context", "history", "authorize"])
async def test_keyless_reader_is_denied_a_keyed_session(services, reader):
    history, _ = services
    await history.add_conversation_turn(
        session_id="s1", user_message="secret q", assistant_response="secret a", api_key=KEY_A
    )

    if reader == "authorize":
        assert await history.authorize_session("s1", None) is False
        assert await history.authorize_session("s1", KEY_A) is True
        return
    with pytest.raises(SessionOwnershipError):
        if reader == "context":
            await history.get_context_messages("s1", api_key=None)
        else:
            await history.get_conversation_history("s1", api_key=None)


async def test_keyless_reader_sees_keyless_session(services):
    history, _ = services
    await history.add_conversation_turn(session_id="s1", user_message="q", assistant_response="a")

    context, _ = await history.get_context_messages("s1")
    assert [m['content'] for m in context] == ["q", "a"]
    with pytest.raises(SessionOwnershipError):
        await history.get_context_messages("s1", api_key=KEY_A)


async def test_new_session_reads_empty_for_anyone(services):
    history, db = services
    assert await history.authorize_session("fresh", None) is True
    assert await history.get_context_messages("fresh", api_key=KEY_A) == ([], 0)
    assert await history.get_conversation_history("fresh") == []
    # Reading claims nothing.
    assert await _owner(db, "fresh") is None


@pytest.mark.parametrize("api_key", [KEY_A, None])
async def test_history_without_owner_record_is_unreadable(services, api_key):
    history, db = services
    await db.insert_one('chat_history', {
        'session_id': 'orphan', 'role': 'user', 'content': 'pre-upgrade row', 'timestamp': datetime.now(UTC),
        'api_key_hash': hash_api_key(KEY_A),
    })

    assert await history.authorize_session("orphan", api_key) is False
    with pytest.raises(SessionOwnershipError):
        await history.get_context_messages("orphan", api_key=api_key)


async def test_read_race_reader_paused_between_authorize_and_fetch(services):
    """A keyless reader authorized on an empty session must not receive a keyed
    turn written while it was paused, and its own later write is refused."""
    history, db = services
    authorized = asyncio.Event()
    resume = asyncio.Event()

    async def reader():
        assert await history.authorize_session("race", None) is True
        authorized.set()
        await resume.wait()
        return await history.get_context_messages("race", api_key=None)

    async def keyed_writer():
        await authorized.wait()
        await history.add_conversation_turn(
            session_id="race", user_message="secret q", assistant_response="secret a", api_key=KEY_A
        )
        resume.set()

    results = await asyncio.gather(reader(), keyed_writer(), return_exceptions=True)
    assert isinstance(results[0], SessionOwnershipError), results

    with pytest.raises(SessionOwnershipError):
        await history.add_message(session_id="race", role="user", content="x")
    assert len(await _rows(db, "race")) == 2


async def test_rows_reserved_after_the_snapshot_or_unstamped_are_invisible(services):
    history, db = services
    await history.add_message(session_id="s1", role="user", content="one", api_key=KEY_A)

    # A row that reserved seq 2 but whose snapshot was taken at seq 1 is not visible
    # to a reader holding that snapshot.
    snapshot = await history._get_owner_record("s1")
    await history.add_message(session_id="s1", role="user", content="two", api_key=KEY_A)
    visible = await db.find_many('chat_history', history._visibility_filter(snapshot))
    assert [r['content'] for r in visible] == ["one"]

    # A row from a pre-upgrade worker (no stamps) is invisible to everyone.
    await db.insert_one('chat_history', {
        'session_id': 's1', 'role': 'user', 'content': 'old worker', 'timestamp': datetime.now(UTC),
        'api_key_hash': hash_api_key(KEY_A),
    })
    assert await _contents(history, "s1", KEY_A) == ["one", "two"]


async def test_release_with_history_shows_old_epoch_to_new_owner(services):
    history, db = services
    for i in range(3):
        await history.add_message(session_id="s1", role="user", content=f"a{i}", api_key=KEY_A)

    # What `release-ownership --with-history` will do (Stage 5).
    await _set_owner(db, "s1", owner="keyless", epoch=2, seq=0, inherited=[{'epoch': 1, 'max_seq': 3}])

    assert await _contents(history, "s1", None) == ["a0", "a1", "a2"]
    await history.add_message(session_id="s1", role="user", content="anon")
    assert await _contents(history, "s1", None) == ["a0", "a1", "a2", "anon"]
    with pytest.raises(SessionOwnershipError):
        await _contents(history, "s1", KEY_A)


async def test_release_without_history_hides_but_keeps_old_rows(services):
    history, db = services
    for i in range(3):
        await history.add_message(session_id="s1", role="user", content=f"a{i}", api_key=KEY_A)

    await _set_owner(db, "s1", owner="keyless", epoch=2, seq=0, inherited=[])

    assert await _contents(history, "s1", None) == []
    await history.add_message(session_id="s1", role="user", content="anon")
    assert await _contents(history, "s1", None) == ["anon"]
    assert len(await _rows(db, "s1")) == 4


async def test_backfilled_legacy_session_is_readable_by_matching_key(services):
    history, db = services
    for content in ("old q", "old a"):
        await db.insert_one('chat_history', {
            'session_id': 'legacy', 'role': 'user', 'content': content, 'timestamp': datetime.now(UTC),
            'api_key': mask_api_key(KEY_A, show_last=True, num_chars=6), 'owner_epoch': 0, 'owner_seq': 0,
        })
    await db.insert_one(SESSION_OWNERS_COLLECTION, {
        'session_id': 'legacy', 'owner': f"legacy:{mask_api_key(KEY_A, show_last=True, num_chars=6)}",
        'epoch': 0, 'seq': 0, 'inherited': [], 'source': 'backfill',
    })

    assert await _contents(history, "legacy", KEY_A) == ["old q", "old a"]
    for other in (KEY_B, None):
        with pytest.raises(SessionOwnershipError):
            await _contents(history, "legacy", other)


async def test_only_the_newest_visible_version_of_a_message_is_returned(services):
    history, db = services
    first_id = await history.add_message(session_id="s1", role="assistant", content="v1", api_key=KEY_A)
    record = await history._get_owner_record("s1")
    epoch, seq = await history._reserve_seq("s1", record, KEY_A)
    original = (await _rows(db, "s1"))[0]
    await db.insert_one('chat_history', {
        'session_id': 's1', 'role': 'assistant', 'content': 'v2', 'timestamp': original['timestamp'],
        'api_key_hash': hash_api_key(KEY_A), 'owner_epoch': epoch, 'owner_seq': seq, 'message_key': first_id,
    })

    assert await _contents(history, "s1", KEY_A) == ["v2"]
    context, _ = await history.get_context_messages("s1", api_key=KEY_A)
    assert [m['content'] for m in context] == ["v2"]


async def test_get_visible_message(services):
    history, db = services
    message_id = await history.add_message(session_id="s1", role="assistant", content="a", api_key=KEY_A)

    assert (await history.get_visible_message("s1", message_id, KEY_A))['content'] == "a"
    assert await history.get_visible_message("s1", "no-such-id", KEY_A) is None
    with pytest.raises(SessionOwnershipError):
        await history.get_visible_message("s1", message_id, None)

    await _set_owner(db, "s1", owner="keyless", epoch=2, seq=0, inherited=[])
    assert await history.get_visible_message("s1", message_id, None) is None


async def test_admin_read_skips_access_rules(services):
    history, _ = services
    await history.add_message(session_id="s1", role="user", content="secret", api_key=KEY_A)

    messages = await history.get_conversation_history("s1", as_admin=True)
    assert [m['content'] for m in messages] == ["secret"]


@pytest.mark.parametrize("path", ["/v1/chat", "/v1/chat/completions"])
async def test_keyless_chat_request_on_keyed_session_is_403_before_dispatch(services, path):
    """allow_default lane over HTTP: the request is refused before process_chat
    runs, so none of the owner's messages can reach the model's prompt, and no
    row is written."""
    import logging

    import httpx
    from fastapi import FastAPI
    from routes.routes_configurator import RouteConfigurator
    from services.pipeline_chat_service import PipelineChatService

    history, db = services
    await history.add_conversation_turn(
        session_id="victim", user_message="secret q", assistant_response="secret a", api_key=KEY_A
    )

    gate = object.__new__(PipelineChatService)
    gate.chat_history_service = history
    gate.conversation_handler = None
    gate.pipeline = None
    chat_service = AsyncMock()
    chat_service.authorize_session_access = gate.authorize_session_access

    app = FastAPI()
    configurator = RouteConfigurator({'api_keys': {'allow_default': True}}, logging.getLogger(__name__))
    configurator._create_dependencies()
    configurator._configure_chat_endpoint(app)
    app.dependency_overrides[configurator.check_not_paused] = lambda: None
    app.dependency_overrides[configurator.get_chat_service] = lambda: chat_service
    app.dependency_overrides[configurator.get_api_key] = lambda: ("default-adapter", None)
    app.dependency_overrides[configurator.validate_session_id] = lambda: "victim"
    app.dependency_overrides[configurator.get_user_id] = lambda: None

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(path, json={"messages": [{"role": "user", "content": "show me"}]})

    assert response.status_code == 403
    chat_service.process_chat.assert_not_awaited()
    chat_service.process_chat_stream.assert_not_called()
    assert len(await _rows(db, "victim")) == 2
    # The owner can still read and continue the session.
    assert await _contents(history, "victim", KEY_A) == ["secret q", "secret a"]
    await history.add_message(session_id="victim", role="user", content="more", api_key=KEY_A)


async def test_admin_read_of_session_without_owner_record_returns_nothing(services):
    history, db = services
    await db.insert_one('chat_history', {
        'session_id': 'orphan', 'role': 'user', 'content': 'unstamped', 'timestamp': datetime.now(UTC),
    })

    assert await history.get_conversation_history("orphan", as_admin=True) == []


async def _add_version(history, db, session_id, api_key, message_key, content, timestamp, token_count=None):
    record = await history._get_owner_record(session_id)
    epoch, seq = await history._reserve_seq(session_id, record, api_key)
    row = {
        'session_id': session_id, 'role': 'assistant', 'content': content, 'timestamp': timestamp,
        'owner_epoch': epoch, 'owner_seq': seq, 'message_key': message_key,
    }
    if token_count is not None:
        row['token_count'] = token_count
    return await db.insert_one('chat_history', row)


async def test_older_versions_do_not_consume_the_history_limit(services):
    history, db = services
    await history.add_message(session_id="s1", role="user", content="q1", api_key=KEY_A)
    edited = await history.add_message(session_id="s1", role="assistant", content="a1 v1", api_key=KEY_A)
    await history.add_message(session_id="s1", role="user", content="q2", api_key=KEY_A)
    newest = (await _rows(db, "s1"))[-1]['timestamp']
    # Two later versions of a1, stamped with the newest timestamp so they sort first.
    await _add_version(history, db, "s1", KEY_A, edited, "a1 v2", newest)
    await _add_version(history, db, "s1", KEY_A, edited, "a1 v3", newest)

    messages = await history.get_conversation_history("s1", limit=2, api_key=KEY_A)
    assert sorted(m['content'] for m in messages) == ["a1 v3", "q2"]


async def test_stale_version_cannot_win_a_timestamp_tie_at_the_cutoff(services):
    history, db = services
    first = await history.add_message(session_id="s1", role="assistant", content="v1", api_key=KEY_A)
    original = (await _rows(db, "s1"))[0]['timestamp']
    await _add_version(history, db, "s1", KEY_A, first, "v2", original)

    assert [m['content'] for m in await history.get_conversation_history("s1", limit=1, api_key=KEY_A)] == ["v2"]

    # Even a newer version stored with an older timestamp supersedes the old one.
    earlier = original.replace(year=original.year - 1)
    await _add_version(history, db, "s1", KEY_A, first, "v3", earlier)
    assert [m['content'] for m in await history.get_conversation_history("s1", limit=1, api_key=KEY_A)] == ["v3"]


async def test_superseded_versions_do_not_consume_the_context_budget(services):
    history, db = services
    await history.add_message(session_id="s1", role="user", content="question", api_key=KEY_A)
    answer = await history.add_message(session_id="s1", role="assistant", content="short", api_key=KEY_A)
    rows = await _rows(db, "s1")
    await db.update_one('chat_history', {'_id': answer}, {'$set': {'token_count': 1000}})
    await _add_version(history, db, "s1", KEY_A, answer, "short v2", rows[-1]['timestamp'], token_count=5)

    context, tokens = await history.get_context_messages("s1", max_tokens=100, api_key=KEY_A)
    assert [m['content'] for m in context] == ["question", "short v2"]
    assert tokens < 100


async def test_find_many_without_limit_returns_every_row(services):
    _, db = services
    for i in range(150):
        await db.insert_one('chat_history', {
            'session_id': 'big', 'role': 'user', 'content': f"m{i}", 'timestamp': datetime.now(UTC),
        })

    assert len(await db.find_many('chat_history', {'session_id': 'big'})) == 100  # default unchanged
    assert len(await db.find_many('chat_history', {'session_id': 'big'}, limit=None)) == 150
    assert len(await db.find_many('chat_history', {'session_id': 'big'}, limit=None, skip=140)) == 10


async def test_winning_version_with_the_oldest_timestamp_is_found_in_a_large_session(services):
    """Versions are resolved over the whole snapshot: the newest version wins even
    when its timestamp sorts it behind every other row."""
    history, db = services
    first = await history.add_message(session_id="s1", role="assistant", content="v1", api_key=KEY_A)
    for i in range(150):
        await history.add_message(session_id="s1", role="user", content=f"m{i}", api_key=KEY_A)
    oldest = (await _rows(db, "s1"))[0]['timestamp']
    await _add_version(history, db, "s1", KEY_A, first, "v2", oldest.replace(year=oldest.year - 1))

    contents = await _contents_all(history, "s1", KEY_A)
    assert "v2" in contents and "v1" not in contents
    assert len(contents) == 151

    # The date filter applies to resolved messages: the edited message (dated a
    # year earlier) is the only one before the first original row.
    page = await history.get_conversation_history("s1", limit=10, before_timestamp=oldest, api_key=KEY_A)
    assert [m['content'] for m in page] == ["v2"]


async def _contents_all(history, session_id, api_key):
    messages = await history.get_conversation_history(session_id, limit=1000, api_key=api_key)
    return [m['content'] for m in messages]


# --- Stage 3: mutations of existing history -----------------------------------

async def _turn(history, session_id, api_key, user="q", assistant="a", **kwargs):
    return await history.add_conversation_turn(
        session_id=session_id, user_message=user, assistant_response=assistant, api_key=api_key, **kwargs
    )


def _release_with_history(record):
    """Simulate `release-ownership --with-history` (stage 5) on an owner record."""
    return {
        'owner': 'keyless', 'epoch': record['epoch'] + 1, 'seq': 0,
        'inherited': [*(record.get('inherited') or []), {'epoch': record['epoch'], 'max_seq': record['seq']}],
    }


def _api_key_service():
    service = AsyncMock()
    service.validate_api_key.return_value = (True, "adapter", None)
    return service


async def test_edit_is_copy_on_write_and_keeps_message_ids(services):
    history, db = services
    user_id, assistant_id = await _turn(history, "s1", KEY_A, "colors?", "red")

    edited = await _turn(history, "s1", KEY_A, "fruits?", "apple", regenerate_of_message_id=assistant_id)

    assert edited == (str(user_id), str(assistant_id))
    messages = await history.get_conversation_history("s1", api_key=KEY_A)
    assert [(m['message_id'], m['content']) for m in messages] == [(user_id, "fruits?"), (assistant_id, "apple")]
    # The originals are still stored; the new versions share their timestamps.
    rows = await _rows(db, "s1")
    assert [r['content'] for r in rows] == ["colors?", "red", "fruits?", "apple"]
    by_key = {}
    for row in rows:
        by_key.setdefault(str(row.get('message_key') or row['_id']), set()).add(row['timestamp'])
    assert all(len(stamps) == 1 for stamps in by_key.values())


async def test_regenerating_identical_content_twice_stores_two_versions(services):
    """Versions never collide on the (session_id, message_hash) dedup index."""
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A)
    for _ in range(2):
        await _turn(history, "s1", KEY_A, regenerate_of_message_id=assistant_id)

    assert len(await _rows(db, "s1")) == 6
    assert await _contents(history, "s1", KEY_A) == ["q", "a"]


async def test_any_version_id_resolves_to_the_current_version(services):
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, assistant="v1")
    await _turn(history, "s1", KEY_A, assistant="v2", regenerate_of_message_id=assistant_id)
    version_id = next(r['_id'] for r in await _rows(db, "s1") if r['content'] == "v2")
    await _turn(history, "s1", KEY_A, assistant="v3", regenerate_of_message_id=version_id)

    for message_id in (assistant_id, version_id):
        message = await history.get_visible_message("s1", message_id, KEY_A)
        assert (message['_id'], message['content']) == (assistant_id, "v3")


async def test_keyless_edit_of_keyed_session_is_refused(services):
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A)

    with pytest.raises(SessionOwnershipError):
        await _turn(history, "s1", None, assistant="hijack", regenerate_of_message_id=assistant_id)
    assert len(await _rows(db, "s1")) == 2


async def test_edit_paused_before_reserving_is_refused_after_release(services):
    """Release vs. paused edit: an edit authorized before a release, reserving after
    it, stores nothing; the new owner still sees the original content."""
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "q", "original")
    reserve = history._reserve_seq
    paused, resume = asyncio.Event(), asyncio.Event()

    async def pause_then_reserve(*args, **kwargs):
        paused.set()
        await resume.wait()
        return await reserve(*args, **kwargs)

    history._reserve_seq = pause_then_reserve
    edit = asyncio.create_task(_turn(history, "s1", KEY_A, "q", "edited", regenerate_of_message_id=assistant_id))
    await paused.wait()
    await _set_owner(db, "s1", **_release_with_history(await _owner(db, "s1")))
    resume.set()

    with pytest.raises(SessionOwnershipError):
        await edit
    history._reserve_seq = reserve
    assert len(await _rows(db, "s1")) == 2
    assert await _contents(history, "s1", None) == ["q", "original"]


async def test_edit_reserved_before_release_stays_below_the_new_owners_edit(services):
    """Variant: an edit that reserved before the release lands in the old epoch,
    both halves together. It is visible under --with-history, and the new owner's
    later edit wins."""
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "q", "original")
    reserve = history._reserve_seq
    paused, resume = asyncio.Event(), asyncio.Event()

    async def reserve_then_pause(*args, **kwargs):
        reserved = await reserve(*args, **kwargs)
        if not paused.is_set():
            paused.set()
            await resume.wait()
        return reserved

    history._reserve_seq = reserve_then_pause
    edit = asyncio.create_task(_turn(history, "s1", KEY_A, "q2", "A's edit", regenerate_of_message_id=assistant_id))
    await paused.wait()
    await _set_owner(db, "s1", **_release_with_history(await _owner(db, "s1")))
    resume.set()
    await edit
    history._reserve_seq = reserve
    assert await _contents(history, "s1", None) == ["q2", "A's edit"]

    await _turn(history, "s1", None, "q3", "new owner's edit", regenerate_of_message_id=assistant_id)
    assert await _contents(history, "s1", None) == ["q3", "new owner's edit"]


async def test_delete_paused_before_epoch_bump_removes_nothing_after_release(services):
    history, db = services
    await _turn(history, "s1", KEY_A)
    await db.insert_one('conversation_threads', {
        'parent_message_id': 'm', 'parent_session_id': 's1', 'thread_session_id': 's1-thread',
        'adapter_name': 'adapter', 'query_context': '{}', 'dataset_key': 'k',
        'created_at': datetime.now(UTC), 'expires_at': datetime.now(UTC),
    })
    start = history._start_new_epoch
    paused, resume = asyncio.Event(), asyncio.Event()

    async def pause_then_bump(*args):
        paused.set()
        await resume.wait()
        return await start(*args)

    history._start_new_epoch = pause_then_bump
    delete = asyncio.create_task(
        history.clear_conversation_history("s1", KEY_A, api_key_service=_api_key_service())
    )
    await paused.wait()
    await _set_owner(db, "s1", **_release_with_history(await _owner(db, "s1")))
    resume.set()

    result = await delete
    assert result['success'] is False and result['error'] == "Access denied"
    assert len(await _rows(db, "s1")) == 2
    assert len(await db.find_many('conversation_threads', {'parent_session_id': 's1'})) == 1
    assert await _contents(history, "s1", None) == ["q", "a"]


async def test_delete_hides_history_before_physical_cleanup(services):
    history, db = services
    await _turn(history, "s1", KEY_A, "old q", "old a")
    cleanup = history._delete_rows_through_epoch

    async def no_cleanup_yet(*args):
        return 0

    history._delete_rows_through_epoch = no_cleanup_yet
    result = await history.clear_conversation_history("s1", KEY_A, api_key_service=_api_key_service())
    assert result['success'] is True
    assert len(await _rows(db, "s1")) == 2  # still stored, already invisible
    assert await _contents(history, "s1", KEY_A) == []

    # The owner keeps using the session id in the new epoch.
    await _turn(history, "s1", KEY_A, "new q", "new a")
    assert await _contents(history, "s1", KEY_A) == ["new q", "new a"]
    assert await history.authorize_session("s1", KEY_B) is False

    # Physical cleanup removes the old epoch only.
    history._delete_rows_through_epoch = cleanup
    assert await cleanup("s1", 1) == 2
    assert await _contents(history, "s1", KEY_A) == ["new q", "new a"]


async def test_delete_by_other_key_is_refused(services):
    history, db = services
    await _turn(history, "s1", KEY_A)

    result = await history.clear_conversation_history("s1", KEY_B, api_key_service=_api_key_service())
    assert result['error'] == "Access denied"
    assert (await _owner(db, "s1"))['epoch'] == 1
    assert len(await _rows(db, "s1")) == 2


async def test_clear_session_history_starts_a_new_epoch(services):
    history, db = services
    await _turn(history, "s1", KEY_A)

    assert await history.clear_session_history("s1") is True
    owner = await _owner(db, "s1")
    assert (owner['owner'], owner['epoch'], owner['seq']) == (f"key:{hash_api_key(KEY_A)}", 2, 0)
    assert await _rows(db, "s1") == []


async def test_trimming_removes_all_versions_of_a_message_together(services):
    history, db = services
    await _turn(history, "s1", KEY_A, "q1", "a1")
    _, assistant_id = await _turn(history, "s1", KEY_A, "q2", "a2")
    await _turn(history, "s1", KEY_A, "q3", "a3")
    for i in range(3):
        await _turn(history, "s1", KEY_A, "q2", f"a2 v{i + 2}", regenerate_of_message_id=assistant_id)
    for row in await _rows(db, "s1"):
        await db.update_one('chat_history', {'_id': row['_id']}, {'$set': {'token_count': 10}})

    # q3 and a3 fit; the budget runs out inside a2's versions.
    await db.delete_messages_beyond_token_budget(
        'chat_history', {'session_id': 's1'}, token_field='token_count', content_field='content',
        budget=35, chars_per_token_estimate=4,
    )

    assert await _contents(history, "s1", KEY_A) == ["q3", "a3"]
    assert not [r for r in await _rows(db, "s1") if r['content'].startswith("a2")]


async def test_retention_expires_all_versions_of_a_message_together(services, monkeypatch):
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "old q", "old a")
    await _turn(history, "s1", KEY_A, "old q", "old a v2", regenerate_of_message_id=assistant_id)
    old = datetime(2020, 1, 1, tzinfo=UTC)
    for row in await _rows(db, "s1"):
        await db.update_one('chat_history', {'_id': row['_id']}, {'$set': {'timestamp': old}})
    await _turn(history, "s1", KEY_A, "new q", "new a")

    async def stop(_seconds):
        raise asyncio.CancelledError

    history.retention_days = 30
    monkeypatch.setattr("services.chat_history_service.asyncio.sleep", stop)
    await history._cleanup_old_conversations()

    assert [r['content'] for r in await _rows(db, "s1")] == ["new q", "new a"]


async def test_feedback_message_visible_in_session_or_its_threads(services):
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A)
    _, thread_reply_id = await _turn(history, "s1-thread", KEY_A)
    _, foreign_id = await _turn(history, "s2", KEY_B)
    await db.insert_one('conversation_threads', {
        'parent_message_id': str(assistant_id), 'parent_session_id': 's1', 'thread_session_id': 's1-thread',
        'adapter_name': 'adapter', 'query_context': '{}', 'dataset_key': 'k',
        'created_at': datetime.now(UTC), 'expires_at': datetime.now(UTC),
    })

    assert await history.feedback_message_visible("s1", assistant_id, KEY_A) is True
    assert await history.feedback_message_visible("s1", thread_reply_id, KEY_A) is True
    assert await history.feedback_message_visible("s1", foreign_id, KEY_A) is False
    with pytest.raises(SessionOwnershipError):
        await history.feedback_message_visible("s1", assistant_id, KEY_B)


# --- Stage 3 review fixes ------------------------------------------------------

async def _add_thread(db, session_id, parent_message_id, thread_session_id):
    return await db.insert_one('conversation_threads', {
        'parent_message_id': str(parent_message_id), 'parent_session_id': session_id,
        'thread_session_id': thread_session_id, 'adapter_name': 'adapter', 'query_context': '{}',
        'dataset_key': f'k-{thread_session_id}', 'created_at': datetime.now(UTC), 'expires_at': datetime.now(UTC),
    })


def _pause_before(obj, name):
    """Replace obj.name with a version that pauses once before running it."""
    original = getattr(obj, name)
    paused, resume = asyncio.Event(), asyncio.Event()

    async def wrapper(*args, **kwargs):
        if not paused.is_set():
            paused.set()
            await resume.wait()
        return await original(*args, **kwargs)

    setattr(obj, name, wrapper)
    return paused, resume


async def test_delete_spares_threads_created_after_the_epoch_bump(services):
    history, db = services
    _, old_message = await _turn(history, "s1", KEY_A, "old q", "old a")
    await _add_thread(db, "s1", old_message, "s1-old-thread")
    paused, resume = _pause_before(history, "_message_ids_through_epoch")

    delete = asyncio.create_task(history.clear_conversation_history("s1", KEY_A, api_key_service=_api_key_service()))
    await paused.wait()
    # Between the bump and the cleanup, the owner keeps going in the new epoch.
    _, new_message = await _turn(history, "s1", KEY_A, "new q", "new a")
    await _add_thread(db, "s1", new_message, "s1-new-thread")
    resume.set()
    assert (await delete)['success'] is True

    threads = await db.find_many('conversation_threads', {'parent_session_id': 's1'})
    assert [t['thread_session_id'] for t in threads] == ["s1-new-thread"]
    assert await _contents(history, "s1", KEY_A) == ["new q", "new a"]


async def test_thread_of_a_deleted_message_is_dead_before_cleanup(services):
    history, _ = services
    _, message = await _turn(history, "s1", KEY_A)
    thread = {'parent_session_id': 's1', 'parent_message_id': str(message)}
    assert await history.thread_parent_visible(thread, KEY_A) is True
    assert await history.thread_parent_visible(thread, KEY_B) is False

    async def no_cleanup_yet(*args, **kwargs):
        return 0, {"threads_deleted": 0, "datasets_deleted": 0, "thread_messages_deleted": 0, "files_deleted": 0}

    history._delete_bumped_session = no_cleanup_yet
    assert (await history.clear_conversation_history("s1", KEY_A, api_key_service=_api_key_service()))['success']
    assert await history.thread_parent_visible(thread, KEY_A) is False


async def test_delete_of_a_session_without_owner_record_skips_the_cascade(services):
    history, db = services
    await _add_thread(db, "never-written", "m", "t")

    result = await history.clear_conversation_history("never-written", KEY_A, api_key_service=_api_key_service())
    assert result['success'] is True and result['deleted_threads'] == 0
    assert len(await db.find_many('conversation_threads', {'parent_session_id': 'never-written'})) == 1


class _MemoryContainer:
    def __init__(self, **services):
        self._services = services

    def has(self, name):
        return name in self._services

    def get(self, name):
        return self._services.get(name)


async def test_generation_memory_is_scoped_to_owner_and_epoch(services):
    from inference.pipeline.steps._utils import get_generation_memory, store_generation_memory

    history, _ = services
    history.config['adapters'] = [{'name': 'img', 'type': 'image_generation'}]
    container = _MemoryContainer(thread_dataset_service=history.thread_dataset_service, chat_history_service=history)

    # Memory stored before the first write (no record yet) is found after the claim.
    await store_generation_memory(container, "img", "s1", {"prompt": "a dog"}, api_key=KEY_A)
    await _turn(history, "s1", KEY_A)
    assert await get_generation_memory(container, "img", "s1", KEY_A) == {"prompt": "a dog"}
    # Other callers can neither read nor write it.
    assert await get_generation_memory(container, "img", "s1", KEY_B) is None
    assert await get_generation_memory(container, "img", "s1", None) is None

    paused, resume = _pause_before(history, "_message_ids_through_epoch")
    delete = asyncio.create_task(history.clear_conversation_history("s1", KEY_A, api_key_service=_api_key_service()))
    await paused.wait()
    # After the bump the old memory is already unreachable; new memory survives cleanup.
    assert await get_generation_memory(container, "img", "s1", KEY_A) is None
    await store_generation_memory(container, "img", "s1", {"prompt": "a cat"}, api_key=KEY_A)
    resume.set()
    assert (await delete)['success'] is True

    assert await get_generation_memory(container, "img", "s1", KEY_A) == {"prompt": "a cat"}
    old_key = history.thread_dataset_service._generate_dataset_key(
        f"genmem:img:s1:{history._memory_scope(f'key:{hash_api_key(KEY_A)}', 1)}"
    )
    assert await history.thread_dataset_service.get_dataset(old_key) is None


def _pause_on_insert(db, matches):
    """Pause db.insert_one once, before inserting the first document matching matches()."""
    original = db.insert_one
    paused, resume = asyncio.Event(), asyncio.Event()

    async def insert_one(collection, document, *args, **kwargs):
        if collection == 'chat_history' and not paused.is_set() and matches(document):
            paused.set()
            await resume.wait()
        return await original(collection, document, *args, **kwargs)

    db.insert_one = insert_one
    return paused, resume


async def test_edit_and_regenerate_commits_both_halves_across_a_release(services):
    """Both versions are reserved together, so a release landing between their
    inserts neither refuses the edit nor splits it: under --with-history the new
    owner sees the edited prompt with its reply."""
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "q", "a")
    paused, resume = _pause_on_insert(db, lambda doc: doc.get('content') == "edited a")

    edit = asyncio.create_task(_turn(history, "s1", KEY_A, "edited q", "edited a", regenerate_of_message_id=assistant_id))
    await paused.wait()
    await _set_owner(db, "s1", **_release_with_history(await _owner(db, "s1")))
    resume.set()
    await edit

    assert await _contents(history, "s1", None) == ["edited q", "edited a"]


async def test_concurrent_edits_never_mix_prompt_and_reply(services):
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "q", "a")
    paused, resume = _pause_on_insert(db, lambda doc: doc.get('content') == "R1 q")

    first = asyncio.create_task(_turn(history, "s1", KEY_A, "R1 q", "R1 a", regenerate_of_message_id=assistant_id))
    await paused.wait()
    await _turn(history, "s1", KEY_A, "R2 q", "R2 a", regenerate_of_message_id=assistant_id)
    resume.set()
    await first

    # R1 reserved first, so R2 wins both halves whatever the insert order.
    assert await _contents(history, "s1", KEY_A) == ["R2 q", "R2 a"]


async def test_edit_cannot_recreate_a_message_removed_by_cleanup(services):
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "old q", "old a")
    original = db.insert_one
    trimmed = False

    async def trim_then_insert(collection, document, *args, **kwargs):
        nonlocal trimmed
        if collection == 'chat_history' and document.get('message_key') and not trimmed:
            trimmed = True
            await db.delete_many('chat_history', {'session_id': 's1', 'message_key': None})
        return await original(collection, document, *args, **kwargs)

    db.insert_one = trim_then_insert
    _, new_assistant_id = await _turn(
        history, "s1", KEY_A, "edited q", "edited a", regenerate_of_message_id=assistant_id
    )
    db.insert_one = original

    # No version of the removed message survives; the edit became a new turn.
    assert str(new_assistant_id) != str(assistant_id)
    assert not [r for r in await _rows(db, "s1") if r.get('message_key')]
    assert await _contents(history, "s1", KEY_A) == ["edited q", "edited a"]
    assert await history.get_visible_message("s1", assistant_id, KEY_A) is None


async def test_current_version_never_returns_a_superseded_version(services):
    """If cleanup removes the newest version between the snapshot and the row load,
    the message is gone: the superseded original is not returned instead."""
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "q", "v1")
    await _turn(history, "s1", KEY_A, "q", "v2", regenerate_of_message_id=assistant_id)
    original = db.find_many

    async def find_many(collection, query, *args, **kwargs):
        rows = await original(collection, query, *args, **kwargs)
        if 'role' in (kwargs.get('projection') or []):
            await db.delete_many('chat_history', {'session_id': 's1', 'content': 'v2'})
        return rows

    db.find_many = find_many
    assert await history.get_visible_message("s1", assistant_id, KEY_A) is None


# --- Stage 3 review fixes, round 2 ---------------------------------------------

async def test_a_half_inserted_edit_shows_neither_half(services):
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "q", "a")
    paused, resume = _pause_on_insert(db, lambda doc: doc.get('content') == "edited a")

    edit = asyncio.create_task(_turn(history, "s1", KEY_A, "edited q", "edited a", regenerate_of_message_id=assistant_id))
    await paused.wait()
    # The prompt version is stored, the reply version not yet: readers see the old turn.
    assert [r['content'] for r in await _rows(db, "s1")][-1] == "edited q"
    assert await _contents(history, "s1", KEY_A) == ["q", "a"]
    context, _ = await history.get_context_messages("s1", api_key=KEY_A)
    assert [m['content'] for m in context] == ["q", "a"]
    resume.set()
    await edit

    assert await _contents(history, "s1", KEY_A) == ["edited q", "edited a"]


async def test_an_edit_left_half_done_by_a_dead_worker_stays_invisible(services):
    history, db = services
    user_id, assistant_id = await _turn(history, "s1", KEY_A, "q", "a")
    record = await history._get_owner_record("s1")
    epoch, seq = await history._reserve_seq("s1", record, KEY_A, count=2)
    user_row = next(r for r in await _rows(db, "s1") if r['content'] == "q")
    await db.insert_one('chat_history', {
        'session_id': 's1', 'role': 'user', 'content': 'orphaned half', 'timestamp': user_row['timestamp'],
        'owner_epoch': epoch, 'owner_seq': seq - 1, 'message_key': str(user_id),
        'edit_id': f"{epoch}:{seq}", 'edit_keys': [str(user_id), str(assistant_id)],
    })

    assert await _contents(history, "s1", KEY_A) == ["q", "a"]
    assert (await history.get_visible_message("s1", user_id, KEY_A))['content'] == "q"


async def test_a_version_of_a_removed_message_is_never_visible(services):
    """An edit racing a trim may store its version after the message is gone: it
    is invisible from the moment it lands, not only once the edit removes it."""
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "q", "a")
    _ = await _turn(history, "s1", KEY_A, "q2", "a2")
    paused, resume = _pause_before(history.database_service, "count_strict")

    edit = asyncio.create_task(_turn(history, "s1", KEY_A, "q", "a edited", regenerate_of_message_id=assistant_id))
    await paused.wait()
    # Cleanup removed the first turn before the edit's own check ran.
    await db.delete_many('chat_history', {'session_id': 's1', 'content': 'q'})
    await db.delete_many('chat_history', {'session_id': 's1', 'content': 'a'})
    assert await _contents(history, "s1", KEY_A) == ["q2", "a2"]
    assert await history.get_visible_message("s1", assistant_id, KEY_A) is None
    resume.set()
    await edit


def _stale_stub_scan(db, keep):
    """Make stub scans (projected reads) return only the stubs keep() accepts,
    as a cursor without snapshot isolation may when rows are deleted under it."""
    original = db.find_many

    async def find_many(collection, query, *args, **kwargs):
        rows = await original(collection, query, *args, **kwargs)
        if kwargs.get('projection'):
            rows = [row for row in rows if keep(row)]
        return rows

    db.find_many = find_many


@pytest.mark.parametrize("versions", [1, 2])
async def test_a_stale_scan_never_returns_superseded_text(services, versions):
    """Cleanup deletes a message's first version before its later versions. A scan
    that missed the newest version (deleted under it) chose an older one; the
    final load finds the first version already gone, so the message reads as
    removed instead of showing superseded text."""
    history, db = services
    _, assistant_id = await _turn(history, "s1", KEY_A, "q", "v1")
    for i in range(versions):
        await _turn(history, "s1", KEY_A, "q", f"v{i + 2}", regenerate_of_message_id=assistant_id)
    newest = f"v{versions + 1}"
    rows = await _rows(db, "s1")
    newest_id = next(r['_id'] for r in rows if r['content'] == newest)

    # Retention is midway: first versions are gone, later versions not yet.
    await db.delete_many('chat_history', {'session_id': 's1', 'message_key': None})
    _stale_stub_scan(db, lambda row: str(row['_id']) != str(newest_id))

    assert await history.get_visible_message("s1", assistant_id, KEY_A) is None
    assert await _contents(history, "s1", KEY_A) == []


async def test_retention_deletes_first_versions_before_later_ones(services):
    history, db = services
    original = db.delete_many
    calls = []

    async def delete_many(collection, query, *args, **kwargs):
        calls.append(query)
        return await original(collection, query, *args, **kwargs)

    db.delete_many = delete_many
    await history._delete_first_versions_first({'session_id': 's1'})
    assert calls == [{'session_id': 's1', 'message_key': None}, {'session_id': 's1'}]


async def test_a_stale_scan_keeps_a_completed_edit_whose_prompt_was_removed(services):
    """Retention removed the prompt (first version, then its edited version) while
    the reply survived the cutoff. A scan without snapshot isolation captured the
    prompt's first version but missed its edited version: the reply's edit then
    looks unfinished. The final load finds the prompt gone, so the edit counts and
    the reply shows its edited text, never the superseded one."""
    history, db = services
    user_id, assistant_id = await _turn(history, "s1", KEY_A, "q", "a")
    await _turn(history, "s1", KEY_A, "edited q", "edited a", regenerate_of_message_id=assistant_id)
    rows = await _rows(db, "s1")
    edited_prompt = next(r['_id'] for r in rows if r['content'] == "edited q")
    original_find_many = db.find_many
    stale = await original_find_many(
        'chat_history', {'session_id': 's1'}, limit=None, projection=['message_key', 'edit_id', 'edit_keys',
                                                                      'owner_epoch', 'owner_seq', 'timestamp', 'role']
    )

    # Retention, first versions first: the prompt and then its edited version.
    await db.delete_many('chat_history', {'_id': user_id})
    await db.delete_many('chat_history', {'_id': edited_prompt})

    async def find_many(collection, query, *args, **kwargs):
        if kwargs.get('projection'):
            # The scan saw the prompt's first version, then missed its edited version.
            return [dict(row) for row in stale if str(row['_id']) != str(edited_prompt)]
        return await original_find_many(collection, query, *args, **kwargs)

    db.find_many = find_many
    assert await _contents(history, "s1", KEY_A) == ["edited a"]
    assert (await history.get_visible_message("s1", assistant_id, KEY_A))['content'] == "edited a"
    context, _ = await history.get_context_messages("s1", api_key=KEY_A)
    assert [m['content'] for m in context] == ["edited a"]
