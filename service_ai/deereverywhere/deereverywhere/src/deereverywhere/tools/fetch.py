"""带 SSRF、响应大小和 Cookie 隔离保护的网页抓取工具。"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from enum import StrEnum
from http.cookiejar import CookieJar
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import browser_cookie3
import httpx
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field, HttpUrl
from selectolax.parser import HTMLParser

from deereverywhere.config import Settings, load_settings
from deereverywhere.services.source_registry import SourceCandidate, SourceRegistry
from deereverywhere.tools.extract import extract_announcement

USER_AGENT = "DeerEverywhere/0.1 (+public-announcement-fetcher)"
MAX_REDIRECTS = 5
MAX_TEXT_CHARS = 20_000
Resolver = Callable[[str, int], Awaitable[set[ipaddress.IPv4Address | ipaddress.IPv6Address]]]
CookieLoader = Callable[[str], CookieJar]


def decode_html(content: bytes, response_encoding: str | None) -> str:
    """优先服从 HTML 自声明编码，并兼容中文站常见的 GB2312/GBK。"""
    head = content[:4096]
    match = re.search(rb"charset\s*=\s*['\"]?([A-Za-z0-9._-]+)", head, re.IGNORECASE)
    declared = match.group(1).decode("ascii", errors="ignore").lower() if match else ""
    encoding = "gb18030" if declared in {"gb2312", "gbk", "gb18030"} else declared or response_encoding or "utf-8"
    try:
        return content.decode(encoding, errors="replace")
    except LookupError:
        return content.decode("utf-8", errors="replace")


class URLSource(StrEnum):
    """允许进入抓取工具的 URL 来源。"""

    USER = "user"
    SEARCH = "search"


class FetchInput(BaseModel):
    """抓取工具输入；拒绝没有来源声明的任意 URL。"""

    model_config = ConfigDict(extra="forbid")

    url: HttpUrl
    url_source: URLSource = Field(description="URL 必须来自用户输入或 web_search 结果")
    product_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="正在核验的游戏或产品名称，用于官方身份匹配与来源缓存",
    )


class FetchError(BaseModel):
    code: str
    message: str
    retryable: bool


class FetchResponse(BaseModel):
    """固定抓取结果，不返回原始完整 HTML。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success", "error"]
    requested_url: str
    final_url: str | None = None
    status_code: int | None = None
    title: str | None = None
    source_name: str | None = None
    publisher_id: str | None = None
    official_evidence: list[str] = Field(default_factory=list)
    text: str | None = None
    content_blocks: list[dict[str, str]] = Field(default_factory=list)
    image_urls: list[str] = Field(default_factory=list)
    published_at_raw: str | None = None
    published_at_source: str | None = None
    fetched_at: str
    truncated: bool = False
    authenticated_retry: bool = False
    warnings: list[str] = Field(default_factory=list)
    error: FetchError | None = None


class UnsafeURLError(ValueError):
    """URL 在发起网络请求前未通过 SSRF 校验。"""


async def resolve_public_addresses(hostname: str, port: int) -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """异步解析主机名并返回其全部地址。"""
    loop = asyncio.get_running_loop()
    records = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    return {ipaddress.ip_address(record[4][0]) for record in records}


