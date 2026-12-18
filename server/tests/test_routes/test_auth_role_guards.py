"""Regression tests for user-role management route guards."""

import pytest
from fastapi import HTTPException
from routes.auth_routes import (
    RegisterRequest,
    ResetPasswordRequest,
    SetRolesRequest,
    activate_user,
    admin_reset_mfa,
    deactivate_user,
    delete_user,
    register_user,
    reset_user_password,
    set_user_roles,
)


class _RoleService:
    async def set_roles(self, *_args):
        raise AssertionError("Self-role updates must not reach the service")


@pytest.mark.asyncio
async def test_set_user_roles_rejects_self_assignment():
    with pytest.raises(HTTPException) as exc_info:
        await set_user_roles(
            user_id="current-user-id",
            request=SetRolesRequest(roles=["user"]),
            current_user={"id": "current-user-id", "permissions": ["users.manage"]},
            auth_service=_RoleService(),
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Cannot change your own roles"


# GHSA-gv84-pf58-vjf8: privilege ceiling for delegated user administration.

USER_MANAGER = {"id": "manager-id", "roles": ["user-manager"], "permissions": ["users.manage", "sessions.manage"]}
ADMIN = {"id": "admin-caller-id", "roles": ["admin"], "permissions": ["*"]}


class _TargetService:
    """Returns a fixed target account; any mutation reaching it is recorded."""

    password_policy = None

    def __init__(self, target_roles, authz_version=7):
        self.target_roles = target_roles
        self.authz_version = authz_version
        self.mutated = False
        self.expected_versions = []

    def validate_password(self, *_args):
        return None

    async def get_user_by_id(self, user_id):
        return {"id": user_id, "roles": self.target_roles, "authz_version": self.authz_version}

    async def _mutate(self, *_args, expected_version=None, **_kwargs):
        self.mutated = True
        self.expected_versions.append(expected_version)
        return True

    set_roles = reset_user_password = delete_user = update_user_status = _mutate

    async def create_user(self, *_args, **_kwargs):
        self.mutated = True
        return "new-user-id"


async def _call_all_target_routes(caller, service):
    """Invoke every route that acts on an existing account; return status codes."""
    calls = [
        lambda: reset_user_password(
            request=ResetPasswordRequest(user_id="target-id", new_password="NewPassw0rd!"),
            current_user=caller, auth_service=service),
        lambda: set_user_roles(user_id="target-id", request=SetRolesRequest(roles=["user"]),
                               current_user=caller, auth_service=service),
        lambda: delete_user(user_id="target-id", current_user=caller, auth_service=service),
        lambda: deactivate_user(user_id="target-id", current_user=caller, auth_service=service),
        lambda: activate_user(user_id="target-id", current_user=caller, auth_service=service),
    ]
    codes = []
    for call in calls:
        try:
            await call()
            codes.append(200)
        except HTTPException as e:
            codes.append(e.status_code)
    return codes


@pytest.mark.asyncio
async def test_user_manager_cannot_act_on_admin_account():
    service = _TargetService(["admin"])
    assert await _call_all_target_routes(USER_MANAGER, service) == [403] * 5
    assert service.mutated is False


@pytest.mark.asyncio
async def test_user_manager_can_act_on_ordinary_user():
    service = _TargetService(["user"])
    assert await _call_all_target_routes(USER_MANAGER, service) == [200] * 5
    # Each mutation is conditional on the version the ceiling was checked against.
    assert service.expected_versions == [7] * 5


@pytest.mark.asyncio
async def test_admin_can_act_on_admin_account():
    service = _TargetService(["admin"])
    assert await _call_all_target_routes(ADMIN, service) == [200] * 5


@pytest.mark.asyncio
async def test_user_manager_cannot_grant_admin():
    service = _TargetService(["user"])
    with pytest.raises(HTTPException) as exc_info:
        await set_user_roles(user_id="target-id", request=SetRolesRequest(roles=["admin"]),
                             current_user=USER_MANAGER, auth_service=service)
    assert exc_info.value.status_code == 403
    assert service.mutated is False


@pytest.mark.asyncio
async def test_user_manager_cannot_register_privileged_user():
    service = _TargetService([])
    for roles in (["admin"], ["operator"], ["user", "auditor"]):
        with pytest.raises(HTTPException) as exc_info:
            await register_user(
                request=RegisterRequest(username="newadmin", password="NewPassw0rd!", roles=roles),
                current_user=USER_MANAGER, auth_service=service)
        assert exc_info.value.status_code == 403
    assert service.mutated is False

    await register_user(
        request=RegisterRequest(username="newuser", password="NewPassw0rd!", roles=["user-manager"]),
        current_user=USER_MANAGER, auth_service=service)
    assert service.mutated is True


@pytest.mark.asyncio
async def test_user_manager_cannot_reset_admin_mfa():
    class _Mfa:
        async def admin_reset(self, _user_id):
            raise AssertionError("MFA reset of an admin must not reach the service")

    service = _TargetService(["admin"])
    service.mfa = _Mfa()
    with pytest.raises(HTTPException) as exc_info:
        await admin_reset_mfa(user_id="target-id", http_request=None,
                              current_user=USER_MANAGER, auth_service=service)
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_mfa_reset_refused_if_target_changed_after_check():
    """The 2FA record is outside the users row, so the route claims the checked
    version first; if the target was promoted meanwhile, nothing is reset."""
    class _Mfa:
        async def admin_reset(self, _user_id):
            raise AssertionError("MFA reset must not run after a failed version claim")

    service = _TargetService(["user"])
    service.mfa = _Mfa()
    claimed = []

    async def bump_authz_version(user_id, expected_version):
        claimed.append(expected_version)
        return False  # promoted between the check and the claim

    service.bump_authz_version = bump_authz_version
    with pytest.raises(HTTPException) as exc_info:
        await admin_reset_mfa(user_id="target-id", http_request=None,
                              current_user=USER_MANAGER, auth_service=service)
    assert exc_info.value.status_code == 409
    assert claimed == [7]
