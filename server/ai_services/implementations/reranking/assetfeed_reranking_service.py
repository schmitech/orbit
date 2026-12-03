"""
AssetFeed reranking service implementation using unified architecture.

Uses the AssetFeed rerank REST API (Cohere-style request). Model details:
https://assetfeed.com/models/reranker
"""

import logging
from typing import Any, Optional
import aiohttp

from ...services import RerankingService

logger = logging.getLogger(__name__)

# One request accepts at most 100 documents.
MAX_DOCUMENTS = 100

_ERROR_HINTS = {
    401: "invalid or missing API key (ASSETFEED_API_KEY)",
    402: "no credits left on the account",
    429: "rate limit reached",
}


class AssetFeedRerankingService(RerankingService):
    """
    AssetFeed reranking service using the Rerank API.

    A request takes at most 100 documents; only the first 100 are sent, so
    results never refer to documents beyond that.
    """

    def __init__(self, config: dict[str, Any]):
        """Initialize the AssetFeed reranking service."""
        super().__init__(config, "assetfeed")

        provider_config = self._extract_provider_config()

        self.api_key = self._resolve_api_key("ASSETFEED_API_KEY")
        self.api_base = provider_config.get(
            'api_base', 'https://api.assetfeed.com/api/v1/models'
        ).rstrip('/')
        self.model = provider_config.get('model', 'assetfeed/assetfeed-rerank-v1')

        self.session = None

    async def initialize(self) -> bool:
        """Initialize the AssetFeed reranking service."""
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            self.session = aiohttp.ClientSession(timeout=timeout)
            self.initialized = True
            logger.debug(f"AssetFeed reranking service initialized with model: {self.model}")
            return True
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"Failed to initialize AssetFeed reranking service: {e!s}")
            return False

    async def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: Optional[int] = None,
        _skip_init_check: bool = False,
        usage_sink: Optional[dict[str, Any]] = None,
    ) -> list[dict[str, Any]]:
        """
        Rerank documents using AssetFeed's Rerank API.

        Args:
            query: The query text
            documents: List of document texts to rerank (only the first 100 are sent)
            top_n: Number of top results to return (if None, uses default or returns all)
            _skip_init_check: Internal flag to skip initialization check (used during verify_connection)

        Returns:
            List of dictionaries with the document index, text and score.
        """
        if not _skip_init_check and not self.initialized:
            if not await self.initialize():
                raise ValueError("Failed to initialize AssetFeed reranking service")

        if not documents:
            return []

        if len(documents) > MAX_DOCUMENTS:
            logger.warning(
                f"AssetFeed rerank accepts {MAX_DOCUMENTS} documents per request; "
                f"ignoring the last {len(documents) - MAX_DOCUMENTS}"
            )
            documents = documents[:MAX_DOCUMENTS]

        if top_n is None:
            top_n = self.top_n_default

        try:
            payload: dict[str, Any] = {
                "model": self.model,
                "query": query,
                "documents": documents,
            }
            if top_n is not None:
                payload["top_n"] = min(top_n, len(documents))

            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            }

            async with self.session.post(
                f"{self.api_base}/rerank", json=payload, headers=headers
            ) as response:
                if response.status != 200:
                    error_text = await response.text()
                    hint = _ERROR_HINTS.get(response.status)
                    logger.error(f"AssetFeed API error {response.status}: {error_text}")
                    raise ValueError(
                        f"AssetFeed rerank failed ({response.status}"
                        f"{': ' + hint if hint else ''}): {error_text}"
                    )

                data = await response.json()

                results = [
                    {
                        'index': result['index'],
                        'text': documents[result['index']],
                        'score': result['relevance_score'],
                    }
                    for result in data.get('results', [])
                ]

                logger.debug(f"Reranked {len(documents)} -> {len(results)} documents")
                return results

        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"Error in AssetFeed reranking: {e!s}")
            raise

    async def verify_connection(self) -> bool:
        """Verify the connection to AssetFeed's API."""
        try:
            # Skip init check to avoid infinite recursion during initialization
            results = await self.rerank("test", ["test document"], top_n=1, _skip_init_check=True)
            if results:
                logger.info("Successfully verified AssetFeed reranking connection")
                return True
            logger.error("Received empty results from AssetFeed")
            return False
        except Exception as e:  # noqa: BLE001 - provider boundary fallback
            logger.error(f"Failed to verify AssetFeed reranking connection: {e!s}")
            return False

    async def close(self) -> None:
        """Close the reranking service and release resources."""
        if self.session:
            await self.session.close()
            self.session = None
        self.initialized = False
        logger.info("AssetFeed reranking service closed")
