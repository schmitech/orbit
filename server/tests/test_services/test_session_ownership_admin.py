"""
Session ownership, stage 5: admin ownership changes (release-ownership,
resolve-denied), their API, audit record and CLI.

See docs/roadmap/complete/session-ownership-keyless-lanes.md (section 1, "Admin
ownership changes", and the acceptance criteria).
"""

import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pytest_asyncio import fixture

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.append(str(SERVER_DIR))
sys.path.append(str(SERVER_DIR.parent))  # for bin.orbit

from middleware.admin_audit_middleware import AdminAuditMiddleware
from routes.admin import chat_history as admin_chat_history
from routes.auth_dependencies import require_admin
from services.chat_history_service import (
    SESSION_OWNERS_COLLECTION,
    ChatHistoryService,
    OwnershipChangeError,
    SessionOwnershipError,
)
from services.session_owner_migration import MIGRATION_MARKER_ID, migrate_session_owners
from services.sqlite_service import SQLiteService
from utils.text_utils import hash_api_key, mask_api_key

KEY_A = "api_tenantAAAAAAAAAAAAAAAAAAAAAAA"
KEY_B = "api_tenantBBBBBBBBBBBBBBBBBBBBBBB"
OWNER_A = f"key:{hash_api_key(KEY_A)}"


def _config(db_path):
    return {
        'internal_services': {'backend': {'type': 'sqlite', 'sqlite': {'database_path': db_path}}},
        'chat_history': {'enabled': True},
    }


@fixture
async def services():
    temp_dir = tempfile.mkdtemp()
    path = os.path.join(temp_dir, "orbit.db")
    SQLiteService.clear_cache()
    db = SQLiteService(_config(path))
    await db.initialize()
    history = ChatHistoryService(_config(path), database_service=db)
    await history.initialize()
    yield history, db
    await history.close()
    db.close()
    SQLiteService.clear_cache()
    shutil.rmtree(temp_dir, ignore_errors=True)


async def _turns(history, session_id, api_key, n, prefix="t"):
    for i in range(n):
        await history.add_conversation_turn(
            session_id=session_id, user_message=f"{prefix}{i}?", assistant_response=f"{prefix}{i}!", api_key=api_key
        )


async def _contents(history, session_id, api_key):
    return [m['content'] for m in await history.get_conversation_history(session_id, api_key=api_key)]


async def _release(history, session_id, with_history):
    return await history.change_session_owner(session_id, "release", "keyless", with_history, "admin")


# --- Release ---------------------------------------------------------------------

async def test_release_with_history(services):
    history, db = services
    await _turns(history, "s1", KEY_A, 3)

    result = await _release(history, "s1", with_history=True)
    assert result["old_owner"] == OWNER_A
    assert result["inherited"] == [{"epoch": 1, "max_seq": 6}]

    assert len(await _contents(history, "s1", None)) == 6
    await _turns(history, "s1", None, 1, prefix="k")
    assert (await _contents(history, "s1", None))[-2:] == ["k0?", "k0!"]
    for call in (history.get_conversation_history("s1", api_key=KEY_A),
                 history.add_conversation_turn(session_id="s1", user_message="x", assistant_response="y", api_key=KEY_A)):
        with pytest.raises(SessionOwnershipError):
            await call
    record = await db.find_one(SESSION_OWNERS_COLLECTION, {'session_id': 's1'})
    assert (record['owner'], record['epoch'], record['source'], record['changed_by']) == ("keyless", 2, "release", "admin")


async def test_release_without_history(services):
    history, db = services
    await _turns(history, "s1", KEY_A, 3)

    await _release(history, "s1", with_history=False)
    assert await _contents(history, "s1", None) == []
    await _turns(history, "s1", None, 1, prefix="k")
    assert await _contents(history, "s1", None) == ["k0?", "k0!"]
    assert await db.count('chat_history', {'session_id': 's1'}) == 8  # old rows still stored


@pytest.mark.parametrize("with_history", [True, False])
async def test_release_against_an_in_flight_write(services, with_history):
    """A write that reserved before the release belongs to the old epoch: visible to
    the new owner exactly when the release kept history. A write that had not
    reserved cannot reserve after it and stores nothing."""
    history, db = services
    await _turns(history, "s1", KEY_A, 1)

    reserved, release_done = asyncio.Event(), asyncio.Event()
    real_insert = db.insert_one

    async def paused_insert(collection, document):
        if collection == 'chat_history' and document.get('content') == "late":
            reserved.set()
            await release_done.wait()
        return await real_insert(collection, document)

    db.insert_one = paused_insert
    writer = asyncio.create_task(history.add_message("s1", "user", "late", api_key=KEY_A))
    await reserved.wait()
    await _release(history, "s1", with_history=with_history)
    release_done.set()
    await writer
    db.insert_one = real_insert

    contents = await _contents(history, "s1", None)
    assert ("late" in contents) is with_history
    with pytest.raises(SessionOwnershipError):
        await history.add_message("s1", "user", "after", api_key=KEY_A)
    assert await db.count('chat_history', {'session_id': 's1', 'content': 'after'}) == 0


