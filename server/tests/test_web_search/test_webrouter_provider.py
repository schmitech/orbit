import pytest

pytest.importorskip("web_router")

from web_router import ExtractedDocument, ExtractResponse, SearchResponse
from web_router import SearchResult as RouterResult
from web_search.providers import webrouter as webrouter_provider
from web_search.providers.webrouter import close_webrouter_routers, search_webrouter
from web_search.registry import get_provider

RESULTS = [
    RouterResult(url="https://example.com/a", title="Result A", description="snippet a"),
    RouterResult(url="https://docs.example.org/b", title="Result B", description=""),
    RouterResult(url="", title="no url, dropped", description="x"),
]


@pytest.fixture(autouse=True)
def _clear_routers():
    webrouter_provider._routers.clear()
    yield
    webrouter_provider._routers.clear()


def _install(
    monkeypatch,
    seen: list,
    results=RESULTS,
    error: Exception | None = None,
    pages: dict[str, str] | None = None,
    extract_error: Exception | None = None,
):
    class FakeRouter:
        def __init__(self, provider="auto", **kwargs):
            seen.append({"init": (provider, kwargs)})
            self.closed = False

        async def search(self, query, **kwargs):
            seen.append({"search": (query, kwargs)})
            if error is not None:
                raise error
            return SearchResponse(query=query, provider="nimble", results=list(results))

        async def extract(self, urls, **kwargs):
            seen.append({"extract": (self, list(urls), kwargs)})
            if extract_error is not None:
                raise extract_error
            documents = [ExtractedDocument(url=url, content=(pages or {})[url]) for url in urls if url in (pages or {})]
            return ExtractResponse(provider="jina", documents=documents)

        async def aclose(self):
            seen.append({"aclose": True})
            self.closed = True

    monkeypatch.setattr("web_router.AsyncWebRouter", FakeRouter)
    return FakeRouter


def _inits(seen):
    return [s["init"] for s in seen if "init" in s]


def _searches(seen):
    return [s["search"] for s in seen if "search" in s]


def _extracts(seen):
    return [s["extract"] for s in seen if "extract" in s]


def test_registered():
    assert get_provider("webrouter") is search_webrouter


@pytest.mark.asyncio
async def test_keyless_auto_ignores_environment(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen)

    results = await search_webrouter("query", 5)

    assert _inits(seen) == [("auto", {"provider_config": None, "use_environment": False})]
    assert _searches(seen) == [
        ("query", {"max_results": 5, "timeout": webrouter_provider.DEFAULT_TIMEOUT, "data_apis": False})
    ]
    assert [r.link for r in results] == ["https://example.com/a", "https://docs.example.org/b"]
    assert results[0].title == "Result A"
    assert results[0].snippet == "snippet a"
    assert results[1].snippet is None


@pytest.mark.asyncio
async def test_router_is_reused_across_searches(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("one", 5)
    await search_webrouter("two", 5)
    await search_webrouter("three", 5, backend="keenable")

    assert _inits(seen) == [
        ("auto", {"provider_config": None, "use_environment": False}),
        ("keenable", {"provider_config": None, "use_environment": False}),
    ]
    assert len(_searches(seen)) == 3
    assert not any("aclose" in s for s in seen)


@pytest.mark.asyncio
async def test_close_webrouter_routers(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])
    await search_webrouter("query", 5)
    await search_webrouter("query", 5, backend="keenable")

    await close_webrouter_routers()

    assert sum("aclose" in s for s in seen) == 2
    assert webrouter_provider._routers == {}

    await search_webrouter("query", 5)  # a later search builds a fresh router
    assert len(_inits(seen)) == 3


@pytest.mark.asyncio
async def test_close_continues_after_error(monkeypatch):
    class Broken:
        async def aclose(self):
            raise RuntimeError("boom")

    closed = []

    class Good:
        async def aclose(self):
            closed.append(True)

    webrouter_provider._routers.update({
        ("a", None): webrouter_provider._Entry(Broken()),
        ("b", None): webrouter_provider._Entry(Good()),
    })

    await close_webrouter_routers()

    assert closed == [True]
    assert webrouter_provider._routers == {}


@pytest.mark.asyncio
async def test_backend_and_timeout(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    assert await search_webrouter("query", 5, backend=" keenable ", timeout=12) == []

    assert _inits(seen)[0] == ("keenable", {"provider_config": None, "use_environment": False})
    assert _searches(seen)[0][1]["timeout"] == 12.0


@pytest.mark.asyncio
async def test_blank_backend_is_auto(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("query", 5, backend="  ")

    assert _inits(seen)[0][0] == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0, 0.0, -5])
