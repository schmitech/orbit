"""WebRouter web search provider. No API key required.

Searches through the open-source WebRouter library, which tries its keyless
search backends in turn and falls back to the next one when a backend fails.
The router is built with ``use_environment=False``, so search API keys in the
server's environment (``TAVILY_API_KEY`` and the like) are never read or billed.

In ``auto`` mode (webrouter 0.17) queries go to these services, in this order,
until one answers: Nimble (keyless), Tavily (keyless), You.com MCP, Exa MCP,
Parallel MCP and Keenable ``/public``.

With ``fetch_pages`` set, the provider also reads the full text of the top
results through WebRouter's keyless extract backends, so the LLM answers from
the pages rather than from search snippets alone. The pages are fetched by
these services, in this order, until one answers: Nimble (keyless), Tavily
(keyless), Jina Reader, Firecrawl (keyless) and Keenable. This always uses the
keyless ``auto`` router, never ``api_key``. Each page is read in its own call,
so its text belongs to the requested URL even when the backend reports another
(after a redirect, for example). Page reading gets only the time left from
``timeout``, and all pages together are capped at ``MAX_TOTAL_PAGE_CHARS``. A
page that cannot be read keeps its snippet.

One router is kept per (backend, api_key) and reused, as the library
recommends, so it remembers which backends recently failed or timed out. A
router unused for ``ROUTER_IDLE_SECONDS`` becomes eligible for cleanup, which
runs at the start of the next valid WebRouter search (skipping routers a search
is still using). With no further WebRouter searches, it stays open until
``close_webrouter_routers()`` closes every router at server shutdown.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from ..base import SearchResult, get_filtered_results

log = logging.getLogger(__name__)

DEFAULT_BACKEND = 'auto'
DEFAULT_TIMEOUT = 30.0
MAX_RESULTS = 20
DEFAULT_MAX_PAGE_CHARS = 4000
MAX_TOTAL_PAGE_CHARS = 40000
# At most this many page reads at once per search: WebRouter's own limit inside
# one extract call (MAX_CONCURRENT_EXTRACTS in 0.17), which one-URL calls bypass.
PAGE_READ_CONCURRENCY = 8
ROUTER_IDLE_SECONDS = 600.0


@dataclass
class _Entry:
    router: Any
    in_flight: int = 0
    last_used: float = field(default_factory=time.monotonic)


_routers: dict[tuple[str, str | None], _Entry] = {}


async def _close(router: Any) -> None:
    try:
        await router.aclose()
    except Exception as e:  # noqa: BLE001 - closing one router must not stop the others
        log.error('Error closing WebRouter router: %s', e)


async def _retire_idle_routers() -> None:
    """Close routers no search is using that have been idle for ROUTER_IDLE_SECONDS."""
    def idle(entry: _Entry) -> bool:
        return entry.in_flight == 0 and time.monotonic() - entry.last_used >= ROUTER_IDLE_SECONDS

    for key in [key for key, entry in _routers.items() if idle(entry)]:
        # Checked again here: a search may have picked this router up while
        # an earlier one in this loop was being closed.
        entry = _routers.get(key)
        if entry is not None and idle(entry):
            del _routers[key]
            await _close(entry.router)


def _get_entry(backend: str, api_key: str | None) -> _Entry:
    """Return the shared router entry for this backend and key, building it on first use."""
    key = (backend, api_key)
    entry = _routers.get(key)
    if entry is None:
        from web_router import AsyncWebRouter

        provider_config = {backend: {'api_key': api_key}} if api_key else None
        entry = _Entry(AsyncWebRouter(backend, provider_config=provider_config, use_environment=False))
        _routers[key] = entry
    return entry


def _is_auto(backend: str) -> bool:
    """True when WebRouter resolves ``backend`` to its auto chain (``auto``, ``AUTO``, ``search:auto``, ...)."""
    from web_router import registry

    return registry.get_provider_class(backend).name == DEFAULT_BACKEND


async def close_webrouter_routers() -> None:
    """Close every shared router. Called at server shutdown."""
    entries = list(_routers.values())
    _routers.clear()
    for entry in entries:
        await _close(entry.router)


async def search_webrouter(
    query: str,
    count: int,
    filter_list: list[str | None] | None = None,
    *,
    backend: str | None = None,
    timeout: float | None = None,
    api_key: str | None = None,
    fetch_pages: int | None = None,
    max_page_chars: int | None = None,
) -> list[SearchResult]:
    """Search using WebRouter's keyless search backends, or one backend with ``api_key``."""
    try:
        import web_router  # noqa: F401 - checked here so a missing package gives a clear message
    except ImportError as exc:
        raise ImportError(
            "webrouter: the 'webrouter' package is not installed (pip install 'webrouter>=0.17,<0.18')"
        ) from exc

    backend = (backend or '').strip() or DEFAULT_BACKEND
    api_key = (api_key or '').strip() or None
    if api_key and _is_auto(backend):
        raise ValueError("webrouter: 'api_key' needs a specific 'backend' (for example 'brave'), not 'auto'")

    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    else:
        timeout = float(timeout)
        if timeout <= 0:
            raise ValueError(f"webrouter: 'timeout' must be a positive number of seconds, got {timeout}")

    fetch_pages = int(fetch_pages or 0)
    if fetch_pages < 0:
        raise ValueError(f"webrouter: 'fetch_pages' must be 0 or more, got {fetch_pages}")
    if max_page_chars is None:
        max_page_chars = DEFAULT_MAX_PAGE_CHARS
    else:
        max_page_chars = int(max_page_chars)
        if max_page_chars <= 0:
            raise ValueError(f"webrouter: 'max_page_chars' must be a positive number, got {max_page_chars}")

    count = max(1, min(int(count), MAX_RESULTS))
    domains = [f for f in (filter_list or []) if f]
    started = time.monotonic()
    await _retire_idle_routers()
    entry = _get_entry(backend, api_key)
    entry.in_flight += 1
    try:
        # The domain filter runs after the search, so fetch the most results the
        # provider allows when one is set and cut back to `count` afterwards.
        response = await entry.router.search(
            query,
            max_results=MAX_RESULTS if domains else count,
            timeout=timeout,
            data_apis=False,
        )
    finally:
        entry.in_flight -= 1
        entry.last_used = time.monotonic()
    log.debug('WebRouter search served by %s', response.provider)

    results = [
        {'url': result.url, 'title': result.title, 'snippet': result.description}
        for result in response.results
        if result.url
    ]
    if domains:
        results = get_filtered_results(results, domains)[:count]

    search_results = [
        SearchResult(link=result['url'], title=result['title'], snippet=result['snippet'] or None)
        for result in results
    ]
    if fetch_pages and search_results:
        # Only the first result for each URL gets its page, so a page is never sent twice.
        to_read: dict[str, SearchResult] = {}
        for result in search_results[:fetch_pages]:
            to_read.setdefault(result.link, result)
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            log.warning('WebRouter search used the whole timeout; using the search snippets')
        else:
            pages = await _read_pages(list(to_read), remaining)
            budget = MAX_TOTAL_PAGE_CHARS
            for url, result in to_read.items():
                text = (pages.get(url) or '').strip()[:min(max_page_chars, budget)]
                if text:
                    result.content = text
                    budget -= len(text)
    return search_results