async def test_release_against_a_paused_delete(services):
    history, db = services
    await _turns(history, "s1", KEY_A, 2)
    api_keys = SimpleNamespace(validate_api_key=AsyncMock(return_value=(True, "demo", None)))

    real_bump = history._start_new_epoch

    async def release_first(session_id, record):
        await _release(history, session_id, with_history=True)
        return await real_bump(session_id, record)

    history._start_new_epoch = release_first
    result = await history.clear_conversation_history("s1", api_key=KEY_A, api_key_service=api_keys)
    assert result["success"] is False
    assert await db.count('chat_history', {'session_id': 's1'}) == 4
    assert len(await _contents(history, "s1", None)) == 4


async def test_release_retries_when_a_write_moves_seq(services):
    history, _db = services
    await _turns(history, "s1", KEY_A, 1)
    stale = await history._get_owner_record("s1")
    await history.add_message("s1", "user", "between", api_key=KEY_A)

    real_get = history._get_owner_record
    calls = []

    async def first_read_stale(session_id):
        calls.append(session_id)
        return dict(stale) if len(calls) == 1 else await real_get(session_id)

    history._get_owner_record = first_read_stale
    result = await _release(history, "s1", with_history=True)
    history._get_owner_record = real_get
    assert len(calls) == 2
    assert result["inherited"] == [{"epoch": 1, "max_seq": 3}]
    assert "between" in await _contents(history, "s1", None)


async def test_release_refuses_sessions_not_owned_by_a_key(services):
    history, _db = services
    await _turns(history, "anon", None, 1)
    with pytest.raises(OwnershipChangeError):
        await _release(history, "anon", with_history=True)
    with pytest.raises(OwnershipChangeError):
        await _release(history, "missing", with_history=True)


# --- Backfilled sessions: legacy and denied ----------------------------------------

async def _legacy(db, session_id, api_key_hash=None, api_key=None, content="old"):
    await db.insert_one('chat_history', {
        'session_id': session_id, 'role': 'user', 'content': content,
        'timestamp': datetime.now(UTC), 'api_key_hash': api_key_hash, 'api_key': api_key,
    })


async def _backfilled(db, path):
    await _legacy(db, "legacy", api_key=mask_api_key(KEY_A, show_last=True, num_chars=6), content="l1")
    await _legacy(db, "denied", api_key_hash=hash_api_key(KEY_A), api_key="...x", content="d1")
    await _legacy(db, "denied", api_key_hash=hash_api_key(KEY_B), api_key="...y", content="d2")
    await db.delete_one('system_state', {'_id': MIGRATION_MARKER_ID})  # reopen the cutover for this test
    await migrate_session_owners(db)
    history = ChatHistoryService(_config(path), database_service=db)
    await history.initialize()
    return history


async def test_legacy_session_after_release_with_history(services):
    _history, db = services
    history = await _backfilled(db, db.database_path)
    assert await _contents(history, "legacy", KEY_A) == ["l1"]
    await _release(history, "legacy", with_history=True)
    assert await _contents(history, "legacy", None) == ["l1"]
    await history.close()


@pytest.mark.parametrize("with_history, expected", [(True, ["d1", "d2"]), (False, [])])
async def test_resolve_denied(services, with_history, expected):
    _history, db = services
    history = await _backfilled(db, db.database_path)
    for caller in (KEY_A, KEY_B, None):
        with pytest.raises(SessionOwnershipError):
            await history.get_conversation_history("denied", api_key=caller)

    preview = await history.preview_ownership_change("denied", "resolve", OWNER_A, with_history)
    assert (preview["messages"], preview["writers"]) == (2, 2)

    result = await history.change_session_owner("denied", "resolve", OWNER_A, with_history, "admin")
    assert result["inherited"] == ([{"epoch": 0, "max_seq": 0}] if with_history else [])
    assert await _contents(history, "denied", KEY_A) == expected
    with pytest.raises(SessionOwnershipError):
        await history.get_conversation_history("denied", api_key=KEY_B)
    await history.close()


