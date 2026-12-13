"""
Chat history lookup (inference-only mode).
"""

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Request, HTTPException, Query
from pydantic import BaseModel, model_validator

from routes.admin._shared import (
    conversations_auth,
)
from routes.auth_dependencies import require_admin
from services.chat_history_service import OWNER_KEYLESS, OwnershipChangeError
from services.database_service import DatabaseDuplicateKeyError

logger = logging.getLogger(__name__)

router = APIRouter()


# Chat History Management (only available in inference-only mode)
@router.get("/chat-history/{session_id}", dependencies=[conversations_auth])
async def get_chat_history(
    session_id: str,
    request: Request,
    limit: int = Query(50, ge=1, le=500),
):
    """Get chat history for a session"""
    chat_history_service = getattr(request.app.state, 'chat_history_service', None)
    if not chat_history_service:
        raise HTTPException(status_code=503, detail="Chat history service is not available")

    # Admin read (conversations.read): not subject to session ownership.
    history = await chat_history_service.get_conversation_history(
        session_id=session_id,
        limit=limit,
        include_metadata=True,
        as_admin=True,
    )

    return {"session_id": session_id, "messages": history, "count": len(history)}


# ---------------------------------------------------------------------------
# Session ownership changes (orbit sessions release-ownership / resolve-denied).
# Both can expose or hide a conversation, so they are admin-only, require an
# explicit history choice (no default), and work in two steps:
#   1. POST .../preview selects the sessions and returns what becomes visible to
#      whom, plus a signed preview_token binding the operation, new owner, history
#      choice, exact targets (each session's owner and epoch), the admin and an
#      expiry. Previews change nothing and are not audited, like other reads.
#   2. POST ... with only that token applies the change to exactly those targets;
#      a target whose owner or epoch changed since is refused. Recorded by
#      AdminAuditMiddleware with every session changed or refused.
# ---------------------------------------------------------------------------

_PREVIEW_TTL_SECONDS = 15 * 60
_PREVIEW_SECRET_ID = "chat_session_ownership_preview_secret"


class ReleasePreviewRequest(BaseModel):
    session_id: Optional[str] = None
    all_keyed: bool = False
    history: Literal["with", "without"]

    @model_validator(mode="after")
    def _one_selector(self):
        if bool(self.session_id) == self.all_keyed:
            raise ValueError("Give exactly one of session_id or all_keyed")
        return self


class ResolvePreviewRequest(BaseModel):
    session_id: str
    owner: str
    history: Literal["with", "without"]


class ApplyOwnershipChangeRequest(BaseModel):
    preview_token: str


def _chat_history(request: Request):
    service = getattr(request.app.state, 'chat_history_service', None)
    if not service or not getattr(service, 'enabled', False):
        raise HTTPException(status_code=503, detail="Chat history service is not available")
    return service


def _actor(admin: dict[str, Any]) -> str:
    return str(admin.get("id") or admin.get("username") or "admin")


async def _preview_secret(db) -> bytes:
    """The key previews are signed with: generated once, shared by every worker."""
    row = await db.find_one_strict("system_state", {"_id": _PREVIEW_SECRET_ID})
    if not row:
        try:
            await db.insert_one("system_state", {"_id": _PREVIEW_SECRET_ID, "value_text": secrets.token_hex(32)})
        except DatabaseDuplicateKeyError:
            pass  # another worker created it first
        row = await db.find_one_strict("system_state", {"_id": _PREVIEW_SECRET_ID})
    if not row or not row.get("value_text"):
        raise HTTPException(status_code=503, detail="Could not obtain the preview signing key")
    return bytes.fromhex(row["value_text"])


def _sign(secret: bytes, payload: dict[str, Any]) -> str:
    body = base64.urlsafe_b64encode(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).decode()
    mac = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def _verify(secret: bytes, token: str, action: str, admin: dict[str, Any]) -> dict[str, Any]:
    body, _, mac = token.rpartition(".")
    expected = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    if not body or not hmac.compare_digest(mac, expected):
        raise HTTPException(status_code=400, detail="Invalid preview token")
    payload = json.loads(base64.urlsafe_b64decode(body.encode()))
    if payload.get("action") != action:
        raise HTTPException(status_code=400, detail="The preview token is for a different operation")
    if payload.get("actor") != _actor(admin):
        raise HTTPException(status_code=403, detail="The preview token was issued to another admin")
    if payload.get("expires_at", 0) < time.time():
        raise HTTPException(status_code=409, detail="The preview has expired; preview again")
    return payload


