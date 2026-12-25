"""Unit tests for A2A (Agent-to-Agent) protocol routes."""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from routes.a2a_routes import create_a2a_router, _tasks, _extract_text


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def make_app(chat_service=None, api_key_service=None, adapter_manager=None, config=None, auth_service=None):
    app = FastAPI()
    app.state.config = config or {}
    svc = chat_service or MagicMock()
    # Routes authorize session access before dispatching; default it to "allowed"
    # so tests that don't exercise authorization aren't awaiting a bare MagicMock.
    if not isinstance(getattr(svc, "authorize_session_access", None), AsyncMock):
        svc.authorize_session_access = AsyncMock(return_value=None)
    app.state.chat_service = svc
    if api_key_service is not None:
        app.state.api_key_service = api_key_service
    if adapter_manager is not None:
        app.state.adapter_manager = adapter_manager
    if auth_service is not None:
        app.state.auth_service = auth_service
    app.include_router(create_a2a_router())
    return app


@pytest.fixture(autouse=True)
def clear_tasks():
    """Isolate in-memory task store between tests."""
    _tasks.clear()
    yield
    _tasks.clear()


# ---------------------------------------------------------------------------
# Agent Card
# ---------------------------------------------------------------------------

class TestAgentCard:
    def test_returns_agent_card(self):
        client = TestClient(make_app())
        resp = client.get("/.well-known/agent.json")
        assert resp.status_code == 200
        card = resp.json()
        assert card["name"] == "ORBIT"
        assert card["capabilities"]["streaming"] is True
        assert isinstance(card["skills"], list)

    def test_skills_from_adapter_manager(self):
        adapter_manager = MagicMock()
        adapter_manager.get_all_skills.return_value = [
            {"name": "HR", "adapter_name": "hr", "description": "HR queries"}
        ]
        client = TestClient(make_app(adapter_manager=adapter_manager))
        card = client.get("/.well-known/agent.json").json()
        assert any(s["id"] == "hr" for s in card["skills"])

    def test_fallback_skill_when_no_adapter_manager(self):
        client = TestClient(make_app())
        card = client.get("/.well-known/agent.json").json()
        assert card["skills"][0]["id"] == "chat"


# ---------------------------------------------------------------------------
# Invalid JSON-RPC
# ---------------------------------------------------------------------------

class TestInvalidRequests:
    def test_bad_json(self):
        client = TestClient(make_app())
        resp = client.post("/a2a", content=b"not-json", headers={"Content-Type": "application/json"})
        assert resp.status_code == 200
        assert resp.json()["error"]["code"] == -32700

    def test_wrong_jsonrpc_version(self):
        client = TestClient(make_app())
        resp = client.post("/a2a", json={"jsonrpc": "1.0", "method": "tasks/send", "id": 1})
        assert resp.json()["error"]["code"] == -32600

    def test_unknown_method(self):
        client = TestClient(make_app())
        body = {"jsonrpc": "2.0", "id": 1, "method": "tasks/unknown", "params": {}}
        resp = client.post("/a2a", json=body)
        assert resp.json()["error"]["code"] == -32601


# ---------------------------------------------------------------------------
# tasks/send
# ---------------------------------------------------------------------------

