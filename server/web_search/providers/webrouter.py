"""WebRouter web search provider. No API key required.

Searches through the open-source WebRouter library, which tries its keyless
search backends in turn and falls back to the next one when a backend fails.
The router is built with ``use_environment=False``, so search API keys in the
server's environment (``TAVILY_API_KEY`` and the like) are never read or billed.
"""
from __future__ import annotations

import logging

from ..base import SearchResult, get_filtered_results

log = logging.getLogger(__name__)

DEFAULT_BACKEND = 'auto'
DEFAULT_TIMEOUT = 30.0
MAX_RESULTS = 20


async def search_webrouter(
    query: str,
    count: int,
    filter_list: list[str | None] | None = None,
    *,
    backend: str | None = None,
    timeout: float | None = None,
) -> list[SearchResult]:
    """Search using WebRouter's keyless search backends."""
    try:
        from web_router import AsyncWebRouter
    except ImportError as exc:
        raise ImportError(
            "webrouter: the 'webrouter' package is not installed (pip install 'webrouter>=0.17')"
        ) from exc

    backend = (backend or '').strip() or DEFAULT_BACKEND
    async with AsyncWebRouter(backend, use_environment=False) as router:
        response = await router.search(
            query,
            max_results=max(1, min(int(count), MAX_RESULTS)),
            timeout=float(timeout) if timeout else DEFAULT_TIMEOUT,
        )
    log.debug('WebRouter search served by %s', response.provider)

    results = [
        {'url': result.url, 'title': result.title, 'snippet': result.description}
        for result in response.results
        if result.url
    ]
    if filter_list:
        results = get_filtered_results(results, filter_list)

    return [
        SearchResult(link=result['url'], title=result['title'], snippet=result['snippet'] or None)
        for result in results
    ]
