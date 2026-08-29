from __future__ import annotations

import ipaddress
import sqlite3
from http.cookiejar import Cookie, CookieJar

import browser_cookie3
import httpx
import pytest

from deereverywhere.config import Settings
from deereverywhere.tools.fetch import (
    FetchInput,
    FetchResponse,
    URLSource,
    decode_html,
    fetch_page,
    validate_public_url,
)

PUBLIC_IPS = {ipaddress.ip_address("93.184.216.34")}


def test_decode_html_honors_gb2312_meta_charset():
    html = '<meta charset="gb2312"><title>服务器更新公告</title>'.encode("gb18030")
    assert "服务器更新公告" in decode_html(html, "utf-8")


async def public_resolver(hostname: str, port: int):
    del hostname, port
    return PUBLIC_IPS


def make_settings(**overrides) -> Settings:
    return Settings(
        deepseek_api_key="test-only-key",
        request_timeout_seconds=2,
        max_body_bytes=1024,
        _env_file=None,
        **overrides,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/page",
        "http://127.0.0.1/page",
        "http://10.0.0.1/page",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/page",
        "https://user:password@example.com/page",
    ],
)
async def test_validate_public_url_rejects_unsafe_targets(url: str) -> None:
    with pytest.raises(ValueError):
        await validate_public_url(url, resolver=public_resolver)


@pytest.mark.asyncio
async def test_validate_public_url_rejects_hostname_resolving_to_private_ip() -> None:
    async def private_resolver(hostname: str, port: int):
        del hostname, port
        return {ipaddress.ip_address("192.168.1.2")}

    with pytest.raises(ValueError):
        await validate_public_url("https://example.com/page", resolver=private_resolver)


@pytest.mark.asyncio
async def test_fetch_returns_clean_limited_html_fields() -> None:
    cookie_loader_called = False

    def cookie_loader(hostname: str) -> CookieJar:
        nonlocal cookie_loader_called
        del hostname
        cookie_loader_called = True
        return CookieJar()

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=(
                b'<html><head><title>Update</title><meta property="article:published_time" '
                b'content="2026-08-21T09:00:00+08:00"></head><body><nav>menu</nav><p>Body text</p>'
                b"<script>secret()</script></body></html>"
            ),
            request=request,
        )
    )
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        result = await fetch_page(
            FetchInput(url="https://example.com/news", url_source=URLSource.SEARCH),
            make_settings(),
            client=client,
            resolver=public_resolver,
            cookie_loader=cookie_loader,
        )

    assert result.status == "success"
    assert result.title == "Update"
    assert result.text == "Body text"
    assert result.published_at_raw == "2026-08-21T09:00:00+08:00"
    assert result.published_at_source == "open_graph:article:published_time"
    assert "<html" not in result.model_dump_json()
    assert cookie_loader_called is False


@pytest.mark.asyncio
async def test_redirect_to_metadata_ip_is_blocked_before_second_request() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        result = await fetch_page(
            FetchInput(url="https://example.com/start", url_source=URLSource.USER),
            make_settings(),
            client=client,
            resolver=public_resolver,
        )

    assert result.error is not None
    assert result.error.code == "unsafe_url"
    assert requests == ["https://example.com/start"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "error_code", "retryable"),
    [(403, "forbidden", False), (429, "rate_limited", True)],
)
async def test_http_status_has_specific_error(status_code: int, error_code: str, retryable: bool) -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            status_code, headers={"content-type": "text/html"}, text="error", request=request
        )
    )
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        result = await fetch_page(
            FetchInput(url="https://example.com/news", url_source=URLSource.SEARCH),
            make_settings(browser_cookie_enabled=False),
            client=client,
            resolver=public_resolver,
        )

    assert result.error is not None
    assert result.error.code == error_code
    assert result.error.retryable is retryable


@pytest.mark.asyncio
async def test_non_html_and_large_response_have_specific_errors() -> None:
    responses = [
        httpx.Response(200, headers={"content-type": "application/json"}, text="{}"),
        httpx.Response(200, headers={"content-type": "text/html", "content-length": "2048"}, text="large"),
    ]
    codes: list[str] = []
    for response in responses:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request, r=response: httpx.Response(
                    r.status_code, headers=r.headers, content=r.content, request=request
                )
            )
        ) as client:
            result = await fetch_page(
                FetchInput(url="https://example.com/news", url_source=URLSource.SEARCH),
                make_settings(),
                client=client,
                resolver=public_resolver,
            )
        assert result.error is not None
        codes.append(result.error.code)
    assert codes == ["non_html", "response_too_large"]