class TestTasksSend:
    def _chat_service(self, response="Hello!"):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": response})
        return svc

    def _body(self, text, task_id=None):
        msg = {"role": "user", "parts": [{"type": "text", "text": text}]}
        params = {"message": msg}
        if task_id:
            params["id"] = task_id
        return {"jsonrpc": "2.0", "id": 1, "method": "tasks/send", "params": params}

    def test_successful_task(self):
        client = TestClient(make_app(chat_service=self._chat_service("Hi there!")))
        resp = client.post("/a2a", json=self._body("Hello"))
        data = resp.json()
        assert "error" not in data
        result = data["result"]
        assert result["status"]["state"] == "completed"
        assert result["artifacts"][0]["parts"][0]["text"] == "Hi there!"

    def test_preserves_provided_task_id(self):
        client = TestClient(make_app(chat_service=self._chat_service()))
        resp = client.post("/a2a", json=self._body("Hello", task_id="my-task-123"))
        assert resp.json()["result"]["id"] == "my-task-123"

    def test_missing_text_returns_error(self):
        client = TestClient(make_app())
        body = {
            "jsonrpc": "2.0", "id": 1, "method": "tasks/send",
            "params": {"message": {"role": "user", "parts": [{"type": "image", "url": "x"}]}}
        }
        resp = client.post("/a2a", json=body)
        assert resp.json()["error"]["code"] == -32602

    def test_chat_service_error_returns_failed_task(self):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"error": "LLM unavailable"})
        client = TestClient(make_app(chat_service=svc))
        resp = client.post("/a2a", json=self._body("Hello"))
        assert resp.json()["error"]["code"] == -32000

    def test_metadata_adapter_override(self):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": "ok"})
        client = TestClient(make_app(chat_service=svc))
        body = self._body("query")
        body["params"]["metadata"] = {"adapter": "hr"}
        client.post("/a2a", json=body)
        call_kwargs = svc.process_chat.call_args
        assert call_kwargs.kwargs.get("adapter_name") == "hr"

    @pytest.mark.parametrize("metadata, expected", [({"effort": "high"}, "high"), ({}, None)])
    @pytest.mark.parametrize("method", ["tasks/send", "tasks/sendSubscribe"])
    def test_metadata_effort(self, method, metadata, expected):
        from services.chat_handlers.streaming_events import DoneEvent

        calls = []

        async def stream(**kwargs):
            calls.append(kwargs)
            yield DoneEvent()

        async def send(**kwargs):
            calls.append(kwargs)
            return {"response": "ok"}

        svc = MagicMock(process_chat=send, process_chat_stream_events=stream)
        body = {**self._body("query"), "method": method}
        body["params"]["metadata"] = metadata
        assert TestClient(make_app(chat_service=svc)).post("/a2a", json=body).status_code == 200
        assert [c["requested_effort"] for c in calls] == [expected]


# ---------------------------------------------------------------------------
# tasks/get and tasks/cancel
# ---------------------------------------------------------------------------

class TestTasksGetCancel:
    def _post(self, client, method, params):
        return client.post("/a2a", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})

    def test_get_nonexistent_task(self):
        client = TestClient(make_app())
        resp = self._post(client, "tasks/get", {"id": "no-such-task"})
        assert resp.json()["error"]["code"] == -32001

    def test_get_existing_task(self):
        _tasks["t1"] = {"id": "t1", "status": {"state": "completed"}, "history": [], "artifacts": []}
        client = TestClient(make_app())
        resp = self._post(client, "tasks/get", {"id": "t1"})
        assert resp.json()["result"]["id"] == "t1"

    def test_cancel_task(self):
        _tasks["t2"] = {"id": "t2", "status": {"state": "working"}, "history": [], "artifacts": []}
        client = TestClient(make_app())
        resp = self._post(client, "tasks/cancel", {"id": "t2"})
        assert resp.json()["result"]["status"]["state"] == "canceled"
        assert _tasks["t2"]["status"]["state"] == "canceled"

    def test_cancel_nonexistent_task(self):
        client = TestClient(make_app())
        resp = self._post(client, "tasks/cancel", {"id": "ghost"})
        assert resp.json()["error"]["code"] == -32001


