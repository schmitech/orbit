import os
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

server_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(server_dir)

from ai_services.factory import AIServiceFactory
from ai_services.implementations.image.atlascloud_image_service import AtlasCloudImageService
from ai_services.implementations.video.atlascloud_video_service import AtlasCloudVideoService
from ai_services.registry import register_image_generation_services, register_video_generation_services


def _image_config(**overrides):
    return {"image_generation": {"atlascloud": {"api_key": "test-key", **overrides}}}


def _video_config(**overrides):
    return {"video_generation": {"atlascloud": {"api_key": "test-key", **overrides}}}


class TestAtlasCloudRegistration:
    @pytest.fixture(autouse=True)
    def reset_factory(self):
        AIServiceFactory._service_registry = {}
        AIServiceFactory._service_cache = {}
        yield
        AIServiceFactory._service_registry = {}
        AIServiceFactory._service_cache = {}

    def test_register_image_and_video_providers(self):
        register_image_generation_services(
            {"image": {"enabled": True}, "image_generation": {"atlascloud": {"enabled": True}}}
        )
        register_video_generation_services(
            {"video": {"enabled": True}, "video_generation": {"atlascloud": {"enabled": True}}}
        )
        available = AIServiceFactory.list_available_services()
        assert "atlascloud" in available.get("image_generation", [])
        assert "atlascloud" in available.get("video_generation", [])


class TestAtlasCloudImageService:
    def test_requires_api_key(self, monkeypatch):
        monkeypatch.delenv("ATLASCLOUD_API_KEY", raising=False)
        with pytest.raises(ValueError, match="Atlas Cloud API key is required"):
            AtlasCloudImageService({"image_generation": {"atlascloud": {}}})

    @pytest.mark.asyncio
    async def test_generate_image_submits_polls_and_downloads(self):
        service = AtlasCloudImageService(_image_config(model="vendor/model", params={"extra": 1}, quality="high"))
        service.client = MagicMock()
        service.client.submit = AsyncMock(return_value="pred-1")
        service.client.wait_for_outputs = AsyncMock(return_value=["https://cdn.example/x.webp"])
        service.client.download = AsyncMock(return_value=(b"img", "image/webp"))
        service.initialized = True

        result = await service.generate_image("a cat", size="512x512")

        endpoint, body = service.client.submit.call_args.args
        assert endpoint == "generateImage"
        assert body == {"extra": 1, "model": "vendor/model", "prompt": "a cat", "size": "512x512", "quality": "high"}
        assert result["image_bytes"] == b"img"
        assert result["format"] == "webp"

    @pytest.mark.asyncio
    async def test_submission_failure_is_not_retried(self):
        service = AtlasCloudImageService(_image_config())
        service.client = MagicMock()
        service.client.submit = AsyncMock(side_effect=RuntimeError("boom"))
        service.initialized = True

        with pytest.raises(ValueError, match="submission failed"):
            await service.generate_image("a cat")
        assert service.client.submit.await_count == 1

    @pytest.mark.asyncio
    async def test_verify_connection_checks_model_is_listed(self):
        service = AtlasCloudImageService(_image_config(model="vendor/model"))
        service.client = MagicMock()
        service.client.list_models = AsyncMock(return_value=[{"model": "vendor/model"}])
        service.initialized = True
        assert await service.verify_connection() is True

        service.client.list_models = AsyncMock(return_value=[{"model": "other"}])
        assert await service.verify_connection() is False


class TestAtlasCloudVideoService:
    @pytest.mark.asyncio
    async def test_generate_video_submits_polls_and_downloads(self):
        service = AtlasCloudVideoService(
            _video_config(model="vendor/video", duration=5, resolution="480P", params={"ratio": "16:9"})
        )
        service.client = MagicMock()
        service.client.submit = AsyncMock(return_value="pred-2")
        service.client.wait_for_outputs = AsyncMock(return_value=["https://cdn.example/x.mp4"])
        service.client.download = AsyncMock(return_value=(b"vid", "video/mp4"))
        service.initialized = True

        result = await service.generate_video("waves")

        endpoint, body = service.client.submit.call_args.args
        assert endpoint == "generateVideo"
        assert body == {
            "ratio": "16:9", "model": "vendor/video", "prompt": "waves", "resolution": "480P", "duration": 5,
        }
        assert result["video_bytes"] == b"vid"
        assert result["format"] == "mp4"
        assert result["media_usage"] == {"unit": "seconds", "quantity": 5}


def _mock_client(outputs, content_type="image/png"):
    client = MagicMock()
    client.submit = AsyncMock(return_value="pred")
    client.wait_for_outputs = AsyncMock(return_value=outputs)
    client.download = AsyncMock(return_value=(b"bytes", content_type))
    return client


