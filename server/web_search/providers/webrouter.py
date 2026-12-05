"""WebRouter web search provider. No API key required.

Searches through the open-source WebRouter library, which tries its keyless
search backends in turn and falls back to the next one when a backend fails.
The router is built with ``use_environment=False``, so search API keys in the
server's environment (``TAVILY_API_KEY`` and the like) are never read or billed.

In ``auto`` mode (webrouter 0.17) queries go to these services, in this order,
until one answers: Nimble (keyless), Tavily (keyless), You.com MCP, Exa MCP,
Parallel MCP and Keenable ``/public``.

One router is kept per (backend, api_key) and reused, as the library
recommends, so it remembers which backends recently failed or timed out. A
router unused for ``ROUTER_IDLE_SECONDS`` becomes eligible for cleanup, which
runs at the start of the next valid WebRouter search (skipping routers a search
is still using). With no further WebRouter searches, it stays open until
``close_webrouter_routers()`` closes every router at server shutdown.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from ..base import SearchResult, get_filtered_results

log = logging.getLogger(__name__)

DEFAULT_BACKEND = 'auto'
DEFAULT_TIMEOUT = 30.0
MAX_RESULTS = 20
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

    count = max(1, min(int(count), MAX_RESULTS))
    domains = [f for f in (filter_list or []) if f]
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

    return [
        SearchResult(link=result['url'], title=result['title'], snippet=result['snippet'] or None)
        for result in results
    ]