class TestTaskOwnership:
    """GHSA-w9xh-99x5-vrw5: tasks/get and tasks/cancel must enforce ownership."""

    def _key_service(self, adapter="hr"):
        svc = MagicMock()
        svc.get_adapter_for_api_key = AsyncMock(return_value=(adapter, None))
        return svc

    def _send(self, client, task_id, bearer):
        body = {
            "jsonrpc": "2.0", "id": 1, "method": "tasks/send",
            "params": {"id": task_id, "message": {"role": "user", "parts": [{"type": "text", "text": "hi"}]}},
        }
        return client.post("/a2a", json=body, headers={"Authorization": f"Bearer {bearer}"})

    def _get(self, client, task_id, bearer=None):
        headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tasks/get", "params": {"id": task_id}}
        return client.post("/a2a", json=body, headers=headers)

    def _cancel(self, client, task_id, bearer=None):
        headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tasks/cancel", "params": {"id": task_id}}
        return client.post("/a2a", json=body, headers=headers)

    def test_other_key_cannot_read_task(self):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": "secret answer"})
        client = TestClient(make_app(chat_service=svc, api_key_service=self._key_service()))

        self._send(client, "audit-task-001", "KEY_A")
        resp = self._get(client, "audit-task-001", "KEY_B")
        assert resp.json()["error"]["code"] == -32001

    def test_owning_key_can_read_task(self):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": "secret answer"})
        client = TestClient(make_app(chat_service=svc, api_key_service=self._key_service()))

        self._send(client, "audit-task-001", "KEY_A")
        resp = self._get(client, "audit-task-001", "KEY_A")
        assert resp.json()["result"]["id"] == "audit-task-001"

    def test_other_key_cannot_cancel_task(self):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": "ok"})
        client = TestClient(make_app(chat_service=svc, api_key_service=self._key_service()))

        self._send(client, "audit-task-002", "KEY_A")
        resp = self._cancel(client, "audit-task-002", "KEY_B")
        assert resp.json()["error"]["code"] == -32001
        assert _tasks["audit-task-002"]["status"]["state"] != "canceled"

    def test_no_key_enforcement_treats_tasks_as_ownerless(self):
        """Auth disabled (no api_key_service) — preserves prior unauthenticated behavior."""
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": "ok"})
        client = TestClient(make_app(chat_service=svc))

        client.post("/a2a", json={
            "jsonrpc": "2.0", "id": 1, "method": "tasks/send",
            "params": {"id": "no-auth-task", "message": {"role": "user", "parts": [{"type": "text", "text": "hi"}]}},
        })
        resp = self._get(client, "no-auth-task")
        assert resp.json()["result"]["id"] == "no-auth-task"

    def test_task_response_does_not_leak_owner_hash(self):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": "ok"})
        client = TestClient(make_app(chat_service=svc, api_key_service=self._key_service()))

        self._send(client, "audit-task-003", "KEY_A")
        resp = self._get(client, "audit-task-003", "KEY_A")
        assert "_owner_api_key_hash" not in resp.json()["result"]


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------

class TestHelpers:
    def test_extract_text_from_parts(self):
        msg = {"parts": [{"type": "text", "text": "hello"}, {"type": "image", "url": "x"}]}
        assert _extract_text(msg) == "hello"

    def test_extract_text_multiple_text_parts(self):
        msg = {"parts": [{"type": "text", "text": "foo"}, {"type": "text", "text": "bar"}]}
        assert _extract_text(msg) == "foo bar"

    def test_extract_text_empty(self):
        assert _extract_text({}) == ""


# ---------------------------------------------------------------------------
# P1: API key enforcement
# ---------------------------------------------------------------------------