async def validate_public_url(url: str, *, resolver: Resolver = resolve_public_addresses) -> None:
    """仅允许无凭据、解析结果全部为公网地址的 HTTP(S) URL。"""
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise UnsafeURLError("only http and https URLs are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURLError("URLs containing credentials are not allowed")
    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise UnsafeURLError("localhost is not allowed")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addresses = {ipaddress.ip_address(hostname)}
    except ValueError:
        addresses = await resolver(hostname, port)
    if not addresses or any(not address.is_global for address in addresses):
        raise UnsafeURLError("URL host must resolve only to public addresses")


def load_browser_cookies(hostname: str) -> CookieJar:
    """按目标域读取本机浏览器 Cookie，不接受明文导出文件。"""
    return browser_cookie3.load(domain_name=hostname)


def _cookie_header(cookie_jar: CookieJar, hostname: str) -> str | None:
    """执行 _cookie_header 对应的局部处理逻辑。"""
    pairs: list[str] = []
    for cookie in cookie_jar:
        domain = cookie.domain.lstrip(".").lower()
        # browser-cookie3 已按域过滤，这里再做一次域边界检查，禁止相似后缀泄露。
        if hostname == domain or hostname.endswith(f".{domain}"):
            pairs.append(f"{cookie.name}={cookie.value}")
    return "; ".join(pairs) or None


def _error_response(
    requested_url: str,
    fetched_at: str,
    code: str,
    message: str,
    *,
    retryable: bool,
    final_url: str | None = None,
    status_code: int | None = None,
    warnings: list[str] | None = None,
) -> FetchResponse:
    """执行 _error_response 对应的局部处理逻辑。"""
    return FetchResponse(
        status="error",
        requested_url=requested_url,
        final_url=final_url,
        status_code=status_code,
        fetched_at=fetched_at,
        warnings=warnings or [],
        error=FetchError(code=code, message=message, retryable=retryable),
    )


async def fetch_page(
    request: FetchInput,
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
    resolver: Resolver = resolve_public_addresses,
    cookie_loader: CookieLoader = load_browser_cookies,
    source_registry: SourceRegistry | None = None,
) -> FetchResponse:
    """安全抓取网页；公开访问失败时可对原目标域进行一次 Cookie 重试。"""
    requested_url = str(request.url)
    fetched_at = datetime.now(UTC).isoformat()
    own_client = client is None
    timeout = httpx.Timeout(
        settings.request_timeout_seconds,
        connect=min(10, settings.request_timeout_seconds),
        read=settings.request_timeout_seconds,
        write=settings.request_timeout_seconds,
        pool=min(10, settings.request_timeout_seconds),
    )
    active_client = client or httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        trust_env=False,
    )
    warnings: list[str] = []
    deadline = asyncio.get_running_loop().time() + settings.request_timeout_seconds

    def remaining_timeout() -> float:
        """执行 remaining_timeout 对应的局部处理逻辑。"""
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def normalized_identity(value: str) -> str:
        """去除标点和身份后缀，让“逆战未来”匹配“《逆战：未来》官方账号”。"""
        compact = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", value.lower())
        return compact.replace("官方账号", "").replace("官方", "")

    def identity_matches(display_name: str, *, website: bool = False) -> bool:
        """执行 identity_matches 对应的局部处理逻辑。"""
        if not request.product_name:
            return True
        product = normalized_identity(request.product_name)
        display = normalized_identity(display_name)
        if website:
            display = display.removesuffix("官方网站").removesuffix("官网").removesuffix("网站")
        # 平台账号必须主体全名一致；“王者荣耀小鞠”不能因包含产品名而冒充游戏官方。
        return bool(product and display and product == display)

    def cache_verified_source(
        *,
        platform: str,
        profile_url: str,
        publisher_id: str,
        display_name: str,
        evidence: list[str],
        official_bio: str | None = None,
    ) -> list[str]:
        """只有多项证据达到确定性阈值时，才缓存并向报告返回官方身份。"""
        if not evidence or not identity_matches(display_name, website=platform == "website"):
            return [] if request.product_name else evidence
        if not request.product_name:
            return evidence
        active_registry = source_registry or SourceRegistry(settings.sqlite_path)
        candidate = SourceCandidate(
            product_name=request.product_name,
            platform=platform,
            profile_url=profile_url,
            publisher_id=publisher_id,
            display_name=display_name,
            official_bio=official_bio or evidence[0],
            verification_type="platform_verified" if platform != "website" else "first_party_website_metadata",
            verification_description=evidence[0],
            identity_match=True,
        )
        result = active_registry.discover_and_cache([candidate])[0]
        return evidence if result.verified else []

    async def verify_bilibili_publisher(publisher_id: str | None, source_name: str) -> list[str]:
        """执行 verify_bilibili_publisher 对应的局部处理逻辑。"""
        if not publisher_id:
            return []
        try:
            await active_client.get(
                "https://www.bilibili.com",
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            )
            verify_response = await active_client.get(
                "https://api.bilibili.com/x/web-interface/search/type",
                params={"search_type": "bili_user", "keyword": source_name},
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "https://search.bilibili.com/",
                },
            )
            verify_payload = verify_response.json()
            for account in (verify_payload.get("data") or {}).get("result") or []:
                verification = account.get("official_verify") or {}
                if str(account.get("mid")) == publisher_id and int(verification.get("type", -1)) >= 0:
                    return [f"Bilibili {verification.get('desc') or '平台认证'}；UID={publisher_id}"]
        except (httpx.HTTPError, TypeError, ValueError):
            return []
        return []

    async def fetch_bilibili_space(uid: str) -> FetchResponse:
        """通过公开动态 XHR 获取空间最新一条；风控时刷新匿名 buvid 后有限重试。"""
        api_url = "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space"
        try:
            await validate_public_url(requested_url, resolver=resolver)
            await validate_public_url(api_url, resolver=resolver)
            await validate_public_url("https://www.bilibili.com", resolver=resolver)
        except UnsafeURLError as exc:
            return _error_response(requested_url, fetched_at, "unsafe_url", str(exc), retryable=False)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128 Safari/537.36",
            "Referer": f"https://space.bilibili.com/{uid}/dynamic",
            "Origin": "https://space.bilibili.com",
        }
        payload: dict[str, Any] | None = None
        # buvid 在同一会话中逐步补齐；清空 Cookie 反而会让每次请求都像新的高风险访客。
        parameter_variants = [
            {"host_mid": uid},
            {
                "host_mid": uid,
                "timezone_offset": -480,
                "platform": "web",
                "features": "itemOpusStyle",
            },
            {"host_mid": uid},
            {"host_mid": uid},
            {"host_mid": uid},
        ]
        try:
            await active_client.get("https://www.bilibili.com", headers=headers)
        except httpx.HTTPError:
            pass
        for params in parameter_variants:
            try:
                response = await active_client.get(
                    api_url,
                    params=params,
                    headers=headers,
                )
                candidate = response.json()
                if candidate.get("code") == 0 and (candidate.get("data") or {}).get("items"):
                    payload = candidate
                    break
                await active_client.get("https://www.bilibili.com", headers=headers)
            except (httpx.HTTPError, ValueError):
                continue
        if payload is None and settings.browser_cookie_enabled:
            try:
                cookie_jar = await asyncio.to_thread(cookie_loader, "bilibili.com")
                cookie_header = _cookie_header(cookie_jar, "api.bilibili.com")
                if cookie_header:
                    response = await active_client.get(
                        api_url,
                        params={"host_mid": uid, "timezone_offset": -480, "platform": "web"},
                        headers={**headers, "Cookie": cookie_header},
                    )
                    candidate = response.json()
                    if candidate.get("code") == 0 and (candidate.get("data") or {}).get("items"):
                        payload = candidate
            except (browser_cookie3.BrowserCookieError, OSError, RuntimeError, ValueError):
                warnings.append("Bilibili Cookie 读取失败，已保留匿名访问结果；不会要求提供明文 Cookie。")
        if payload is None:
            return _error_response(
                requested_url,
                fetched_at,
                "bilibili_dynamic_restricted",
                "Bilibili dynamic API is restricted; 最新性未完全核实",
                retryable=True,
                warnings=warnings,
            )
        item = payload["data"]["items"][0]
        modules = item.get("modules") or {}
        author = modules.get("module_author") or {}
        dynamic = modules.get("module_dynamic") or {}
        description = str((dynamic.get("desc") or {}).get("text") or "").strip()
        major = dynamic.get("major") or {}
        opus = major.get("opus") or {}
        archive = major.get("archive") or {}
        draw = major.get("draw") or {}
        body = str(opus.get("summary", {}).get("text") or description or archive.get("desc") or "").strip()
        first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
        source_name = str(author.get("name") or f"Bilibili UID {uid}")
        title = str(
            opus.get("title") or archive.get("title") or first_line[:80] or f"{source_name}动态（原文未提供文本标题）"
        )
        images: list[str] = []
        for picture in opus.get("pics") or []:
            url = str(picture.get("url") or "").strip()
            if url:
                images.append(url)
        for picture in draw.get("items") or []:
            url = str(picture.get("src") or picture.get("url") or "").strip()
            if url:
                images.append(url)
        archive_cover = str(archive.get("cover") or "").strip()
        if archive_cover:
            images.append(archive_cover)
        publisher_id = str(author.get("mid") or uid)
        published = datetime.fromtimestamp(int(author["pub_ts"]), tz=UTC).isoformat() if author.get("pub_ts") else None
        dynamic_id = str(item.get("id_str") or "")
        blocks = ([{"kind": "text", "value": body}] if body else []) + [
            {"kind": "image", "value": image} for image in images
        ]
        evidence = await verify_bilibili_publisher(publisher_id, source_name)
        evidence = cache_verified_source(
            platform="bilibili",
            profile_url=f"https://space.bilibili.com/{publisher_id}/dynamic",
            publisher_id=publisher_id,
            display_name=source_name,
            evidence=evidence,
        )
        return FetchResponse(
            status="success",
            requested_url=requested_url,
            final_url=f"https://www.bilibili.com/opus/{dynamic_id}" if dynamic_id else requested_url,
            status_code=200,
            title=title,
            source_name=source_name,
            publisher_id=publisher_id,
            official_evidence=evidence,
            text=body,
            content_blocks=blocks,
            image_urls=images,
            published_at_raw=published,
            published_at_source="bilibili_dynamic_api:pub_ts",
            fetched_at=fetched_at,
            warnings=warnings,
        )

    async def fetch_bilibili_video(bvid: str) -> FetchResponse:
        """静态页面受限时使用公开 JSON 接口，不启动浏览器。"""
        api_url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
        try:
            await validate_public_url(api_url, resolver=resolver)
            response = await active_client.get(
                api_url,
                headers={"Referer": f"https://www.bilibili.com/video/{bvid}"},
            )
            response.raise_for_status()
            if len(response.content) > settings.max_body_bytes:
                raise ResponseTooLargeError
            payload = response.json()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            return _error_response(
                requested_url,
                fetched_at,
                "bilibili_api_error",
                f"Bilibili public API failed ({type(exc).__name__})",
                retryable=True,
            )
        if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
            return _error_response(
                requested_url,
                fetched_at,
                "bilibili_api_error",
                "Bilibili public API returned no usable data",
                retryable=True,
            )
        data = payload["data"]
        owner = data.get("owner") or {}
        description = str(data.get("desc") or "").strip()
        title = str(data.get("title") or "").strip() or None
        published = datetime.fromtimestamp(int(data["pubdate"]), tz=UTC).isoformat() if data.get("pubdate") else None
        publisher_id = str(owner.get("mid")) if owner.get("mid") is not None else None
        source_name = str(owner.get("name") or "Bilibili")
        evidence = await verify_bilibili_publisher(publisher_id, source_name)
        if publisher_id:
            evidence = cache_verified_source(
                platform="bilibili",
                profile_url=f"https://space.bilibili.com/{publisher_id}/dynamic",
                publisher_id=publisher_id,
                display_name=source_name,
                evidence=evidence,
            )
        image = str(data.get("pic") or "").strip()
        blocks = ([{"kind": "text", "value": description}] if description else []) + (
            [{"kind": "image", "value": image}] if image else []
        )
        return FetchResponse(
            status="success",
            requested_url=requested_url,
            final_url=f"https://www.bilibili.com/video/{bvid}",
            status_code=200,
            title=title,
            source_name=source_name,
            publisher_id=publisher_id,
            official_evidence=evidence,
            text=description,
            content_blocks=blocks,
            image_urls=[image] if image else [],
            published_at_raw=published,
            published_at_source="bilibili_api:pubdate",
            fetched_at=fetched_at,
        )

    async def fetch_mihoyo_news(content_id: str) -> FetchResponse:
        """原神新闻页是空壳 SPA，使用站点自身公开内容 API 获取完整正文。"""
        api_url = "https://act-api-takumi-static.mihoyo.com/content_v2_user/app/16471662a82d418a/getContent"
        try:
            await validate_public_url(api_url, resolver=resolver)
            response = await active_client.get(
                api_url,
                params={"iAppId": 43, "iInfoId": content_id, "sLangKey": "zh-cn"},
                headers={"Referer": "https://ys.mihoyo.com/"},
            )
            response.raise_for_status()
            if len(response.content) > settings.max_body_bytes:
                raise ResponseTooLargeError
            payload = response.json()
        except ResponseTooLargeError:
            return _error_response(
                requested_url,
                fetched_at,
                "response_too_large",
                "MiHoYo content response exceeds limit",
                retryable=False,
            )
        except (httpx.HTTPError, ValueError, OSError) as exc:
            return _error_response(
                requested_url,
                fetched_at,
                "mihoyo_api_error",
                f"MiHoYo public content API failed ({type(exc).__name__})",
                retryable=True,
            )
        data = payload.get("data") if payload.get("retcode") == 0 else None
        if not isinstance(data, dict) or not data.get("sContent") or not data.get("sTitle"):
            return _error_response(
                requested_url,
                fetched_at,
                "mihoyo_api_error",
                "MiHoYo public content API returned no usable announcement",
                retryable=True,
            )
        published_text = str(data.get("dtStartTime") or "").strip()
        try:
            published = datetime.strptime(published_text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        except ValueError:
            published = None
        title = str(data["sTitle"]).strip()
        wrapped_html = (
            "<html><head><title>"
            + html.escape(title)
            + "</title></head><body><article>"
            + str(data["sContent"])
            + "</article></body></html>"
        )
        extracted = await asyncio.to_thread(
            extract_announcement,
            wrapped_html,
            base_url=requested_url,
        )
        evidence = cache_verified_source(
            platform="website",
            profile_url="https://ys.mihoyo.com/",
            publisher_id="ys.mihoyo.com",
            display_name="原神官网",
            evidence=["米哈游原神官网公开内容 API；域名=ys.mihoyo.com"],
            official_bio="《原神》官方网站",
        )
        return FetchResponse(
            status="success",
            requested_url=requested_url,
            final_url=requested_url,
            status_code=200,
            title=title,
            source_name="原神官网",
            publisher_id="ys.mihoyo.com",
            official_evidence=evidence,
            text=extracted.text[:MAX_TEXT_CHARS],
            content_blocks=[{"kind": block.kind, "value": block.value} for block in extracted.blocks],
            image_urls=list(extracted.image_urls),
            published_at_raw=published.isoformat() if published else None,
            published_at_source="mihoyo_content_api:dtStartTime",
            fetched_at=fetched_at,
            truncated=len(extracted.text) > MAX_TEXT_CHARS,
        )

    async def request_chain(start_url: str, cookie_header: str | None = None) -> tuple[httpx.Response, bytes, str]:
        """执行 request_chain 对应的局部处理逻辑。"""
        current_url = start_url
        original_host = (urlsplit(start_url).hostname or "").lower()
        for redirect_count in range(MAX_REDIRECTS + 1):
            await validate_public_url(current_url, resolver=resolver)
            current_host = (urlsplit(current_url).hostname or "").lower()
            headers = {"Cookie": cookie_header} if cookie_header and current_host == original_host else None
            async with active_client.stream("GET", current_url, headers=headers) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location or redirect_count == MAX_REDIRECTS:
                        raise httpx.TooManyRedirects("redirect limit exceeded", request=response.request)
                    current_url = urljoin(str(response.url), location)
                    continue
                # 先把 HTTP 错误交给上层分类；错误页没有 Content-Type 时也应保留真实状态码。
                if response.status_code >= 400:
                    return response, b"", current_url
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type not in {"text/html", "application/xhtml+xml"}:
                    raise UnsupportedMediaTypeError(content_type or "missing")
                length_header = response.headers.get("content-length")
                if length_header and length_header.isdigit() and int(length_header) > settings.max_body_bytes:
                    raise ResponseTooLargeError
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > settings.max_body_bytes:
                        raise ResponseTooLargeError
                    chunks.append(chunk)
                return response, b"".join(chunks), current_url
        raise AssertionError("redirect loop must return or raise")

    try:
        bvid_match = re.search(r"/video/(BV[0-9A-Za-z]+)", requested_url)
        if bvid_match:
            return await fetch_bilibili_video(bvid_match.group(1))
        parsed_requested = urlsplit(requested_url)
        space_match = re.fullmatch(r"/(\d+)(?:/dynamic)?/?", parsed_requested.path)
        if parsed_requested.hostname == "space.bilibili.com" and space_match:
            return await fetch_bilibili_space(space_match.group(1))
        mihoyo_match = re.fullmatch(r"/main/(?:m/)?news/detail/(\d+)/?", parsed_requested.path)
        if parsed_requested.hostname == "ys.mihoyo.com" and mihoyo_match:
            return await fetch_mihoyo_news(mihoyo_match.group(1))
        try:
            response, content, final_url = await asyncio.wait_for(
                request_chain(requested_url),
                timeout=remaining_timeout(),
            )
        except UnsafeURLError as exc:
            return _error_response(requested_url, fetched_at, "unsafe_url", str(exc), retryable=False)
        except UnsupportedMediaTypeError as exc:
            return _error_response(
                requested_url, fetched_at, "non_html", f"unsupported content type: {exc}", retryable=False
            )
        except ResponseTooLargeError:
            return _error_response(
                requested_url, fetched_at, "response_too_large", "HTML response exceeds limit", retryable=False
            )
        except (TimeoutError, httpx.TimeoutException):
            return _error_response(requested_url, fetched_at, "timeout", "request timed out", retryable=True)
        except httpx.TooManyRedirects:
            return _error_response(
                requested_url, fetched_at, "too_many_redirects", "redirect limit exceeded", retryable=False
            )
        except httpx.RequestError as exc:
            return _error_response(
                requested_url, fetched_at, "network_error", f"request failed ({type(exc).__name__})", retryable=True
            )
        except OSError as exc:
            return _error_response(
                requested_url, fetched_at, "dns_error", f"host resolution failed ({type(exc).__name__})", retryable=True
            )

        authenticated_retry = False
        if response.status_code in {401, 403} and settings.browser_cookie_enabled:
            original_host = (urlsplit(requested_url).hostname or "").lower()
            if (urlsplit(final_url).hostname or "").lower() == original_host:
                try:
                    cookie_jar = await asyncio.wait_for(
                        asyncio.to_thread(cookie_loader, original_host),
                        timeout=remaining_timeout(),
                    )
                    cookie_header = _cookie_header(cookie_jar, original_host)
                    if cookie_header:
                        response, content, final_url = await asyncio.wait_for(
                            request_chain(requested_url, cookie_header),
                            timeout=remaining_timeout(),
                        )
                        authenticated_retry = True
                except (browser_cookie3.BrowserCookieError, OSError, RuntimeError):
                    warnings.append("浏览器 Cookie 读取失败，已降级为公开访问；不会要求提供明文 Cookie。")
                except UnsafeURLError as exc:
                    return _error_response(requested_url, fetched_at, "unsafe_url", str(exc), retryable=False)
                except UnsupportedMediaTypeError as exc:
                    warnings.append(f"Cookie 重试收到非 HTML 响应：{exc}。")
                except ResponseTooLargeError:
                    warnings.append("Cookie 重试响应超过大小限制。")
                except (TimeoutError, httpx.TimeoutException):
                    return _error_response(requested_url, fetched_at, "timeout", "request timed out", retryable=True)
                except (httpx.RequestError, httpx.TooManyRedirects) as exc:
                    warnings.append(f"Cookie 重试失败（{type(exc).__name__}），已保留公开访问结果。")

        if response.status_code == 403:
            return _error_response(
                requested_url,
                fetched_at,
                "forbidden",
                "target returned HTTP 403",
                retryable=False,
                final_url=final_url,
                status_code=403,
                warnings=warnings,
            )
        if response.status_code == 429:
            return _error_response(
                requested_url,
                fetched_at,
                "rate_limited",
                "target returned HTTP 429",
                retryable=True,
                final_url=final_url,
                status_code=429,
                warnings=warnings,
            )
        if response.status_code >= 400:
            return _error_response(
                requested_url,
                fetched_at,
                "http_error",
                f"target returned HTTP {response.status_code}",
                retryable=response.status_code >= 500,
                final_url=final_url,
                status_code=response.status_code,
                warnings=warnings,
            )

        decoded_html = decode_html(content, response.encoding)
        try:
            extracted = await asyncio.wait_for(
                asyncio.to_thread(
                    extract_announcement,
                    decoded_html,
                    base_url=final_url,
                ),
                timeout=remaining_timeout(),
            )
        except TimeoutError:
            return _error_response(requested_url, fetched_at, "timeout", "request timed out", retryable=True)
        tree = HTMLParser(decoded_html)
        site_name_node = tree.css_first('meta[property="og:site_name"]')
        site_name = (site_name_node.attributes.get("content") or "").strip() if site_name_node else ""
        final_host = (urlsplit(final_url).hostname or "").lower()
        website_evidence: list[str] = []
        publisher_id: str | None = None
        source_name: str | None = None
        # 官网身份至少要求稳定域名、产品名称一致和页面声明的站点元数据三项同时成立。
        if request.product_name and site_name and identity_matches(site_name, website=True) and final_host:
            publisher_id = final_host
            source_name = site_name
            website_evidence = cache_verified_source(
                platform="website",
                profile_url=f"{urlsplit(final_url).scheme}://{final_host}/",
                publisher_id=final_host,
                display_name=site_name,
                evidence=[f"官网元数据“{site_name}”与产品名称一致；域名={final_host}"],
                official_bio=site_name,
            )
        return FetchResponse(
            status="success",
            requested_url=requested_url,
            final_url=final_url,
            status_code=response.status_code,
            title=extracted.title,
            source_name=source_name,
            publisher_id=publisher_id,
            official_evidence=website_evidence,
            text=extracted.text[:MAX_TEXT_CHARS],
            content_blocks=[{"kind": block.kind, "value": block.value} for block in extracted.blocks],
            image_urls=list(extracted.image_urls),
            published_at_raw=extracted.published_at_raw,
            published_at_source=extracted.published_at_source,
            fetched_at=fetched_at,
            truncated=len(extracted.text) > MAX_TEXT_CHARS,
            authenticated_retry=authenticated_retry,
            warnings=warnings,
        )
    finally:
        if own_client:
            await active_client.aclose()


class UnsupportedMediaTypeError(ValueError):
    """响应不是 HTML。"""


class ResponseTooLargeError(ValueError):
    """响应超过配置的字节上限。"""


@tool(args_schema=FetchInput)
async def web_fetch(url: str, url_source: URLSource, product_name: str | None = None) -> str:
    """抓取用户提供或 web_search 返回的公开网页 URL，并返回受限文本。"""
    settings = load_settings()
    response = await fetch_page(FetchInput(url=url, url_source=url_source, product_name=product_name), settings)
    return response.model_dump_json()
