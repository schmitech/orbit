"""
Shared client for Atlas Cloud's asynchronous media API.

Unlike Atlas Cloud's OpenAI-compatible chat endpoint, image and video models
are served as prediction jobs: ``POST {api_base}/model/generateImage`` (or
``generateVideo``) returns a prediction id, and ``GET
{api_base}/model/prediction/{id}`` is polled until ``status`` is ``completed``
(output URLs in ``outputs``) or ``failed``.
"""

import asyncio
import logging
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://api.atlascloud.ai/api/v1"
DEFAULT_POLL_INTERVAL_SECONDS = 3
_FAILED_STATUSES = {"failed", "canceled", "cancelled", "error", "expired", "timeout", "timed_out", "rejected"}

# Errors worth retrying while polling/downloading an existing prediction.
# Terminal job failures (AtlasCloudPredictionError) and the overall deadline
# (TimeoutError) are deliberately not retryable.
RETRYABLE_ERRORS = (httpx.TransportError, httpx.HTTPStatusError)


class AtlasCloudPredictionError(Exception):
    """A prediction reached a terminal non-success state; retrying cannot help."""


class AtlasCloudMediaClient:
    """Submit, poll and download Atlas Cloud prediction jobs."""

    def __init__(
        self,
        api_key: str,
        api_base: str,
        timeout_seconds: float,
        poll_interval: float,
        connect_timeout_seconds: float = 15.0,
    ):
        self.api_base = api_base.rstrip("/")
        self.poll_interval = poll_interval
        self.client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": "orbit-atlascloud-media"},
            timeout=httpx.Timeout(timeout_seconds, connect=connect_timeout_seconds),
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def list_models(self) -> list[dict[str, Any]]:
        response = await self.client.get(f"{self.api_base}/models")
        response.raise_for_status()
        payload = response.json()
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    async def submit(self, endpoint: str, body: dict[str, Any]) -> str:
        # Submission is not retried by callers: a retry after a lost response
        # could create (and bill) a second job.
        response = await self.client.post(f"{self.api_base}/model/{endpoint}", json=body)
        response.raise_for_status()
        data = response.json().get("data") or {}
        prediction_id = data.get("id")
        if not prediction_id:
            raise ValueError("Atlas Cloud did not return a prediction id")
        return prediction_id

    async def wait_for_outputs(self, prediction_id: str, deadline: float) -> list[str]:
        while True:
            response = await self.client.get(f"{self.api_base}/model/prediction/{prediction_id}")
            response.raise_for_status()
            data = response.json().get("data") or {}
            status = data.get("status")
            if status == "completed":
                outputs = data.get("outputs") or []
                if not outputs:
                    raise AtlasCloudPredictionError("Atlas Cloud prediction completed without outputs")
                return outputs
            if status in _FAILED_STATUSES:
                raise AtlasCloudPredictionError(f"Atlas Cloud prediction {status}: {data.get('error') or 'no details'}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Atlas Cloud prediction {prediction_id} did not finish in time")
            await asyncio.sleep(self.poll_interval)

    async def download(self, url: str) -> tuple[bytes, str | None]:
        # Output URLs are pre-signed CDN links, so the API key is not sent.
        async with httpx.AsyncClient(timeout=self.client.timeout, follow_redirects=True) as plain:
            response = await plain.get(url)
            response.raise_for_status()
            return response.content, response.headers.get("content-type")