class TestApiKeyEnforcement:
    def _body(self, text="Hello"):
        msg = {"role": "user", "parts": [{"type": "text", "text": text}]}
        return {"jsonrpc": "2.0", "id": 1, "method": "tasks/send", "params": {"message": msg}}

    def test_missing_bearer_when_key_service_present_returns_401(self):
        key_svc = MagicMock()
        client = TestClient(make_app(api_key_service=key_svc), raise_server_exceptions=False)
        resp = client.post("/a2a", json=self._body())
        assert resp.status_code == 401

    def test_invalid_bearer_propagates_auth_error(self):
        from fastapi import HTTPException as FastAPIHTTPException
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(
            side_effect=FastAPIHTTPException(status_code=403, detail="Invalid API key")
        )
        client = TestClient(make_app(api_key_service=key_svc), raise_server_exceptions=False)
        resp = client.post("/a2a", json=self._body(), headers={"Authorization": "Bearer bad-key"})
        assert resp.status_code == 403

    def test_no_key_service_allows_default_without_bearer(self):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": "ok"})
        # No api_key_service set — auth disabled
        client = TestClient(make_app(chat_service=svc))
        resp = client.post("/a2a", json=self._body())
        assert resp.status_code == 200

    def test_valid_bearer_resolves_adapter(self):
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(return_value=("hr", None))
        chat_svc = MagicMock()
        chat_svc.process_chat = AsyncMock(return_value={"response": "ok"})
        client = TestClient(make_app(chat_service=chat_svc, api_key_service=key_svc))
        resp = client.post("/a2a", json=self._body(), headers={"Authorization": "Bearer valid-key"})
        assert resp.status_code == 200
        call_kwargs = chat_svc.process_chat.call_args.kwargs
        assert call_kwargs["adapter_name"] == "hr"

    def test_bearer_key_is_passed_to_chat_service(self):
        """History written by A2A must be attributable to the calling key."""
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(return_value=("hr", None))
        chat_svc = MagicMock()
        chat_svc.process_chat = AsyncMock(return_value={"response": "ok"})
        client = TestClient(make_app(chat_service=chat_svc, api_key_service=key_svc))
        client.post("/a2a", json=self._body(), headers={"Authorization": "Bearer valid-key"})
        assert chat_svc.process_chat.call_args.kwargs["api_key"] == "valid-key"

    def test_restricted_key_rejected_without_user_authorization_header(self):
        """A key with allowed_user_ids must fail when no separate user credential is supplied."""
        from fastapi import HTTPException as FastAPIHTTPException
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(
            side_effect=FastAPIHTTPException(status_code=401, detail="Invalid or missing API key")
        )
        client = TestClient(make_app(api_key_service=key_svc), raise_server_exceptions=False)
        resp = client.post("/a2a", json=self._body(), headers={"Authorization": "Bearer restricted-key"})
        assert resp.status_code == 401
        # Confirms the API key alone (no X-ORBIT-User-Authorization) resolves no user id
        assert key_svc.get_adapter_for_api_key.call_args.kwargs["current_user_id"] is None

    def test_restricted_key_resolves_user_id_from_dedicated_header(self):
        """X-ORBIT-User-Authorization, not Authorization, supplies the user credential for A2A."""
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(return_value=("hr", None))
        chat_svc = MagicMock()
        chat_svc.process_chat = AsyncMock(return_value={"response": "ok"})
        auth_svc = MagicMock()
        auth_svc.validate_token = AsyncMock(return_value=(True, {"id": "user-123", "username": "alice"}))
        client = TestClient(make_app(chat_service=chat_svc, api_key_service=key_svc, auth_service=auth_svc))

        resp = client.post(
            "/a2a", json=self._body(),
            headers={
                "Authorization": "Bearer restricted-key",
                "X-ORBIT-User-Authorization": "Bearer user-session-token",
            },
        )

        assert resp.status_code == 200
        auth_svc.validate_token.assert_awaited_once_with("user-session-token")
        assert key_svc.get_adapter_for_api_key.call_args.kwargs["current_user_id"] == "user-123"

    def test_restricted_key_resolves_user_email_from_dedicated_header(self):
        """X-ORBIT-User-Authorization also supplies the caller's email for A2A."""
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(return_value=("hr", None))
        chat_svc = MagicMock()
        chat_svc.process_chat = AsyncMock(return_value={"response": "ok"})
        auth_svc = MagicMock()
        auth_svc.validate_token = AsyncMock(
            return_value=(True, {"id": "user-123", "username": "alice", "email": "alice@example.com"})
        )
        client = TestClient(make_app(chat_service=chat_svc, api_key_service=key_svc, auth_service=auth_svc))

        resp = client.post(
            "/a2a", json=self._body(),
            headers={
                "Authorization": "Bearer restricted-key",
                "X-ORBIT-User-Authorization": "Bearer user-session-token",
            },
        )

        assert resp.status_code == 200
        assert key_svc.get_adapter_for_api_key.call_args.kwargs["current_user_email"] == "alice@example.com"

    def test_strict_mode_rejects_unrestricted_key_without_user_authorization_header(self):
        """auth.require_authenticated_user makes X-ORBIT-User-Authorization mandatory
        even for a key with no allowed_user_ids/allowed_emails set."""
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(return_value=("hr", None))
        client = TestClient(
            make_app(api_key_service=key_svc, config={"auth": {"require_authenticated_user": True}}),
            raise_server_exceptions=False,
        )
        resp = client.post("/a2a", json=self._body(), headers={"Authorization": "Bearer unrestricted-key"})
        assert resp.status_code == 401

    def test_strict_mode_passes_with_user_authorization_header(self):
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(return_value=("hr", None))
        chat_svc = MagicMock()
        chat_svc.process_chat = AsyncMock(return_value={"response": "ok"})
        auth_svc = MagicMock()
        auth_svc.validate_token = AsyncMock(return_value=(True, {"id": "user-123", "username": "alice"}))
        client = TestClient(make_app(
            chat_service=chat_svc, api_key_service=key_svc, auth_service=auth_svc,
            config={"auth": {"require_authenticated_user": True}},
        ))
        resp = client.post(
            "/a2a", json=self._body(),
            headers={
                "Authorization": "Bearer unrestricted-key",
                "X-ORBIT-User-Authorization": "Bearer user-session-token",
            },
        )
        assert resp.status_code == 200


