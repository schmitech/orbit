import pytest
from web_router import SearchResponse
from web_router import SearchResult as RouterResult
from web_search.providers import webrouter as webrouter_provider
from web_search.providers.webrouter import search_webrouter
from web_search.registry import get_provider

RESULTS = [
    RouterResult(url="https://example.com/a", title="Result A", description="snippet a"),
    RouterResult(url="https://docs.example.org/b", title="Result B", description=""),
    RouterResult(url="", title="no url, dropped", description="x"),
]


def _install(monkeypatch, seen: list, results=RESULTS, error: Exception | None = None):
    class FakeRouter:
        def __init__(self, provider="auto", **kwargs):
            seen.append({"init": (provider, kwargs)})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def search(self, query, **kwargs):
            seen.append({"search": (query, kwargs)})
            if error is not None:
                raise error
            return SearchResponse(query=query, provider="nimble", results=list(results))

    monkeypatch.setattr("web_router.AsyncWebRouter", FakeRouter)


def test_registered():
    assert get_provider("webrouter") is search_webrouter


@pytest.mark.asyncio
async def test_keyless_auto_ignores_environment(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen)

    results = await search_webrouter("query", 5)

    assert seen[0]["init"] == ("auto", {"use_environment": False})
    assert seen[1]["search"] == ("query", {"max_results": 5, "timeout": webrouter_provider.DEFAULT_TIMEOUT})
    assert [r.link for r in results] == ["https://example.com/a", "https://docs.example.org/b"]
    assert results[0].title == "Result A"
    assert results[0].snippet == "snippet a"
    assert results[1].snippet is None


@pytest.mark.asyncio
async def test_backend_and_timeout(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    assert await search_webrouter("query", 5, backend=" keenable ", timeout=12) == []

    assert seen[0]["init"] == ("keenable", {"use_environment": False})
    assert seen[1]["search"][1]["timeout"] == 12.0


@pytest.mark.asyncio
async def test_blank_backend_is_auto(monkeypatch):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("query", 5, backend="  ")

    assert seen[0]["init"][0] == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "expected"), [(0, 1), (200, 20)])
async def test_count_is_clamped(monkeypatch, count, expected):
    seen: list = []
    _install(monkeypatch, seen, results=[])

    await search_webrouter("query", count)

    assert seen[1]["search"][1]["max_results"] == expected


@pytest.mark.asyncio
async def test_filter_list(monkeypatch):
    _install(monkeypatch, [])

    results = await search_webrouter("query", 5, filter_list=["example.org"])

    assert [r.link for r in results] == ["https://docs.example.org/b"]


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