async def test_non_positive_timeout_is_rejected(monkeypatch, timeout):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    with pytest.raises(ValueError, match="timeout"):
        await search_webrouter("query", 5, timeout=timeout)

    assert seen == []


@pytest.mark.asyncio
async def test_api_key_goes_to_the_named_backend(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("query", 5, backend="brave", api_key=" brave-key ")

    assert _inits(seen) == [
        ("brave", {"provider_config": {"brave": {"api_key": "brave-key"}}, "use_environment": False})
    ]


@pytest.mark.asyncio
async def test_api_key_with_auto_is_rejected(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    with pytest.raises(ValueError, match="api_key"):
        await search_webrouter("query", 5, api_key="some-key")

    assert seen == []


@pytest.mark.asyncio
async def test_routers_are_kept_per_api_key(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("query", 5, backend="brave", api_key="key-1")
    await search_webrouter("query", 5, backend="brave", api_key="key-2")
    await search_webrouter("query", 5, backend="brave", api_key="key-1")

    assert len(_inits(seen)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "expected"), [(0, 1), (200, 20)])
async def test_count_is_clamped(monkeypatch, count, expected):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("query", count)

    assert _searches(seen)[0][1]["max_results"] == expected


@pytest.mark.asyncio
async def test_filter_list(monkeypatch):
    _install(monkeypatch, [])

    results = await search_webrouter("query", 5, filter_list=["example.org"])

    assert [r.link for r in results] == ["https://docs.example.org/b"]


@pytest.mark.asyncio
async def test_filter_list_fetches_max_then_trims_to_count(monkeypatch):
    seen: list = []
    many = [RouterResult(url=f"https://other{i}.com/", title=f"o{i}", description="") for i in range(10)]
    many += [RouterResult(url=f"https://www.postgresql.org/{i}", title=f"p{i}", description="") for i in range(4)]
    _install(monkeypatch, seen, results=many)

    results = await search_webrouter("query", 2, filter_list=["postgresql.org", None])

    assert _searches(seen)[0][1]["max_results"] == webrouter_provider.MAX_RESULTS
    assert [r.link for r in results] == ["https://www.postgresql.org/0", "https://www.postgresql.org/1"]


@pytest.mark.asyncio
async def test_empty_filter_list_keeps_count(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("query", 3, filter_list=[None, ""])

    assert _searches(seen)[0][1]["max_results"] == 3


@pytest.mark.asyncio
async def test_router_error_raises(monkeypatch):
    from web_router import WebRouterError

    _install(monkeypatch, [], error=WebRouterError("all backends failed"))

    with pytest.raises(WebRouterError, match="all backends failed"):
        await search_webrouter("query", 5)


@pytest.mark.asyncio
async def test_environment_keys_are_not_used(monkeypatch):
    """The real router ignores a search key that is only in the environment, before any request."""
    from web_router import ConfigurationError

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-from-environment")

    with pytest.raises(ConfigurationError, match="tavily"):
        await search_webrouter("query", 5, backend="tavily")
    await close_webrouter_routers()


@pytest.mark.asyncio
async def test_real_router_passes_api_key_to_backend():
    """The real library builds the keyed backend from provider_config, without reading the environment."""
    entry = webrouter_provider._get_entry("brave", "brave-key")
    try:
        backend = entry.router.get_provider()  # built here, no network request
        assert type(backend).__name__ == "BraveProvider"
        assert backend.api_key == "brave-key"
    finally:
        await close_webrouter_routers()


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["auto", "AUTO", " Auto ", "search:auto", "SEARCH:AUTO"])
async def test_api_key_with_any_spelling_of_auto_is_rejected(monkeypatch, backend):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    with pytest.raises(ValueError, match="api_key"):
        await search_webrouter("query", 5, backend=backend, api_key="some-key")

    assert seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["BRAVE", "search:brave"])
async def test_api_key_with_other_spellings_of_a_named_backend_is_allowed(monkeypatch, backend):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("query", 5, backend=backend, api_key="brave-key")

    assert len(_inits(seen)) == 1


@pytest.mark.asyncio
async def test_idle_router_is_retired_on_next_search(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])
    await search_webrouter("query", 5, backend="brave", api_key="old-key")
    old = webrouter_provider._routers[("brave", "old-key")]
    old.last_used -= webrouter_provider.ROUTER_IDLE_SECONDS

    await search_webrouter("query", 5, backend="brave", api_key="new-key")

    assert old.router.closed
    assert list(webrouter_provider._routers) == [("brave", "new-key")]