async def test_resolve_denied_validates_its_input(services):
    history, _db = services
    await _turns(history, "keyed", KEY_A, 1)
    with pytest.raises(OwnershipChangeError, match="not denied"):
        await history.change_session_owner("keyed", "resolve", "keyless", True, "admin")
    history2 = await _backfilled(_db, _db.database_path)
    for bad in ("key:short", "legacy:...x", "denied", "anyone"):
        with pytest.raises(OwnershipChangeError, match="new owner"):
            await history2.change_session_owner("denied", "resolve", bad, True, "admin")
    await history2.close()


# --- Configuration transition, full cycle (service level) --------------------------

async def test_configuration_transition_full_cycle(services):
    history, _db = services
    # 1. keys enabled: key A creates S1 and S3.
    await _turns(history, "S1", KEY_A, 1, prefix="a")
    await _turns(history, "S3", KEY_A, 1, prefix="c")
    # 2. keys disabled: a keyless request on S1 is refused; a new keyless S2 works.
    with pytest.raises(SessionOwnershipError):
        await history.get_conversation_history("S1", api_key=None)
    await _turns(history, "S2", None, 1, prefix="b")
    # 3. release S1 with history: keyless sees A's earlier turns.
    await _release(history, "S1", with_history=True)
    assert await _contents(history, "S1", None) == ["a0?", "a0!"]
    # 4. keys enabled again: A is refused on S1 and S2, S3 is still A's;
    #    keyless callers may use S1 and S2 only (the allow_default lane), never S3.
    for session_id in ("S1", "S2"):
        with pytest.raises(SessionOwnershipError):
            await history.get_conversation_history(session_id, api_key=KEY_A)
        assert await _contents(history, session_id, None)
    assert await _contents(history, "S3", KEY_A) == ["c0?", "c0!"]
    await _turns(history, "S3", KEY_A, 1, prefix="d")
    with pytest.raises(SessionOwnershipError):
        await history.get_conversation_history("S3", api_key=None)


# --- API and audit ----------------------------------------------------------------

RELEASE = "/admin/chat-sessions/release-ownership"
RESOLVE = "/admin/chat-sessions/resolve-denied"


def _api(history, admin_user=None):
    captured = []
    audit_service = Mock(admin_events_enabled=True)
    audit_service.log_admin_event = AsyncMock(side_effect=captured.append)

    app = FastAPI()
    app.add_middleware(AdminAuditMiddleware, config={})
    app.include_router(admin_chat_history.router, prefix="/admin")
    app.state.audit_service = audit_service
    app.state.chat_history_service = history
    user = {"current": admin_user or {"id": "u1", "username": "root", "roles": ["admin"]}}

    async def fake_admin(request: Request):
        request.state.current_user = user["current"]
        return user["current"]

    app.dependency_overrides[require_admin] = fake_admin
    client = TestClient(app)
    client.as_admin = lambda u: user.__setitem__("current", u)
    return client, captured


async def _post(client, path, body):
    return await asyncio.to_thread(client.post, path, json=body)


async def test_api_previews_then_applies_and_audits(services):
    history, db = services
    await _turns(history, "s1", KEY_A, 2)
    client, audit = _api(history)

    preview = await _post(client, f"{RELEASE}/preview", {"session_id": "s1", "history": "with"})
    assert preview.status_code == 200
    assert preview.json()["sessions"][0]["messages"] == 4
    assert (await db.find_one(SESSION_OWNERS_COLLECTION, {'session_id': 's1'}))['owner'] == OWNER_A
    assert audit == []  # previews are read-only and not audited

    applied = await _post(client, RELEASE, {"preview_token": preview.json()["preview_token"]})
    assert applied.status_code == 200
    record = await db.find_one(SESSION_OWNERS_COLLECTION, {'session_id': 's1'})
    assert (record['owner'], record['changed_by']) == ("keyless", "root")

    event = audit[-1]
    assert event.event_type == "admin.chat_session.release_ownership"
    assert event.resource_id == "s1"
    assert event.actor_id == "u1"
    summary = event.request_summary
    assert "preview_token" not in summary
    assert summary["history"] == "with"
    assert summary["new_owner"] == "keyless"
    assert summary["changes"] == [{"session_id": "s1", "old_owner": OWNER_A, "inherited": [{"epoch": 1, "max_seq": 4}]}]


