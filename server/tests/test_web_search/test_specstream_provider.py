import httpx
import pytest
from web_search.providers.specstream import DEFAULT_ENDPOINT_URL, search_specstream
from web_search.registry import get_provider

_RealAsyncClient = httpx.AsyncClient


def _install(monkeypatch, payload: dict, seen: list, status: int = 200, headers: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=payload, headers=headers)

    transport = httpx.MockTransport(handler)

    def fake_client(*args, **kwargs):
        return _RealAsyncClient(transport=transport)

    monkeypatch.setattr("web_search.providers.specstream.httpx.AsyncClient", fake_client)


PAYLOAD = {
    "data": {
        "sources": [
            {
                "url": "https://example.com/a",
                "title": "Result A",
                "snippet": "snippet a",
                "published": "2026-11-20",
                "highlights": ["ignored"],
            },
            {
                "url": "https://docs.example.org/b",
                "title": "Result B",
                "snippet": None,
                "published": None,
                "highlights": ["first part", "second part"],
            },
            {"title": "no url, dropped", "snippet": "x"},
        ],
    }
}


def test_registered():
    assert get_provider("specstream") is search_specstream


@pytest.mark.asyncio
async def test_request_shape_and_results(monkeypatch):
    seen: list[httpx.Request] = []
    _install(monkeypatch, PAYLOAD, seen)

    results = await search_specstream("secret", "query", 5)

    request = seen[0]
    assert request.method == "GET"
    assert str(request.url).startswith(DEFAULT_ENDPOINT_URL + "?")
    assert request.headers["authorization"] == "Bearer secret"
    assert dict(request.url.params) == {"q": "query", "num": "5", "speed": "fast"}
    assert [r.link for r in results] == ["https://example.com/a", "https://docs.example.org/b"]
    assert results[0].title == "Result A"
    assert results[0].snippet == "snippet a"
    assert results[1].snippet == "first part second part"


@pytest.mark.asyncio
async def test_top_level_sources_are_not_read(monkeypatch):
    # Results live under "data"; a top-level "sources" key is not the response shape.
    payload = {"sources": [{"url": "https://wrong.example.com"}], "data": {"sources": []}}
    _install(monkeypatch, payload, [])

    assert await search_specstream("secret", "query", 5) == []


@pytest.mark.asyncio
async def test_empty_data_returns_no_results(monkeypatch):
    _install(monkeypatch, {"data": {}}, [])

    assert await search_specstream("secret", "query", 5) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("count", "expected"), [(0, "1"), (200, "20")])
async def test_count_is_clamped(monkeypatch, count, expected):
    seen: list[httpx.Request] = []
    _install(monkeypatch, {"data": {"sources": []}}, seen)

    await search_specstream("secret", "query", count)

    assert seen[0].url.params["num"] == expected


@pytest.mark.asyncio
async def test_filter_list(monkeypatch):
    _install(monkeypatch, PAYLOAD, [])

    results = await search_specstream("secret", "query", 5, filter_list=["example.org"])

    assert [r.link for r in results] == ["https://docs.example.org/b"]


@pytest.mark.asyncio
async def test_endpoint_url_override(monkeypatch):
    seen: list[httpx.Request] = []
    _install(monkeypatch, {"data": {"sources": []}}, seen)

    await search_specstream("secret", "query", 5, endpoint_url="http://localhost:9000/v1/web-search")

    assert str(seen[0].url).startswith("http://localhost:9000/v1/web-search?")


@pytest.mark.asyncio
async def test_malformed_endpoint_url_raises():
    with pytest.raises(ValueError, match="specstream"):
        await search_specstream("secret", "query", 5, endpoint_url="/v1/web-search")


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", ["", "  ", None])
async def test_missing_key_raises(api_key):
    with pytest.raises(ValueError, match="SPECSTREAM_API_KEY"):
        await search_specstream(api_key, "query", 5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "message"),
    [(401, "Invalid API key"), (402, "Out of credit"), (429, "Too many requests")],
)
async def test_http_error_surfaces_message(monkeypatch, status, message):
    body = {"error": {"code": "error", "message": message, "details": {}}}
    _install(monkeypatch, body, [], status=status, headers={"Retry-After": "2"} if status == 429 else None)

    with pytest.raises(httpx.HTTPStatusError, match=f"specstream: {message} \\(HTTP {status}\\)"):
        await search_specstream("secret", "query", 5)


@pytest.mark.asyncio
async def test_http_error_without_json_body(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "web_search.providers.specstream.httpx.AsyncClient",
        lambda *a, **k: _RealAsyncClient(transport=transport),
    )

    with pytest.raises(httpx.HTTPStatusError, match="HTTP 502"):
        await search_specstream("secret", "query", 5)