class TestSessionAuthorization:
    """A denied session must surface as a real 403, not a 200 with an error body."""

    def _body(self, task_id="someone-elses-task"):
        msg = {"role": "user", "parts": [{"type": "text", "text": "hi"}]}
        return {"jsonrpc": "2.0", "id": 1, "method": "tasks/send",
                "params": {"id": task_id, "message": msg}}

    def _denying_service(self):
        svc = MagicMock()
        svc.process_chat = AsyncMock(return_value={"response": "ok"})
        svc.authorize_session_access = AsyncMock(
            side_effect=HTTPException(status_code=403, detail="Access denied")
        )
        return svc

    def test_tasks_send_returns_403(self):
        svc = self._denying_service()
        client = TestClient(make_app(chat_service=svc))
        resp = client.post("/a2a", json=self._body())
        assert resp.status_code == 403
        # The request must not have been processed at all.
        svc.process_chat.assert_not_called()

    def test_tasks_send_subscribe_returns_403(self):
        svc = self._denying_service()
        svc.process_chat_stream_events = MagicMock()
        client = TestClient(make_app(chat_service=svc))
        body = self._body()
        body["method"] = "tasks/sendSubscribe"
        resp = client.post("/a2a", json=body)
        assert resp.status_code == 403
        svc.process_chat_stream_events.assert_not_called()


# ---------------------------------------------------------------------------
# P2: Streaming error propagation
# ---------------------------------------------------------------------------

class TestStreamingErrorPropagation:
    def _body(self, text="Hello"):
        msg = {"role": "user", "parts": [{"type": "text", "text": text}]}
        return {"jsonrpc": "2.0", "id": 1, "method": "tasks/sendSubscribe", "params": {"message": msg}}

    def _collect_sse_events(self, client, body):
        """Collect all SSE data lines from a streaming response."""
        events = []
        with client.stream("POST", "/a2a", json=body) as resp:
            for line in resp.iter_lines():
                if line.startswith("data:"):
                    events.append(json.loads(line[6:].strip()))
        return events

    def test_error_in_done_chunk_marks_task_failed(self):
        from services.chat_handlers.streaming_events import ErrorEvent, ResponseEvent

        async def bad_stream(**kwargs):
            yield ResponseEvent(text="partial", extra={"done": False})
            yield ErrorEvent(error="Pipeline failed", extra={"done": True})

        chat_svc = MagicMock()
        chat_svc.process_chat_stream_events = bad_stream
        # No api_key_service — auth disabled
        client = TestClient(make_app(chat_service=chat_svc))

        events = self._collect_sse_events(client, self._body())

        completed = any(
            e.get("result", {}).get("status", {}).get("state") == "completed"
            for e in events
        )
        assert not completed, "Task must not be marked completed when stream reports an error"

    def test_error_event_without_done_true_does_not_fail_task(self):
        """Matches the legacy SSE condition `if data.get("done"): if
        data.get("error"): raise ...` — an error payload with done
        false/absent was never raised, just silently ignored, and the stream
        continued to a normal completion."""
        from services.chat_handlers.streaming_events import DoneEvent, ErrorEvent, ResponseEvent

        async def stream_with_ignored_error(**kwargs):
            yield ErrorEvent(error="transient warning", extra={"done": False})
            yield ResponseEvent(text="Hello!", extra={"done": False})
            yield DoneEvent()

        chat_svc = MagicMock()
        chat_svc.process_chat_stream_events = stream_with_ignored_error
        client = TestClient(make_app(chat_service=chat_svc))

        events = self._collect_sse_events(client, self._body())

        completed = any(
            e.get("result", {}).get("status", {}).get("state") == "completed"
            for e in events
        )
        assert completed, "An error event with done=false must not fail the task"

    def test_clean_stream_marks_task_completed(self):
        from services.chat_handlers.streaming_events import DoneEvent, ResponseEvent

        async def good_stream(**kwargs):
            yield ResponseEvent(text="Hello!", extra={"done": False})
            yield DoneEvent()

        chat_svc = MagicMock()
        chat_svc.process_chat_stream_events = good_stream
        client = TestClient(make_app(chat_service=chat_svc))

        events = self._collect_sse_events(client, self._body())

        completed = any(
            e.get("result", {}).get("status", {}).get("state") == "completed"
            for e in events
        )
        assert completed