@pytest.mark.asyncio
async def test_recently_used_router_is_kept(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])
    await search_webrouter("query", 5)
    await search_webrouter("query", 5, backend="keenable")

    assert len(webrouter_provider._routers) == 2
    assert not any("aclose" in s for s in seen)


@pytest.mark.asyncio
async def test_idle_router_with_search_in_flight_is_kept(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])
    await search_webrouter("query", 5)
    busy = webrouter_provider._routers[("auto", None)]
    busy.last_used -= webrouter_provider.ROUTER_IDLE_SECONDS
    busy.in_flight = 1  # a search on this router has not finished yet

    await search_webrouter("query", 5, backend="keenable")

    assert not busy.router.closed
    assert ("auto", None) in webrouter_provider._routers


@pytest.mark.asyncio
async def test_failed_search_still_releases_router(monkeypatch):
    from web_router import WebRouterError

    _install(monkeypatch, [], error=WebRouterError("all backends failed"))

    with pytest.raises(WebRouterError):
        await search_webrouter("query", 5)

    assert webrouter_provider._routers[("auto", None)].in_flight == 0


# --- fetch_pages: read the top result pages -------------------------------------------------

PAGES = {"https://example.com/a": "  Full text of page A.  ", "https://docs.example.org/b": "Full text of page B."}


@pytest.mark.asyncio
async def test_pages_are_not_read_by_default(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)

    results = await search_webrouter("query", 5)

    assert _extracts(seen) == []
    assert all(r.content is None for r in results)


@pytest.mark.asyncio
async def test_fetch_pages_reads_the_top_results(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)

    results = await search_webrouter("query", 5, fetch_pages=1, timeout=12)

    [(_, urls, kwargs)] = _extracts(seen)
    assert urls == ["https://example.com/a"]
    assert kwargs["data_apis"] is False
    assert 11.0 < kwargs["timeout"] <= 12.0  # the time left after the search
    assert results[0].content == "Full text of page A."
    assert results[0].snippet == "snippet a"  # the snippet is kept
    assert results[1].content is None


@pytest.mark.asyncio
async def test_fetch_pages_larger_than_the_results(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)

    results = await search_webrouter("query", 5, fetch_pages=10)

    assert [urls for _, urls, _ in _extracts(seen)] == [["https://example.com/a"], ["https://docs.example.org/b"]]
    assert [r.content for r in results] == ["Full text of page A.", "Full text of page B."]


@pytest.mark.asyncio
async def test_page_that_cannot_be_read_keeps_its_snippet(monkeypatch):
    _install(monkeypatch, [], pages={"https://docs.example.org/b": "Full text of page B."})

    results = await search_webrouter("query", 5, fetch_pages=2)

    assert results[0].content is None
    assert results[0].snippet == "snippet a"
    assert results[1].content == "Full text of page B."


@pytest.mark.asyncio
async def test_extract_error_returns_the_search_results(monkeypatch):
    from web_router import WebRouterError

    _install(monkeypatch, [], extract_error=WebRouterError("no page came back"))

    results = await search_webrouter("query", 5, fetch_pages=2)

    assert [r.link for r in results] == ["https://example.com/a", "https://docs.example.org/b"]
    assert all(r.content is None for r in results)
    assert webrouter_provider._routers[("auto", None)].in_flight == 0


@pytest.mark.asyncio
async def test_max_page_chars_trims_page_text(monkeypatch):
    _install(monkeypatch, [], pages={"https://example.com/a": "x" * 50})

    results = await search_webrouter("query", 5, fetch_pages=1, max_page_chars=10)

    assert results[0].content == "x" * 10


@pytest.mark.asyncio
async def test_default_max_page_chars(monkeypatch):
    _install(monkeypatch, [], pages={"https://example.com/a": "x" * 10_000})

    results = await search_webrouter("query", 5, fetch_pages=1)

    assert len(results[0].content) == webrouter_provider.DEFAULT_MAX_PAGE_CHARS