@pytest.mark.asyncio
async def test_timeout_returns_structured_error() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private detail", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await fetch_page(
            FetchInput(url="https://example.com/news", url_source=URLSource.SEARCH),
            make_settings(),
            client=client,
            resolver=public_resolver,
        )

    assert result.error is not None
    assert result.error.code == "timeout"
    assert "private detail" not in result.model_dump_json()


def cookie_jar_for(domain: str) -> CookieJar:
    jar = CookieJar()
    jar.set_cookie(
        Cookie(
            version=0,
            name="session",
            value="browser-secret-cookie",
            port=None,
            port_specified=False,
            domain=domain,
            domain_specified=True,
            domain_initial_dot=domain.startswith("."),
            path="/",
            path_specified=True,
            secure=True,
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
    )
    return jar


@pytest.mark.asyncio
async def test_cookie_is_loaded_only_after_403_and_not_returned(tmp_path, caplog) -> None:
    seen_cookie_headers: list[str | None] = []
    cookie_loads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookie_headers.append(request.headers.get("cookie"))
        status = 200 if request.headers.get("cookie") else 403
        return httpx.Response(status, headers={"content-type": "text/html"}, text="<p>Authorized</p>", request=request)

    def loader(hostname: str) -> CookieJar:
        cookie_loads.append(hostname)
        return cookie_jar_for("example.com")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        result = await fetch_page(
            FetchInput(url="https://example.com/news", url_source=URLSource.USER),
            make_settings(),
            client=client,
            resolver=public_resolver,
            cookie_loader=loader,
        )

    assert result.status == "success"
    assert result.authenticated_retry is True
    assert cookie_loads == ["example.com"]
    assert seen_cookie_headers == [None, "session=browser-secret-cookie"]
    serialized = result.model_dump_json()
    assert "browser-secret-cookie" not in serialized
    # 模拟 checkpoint/输出边界，确认可持久化结果和日志都不携带 Cookie。
    database = tmp_path / "checkpoint.sqlite3"
    with sqlite3.connect(database) as conn:
        conn.execute("CREATE TABLE result (payload TEXT)")
        conn.execute("INSERT INTO result VALUES (?)", (serialized,))
    output = tmp_path / "公告.md"
    output.write_text(serialized, encoding="utf-8")
    assert b"browser-secret-cookie" not in database.read_bytes()
    assert "browser-secret-cookie" not in output.read_text(encoding="utf-8")
    assert "browser-secret-cookie" not in caplog.text


@pytest.mark.asyncio
async def test_cookie_failure_degrades_to_public_403() -> None:
    def loader(hostname: str) -> CookieJar:
        del hostname
        raise browser_cookie3.BrowserCookieError("locked browser profile")

    transport = httpx.MockTransport(
        lambda request: httpx.Response(403, headers={"content-type": "text/html"}, text="denied", request=request)
    )
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        result = await fetch_page(
            FetchInput(url="https://example.com/news", url_source=URLSource.USER),
            make_settings(),
            client=client,
            resolver=public_resolver,
            cookie_loader=loader,
        )

    assert result.error is not None
    assert result.error.code == "forbidden"
    assert result.warnings == ["浏览器 Cookie 读取失败，已降级为公开访问；不会要求提供明文 Cookie。"]
    assert "locked browser profile" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_cookie_header_is_not_forwarded_to_redirected_domain() -> None:
    requests: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.url.host, request.headers.get("cookie")))
        if request.url.host == "example.com" and request.headers.get("cookie"):
            return httpx.Response(302, headers={"location": "https://other.example.net/page"}, request=request)
        if request.url.host == "other.example.net":
            return httpx.Response(
                200, headers={"content-type": "text/html"}, text="<p>Public redirect</p>", request=request
            )
        return httpx.Response(403, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
        result = await fetch_page(
            FetchInput(url="https://example.com/news", url_source=URLSource.USER),
            make_settings(),
            client=client,
            resolver=public_resolver,
            cookie_loader=lambda hostname: cookie_jar_for(hostname),
        )

    assert result.status == "success"
    assert requests == [
        ("example.com", None),
        ("example.com", "session=browser-secret-cookie"),
        ("other.example.net", None),
    ]
    assert "browser-secret-cookie" not in result.model_dump_json()


def test_fetch_checkpoint_payload_schema_never_contains_complete_html():
    assert "html" not in FetchResponse.model_fields
    assert "raw_html" not in FetchResponse.model_fields
