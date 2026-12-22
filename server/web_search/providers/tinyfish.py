"""TinyFish web search provider.

Calls ``GET https://api.search.tinyfish.ai/?query=...`` with the key in the
``X-API-Key`` header. The API returns one page of up to 10 results and takes
no result count, so results are trimmed to ``count`` after the response.
"""
from __future__ import annotations

import logging

import httpx

from ..base import SearchResult, get_filtered_results, resolve_endpoint_url

log = logging.getLogger(__name__)

DEFAULT_ENDPOINT_URL = 'https://api.search.tinyfish.ai/'
# One results page holds up to 10 rows.
MAX_RESULTS = 10
# The API rejects longer queries.
MAX_QUERY_CHARS = 2000
# Lets TinyFish see the request came from ORBIT; carries no user data.
CLIENT_NAME = 'orbit'


def _error_message(response: httpx.Response, api_key: str) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        for key in ('message', 'error', 'detail'):
            value = body.get(key)
            if isinstance(value, dict):
                value = value.get('message')
            if isinstance(value, str) and value.strip():
                # Vendor text lands in logs and user-facing errors; keep it one short line.
                return ' '.join(value.replace(api_key, '***').split())[:200]
    return response.reason_phrase or 'request failed'


async def search_tinyfish(
    api_key: str,
    query: str,
    count: int,
    filter_list: list[str | None] | None = None,
    *,
    endpoint_url: str | None = None,
) -> list[SearchResult]:
    """Search using the TinyFish Search API."""
    api_key = (api_key or '').strip()
    if not api_key:
        raise ValueError("tinyfish: 'api_key' is required (set TINYFISH_API_KEY)")
    url = resolve_endpoint_url(endpoint_url, DEFAULT_ENDPOINT_URL, provider='tinyfish')
    headers = {'X-API-Key': api_key, 'X-TF-Client-Name': CLIENT_NAME, 'Accept': 'application/json'}
    params = {'query': query[:MAX_QUERY_CHARS]}
    limit = max(1, min(int(count), MAX_RESULTS))

    # httpx keeps custom headers like X-API-Key on a cross-host redirect.
    async with httpx.AsyncClient(follow_redirects=False) as client:
        response = await client.get(url, headers=headers, params=params)
        if not response.is_success:
            raise httpx.HTTPStatusError(
                f'tinyfish: {_error_message(response, api_key)} (HTTP {response.status_code})',
                request=response.request,
                response=response,
            )
        try:
            payload = response.json()
        except ValueError:
            raise ValueError(f'tinyfish: non-JSON response (HTTP {response.status_code})') from None

    results = payload.get('results') if isinstance(payload, dict) else None
    if not isinstance(results, list):
        results = []
    results = [r for r in results if isinstance(r, dict) and isinstance(r.get('url'), str) and r['url'].strip()]
    if filter_list:
        results = get_filtered_results(results, filter_list)

    return [
        SearchResult(
            link=result['url'],
            title=result['title'] if isinstance(result.get('title'), str) else '',
            snippet=result['snippet'] if isinstance(result.get('snippet'), str) and result['snippet'] else None,
        )
        for result in results[:limit]
    ]
