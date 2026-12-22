"""SearchApi (Google Search via searchapi.io) provider.

Calls ``GET /api/v1/search`` with ``engine=google`` and the key as a Bearer
token. One request returns one Google page, so at most about 10 results.

Two response details matter here:

- Zero results is an HTTP 200 with ``error: "Google didn't return any
  results."``, or a completed search without ``organic_results``. Any other
  ``error`` on a 200 is a failure.
- Google returns some links as opaque ``google.com/goto`` redirects. SearchApi
  marks them with a ``link_token`` and reports the destination in ``domain``.
  The redirect is passed through, with the site added to the title, so the LLM
  and the user can see where the result comes from.
"""
from __future__ import annotations

import logging

import httpx

from ..base import SearchResult, get_filtered_results, resolve_endpoint_url

log = logging.getLogger(__name__)

DEFAULT_ENDPOINT_URL = 'https://www.searchapi.io/api/v1/search'
# A live Google search often takes longer than httpx's default 5 seconds.
REQUEST_TIMEOUT = 30.0
NO_RESULTS_ERROR = "Google didn't return any results."


def _error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict) and isinstance(payload.get('error'), str) and payload['error']:
        return payload['error']
    return response.reason_phrase or 'request failed'


def _filter_url(item: dict) -> str:
    """URL whose host is matched against ``filter_list``.

    For a redirect that is the destination site, not google.com. A redirect with
    no reported site gets an empty host, so it never passes a filter.
    """
    if item.get('link_token'):
        return f"https://{item.get('domain') or ''}"
    return item['link']


def _title(item: dict) -> str | None:
    title, site = item.get('title'), item.get('domain')
    if item.get('link_token') and site:
        return f'{title} ({site})' if title else site
    return title


async def search_searchapi(
    api_key: str,
    query: str,
    count: int,
    filter_list: list[str | None] | None = None,
    *,
    endpoint_url: str | None = None,
) -> list[SearchResult]:
    """Search Google using SearchApi and return normalised results."""
    api_key = (api_key or '').strip()
    if not api_key:
        raise ValueError("searchapi: 'api_key' is required (set SEARCHAPI_API_KEY)")
    if not (api_key.isascii() and api_key.isprintable()):
        # httpx would put the rejected header, key included, in its error message.
        raise ValueError("searchapi: 'api_key' contains characters that are not valid in an HTTP header")
    url = resolve_endpoint_url(endpoint_url, DEFAULT_ENDPOINT_URL, provider='searchapi')

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        response = await client.get(
            url,
            headers={'Authorization': f'Bearer {api_key}'},
            params={'engine': 'google', 'q': query},
        )
        # Redirects are not followed, so a 3xx is an error here too.
        if not response.is_success:
            raise httpx.HTTPStatusError(
                f'searchapi: {_error_message(response)} (HTTP {response.status_code})',
                request=response.request,
                response=response,
            )
        payload = response.json()

    body = payload if isinstance(payload, dict) else {}
    error = body.get('error')
    if error == NO_RESULTS_ERROR:
        return []
    if error:
        raise ValueError(f'searchapi: {error}')

    organic = body.get('organic_results')
    if organic is None:
        if 'search_metadata' in body:  # a completed search whose page had no organic results
            return []
        raise ValueError("searchapi: the response has no 'organic_results'")
    items = [item for item in organic if isinstance(item, dict) and item.get('link')]
    if organic and not items:
        raise ValueError("searchapi: no entry in 'organic_results' has a link")
    if filter_list:
        items = get_filtered_results([{**item, 'url': _filter_url(item)} for item in items], filter_list)

    return [
        SearchResult(link=item['link'], title=_title(item), snippet=item.get('snippet'))
        for item in items[:max(1, int(count))]
    ]
