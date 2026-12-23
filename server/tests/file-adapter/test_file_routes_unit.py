"""
Unit tests for file upload route validation behavior.
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# Add server directory to Python path
SCRIPT_DIR = Path(__file__).parent.absolute()
SERVER_DIR = SCRIPT_DIR.parent.parent
sys.path.append(str(SERVER_DIR))

from routes.file_routes import create_file_router
from services.file_processing.magika_detector import FileValidationError
from services.pricing_service import PricingService


class DummyProcessingService:
    def __init__(self, inspect_result=None, inspect_error=None):
        self.inspect_result = inspect_result
        self.inspect_error = inspect_error
        self.received_mime_type = None

    def inspect_upload(self, *, file_data, filename, claimed_mime_type):
        if self.inspect_error:
            raise self.inspect_error
        return self.inspect_result or claimed_mime_type

    async def process_file(self, *, file_data, filename, mime_type, api_key):
        self.received_mime_type = mime_type
        return {
            "file_id": "file-123",
            "filename": filename,
            "mime_type": mime_type,
            "file_size": len(file_data),
            "status": "completed",
            "chunk_count": 1,
        }

    async def quick_upload(self, *, file_data, filename, mime_type, api_key, current_user_id=None, current_user_email=None):
        self.received_mime_type = mime_type
        return "file-123"

    async def process_file_content(self, **_kwargs):
        return None


def create_test_client(service: DummyProcessingService) -> TestClient:
    app = FastAPI()
    app.include_router(create_file_router())
    app.state.file_processing_service = service
    app.state.config = {}
    return TestClient(app)


def test_upload_rejects_validation_error():
    service = DummyProcessingService(
        inspect_error=FileValidationError(
            "Uploaded file content does not match the declared file type"
        )
    )
    client = create_test_client(service)

    response = client.post(
        "/api/files/upload",
        headers={"X-API-Key": "files"},
        files={"file": ("test.txt", b"not text", "text/plain")},
    )

    assert response.status_code == 415
    assert response.json()["detail"] == "Uploaded file content does not match the declared file type"


def test_upload_uses_verified_mime_type():
    service = DummyProcessingService(inspect_result="text/markdown")
    client = create_test_client(service)

    response = client.post(
        "/api/files/upload",
        headers={"X-API-Key": "files"},
        files={"file": ("test.md", b"# heading\n", "application/octet-stream")},
    )

    assert response.status_code == 200
    assert response.json()["mime_type"] == "text/markdown"
    assert service.received_mime_type == "text/markdown"


@pytest.mark.parametrize(("status", "stored_error", "expected"), [
    ("failed", "File processing timed out after 120s", "File processing timed out after 120s"),
    ("failed", "Internal provider exception", "File processing failed. See server logs for details."),
    ("completed", "File processing timed out after 120s", None),
])
def test_file_status_only_exposes_safe_processing_errors(status, stored_error, expected):
    service = DummyProcessingService()
    service.metadata_store = SimpleNamespace(
        get_file_info=AsyncMock(return_value={
            "file_id": "file-123",
            "filename": "notes.md",
            "mime_type": "text/markdown",
            "file_size": 51296,
            "upload_timestamp": "2026-12-22T15:37:54Z",
            "processing_status": status,
            "chunk_count": 0,
            "storage_type": "vector",
            "metadata": {"error": stored_error},
        }),
        verify_ownership=lambda file_info, api_key: api_key == "files",
    )

    response = create_test_client(service).get("/api/files/file-123", headers={"X-API-Key": "files"})

    assert response.status_code == 200
    assert response.json()["error_message"] == expected


def test_file_query_audits_embedding_usage(monkeypatch):
    service = DummyProcessingService()
    service.metadata_store = SimpleNamespace(
        get_file_info=AsyncMock(return_value={
            "collection_name": "collection-1",
            "filename": "notes.txt",
        }),
        verify_ownership=lambda file_info, api_key: api_key == "files",
    )
    service._get_adapter_config_for_api_key = AsyncMock(return_value={})

    async def get_relevant_context(**kwargs):
        kwargs["usage_sink"].update({
            "prompt_tokens": 500,
            "completion_tokens": 0,
            "total_tokens": 500,
            "provider": "openai",
            "model": "text-embedding-3-small",
            "reported": True,
        })
        return []

    retriever = SimpleNamespace(get_relevant_context=get_relevant_context)
    cache = SimpleNamespace(get_retriever=AsyncMock(return_value=retriever))
    monkeypatch.setattr(
        "services.retriever_cache.get_retriever_cache", lambda: cache
    )

    audit_service = AsyncMock()
    app = FastAPI()
    app.include_router(create_file_router())
    app.state.file_processing_service = service
    app.state.audit_service = audit_service
    app.state.config = {}
    app.state.pricing_service = PricingService({
        "pricing": {
            "providers": {
                "openai": {
                    "text-embedding-3-small": {
                        "input_per_1m": 0.02,
                        "output_per_1m": 0.0,
                    }
                }
            }
        }
    })
    client = TestClient(app)

    response = client.post(
        "/api/files/file-1/query",
        headers={"X-API-Key": "files"},
        json={"query": "find notes"},
    )

    assert response.status_code == 200
    usage = audit_service.log_conversation.call_args.kwargs["usage"]
    assert usage["embedding_prompt_tokens"] == 500
    assert usage["embedding_cost_usd"] == 0.00001
    assert audit_service.log_conversation.call_args.kwargs["adapter_name"] == "file-query"


# --- GHSA-36fr-cpmp-q22r: revoked keys must not keep access to their files ---


FILE_ROUTES = [
    ("get", "/api/files", None),
    ("get", "/api/files/file-123", None),
    ("get", "/api/files/file-123/content", None),
    ("delete", "/api/files", None),
    ("delete", "/api/files/file-123", None),
    ("post", "/api/files/file-123/reprocess", None),
    ("post", "/api/files/reprocess", None),
    ("post", "/api/files/file-123/query", {"query": "canary"}),
]


def _client_with_key_validity(is_valid: bool):
    service = DummyProcessingService()
    # Ownership always passes: the stale key is the original uploader's key.
    service.metadata_store = SimpleNamespace(
        get_file_info=AsyncMock(return_value={"file_id": "file-123"}),
        verify_ownership=lambda file_info, api_key: True,
        list_files=AsyncMock(return_value=[]),
        update_processing_status=AsyncMock(),
    )
    service.get_file = AsyncMock(return_value=b"CANARY")
    service.delete_file = AsyncMock(return_value=True)
    api_key_service = SimpleNamespace(
        validate_api_key=AsyncMock(return_value=(is_valid, "files" if is_valid else None, None))
    )
    app = FastAPI()
    app.include_router(create_file_router())
    app.state.file_processing_service = service
    app.state.api_key_service = api_key_service
    app.state.config = {}
    return TestClient(app), service, api_key_service


@pytest.mark.parametrize("method,path,body", FILE_ROUTES)
def test_file_routes_reject_invalid_api_key(method, path, body):
    """Deactivated/expired/allowlist-restricted keys get 401 on every file route."""
    client, service, api_key_service = _client_with_key_validity(False)

    response = client.request(method, path, headers={"X-API-Key": "revoked"}, json=body)

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid API key"
    api_key_service.validate_api_key.assert_awaited_once()
    assert api_key_service.validate_api_key.await_args.args[0] == "revoked"
    service.metadata_store.get_file_info.assert_not_awaited()
    service.metadata_store.list_files.assert_not_awaited()
    service.get_file.assert_not_awaited()
    service.delete_file.assert_not_awaited()


@pytest.mark.parametrize("method,path,body", FILE_ROUTES)
def test_file_routes_require_api_key_header(method, path, body):
    client, _, api_key_service = _client_with_key_validity(True)

    response = client.request(method, path, json=body)

    assert response.status_code == 401
    api_key_service.validate_api_key.assert_not_awaited()


def test_upload_rejects_invalid_api_key():
    client, _, _ = _client_with_key_validity(False)

    response = client.post(
        "/api/files/upload",
        headers={"X-API-Key": "revoked"},
        files={"file": ("test.txt", b"hello", "text/plain")},
    )

    assert response.status_code == 401


def test_file_routes_validation_error_fails_closed():
    client, service, api_key_service = _client_with_key_validity(True)
    api_key_service.validate_api_key.side_effect = RuntimeError("db down")

    response = client.get("/api/files/file-123/content", headers={"X-API-Key": "k"})

    assert response.status_code == 401
    service.get_file.assert_not_awaited()


def test_file_content_allowed_for_valid_api_key():
    client, _, api_key_service = _client_with_key_validity(True)

    response = client.get("/api/files/file-123/content", headers={"X-API-Key": "valid"})

    assert response.status_code == 200
    assert response.content == b"CANARY"
    api_key_service.validate_api_key.assert_awaited_once()


@pytest.mark.parametrize("method,path,service_method", [
    ("delete", "/api/files", "delete_file"),
    ("delete", "/api/files/file-123", "delete_file"),
    ("post", "/api/files/file-123/reprocess", "reprocess_file"),
    ("post", "/api/files/reprocess", "reprocess_file"),
])
def test_file_changes_pass_caller_identity(method, path, service_method):
    """A key restricted by email only resolves its adapter (and vector store) with the caller's email."""
    client, service, _ = _client_with_key_validity(True)
    service.metadata_store.list_files.return_value = [{"file_id": "file-123", "mime_type": "image/png"}]
    service.reprocess_file = AsyncMock()
    user = {"id": "u1", "email": "alice@example.com"}
    client.app.state.auth_service = SimpleNamespace(validate_token=AsyncMock(return_value=(True, user)))

    response = client.request(method, path, headers={"X-API-Key": "valid", "Authorization": "Bearer token"})

    assert response.status_code in (200, 202)
    getattr(service, service_method).assert_awaited_once_with(
        "file-123", "valid", current_user_id="u1", current_user_email="alice@example.com"
    )