async def test_api_all_keyed_applies_only_the_previewed_sessions(services):
    history, db = services
    await _turns(history, "k1", KEY_A, 1)
    await _turns(history, "k2", KEY_B, 1)
    await _turns(history, "anon", None, 1)
    client, _audit = _api(history)
    preview = (await _post(client, f"{RELEASE}/preview", {"all_keyed": True, "history": "without"})).json()
    assert sorted(s["session_id"] for s in preview["sessions"]) == ["k1", "k2"]

    # A keyed session created while the admin reviews the preview is not released.
    await _turns(history, "k3", KEY_A, 1)
    response = await _post(client, RELEASE, {"preview_token": preview["preview_token"]})
    assert response.status_code == 200
    owners = {r['session_id']: r['owner'] for r in await db.find_many(SESSION_OWNERS_COLLECTION, {}, limit=None)}
    assert owners == {"k1": "keyless", "k2": "keyless", "anon": "keyless", "k3": OWNER_A}


@pytest.mark.parametrize("path, body", [
    (f"{RELEASE}/preview", {"session_id": "s1"}),                                       # no history choice
    (f"{RELEASE}/preview", {"session_id": "s1", "history": "maybe"}),                   # invalid choice
    (f"{RELEASE}/preview", {"history": "with"}),                                        # nothing selected
    (f"{RELEASE}/preview", {"session_id": "s1", "all_keyed": True, "history": "with"}),  # both selectors
    (RELEASE, {"session_id": "s1", "history": "with"}),                                 # apply without a preview
    (RELEASE, {"targets": [{"session_id": "s1", "owner": OWNER_A, "epoch": 1}], "history": "with"}),
])
async def test_api_refuses_requests_without_a_history_choice_or_a_preview(services, path, body):
    history, db = services
    await _turns(history, "s1", KEY_A, 1)
    client, _audit = _api(history)
    response = await _post(client, path, body)
    assert response.status_code == 422
    assert (await db.find_one(SESSION_OWNERS_COLLECTION, {'session_id': 's1'}))['owner'] == OWNER_A


async def test_api_apply_requires_a_genuine_preview_token(services, monkeypatch):
    """Targets cannot be supplied directly: apply takes only a token the server
    signed when it previewed, bound to the operation, the admin and an expiry."""
    history, db = services
    await _turns(history, "s1", KEY_A, 1)
    await _turns(history, "s2", KEY_A, 1)
    client, _audit = _api(history)
    token = (await _post(client, f"{RELEASE}/preview", {"session_id": "s1", "history": "with"})).json()["preview_token"]

    body, _, mac = token.rpartition(".")
    payload = json.loads(base64.urlsafe_b64decode(body))
    payload["targets"].append({"session_id": "s2", "owner": OWNER_A, "epoch": 1})
    forged = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).decode()
    assert (await _post(client, RELEASE, {"preview_token": f"{forged}.{mac}"})).status_code == 400
    assert (await _post(client, RESOLVE, {"preview_token": token})).status_code == 400  # other operation

    client.as_admin({"id": "u2", "username": "other", "roles": ["admin"]})
    assert (await _post(client, RELEASE, {"preview_token": token})).status_code == 403
    client.as_admin({"id": "u1", "username": "root", "roles": ["admin"]})

    monkeypatch.setattr(admin_chat_history.time, "time", lambda: datetime.now(UTC).timestamp() + 3600)
    assert (await _post(client, RELEASE, {"preview_token": token})).status_code == 409
    monkeypatch.undo()

    owners = {r['session_id']: r['owner'] for r in await db.find_many(SESSION_OWNERS_COLLECTION, {}, limit=None)}
    assert owners == {"s1": OWNER_A, "s2": OWNER_A}
    assert (await _post(client, RELEASE, {"preview_token": token})).status_code == 200


async def test_api_refused_change_is_a_conflict(services):
    history, _db = services
    await _turns(history, "anon", None, 1)
    client, _audit = _api(history)
    response = await _post(client, f"{RESOLVE}/preview", {"session_id": "anon", "owner": "keyless", "history": "with"})
    assert response.status_code == 409
    assert "not denied" in response.json()["detail"]


async def test_target_changed_since_preview_is_refused_and_partial_result_audited(services):
    history, db = services
    await _turns(history, "k1", KEY_A, 1)
    await _turns(history, "k2", KEY_B, 1)
    client, audit = _api(history)
    token = (await _post(client, f"{RELEASE}/preview", {"all_keyed": True, "history": "with"})).json()["preview_token"]

    # k2's owner deletes its history after the preview: a new epoch, so the
    # preview no longer describes it.
    await history._start_new_epoch("k2", await history._get_owner_record("k2"))

    response = await _post(client, RELEASE, {"preview_token": token})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["changed"] == ["k1"]
    assert [f["session_id"] for f in detail["failed"]] == ["k2"]
    owners = {r['session_id']: r['owner'] for r in await db.find_many(SESSION_OWNERS_COLLECTION, {}, limit=None)}
    assert owners == {"k1": "keyless", "k2": f"key:{hash_api_key(KEY_B)}"}

    summary = audit[-1].request_summary
    assert [c["session_id"] for c in summary["changes"]] == ["k1"]
    assert [f["session_id"] for f in summary["failed"]] == ["k2"]
    assert summary["sessions_changed"] == 1


