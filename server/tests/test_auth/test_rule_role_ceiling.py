"""GHSA-w673-r5q8-q376: identity rules and session revocation honor the role ceiling.

A ``user-manager`` must not be able to cut off, or restore, an account whose
permissions it does not hold. Real routes over a real SQLite backend.
"""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

SERVER_DIR = Path(__file__).parent.parent.parent.absolute()
sys.path.append(str(SERVER_DIR))

from routes.auth_routes import auth_router
from services import identity_rule_lock as lock
from services.auth_service import AuthService
from services.sqlite_service import SQLiteService

PASSWORD = "Passw0rd!123"
ACCOUNTS = {"boss": "admin", "opal": "operator", "nico": "user", "uma": "user-manager"}


class Env:
    def __init__(self, service, client):
        self.service, self.client = service, client
        self.ids, self.tokens = {}, {}

    async def call(self, caller, method, path, **kwargs):
        headers = {"Authorization": f"Bearer {self.tokens[caller]}"}
        return await self.client.request(method, f"/auth{path}", headers=headers, **kwargs)

    async def signed_in(self, name):
        return (await self.service.validate_token(self.tokens[name]))[0]

    async def session_id(self, name):
        return (await self.service.list_sessions(self.ids[name]))[0]["id"]

    async def add_external(self, name, role):
        """An already provisioned external account."""
        self.ids[name] = str(await self.service.database.insert_one("users", {
            "username": f"entra:{name}", "email": f"{name}@corp.example.com", "password": "",
            "role": role, "roles": [role], "active": True, "provider": "entra",
            "created_at": datetime.now(UTC),
        }))