async def _read_pages(urls: list[str], timeout: float) -> dict[str, str]:
    """Return the text of each page WebRouter's keyless extract backends could read, by requested URL.

    Each URL is read in its own call, so a page whose backend reports another URL
    (after a redirect or normalization) still belongs to the URL that was asked for.
    At most PAGE_READ_CONCURRENCY reads run at once. Reads still running when
    ``timeout`` ends are cancelled, and the pages that finished in time are kept.
    """
    entry = _get_entry(DEFAULT_BACKEND, None)
    deadline = time.monotonic() + timeout
    slots = asyncio.Semaphore(PAGE_READ_CONCURRENCY)

    async def read(url: str):
        async with slots:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError('no time left')
            return await entry.router.extract([url], timeout=left, data_apis=False)

    tasks = {asyncio.ensure_future(read(url)): url for url in urls}
    entry.in_flight += 1
    try:
        await asyncio.wait(tasks, timeout=timeout)
    finally:
        for task in tasks:
            task.cancel()  # a no-op for finished reads
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            # Runs even if the caller cancels the search during this cleanup,
            # so the router is never left marked busy.
            entry.in_flight -= 1
            entry.last_used = time.monotonic()

    pages: dict[str, str] = {}
    for task, url in tasks.items():
        if task.cancelled():
            log.warning('WebRouter did not read %s within the timeout, using its search snippet', url)
            continue
        if task.exception() is not None:
            log.warning('WebRouter could not read %s, using its search snippet: %s', url, task.exception())
            continue
        text = next((document.content for document in task.result().documents if document.content), '')
        if text:
            pages[url] = text
        else:
            log.warning('WebRouter returned no text for %s, using its search snippet', url)
    log.debug('WebRouter read %d of %d pages', len(pages), len(urls))
    return pages
