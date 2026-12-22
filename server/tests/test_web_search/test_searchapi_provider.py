import httpx
import pytest
from web_search.providers.searchapi import DEFAULT_ENDPOINT_URL, NO_RESULTS_ERROR, search_searchapi
from web_search.registry import get_provider

_RealAsyncClient = httpx.AsyncClient


def _install(monkeypatch, respond, seen: list | None = None):
    """Route the provider's requests to ``respond``: a payload dict or a Response."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return respond if isinstance(respond, httpx.Response) else httpx.Response(200, json=respond)

    transport = httpx.MockTransport(handler)

    def fake_client(*args, **kwargs):
        return _RealAsyncClient(*args, transport=transport, **kwargs)

    monkeypatch.setattr("web_search.providers.searchapi.httpx.AsyncClient", fake_client)


REDIRECT = "https://www.google.com/goto?url=opaque"

PAYLOAD = {
    "organic_results": [
        {
            "position": 1,
            "title": "Result A",
            "link": "https://example.com/a",
            "domain": "example.com",
            "snippet": "snippet a",
        },
        {
            "position": 2,
            "title": "Result B",
            "link": REDIRECT,
            "link_token": "token-b",
            "domain": "docs.example.org",
            "snippet": "snippet b",
        },
        {"position": 3, "title": "Result C", "link": REDIRECT, "link_token": "token-c"},
        {"position": 4, "title": "no link, dropped", "snippet": "x"},
    ]
}


def test_registered():
    assert get_provider("searchapi") is search_searchapi


@pytest.mark.asyncio
async def test_request_shape_and_results(monkeypatch):
    seen: list[httpx.Request] = []
    _install(monkeypatch, PAYLOAD, seen)

    results = await search_searchapi(" secret\n", "query", 5)

    assert len(seen) == 1
    request = seen[0]
    assert request.method == "GET"
    assert str(request.url).startswith(DEFAULT_ENDPOINT_URL + "?")
    assert request.headers["authorization"] == "Bearer secret"
    assert dict(request.url.params) == {"engine": "google", "q": "query"}
    assert [r.link for r in results] == ["https://example.com/a", REDIRECT, REDIRECT]
    assert results[0].title == "Result A"
    assert results[0].snippet == "snippet a"


@pytest.mark.asyncio
async def test_redirect_titles_name_the_site_when_it_is_known(monkeypatch):
    _install(monkeypatch, PAYLOAD)

    results = await search_searchapi("secret", "query", 5)

    assert [r.title for r in results] == ["Result A", "Result B (docs.example.org)", "Result C"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "expected"), [(0, 1), (2, 2), (50, 3)])
async def test_count_limits_results(monkeypatch, count, expected):
    _install(monkeypatch, PAYLOAD)

    assert len(await search_searchapi("secret", "query", count)) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filter_list", "titles"),
    [
        (["example.com"], ["Result A"]),
        # A redirect is matched on its destination site...
        (["example.org"], ["Result B (docs.example.org)"]),
        # ...and never on google.com, with or without a reported site.
        (["google.com"], []),
    ],
)
async def test_filter_list(monkeypatch, filter_list, titles):
    _install(monkeypatch, PAYLOAD)

    results = await search_searchapi("secret", "query", 5, filter_list=filter_list)

    assert [r.title for r in results] == titles


@pytest.mark.asyncio
async def test_filter_runs_before_count(monkeypatch):
    _install(monkeypatch, PAYLOAD)

    results = await search_searchapi("secret", "query", 1, filter_list=["example.org"])

    assert [r.link for r in results] == [REDIRECT]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"error": NO_RESULTS_ERROR},
        {"organic_results": []},
        # A page can hold other blocks, such as an AI overview, and no organic results.
        {"search_metadata": {"status": "Success"}, "ai_overview": {}},
    ],
)
async def test_no_results_is_not_an_error(monkeypatch, payload):
    _install(monkeypatch, payload)

    assert await search_searchapi("secret", "query", 5) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"error": "Something else went wrong."}, "Something else went wrong"),
        ({}, "organic_results"),
        (["not an object"], "organic_results"),
        ({"organic_results": [{"title": "no link"}]}, "has a link"),
    ],
)
async def test_failures_with_http_200_raise(monkeypatch, payload, message):
    _install(monkeypatch, httpx.Response(200, json=payload))

    with pytest.raises(ValueError, match=f"searchapi: .*{message}"):
        await search_searchapi("secret", "query", 5)


@pytest.mark.asyncio
async def test_endpoint_url_override(monkeypatch):
    seen: list[httpx.Request] = []
    _install(monkeypatch, PAYLOAD, seen)

    await search_searchapi("secret", "query", 5, endpoint_url="http://localhost:9000/search")

    assert str(seen[0].url).startswith("http://localhost:9000/search?")


@pytest.mark.asyncio
async def test_malformed_endpoint_url_raises():
    with pytest.raises(ValueError, match="searchapi"):
        await search_searchapi("secret", "query", 5, endpoint_url="/api/v1/search")


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", ["", "  ", None])
async def test_missing_key_raises(api_key):
    with pytest.raises(ValueError, match="SEARCHAPI_API_KEY"):
        await search_searchapi(api_key, "query", 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", ["sec\nret", "s\u00e9cret"])
async def test_key_invalid_in_a_header_is_not_echoed(api_key):
    with pytest.raises(ValueError, match="not valid in an HTTP header") as excinfo:
        await search_searchapi(api_key, "query", 5)

    assert api_key not in str(excinfo.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(401, json={"error": "Invalid API key."}), r"Invalid API key\. \(HTTP 401\)"),
        (httpx.Response(429, json={"error": "Too many requests"}), r"Too many requests \(HTTP 429\)"),
        (httpx.Response(502, text="bad gateway"), r"Bad Gateway \(HTTP 502\)"),
        (httpx.Response(302, headers={"Location": "https://elsewhere.example"}), r"Found \(HTTP 302\)"),
    ],
)
async def test_http_errors(monkeypatch, response, message):
    seen: list[httpx.Request] = []
    _install(monkeypatch, response, seen)

    with pytest.raises(httpx.HTTPStatusError, match=f"searchapi: {message}"):
        await search_searchapi("secret", "query", 5)

    assert len(seen) == 1