# ---------------------------------------------------------------------------
# Adapter override authorization (GHSA-q34c-4jj4-w6rg)
# ---------------------------------------------------------------------------

class TestAdapterOverrideAuthorization:
    """A key bound to one adapter must not reach another via metadata.adapter/skill."""

    def _body(self, method="tasks/send", metadata=None):
        msg = {"role": "user", "parts": [{"type": "text", "text": "query"}]}
        params = {"message": msg}
        if metadata is not None:
            params["metadata"] = metadata
        return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}

    def _client(self):
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(return_value=("hr", None))
        chat_svc = MagicMock()
        chat_svc.process_chat = AsyncMock(return_value={"response": "ok"})
        chat_svc.process_chat_stream_events = MagicMock()
        client = TestClient(
            make_app(chat_service=chat_svc, api_key_service=key_svc), raise_server_exceptions=False
        )
        return client, chat_svc

    def _post(self, client, body):
        return client.post("/a2a", json=body, headers={"Authorization": "Bearer hr-key"})

    @pytest.mark.parametrize("method", ["tasks/send", "tasks/sendSubscribe"])
    @pytest.mark.parametrize("field", ["adapter", "skill"])
    def test_override_to_other_adapter_rejected(self, method, field):
        client, chat_svc = self._client()
        resp = self._post(client, self._body(method, {field: "sales"}))
        assert resp.status_code == 403
        assert resp.json()["detail"] == "API key is not authorized for this adapter"
        chat_svc.process_chat.assert_not_called()
        chat_svc.process_chat_stream_events.assert_not_called()
        chat_svc.authorize_session_access.assert_not_awaited()
        assert _tasks == {}

    def test_override_matching_key_adapter_allowed(self):
        client, chat_svc = self._client()
        resp = self._post(client, self._body(metadata={"adapter": "hr"}))
        assert resp.status_code == 200
        assert "error" not in resp.json()
        assert chat_svc.process_chat.call_args.kwargs["adapter_name"] == "hr"

    @pytest.mark.parametrize("method", ["tasks/send", "tasks/sendSubscribe"])
    def test_empty_bearer_default_key_stays_bound(self, method):
        """With api_keys.allow_default, an empty key resolves to the default adapter;
        it must stay bound to it rather than be treated as auth-disabled."""
        key_svc = MagicMock()
        key_svc.get_adapter_for_api_key = AsyncMock(return_value=("default-adapter", None))
        chat_svc = MagicMock()
        chat_svc.process_chat = AsyncMock(return_value={"response": "ok"})
        chat_svc.process_chat_stream_events = MagicMock()
        client = TestClient(
            make_app(chat_service=chat_svc, api_key_service=key_svc), raise_server_exceptions=False
        )
        resp = client.post(
            "/a2a", json=self._body(method, {"adapter": "sales"}), headers={"Authorization": "Bearer "}
        )
        assert key_svc.get_adapter_for_api_key.await_args.args[0] == ""
        assert resp.status_code == 403
        chat_svc.process_chat.assert_not_called()
        chat_svc.process_chat_stream_events.assert_not_called()