async def test_bulk_audit_records_every_session(services):
    history, _db = services
    for i in range(120):
        await history.add_message(f"k{i:03d}", "user", "hi", api_key=KEY_A)
    client, audit = _api(history)
    token = (await _post(client, f"{RELEASE}/preview", {"all_keyed": True, "history": "without"})).json()["preview_token"]
    assert (await _post(client, RELEASE, {"preview_token": token})).status_code == 200
    summary = audit[-1].request_summary
    assert summary["sessions_changed"] == 120
    assert len(summary["changes"]) == 120


async def test_preview_counts_messages_not_stored_versions(services):
    history, _db = services
    _user_id, assistant_id = await history.add_conversation_turn(
        session_id="s1", user_message="q", assistant_response="a", api_key=KEY_A
    )
    await history.add_conversation_turn(
        session_id="s1", user_message="q2", assistant_response="a2", api_key=KEY_A,
        regenerate_of_message_id=assistant_id,
    )
    assert len(await _contents(history, "s1", KEY_A)) == 2
    preview = await history.preview_ownership_change("s1", "release", "keyless", True)
    assert preview["messages"] == 2
    assert preview["visible_to_new_owner"] == 2



# --- CLI ----------------------------------------------------------------------------

def _cli(command_cls, argv, preview_sessions=1):
    import argparse

    api = MagicMock()
    preview = {"history": "with", "new_owner": "keyless", "preview_token": "tok", "sessions": [
        {"session_id": f"s{i}", "old_owner": OWNER_A, "epoch": 1, "new_owner": "keyless",
         "messages": 2, "writers": 1, "visible_to_new_owner": 2}
        for i in range(preview_sessions)
    ]}
    applied = {"history": "with", "new_owner": "keyless", "sessions": preview["sessions"]}
    api.preview_release_session_ownership.return_value = preview
    api.preview_resolve_denied_session.return_value = preview
    api.release_session_ownership.return_value = applied
    api.resolve_denied_session.return_value = applied
    command = command_cls(api, MagicMock())
    parser = argparse.ArgumentParser()
    command.add_arguments(parser)
    return command, api, parser.parse_args(argv)


@pytest.mark.parametrize("argv", [
    ["--session", "s1"],
    ["--session", "s1", "--with-history", "--without-history"],
    ["--with-history"],
    ["--session", "s1", "--all-keyed", "--with-history"],
])
def test_cli_release_requires_one_target_and_one_history_choice(argv):
    from bin.orbit.commands.sessions import SessionReleaseOwnershipCommand

    with pytest.raises(SystemExit):
        _cli(SessionReleaseOwnershipCommand, argv)


def test_cli_resolve_requires_a_history_choice():
    from bin.orbit.commands.sessions import SessionResolveDeniedCommand

    with pytest.raises(SystemExit):
        _cli(SessionResolveDeniedCommand, ["--session", "d", "--owner", "keyless"])


def test_cli_refuses_non_interactively_without_yes(monkeypatch):
    from bin.orbit.commands.sessions import SessionReleaseOwnershipCommand

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    command, api, args = _cli(SessionReleaseOwnershipCommand, ["--all-keyed", "--with-history"])
    assert command.execute(args) == 1
    api.preview_release_session_ownership.assert_called_once()
    api.release_session_ownership.assert_not_called()


def test_cli_previews_then_applies_the_preview_token_with_yes():
    from bin.orbit.commands.sessions import SessionResolveDeniedCommand

    command, api, args = _cli(
        SessionResolveDeniedCommand, ["--session", "d", "--owner", OWNER_A, "--without-history", "--yes"]
    )
    assert command.execute(args) == 0
    api.preview_resolve_denied_session.assert_called_once_with(session_id="d", owner=OWNER_A, history="without")
    api.resolve_denied_session.assert_called_once_with("tok")


def test_cli_lists_every_bulk_target(monkeypatch, capsys):
    from bin.orbit.commands import sessions as sessions_cli
    from rich.console import Console

    monkeypatch.setattr(sessions_cli, "console", Console(width=200, force_terminal=False))
    command, _api_mock, args = _cli(sessions_cli.SessionReleaseOwnershipCommand,
                                    ["--all-keyed", "--with-history", "--yes"], preview_sessions=60)
    assert command.execute(args) == 0
    out = capsys.readouterr().out
    assert all(f"s{i} " in out for i in range(60))
