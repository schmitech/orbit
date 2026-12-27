"""Startup must fail when throttling is enabled but can't be enforced."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services.service_factory import ServiceFactory


async def initialize(enabled, cache_service):
    factory = ServiceFactory.__new__(ServiceFactory)  # only config is needed here
    factory.config = {"security": {"throttling": {"enabled": enabled}}}
    app = SimpleNamespace(state=SimpleNamespace(cache_service=cache_service, database_service=None))
    await factory._initialize_quota_service(app)
    return app


@pytest.mark.parametrize("cache_service", [None, SimpleNamespace(enabled=False)])
async def test_startup_fails_if_cache_is_unavailable(cache_service):
    with pytest.raises(RuntimeError, match="its cache is not available.*set security.throttling.enabled to false"):
        await initialize(True, cache_service)


async def test_startup_fails_if_quota_service_cannot_initialize():
    cache = SimpleNamespace(enabled=True, initialized=True)
    with patch("services.quota_service.QuotaService.initialize", AsyncMock(side_effect=ValueError("boom"))):
        with pytest.raises(RuntimeError, match="could not be initialized: boom.*set security.throttling.enabled"):
            await initialize(True, cache)


async def test_startup_continues_without_cache_when_throttling_is_off():
    app = await initialize(False, None)
    assert app.state.quota_service is None
