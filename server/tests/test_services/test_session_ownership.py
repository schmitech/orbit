"""
Session ownership: owner records, first-owner claim and write reservation.

See docs/roadmap/session-ownership-keyless-lanes.md (section 1).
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