class TestAtlasCloudReviewFixes:
    @pytest.mark.asyncio
    async def test_video_entry_overrides_are_forwarded(self):
        service = AtlasCloudVideoService(_video_config(model="vendor/video", params={"ratio": "16:9"}))
        service.client = _mock_client(["https://cdn.example/x.mp4"])
        service.initialized = True

        await service.generate_video("waves", ratio="9:16")

        _, body = service.client.submit.call_args.args
        assert body["ratio"] == "9:16"

    @pytest.mark.asyncio
    async def test_global_params_skipped_for_other_model(self):
        service = AtlasCloudVideoService(_video_config(model="vendor/video", params={"ratio": "16:9"}))
        service.client = _mock_client(["https://cdn.example/x.mp4"])
        service.initialized = True

        await service.generate_video("waves", model="vendor/other", duration=4)

        _, body = service.client.submit.call_args.args
        assert "ratio" not in body
        assert body["model"] == "vendor/other"
        assert body["duration"] == 4

        image = AtlasCloudImageService(_image_config(model="vendor/model", params={"extra": 1}))
        image.client = _mock_client(["https://cdn.example/x.png"])
        image.initialized = True
        await image.generate_image("a cat", model="vendor/other", style="vivid")
        _, body = image.client.submit.call_args.args
        assert body == {"model": "vendor/other", "prompt": "a cat", "style": "vivid"}

    @pytest.mark.asyncio
    async def test_image_submit_is_bounded_by_deadline(self):
        import asyncio

        service = AtlasCloudImageService(_image_config(timeout={"connect": 1000, "total": 50}))
        service.client = _mock_client(["https://cdn.example/x.png"])

        async def slow_submit(*_):
            await asyncio.sleep(1)
            return "pred"

        service.client.submit = AsyncMock(side_effect=slow_submit)
        service.initialized = True

        with pytest.raises(ValueError, match="submission failed"):
            await service.generate_image("a cat")
        service.client.wait_for_outputs.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_terminal_prediction_failure_is_not_retried(self):
        from ai_services.providers.atlascloud_media import AtlasCloudPredictionError

        service = AtlasCloudImageService(
            _image_config(retry={"enabled": True, "max_retries": 2, "initial_wait_ms": 1})
        )
        service.client = _mock_client([])
        service.client.wait_for_outputs = AsyncMock(side_effect=AtlasCloudPredictionError("failed"))
        service.initialized = True

        with pytest.raises(AtlasCloudPredictionError):
            await service.generate_image("a cat")
        assert service.client.wait_for_outputs.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["error", "expired", "timeout"])
    async def test_other_terminal_statuses_stop_polling(self, status):
        import time

        from ai_services.providers.atlascloud_media import AtlasCloudMediaClient, AtlasCloudPredictionError

        client = AtlasCloudMediaClient("k", "https://api.example", 10, poll_interval=0)
        response = MagicMock()
        response.json.return_value = {"data": {"status": status, "error": "bad"}}
        client.client = MagicMock()
        client.client.get = AsyncMock(return_value=response)

        with pytest.raises(AtlasCloudPredictionError, match=status):
            await client.wait_for_outputs("pred", time.monotonic() + 60)
        assert client.client.get.await_count == 1

    @pytest.mark.asyncio
    async def test_connect_timeout_comes_from_config(self):
        service = AtlasCloudImageService(_image_config(timeout={"connect": 5000, "total": 60000}))
        await service.initialize()
        try:
            assert service.client.client.timeout.connect == 5.0
            assert service.client.client.timeout.read == 60.0
        finally:
            await service.close()

    @pytest.mark.parametrize("service_cls, config", [
        (AtlasCloudImageService, _image_config()),
        (AtlasCloudVideoService, _video_config()),
    ])
    def test_connect_timeout_defaults_to_15_seconds(self, service_cls, config):
        assert service_cls(config)._connect_timeout_seconds == 15.0

    @pytest.mark.asyncio
    async def test_image_format_falls_back_to_url_extension(self):
        service = AtlasCloudImageService(_image_config())
        service.client = _mock_client(["https://cdn.example/x.webp?sig=1"], "application/octet-stream")
        service.initialized = True

        result = await service.generate_image("a cat")
        assert result["format"] == "webp"

    @pytest.mark.asyncio
    async def test_concurrent_initialize_creates_one_client(self):
        import asyncio

        service = AtlasCloudVideoService(_video_config())
        await asyncio.gather(service.initialize(), service.initialize())
        first = service.client
        assert await service.initialize() is True
        assert service.client is first
        await service.close()