@pytest.mark.asyncio
async def test_pages_are_read_keyless_even_with_an_api_key(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)

    await search_webrouter("query", 5, backend="brave", api_key="brave-key", fetch_pages=1)

    assert _inits(seen) == [
        ("brave", {"provider_config": {"brave": {"api_key": "brave-key"}}, "use_environment": False}),
        ("auto", {"provider_config": None, "use_environment": False}),
    ]
    extract_router = _extracts(seen)[0][0]
    assert extract_router is webrouter_provider._routers[("auto", None)].router


@pytest.mark.asyncio
async def test_no_results_reads_no_pages(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[], pages=PAGES)

    assert await search_webrouter("query", 5, fetch_pages=3) == []
    assert _extracts(seen) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("option", "value"), [("fetch_pages", -1), ("max_page_chars", 0), ("max_page_chars", -5)])
async def test_bad_page_options_are_rejected(monkeypatch, option, value):
    seen: list = []
    _install(monkeypatch, seen)

    with pytest.raises(ValueError, match=option):
        await search_webrouter("query", 5, **{option: value})

    assert seen == []


@pytest.mark.asyncio
async def test_page_is_kept_when_backend_reports_another_url(monkeypatch):
    """A redirect or normalization changes the reported URL; the page still belongs to the requested one."""
    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)

    async def extract(self, urls, **kwargs):
        seen.append({"extract": (self, list(urls), kwargs)})
        [url] = urls
        reported = url.replace("https://", "http://") + "/"
        return ExtractResponse(provider="jina", documents=[ExtractedDocument(url=reported, content=f"text of {url}")])

    monkeypatch.setattr("web_router.AsyncWebRouter.extract", extract)

    results = await search_webrouter("query", 5, fetch_pages=2)

    assert [r.content for r in results] == ["text of https://example.com/a", "text of https://docs.example.org/b"]


@pytest.mark.asyncio
async def test_one_failed_page_does_not_drop_the_others(monkeypatch):
    from web_router import WebRouterError

    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)

    async def extract(self, urls, **kwargs):
        seen.append({"extract": (self, list(urls), kwargs)})
        if urls == ["https://example.com/a"]:
            raise WebRouterError("blocked")
        return ExtractResponse(provider="jina", documents=[ExtractedDocument(url=urls[0], content="page b")])

    monkeypatch.setattr("web_router.AsyncWebRouter.extract", extract)

    results = await search_webrouter("query", 5, fetch_pages=2)

    assert [r.content for r in results] == [None, "page b"]
    assert results[0].snippet == "snippet a"
    assert webrouter_provider._routers[("auto", None)].in_flight == 0


@pytest.mark.asyncio
async def test_duplicate_urls_are_read_and_attached_once(monkeypatch):
    seen: list = []
    dupes = [
        RouterResult(url="https://example.com/a", title="A", description="first"),
        RouterResult(url="https://docs.example.org/b", title="B", description=""),
        RouterResult(url="https://example.com/a", title="A again", description="second"),
    ]
    _install(monkeypatch, seen, results=dupes, pages=PAGES)

    results = await search_webrouter("query", 5, fetch_pages=3)

    assert [urls for _, urls, _ in _extracts(seen)] == [["https://example.com/a"], ["https://docs.example.org/b"]]
    assert [r.content for r in results] == ["Full text of page A.", "Full text of page B.", None]


@pytest.mark.asyncio
async def test_results_past_fetch_pages_get_no_page_text(monkeypatch):
    seen: list = []
    dupes = [
        RouterResult(url="https://example.com/a", title="A", description=""),
        RouterResult(url="https://docs.example.org/b", title="B", description=""),
        RouterResult(url="https://example.com/a", title="A again", description=""),
    ]
    _install(monkeypatch, seen, results=dupes, pages=PAGES)

    results = await search_webrouter("query", 5, fetch_pages=1)

    assert [r.content for r in results] == ["Full text of page A.", None, None]


@pytest.mark.asyncio
async def test_total_page_text_is_capped(monkeypatch):
    seen: list = []
    many = [RouterResult(url=f"https://site{i}.com/", title=f"t{i}", description="") for i in range(4)]
    pages = {f"https://site{i}.com/": "x" * 30000 for i in range(4)}
    _install(monkeypatch, seen, results=many, pages=pages)

    results = await search_webrouter("query", 4, fetch_pages=4, max_page_chars=30000)

    lengths = [len(r.content or "") for r in results]
    assert sum(lengths) == webrouter_provider.MAX_TOTAL_PAGE_CHARS
    assert lengths == [30000, 10000, 0, 0]


