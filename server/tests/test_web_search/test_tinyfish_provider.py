import httpx
import pytest
from web_search.providers.tinyfish import DEFAULT_ENDPOINT_URL, search_tinyfish
from web_search.registry import get_provider

_RealAsyncClient = httpx.AsyncClient


def _install(monkeypatch, seen: list, status: int = 200, json=None, text: str | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if text is not None:
            return httpx.Response(status, text=text)
        return httpx.Response(status, json=json)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "web_search.providers.tinyfish.httpx.AsyncClient",
        lambda *a, **k: _RealAsyncClient(transport=transport, **k),
    )


PAYLOAD = {
    "query": "query",
    "results": [
        {"position": 1, "site_name": "example.com", "title": "Result A", "snippet": "snippet a", "url": "https://example.com/a"},
        {"position": 2, "site_name": "example.org", "title": "Result B", "snippet": "", "url": "https://docs.example.org/b"},
        {"position": 3, "title": "no url, dropped", "snippet": "x"},
        "not-an-object",
        {"position": 4, "title": "Result C", "snippet": "c", "url": "https://c.example.net/c"},
    ],
    "total_results": 5,
    "page": 0,
}


def test_registered():
    assert get_provider("tinyfish") is search_tinyfish


@pytest.mark.asyncio
async def test_request_shape_and_results(monkeypatch):
    seen: list[httpx.Request] = []
    _install(monkeypatch, seen, json=PAYLOAD)

    results = await search_tinyfish("secret", "query & more", 5)

    request = seen[0]
    assert request.method == "GET"
    assert str(request.url).startswith(DEFAULT_ENDPOINT_URL + "?")
    assert request.headers["x-api-key"] == "secret"
    assert request.headers["x-tf-client-name"] == "orbit"
    assert "authorization" not in request.headers
    assert dict(request.url.params) == {"query": "query & more"}
    assert [r.link for r in results] == ["https://example.com/a", "https://docs.example.org/b", "https://c.example.net/c"]
    assert results[0].title == "Result A"
    assert results[0].snippet == "snippet a"
    assert results[1].snippet is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "expected"), [(-3, 1), (0, 1), (2, 2), (200, 3)])
async def test_count_is_clamped_after_the_response(monkeypatch, count, expected):
    seen: list[httpx.Request] = []
    _install(monkeypatch, seen, json=PAYLOAD)

    results = await search_tinyfish("secret", "query", count)

    assert len(results) == expected
    assert "num" not in seen[0].url.params


@pytest.mark.asyncio
async def test_long_query_is_cut_to_the_api_limit(monkeypatch):
    seen: list[httpx.Request] = []
    _install(monkeypatch, seen, json={"results": []})

    await search_tinyfish("secret", "검" * 2005, 5)

    assert len(seen[0].url.params["query"]) == 2000


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"results": []}, {"results": None}, {}, []])
async def test_empty_or_missing_results(monkeypatch, payload):
    _install(monkeypatch, [], json=payload)

    assert await search_tinyfish("secret", "query", 5) == []


@pytest.mark.asyncio
async def test_filter_list(monkeypatch):
    _install(monkeypatch, [], json=PAYLOAD)

    results = await search_tinyfish("secret", "query", 5, filter_list=["example.org"])

    assert [r.link for r in results] == ["https://docs.example.org/b"]


@pytest.mark.asyncio
async def test_endpoint_url_override(monkeypatch):
    seen: list[httpx.Request] = []
    _install(monkeypatch, seen, json={"results": []})

    await search_tinyfish("secret", "query", 5, endpoint_url="http://localhost:9000/search")

    assert str(seen[0].url).startswith("http://localhost:9000/search?")


@pytest.mark.asyncio
async def test_malformed_endpoint_url_raises():
    with pytest.raises(ValueError, match="tinyfish"):
        await search_tinyfish("secret", "query", 5, endpoint_url="/search")


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", ["", "  ", None])
async def test_missing_key_raises(api_key):
    with pytest.raises(ValueError, match="TINYFISH_API_KEY"):
        await search_tinyfish(api_key, "query", 5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (401, {"error": "Invalid API key"}, "Invalid API key"),
        (429, {"message": "Too many requests"}, "Too many requests"),
        (400, {"error": {"message": "query too long"}}, "query too long"),
    ],
)
async def test_http_error_surfaces_message(monkeypatch, status, body, message):
    _install(monkeypatch, [], status=status, json=body)

    with pytest.raises(httpx.HTTPStatusError, match=f"tinyfish: {message} \\(HTTP {status}\\)"):
        await search_tinyfish("secret", "query", 5)


@pytest.mark.asyncio
async def test_http_error_without_json_body(monkeypatch):
    _install(monkeypatch, [], status=502, text="bad gateway")

    with pytest.raises(httpx.HTTPStatusError, match="HTTP 502"):
        await search_tinyfish("secret", "query", 5)


@pytest.mark.asyncio
async def test_key_echoed_in_error_body_is_redacted(monkeypatch):
    _install(monkeypatch, [], status=401, json={"error": "Invalid API key: secret\nFAKE LOG LINE"})

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        await search_tinyfish("secret", "query", 5)

    assert "secret" not in str(excinfo.value)
    assert "\n" not in str(excinfo.value)
    assert "Invalid API key: *** FAKE LOG LINE" in str(excinfo.value)


@pytest.mark.asyncio
async def test_redirect_is_an_error_and_not_followed(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://elsewhere.example/"}, json={"results": []})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "web_search.providers.tinyfish.httpx.AsyncClient",
        lambda *a, **k: _RealAsyncClient(transport=transport, **k),
    )

    with pytest.raises(httpx.HTTPStatusError, match="HTTP 302"):
        await search_tinyfish("secret", "query", 5)
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_non_json_success_raises(monkeypatch):
    _install(monkeypatch, [], text="<html>captive portal</html>")

    with pytest.raises(ValueError, match="tinyfish: non-JSON response"):
        await search_tinyfish("secret", "query", 5)


@pytest.mark.asyncio
async def test_bad_field_types_drop_rows_instead_of_failing(monkeypatch):
    payload = {
        "results": [
            {"url": 123, "title": "numeric url"},
            {"url": "  ", "title": "blank url"},
            {"url": "https://ok.example.com/", "title": 5, "snippet": ["a"]},
        ]
    }
    _install(monkeypatch, [], json=payload)

    results = await search_tinyfish("secret", "query", 5, filter_list=["example.com"])

    assert [(r.link, r.title, r.snippet) for r in results] == [("https://ok.example.com/", "", None)]


@pytest.mark.asyncio
async def test_results_not_a_list(monkeypatch):
    _install(monkeypatch, [], json={"results": 5})

    assert await search_tinyfish("secret", "query", 5) == []
