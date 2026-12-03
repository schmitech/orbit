"""
AssetFeed embedding service implementation using unified architecture.

Uses the AssetFeed embeddings REST API (OpenAI request format). Model details:
https://assetfeed.com/models/embeddings
"""

import logging
from typing import Any
import aiohttp

from ...providers.usage_reporting import UsageReportingMixin, accumulate_usage_sink
from ...services import EmbeddingService

logger = logging.getLogger(__name__)

# One request accepts at most 64 inputs.
MAX_BATCH_SIZE = 64
SUPPORTED_DIMENSIONS = (1024, 512, 256)

_ERROR_HINTS = {
    401: "invalid or missing API key (ASSETFEED_API_KEY)",
    402: "no credits left on the account",
    429: "rate limit reached",
}


class AssetFeedEmbeddingService(UsageReportingMixin, EmbeddingService):
    """
    AssetFeed embedding service using the Embeddings API.

    Features:
    - Embedding sizes of 1024, 512 or 256 dimensions
    - Separate input_type for queries and documents
    - Batches of up to 64 inputs per request
    """

    def __init__(self, config: dict[str, Any]):
        """Initialize the AssetFeed embedding service."""
        super().__init__(config, "assetfeed")

        provider_config = self._extract_provider_config()

        self.api_key = self._resolve_api_key("ASSETFEED_API_KEY")
        self.api_base = provider_config.get(
            'api_base', 'https://api.assetfeed.com/api/v1/models'
        ).rstrip('/')
        self.model = provider_config.get('model', 'assetfeed/assetfeed-embed-v1')
        self.dimensions = self._get_dimensions_config() or 1024
        if self.dimensions not in SUPPORTED_DIMENSIONS:
            raise ValueError(
                f"AssetFeed embeddings support dimensions {SUPPORTED_DIMENSIONS}, "
                f"got {self.dimensions}"
            )
        self.batch_size = max(1, min(self._get_batch_size(default=MAX_BATCH_SIZE), MAX_BATCH_SIZE))

        self.session = None

        logger.debug(
            f"AssetFeedEmbeddingService initialized: model={self.model}, "
            f"dimensions={self.dimensions}, batch_size={self.batch_size}, "
            f"api_base={self.api_base}"
        )

    async def initialize(self) -> bool:
        """Initialize the AssetFeed embedding service."""
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            self.session = aiohttp.ClientSession(timeout=timeout)
            self.initialized = True
            logger.debug(f"AssetFeed embedding service initialized with model: {self.model}")
            return True
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"Failed to initialize AssetFeed embedding service: {e}")
            return False

    async def embed_query(self, text: str, usage_sink=None) -> list[float]:
        """Generate an embedding for a single query text."""
        await self._ensure_initialized("AssetFeed embedding service")

        try:
            embeddings = await self._call_api([text], input_type="query", usage_sink=usage_sink)
            return embeddings[0]
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"AssetFeedEmbeddingService.embed_query failed: {e}")
            raise

    async def embed_documents(self, texts: list[str], usage_sink=None) -> list[list[float]]:
        """Generate embeddings for multiple documents, at most 64 per request."""
        await self._ensure_initialized("AssetFeed embedding service")

        if not texts:
            return []

        all_embeddings: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            batch_texts = texts[i:i + self.batch_size]
            try:
                batch_usage: dict[str, Any] = {}
                all_embeddings.extend(
                    await self._call_api(batch_texts, input_type="document", usage_sink=batch_usage)
                )
                accumulate_usage_sink(usage_sink, batch_usage)
            except Exception as e:  # noqa: BLE001 - provider boundary fallback
                logger.error(
                    f"AssetFeedEmbeddingService.embed_documents: batch "
                    f"{i // self.batch_size + 1} failed: {e}"
                )
                raise

        return all_embeddings

    async def _call_api(
        self,
        texts: list[str],
        input_type: str = "document",
        usage_sink=None,
    ) -> list[list[float]]:
        """
        Call the AssetFeed embeddings API.

        Args:
            texts: List of texts to embed (at most 64)
            input_type: "query" or "document"

        Returns:
            List of embedding vectors
        """
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "input": texts,
            "dimensions": self.dimensions,
            "encoding_format": "float",
            "input_type": input_type,
        }

        async with self.session.post(
            f"{self.api_base}/embeddings", json=payload, headers=headers
        ) as response:
            if response.status != 200:
                error_text = await response.text()
                hint = _ERROR_HINTS.get(response.status)
                logger.error(f"AssetFeed API error {response.status}: {error_text}")
                raise ValueError(
                    f"AssetFeed embedding failed ({response.status}"
                    f"{': ' + hint if hint else ''}): {error_text}"
                )

            data = await response.json()
            usage = data.get("usage") or {}
            total_tokens = usage.get("total_tokens", usage.get("prompt_tokens"))
            if total_tokens is not None:
                self._report_usage(usage_sink, total_tokens, 0)

            if not data.get("data"):
                raise ValueError(f"Unexpected response structure from AssetFeed: {data}")

            # Sort by index to ensure order matches input
            sorted_data = sorted(data["data"], key=lambda x: x["index"])
            return [item["embedding"] for item in sorted_data]

    async def get_dimensions(self) -> int:
        """Get the dimensionality of the embeddings."""
        return self.dimensions

    async def verify_connection(self) -> bool:
        """Verify the connection to AssetFeed's API."""
        try:
            result = await self.embed_query("test")
            if result and len(result) > 0:
                logger.info("Successfully verified AssetFeed embedding connection")
                return True
            return False
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"Failed to verify AssetFeed embedding connection: {e}")
            return False

    async def close(self) -> None:
        """Close the embedding service and release resources."""
        if self.session:
            await self.session.close()
            self.session = None
        self.initialized = False
        logger.info("AssetFeed embedding service closed")