@pytest.mark.asyncio
async def test_pages_get_only_the_time_left(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)
    clock = iter([100.0, 125.0])  # the search took 25 of the 30 seconds
    monkeypatch.setattr(webrouter_provider.time, "monotonic", lambda: next(clock, 125.0))

    await search_webrouter("query", 5, fetch_pages=1, timeout=30)

    assert _extracts(seen)[0][2]["timeout"] == 5.0


@pytest.mark.asyncio
async def test_no_time_left_skips_pages(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)
    clock = iter([100.0, 131.0])
    monkeypatch.setattr(webrouter_provider.time, "monotonic", lambda: next(clock, 131.0))

    results = await search_webrouter("query", 5, fetch_pages=1, timeout=30)

    assert _extracts(seen) == []
    assert results[0].content is None
    assert results[0].snippet == "snippet a"


@pytest.mark.asyncio
async def test_slow_page_is_cut_off_and_finished_pages_are_kept(monkeypatch):
    """The deadline holds even when an extract call ignores its own timeout."""
    import asyncio

    seen: list = []
    _install(monkeypatch, seen, pages=PAGES)

    async def extract(self, urls, **kwargs):
        seen.append({"extract": (self, list(urls), kwargs)})
        if urls == ["https://docs.example.org/b"]:
            await asyncio.sleep(30)  # stuck, e.g. waiting on a busy thread pool
        return ExtractResponse(provider="jina", documents=[ExtractedDocument(url=urls[0], content="page a")])

    monkeypatch.setattr("web_router.AsyncWebRouter.extract", extract)

    loop = asyncio.get_running_loop()
    began = loop.time()
    results = await webrouter_provider._read_pages(["https://example.com/a", "https://docs.example.org/b"], 0.2)

    assert loop.time() - began < 2
    assert results == {"https://example.com/a": "page a"}
    assert webrouter_provider._routers[("auto", None)].in_flight == 0


@pytest.mark.asyncio
async def test_page_reads_are_bounded(monkeypatch):
    import asyncio

    seen: list = []
    _install(monkeypatch, seen)
    running = 0
    peak = 0

    async def extract(self, urls, **kwargs):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return ExtractResponse(provider="jina", documents=[ExtractedDocument(url=urls[0], content="text")])

    monkeypatch.setattr("web_router.AsyncWebRouter.extract", extract)
    urls = [f"https://site{i}.com/" for i in range(20)]

    pages = await webrouter_provider._read_pages(urls, 5)

    assert peak == webrouter_provider.PAGE_READ_CONCURRENCY
    assert list(pages) == urls  # one response per URL


@pytest.mark.asyncio
async def test_queued_reads_get_only_the_time_left(monkeypatch):
    import asyncio

    seen: list = []
    _install(monkeypatch, seen)
    monkeypatch.setattr(webrouter_provider, "PAGE_READ_CONCURRENCY", 1)

    async def extract(self, urls, **kwargs):
        seen.append({"extract": (self, list(urls), kwargs)})
        await asyncio.sleep(0.05)
        return ExtractResponse(provider="jina", documents=[ExtractedDocument(url=urls[0], content="text")])

    monkeypatch.setattr("web_router.AsyncWebRouter.extract", extract)

    await webrouter_provider._read_pages(["https://a.com/", "https://b.com/"], 5)

    first, second = (kwargs["timeout"] for _, _, kwargs in _extracts(seen))
    assert second < first <= 5



@pytest.mark.asyncio
async def test_cancel_during_cleanup_still_releases_router(monkeypatch):
    """The caller cancels the search while timed-out reads are still being cleaned up."""
    import asyncio

    _install(monkeypatch, [])
    cleanup_started = asyncio.Event()

    async def extract(self, urls, **kwargs):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cleanup_started.set()
            await asyncio.Event().wait()  # slow to finish after being cancelled
        raise AssertionError("not reached")

    monkeypatch.setattr("web_router.AsyncWebRouter.extract", extract)

    search = asyncio.create_task(webrouter_provider._read_pages(["https://example.com/a"], 0.05))
    await asyncio.wait_for(cleanup_started.wait(), 2)
    search.cancel()

    with pytest.raises(asyncio.CancelledError):
        await search
    entry = webrouter_provider._routers[("auto", None)]
    assert entry.in_flight == 0