@pytest_asyncio.fixture
async def env(tmp_path):
    config = {
        "general": {},
        "auth": {
            "default_admin_username": "admin",
            "default_admin_password": "admin12345",
            "blacklist": {"cache_ttl": 0},
            "allowlist": {"cache_ttl": 0},
            "providers": {"enabled": True, "access_control": "allowlist"},
        },
        "internal_services": {
            "backend": {"type": "sqlite", "sqlite": {"database_path": str(tmp_path / "orbit.db")}}
        },
    }
    service = AuthService(config, SQLiteService(config))
    await service.database.initialize()
    await service.initialize()

    app = FastAPI()
    app.state.auth_service = service
    app.include_router(auth_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        env = Env(service, client)
        for name, role in ACCOUNTS.items():
            env.ids[name] = str(await service.create_user(name, PASSWORD, roles=[role]))
            response = await client.post("/auth/login", json={"username": name, "password": PASSWORD})
            assert response.status_code == 200, response.text
            env.tokens[name] = response.json()["token"]
        yield env
    await service.close()


def rule(pattern, entry_type="username"):
    return {"pattern": pattern, "entry_type": entry_type}


@pytest.mark.asyncio
@pytest.mark.parametrize("pattern", ["boss", "opal", "[!u]*"])
async def test_user_manager_cannot_blacklist_accounts_beyond_ceiling(env, pattern):
    response = await env.call("uma", "POST", "/blacklist", json=rule(pattern))
    assert response.status_code == 403
    assert await env.service.blacklist.list_rules() == []
    assert await env.signed_in("boss") and await env.signed_in("opal")


@pytest.mark.asyncio
async def test_user_manager_cannot_blacklist_admin_by_user_id(env):
    response = await env.call("uma", "POST", "/blacklist", json=rule(env.ids["boss"], "user_id"))
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_user_manager_can_still_manage_rules_within_ceiling(env):
    created = await env.call("uma", "POST", "/blacklist", json=rule("nico"))
    assert created.status_code == 200
    assert created.json()["revoked_sessions"] == 1
    path = f"/blacklist/{created.json()['id']}"
    assert (await env.call("uma", "PUT", path, json=rule("*@spam.example", "email"))).status_code == 200
    assert (await env.call("uma", "DELETE", path)).status_code == 200


@pytest.mark.asyncio
async def test_user_manager_cannot_widen_a_rule_onto_an_admin(env):
    created = await env.call("uma", "POST", "/blacklist", json=rule("nico"))
    response = await env.call("uma", "PUT", f"/blacklist/{created.json()['id']}", json=rule("boss"))
    assert response.status_code == 403
    assert await env.signed_in("boss")


@pytest.mark.asyncio
async def test_user_manager_cannot_lift_a_block_on_an_operator(env):
    """Same ceiling as /activate: only an admin may restore an operator."""
    created = await env.call("boss", "POST", "/blacklist", json=rule("opal"))
    assert created.status_code == 200
    path = f"/blacklist/{created.json()['id']}"
    assert (await env.call("uma", "PUT", path, json=rule("nobody"))).status_code == 403
    assert (await env.call("uma", "DELETE", path)).status_code == 403
    assert (await env.call("boss", "DELETE", path)).status_code == 200


@pytest.mark.asyncio
async def test_unreadable_user_list_fails_closed(env, monkeypatch):
    """list_users reports a database error as an empty list."""
    async def no_users(*_args, **_kwargs):
        return []

    monkeypatch.setattr(env.service, "list_users", no_users)
    assert (await env.call("uma", "POST", "/blacklist", json=rule("boss"))).status_code == 503
    assert await env.service.blacklist.list_rules() == []


@pytest.mark.asyncio
async def test_user_manager_cannot_withdraw_clearance_of_external_operator(env):
    await env.add_external("olga", "operator")
    created = await env.call("boss", "POST", "/allowlist", json=rule("*@corp.example.com", "email"))
    path = f"/allowlist/{created.json()['id']}"
    assert (await env.call("uma", "PUT", path, json=rule("x@corp.example.com", "email"))).status_code == 403
    assert (await env.call("uma", "DELETE", path)).status_code == 403
    assert len(await env.service.allowlist.list_rules()) == 1
    # An edit that keeps the operator cleared withdraws nothing.
    assert (await env.call("uma", "PUT", path, json=rule("olga@*", "email"))).status_code == 200
    assert (await env.call("boss", "DELETE", path)).status_code == 200


@pytest.mark.asyncio
async def test_user_manager_can_withdraw_clearance_of_external_user(env):
    # An operator who is already uncleared must not block unrelated changes.
    await env.add_external("olga", "operator")
    await env.add_external("ned", "user")
    created = await env.call("uma", "POST", "/allowlist", json=rule("ned@*", "email"))
    assert (await env.call("uma", "DELETE", f"/allowlist/{created.json()['id']}")).status_code == 200


@pytest.mark.asyncio
async def test_user_manager_cannot_revoke_operator_session(env):
    session_id = await env.session_id("opal")
    response = await env.call("uma", "DELETE", f"/users/{env.ids['opal']}/sessions/{session_id}")
    assert response.status_code == 403
    # Nor through the self-service route, which is for the caller's own sessions.
    assert (await env.call("uma", "DELETE", f"/sessions/{session_id}")).status_code == 404
    assert await env.signed_in("opal")


@pytest.mark.asyncio
async def test_permitted_session_revocation_still_works(env):
    for caller, target in (("uma", "nico"), ("boss", "opal")):
        path = f"/users/{env.ids[target]}/sessions/{await env.session_id(target)}"
        assert (await env.call(caller, "DELETE", path)).status_code == 200
        assert not await env.signed_in(target)
    assert (await env.call("uma", "DELETE", f"/sessions/{await env.session_id('uma')}")).status_code == 200
    assert not await env.signed_in("uma")


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_alternate_id_spelling_does_not_bypass_ceiling(env, monkeypatch, method):
    """MongoDB resolves an uppercase id to the same rule; emulate that here."""
    await env.add_external("olga", "operator")
    created = await env.call("boss", "POST", "/allowlist", json=rule("olga@*", "email"))
    rule_id = created.json()["id"]
    assert rule_id.upper() != rule_id

    async def fold_case(id_value):
        return str(id_value).lower()

    monkeypatch.setattr(env.service.database, "ensure_id_is_object_id", fold_case)
    body = {"json": rule("nobody@*", "email")} if method == "PUT" else {}
    response = await env.call("uma", method, f"/allowlist/{rule_id.upper()}", **body)
    assert response.status_code == 403
    assert [r["pattern"] for r in await env.service.allowlist.list_rules()] == ["olga@*"]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_concurrent_changes_cannot_jointly_withdraw_clearance(env, monkeypatch, method):
    """Each change alone leaves the operator cleared by the other rule."""
    await env.add_external("olga", "operator")
    paths = []
    for pattern in ("olga@*", "*@corp.example.com"):
        created = await env.call("boss", "POST", "/allowlist", json=rule(pattern, "email"))
        paths.append(f"/allowlist/{created.json()['id']}")

    list_users = env.service.list_users

    async def slow_list_users(*args, **kwargs):
        await asyncio.sleep(0.2)  # hold the window between check and write open
        return await list_users(*args, **kwargs)

    monkeypatch.setattr(env.service, "list_users", slow_list_users)
    responses = await asyncio.gather(*(
        env.call("uma", method, path, **({"json": rule(f"nobody{i}@*", "email")} if method == "PUT" else {}))
        for i, path in enumerate(paths)
    ))
    assert sorted(r.status_code for r in responses) == [200, 403]
    olga = await env.service.get_user_by_id(env.ids["olga"])
    assert await env.service.allowlist.is_user_cleared(olga)


@pytest.mark.asyncio
async def test_unreadable_rule_list_fails_closed(env, monkeypatch):
    """list_rules reports a database error as an empty list."""
    await env.add_external("olga", "operator")
    created = await env.call("boss", "POST", "/allowlist", json=rule("olga@*", "email"))

    async def no_rules():
        return []

    with monkeypatch.context() as patched:
        patched.setattr(env.service.allowlist, "list_rules", no_rules)
        response = await env.call("uma", "DELETE", f"/allowlist/{created.json()['id']}")
    assert response.status_code == 503
    assert len(await env.service.allowlist.list_rules()) == 1


@pytest.mark.asyncio
async def test_lock_blocks_other_writers_until_released_or_expired(env, monkeypatch):
    monkeypatch.setattr(lock, "WAIT_SECONDS", 0.2)
    database = env.service.database
    created = await env.call("uma", "POST", "/blacklist", json=rule("nico"))
    path = f"/blacklist/{created.json()['id']}"

    async with lock.identity_rule_lock(database):
        assert (await env.call("uma", "DELETE", path)).status_code == 503
        assert (await env.call("nico", "DELETE", path)).status_code == 401  # refused before the lock

    # A lock left by a crashed worker is taken over once it expires.
    for age, status in ((-30, 503), (1, 200)):
        await database.update_one(lock.COLLECTION, {"_id": lock.LOCK_ID}, {
            "$set": {"expires_at": datetime.now(UTC) - timedelta(seconds=age)},
        })
        assert (await env.call("uma", "DELETE", path)).status_code == status


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_stalled_writer_cannot_write_after_losing_the_lock(env, monkeypatch, method):
    """A request that outlives its lease must not apply its outdated decision."""
    await env.add_external("olga", "operator")
    paths = []
    for pattern in ("olga@*", "*@corp.example.com"):
        created = await env.call("boss", "POST", "/allowlist", json=rule(pattern, "email"))
        paths.append(f"/allowlist/{created.json()['id']}")

    monkeypatch.setattr(lock, "LEASE_SECONDS", 0)
    checked, resume = asyncio.Event(), asyncio.Event()
    clears_under = env.service.allowlist.clears_under

    async def stall_first(*args):
        result = await clears_under(*args)
        if not checked.is_set() and args[1].get("email") == "olga@corp.example.com":
            checked.set()
            await resume.wait()
        return result

    monkeypatch.setattr(env.service.allowlist, "clears_under", stall_first)
    body = {"json": rule("nobody@*", "email")} if method == "PUT" else {}
    stalled = asyncio.create_task(env.call("uma", method, paths[0], **body))
    await checked.wait()
    assert (await env.call("uma", "DELETE", paths[1])).status_code == 200  # olga@* still clears her
    resume.set()

    assert (await stalled).status_code == 503
    assert [r["pattern"] for r in await env.service.allowlist.list_rules()] == ["olga@*"]
