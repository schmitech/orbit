"""SpecStream web search provider.

Calls ``GET /v1/web-search`` with the key as a Bearer token and ``speed=fast``.
Results are nested under ``data.sources``; error bodies carry
``{"error": {"code", "message"}}``, and the message is surfaced in the raised
``httpx.HTTPStatusError``.
"""
from __future__ import annotations

import logging

import httpx

from ..base import SearchResult, get_filtered_results, resolve_endpoint_url

log = logging.getLogger(__name__)

DEFAULT_ENDPOINT_URL = 'https://api.specstream.ai/v1/web-search'
# SpecStream accepts num from 1 to 20.
MAX_RESULTS = 20


def _error_message(response: httpx.Response) -> str:
    try:
        error = response.json().get('error') or {}
    except ValueError:
        error = {}
    if isinstance(error, dict) and error.get('message'):
        return str(error['message'])
    return response.reason_phrase or 'request failed'


async def search_specstream(
    api_key: str,
    query: str,
    count: int,
    filter_list: list[str | None] | None = None,
    *,
    endpoint_url: str | None = None,
) -> list[SearchResult]:
    """Search using the SpecStream web search API."""
    api_key = (api_key or '').strip()
    if not api_key:
        raise ValueError("specstream: 'api_key' is required (set SPECSTREAM_API_KEY)")
    url = resolve_endpoint_url(endpoint_url, DEFAULT_ENDPOINT_URL, provider='specstream')
    headers = {'Authorization': f'Bearer {api_key}'}
    params = {'q': query, 'num': max(1, min(int(count), MAX_RESULTS)), 'speed': 'fast'}

    async with httpx.AsyncClient() as client:
        response = await client.get(url, headers=headers, params=params)
        if response.is_error:
            raise httpx.HTTPStatusError(
                f'specstream: {_error_message(response)} (HTTP {response.status_code})',
                request=response.request,
                response=response,
            )
        payload = response.json()

    sources = (payload.get('data') or {}).get('sources') or []
    if filter_list:
        sources = get_filtered_results(sources, filter_list)

    return [
        SearchResult(
            link=source['url'],
            title=source.get('title', ''),
            snippet=source.get('snippet') or ' '.join(source.get('highlights') or []) or None,
        )
        for source in sources
        if source.get('url')
    ]
