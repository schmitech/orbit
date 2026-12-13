"""
Generated artifacts (image/video/document/audio) are stored, and given a
/api/files/{id}/content URL, only for keyed callers. A keyless caller has no
credential that could authorize the download, so its artifact is returned inline
only and never stored under a shared placeholder owner (GHSA-36fr-cpmp-q22r).
"""

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from inference.pipeline.base import ProcessingContext
from services.pipeline_chat_service import PipelineChatService

PAYLOAD = base64.b64encode(b"artifact-bytes").decode()

ARTIFACTS = [
    ("_persist_generated_image", "image", "image_url"),
    ("_persist_generated_video", "video", "video_url"),
    ("_persist_generated_document", "document", "document_url"),
    ("_persist_generated_audio", "generated_audio", "generated_audio_url"),
]


def _service():
    svc = PipelineChatService.__new__(PipelineChatService)
    svc.file_processing_service = SimpleNamespace(
        storage=SimpleNamespace(put_file=AsyncMock()),
        metadata_store=SimpleNamespace(
            record_file_upload=AsyncMock(),
            update_processing_status=AsyncMock(),
        ),
        _storage_key_namespace=lambda api_key: f"ns-{api_key}",
    )
    return svc


@pytest.mark.parametrize("method,field,url_field", ARTIFACTS)
async def test_keyless_artifact_is_not_stored(method, field, url_field):
    svc = _service()
    context = ProcessingContext(message="hi", api_key=None)
    setattr(context, field, PAYLOAD)

    await getattr(svc, method)(context)

    assert getattr(context, url_field) is None
    assert getattr(context, field) == PAYLOAD  # still returned inline
    svc.file_processing_service.storage.put_file.assert_not_awaited()
    svc.file_processing_service.metadata_store.record_file_upload.assert_not_awaited()


@pytest.mark.parametrize("method,field,url_field", ARTIFACTS)
async def test_keyed_artifact_is_stored_under_caller_key(method, field, url_field):
    svc = _service()
    context = ProcessingContext(message="hi", api_key="orbit_key")
    setattr(context, field, PAYLOAD)

    await getattr(svc, method)(context)

    url = getattr(context, url_field)
    assert url.startswith("/api/files/") and url.endswith("/content")
    record = svc.file_processing_service.metadata_store.record_file_upload
    record.assert_awaited_once()
    assert record.await_args.kwargs["api_key"] == "orbit_key"