async def _preview(
    request: Request, admin: dict[str, Any], session_ids: list[str],
    action: str, new_owner: str, history: str,
) -> dict[str, Any]:
    service = _chat_history(request)
    try:
        sessions = [
            await service.preview_ownership_change(sid, action, new_owner, history == "with")
            for sid in session_ids
        ]
    except OwnershipChangeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    token = _sign(await _preview_secret(service.database_service), {
        "action": action,
        "new_owner": new_owner,
        "history": history,
        "targets": [{"session_id": s["session_id"], "owner": s["old_owner"], "epoch": s["epoch"]} for s in sessions],
        "actor": _actor(admin),
        "expires_at": int(time.time()) + _PREVIEW_TTL_SECONDS,
    })
    return {
        "history": history, "new_owner": new_owner, "sessions": sessions,
        "preview_token": token, "expires_in": _PREVIEW_TTL_SECONDS,
    }


async def _apply(request: Request, admin: dict[str, Any], token: str, action: str) -> dict[str, Any]:
    """
    Apply a previewed change to exactly its targets. Each session commits on its
    own, so every target is attempted; the audit entry records every session
    changed and refused, and a partial result is reported as 409 with both lists.
    """
    service = _chat_history(request)
    payload = _verify(await _preview_secret(service.database_service), token, action, admin)
    new_owner, history, targets = payload["new_owner"], payload["history"], payload["targets"]
    changed_by = str(admin.get("username") or admin.get("id") or "admin")
    changed: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    for target in targets:
        try:
            changed.append(await service.change_session_owner(
                target["session_id"], action, new_owner, history == "with", changed_by,
                expected_owner=target["owner"], expected_epoch=target["epoch"],
            ))
        except OwnershipChangeError as e:
            failed.append({"session_id": target["session_id"], "error": str(e)})

    # Everything the ledger needs comes from the verified preview and the result,
    # never truncated: each session whose transcript was released or hidden.
    request.state.audit_context = {
        "resource_id": targets[0]["session_id"] if len(targets) == 1 else None,
        "summary": {
            "history": history,
            "new_owner": new_owner,
            "sessions_changed": len(changed),
            "changes": [
                {"session_id": c["session_id"], "old_owner": c["old_owner"], "inherited": c["inherited"]}
                for c in changed
            ],
            "failed": failed,
        },
    }
    if failed:
        raise HTTPException(status_code=409, detail={
            "message": f"Changed {len(changed)} of {len(targets)} session(s); {len(failed)} refused",
            "changed": [c["session_id"] for c in changed],
            "failed": failed,
        })
    return {"history": history, "new_owner": new_owner, "sessions": changed}


@router.post("/chat-sessions/release-ownership/preview")
async def preview_release_session_ownership(
    body: ReleasePreviewRequest, request: Request, admin: dict[str, Any] = Depends(require_admin),
):
    """Preview making keyed sessions keyless; returns the token that applies it."""
    service = _chat_history(request)
    session_ids = [body.session_id] if body.session_id else await service.keyed_session_ids()
    return await _preview(request, admin, session_ids, "release", OWNER_KEYLESS, body.history)


@router.post("/chat-sessions/release-ownership")
async def release_session_ownership(
    body: ApplyOwnershipChangeRequest, request: Request, admin: dict[str, Any] = Depends(require_admin),
):
    """Make the previewed keyed sessions keyless (callers without a key may then use them)."""
    return await _apply(request, admin, body.preview_token, "release")


@router.post("/chat-sessions/resolve-denied/preview")
async def preview_resolve_denied_session(
    body: ResolvePreviewRequest, request: Request, admin: dict[str, Any] = Depends(require_admin),
):
    """Preview giving a denied session one owner; returns the token that applies it."""
    return await _preview(request, admin, [body.session_id], "resolve", body.owner, body.history)


@router.post("/chat-sessions/resolve-denied")
async def resolve_denied_session(
    body: ApplyOwnershipChangeRequest, request: Request, admin: dict[str, Any] = Depends(require_admin),
):
    """Give the previewed denied session (mixed pre-v2.3 ownership) a single owner."""
    return await _apply(request, admin, body.preview_token, "resolve")
