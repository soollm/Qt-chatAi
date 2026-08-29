"""仅发现候选 URL 的 DDGS 搜索工具。"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from enum import StrEnum
from typing import Any, Literal
from urllib.parse import quote, urljoin, urlsplit

import httpx
from ddgs import DDGS
from ddgs.exceptions import DDGSException
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator
from selectolax.parser import HTMLParser

from deereverywhere.config import load_settings
from deereverywhere.services.source_registry import SourceRegistry


class SearchScope(StrEnum):
    """查询计划的用途，不代表搜索结果已经通过官方核验。"""

    SITE = "site"
    OFFICIAL_WEBSITE_DISCOVERY = "official_website_discovery"
    OFFICIAL_SOCIAL_DISCOVERY = "official_social_discovery"


class SearchInput(BaseModel):
    """搜索工具的受限输入。"""

    query: str = Field(min_length=1, max_length=200, description="游戏或产品名称及搜索意图")
    max_results: int = Field(default=10, ge=1, le=30)
    site: str | None = Field(default=None, description="可选站点域名，例如 bilibili.com")
    time_range: Literal["d", "w", "m", "y"] | None = Field(
        default=None,
        description="可选时间范围：天、周、月或年",
    )

    @field_validator("site")
    @classmethod
    def normalize_site(cls, value: str | None) -> str | None:
        """校验并规范化输入参数。"""
        if value is None:
            return None
        candidate = value.strip().lower()
        candidate = candidate.removeprefix("site:")
        parsed = urlsplit(candidate if "://" in candidate else f"//{candidate}")
        hostname = parsed.hostname
        # site 只接受纯域名，避免把额外搜索语法注入查询字符串。
        if not hostname or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("site must be a domain name")
        try:
            normalized_hostname = hostname.encode("idna").decode("ascii").removeprefix("www.")
        except UnicodeError as exc:
            raise ValueError("site must be a domain name") from exc
        if DOMAIN_PATTERN.fullmatch(normalized_hostname) is None:
            raise ValueError("site must be a domain name")
        return normalized_hostname


class SearchSource(BaseModel):
    """候选 URL 的来源信息。"""

    name: str
    domain: str
    scope: SearchScope
    is_official_verified: bool = False
    usage: Literal["discovery_only"] = "discovery_only"


class SearchCandidate(BaseModel):
    """搜索引擎返回的候选，不包含网页正文。"""

    title: str
    url: HttpUrl
    snippet: str
    source: SearchSource


class SearchError(BaseModel):
    """可供 Agent 决定是否重试的结构化错误。"""

    code: str
    message: str
    retryable: bool
    search_query: str | None = None


class SearchResponse(BaseModel):
    """搜索工具固定 JSON 响应。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal["success", "partial", "error"]
    query: str
    executed_queries: list[str]
    results: list[SearchCandidate]
    errors: list[SearchError]


class SearchPlan(BaseModel):
    """一次 DDGS 查询及其来源发现用途。"""

    query: str
    scope: SearchScope


SearchRunner = Callable[[str, int, str | None], list[dict[str, Any]]]
DOMAIN_PATTERN = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def build_search_plans(query: str, site: str | None = None) -> list[SearchPlan]:
    """根据产品和站点动态生成查询，不绑定具体游戏名称。"""
    normalized_query = " ".join(query.split())
    if site:
        # Bilibili 的官方内容常使用“动态”；其他站点使用更通用的“公告”。
        content_term = "动态" if site == "bilibili.com" or site.endswith(".bilibili.com") else "公告"
        return [SearchPlan(query=f"site:{site} {normalized_query} 官方 {content_term}", scope=SearchScope.SITE)]

    # 未指定站点时同时发现官网与官方社交入口；真正的账号核验由 source_registry 完成。
    return [
        SearchPlan(query=f"{normalized_query} 官方网站 最新公告", scope=SearchScope.OFFICIAL_WEBSITE_DISCOVERY),
        SearchPlan(query=f"{normalized_query} 官方 社交账号 最新动态", scope=SearchScope.OFFICIAL_SOCIAL_DISCOVERY),
    ]


def _run_ddgs(query: str, max_results: int, time_range: str | None) -> list[dict[str, Any]]:
    """执行 DDGS；全部公开后端失败时降级到无密钥的搜狗 HTML 发现页。"""
    if query.startswith("site:ys.mihoyo.com "):
        try:
            return _run_mihoyo_news(max_results)
        except httpx.HTTPError:
            pass
    try:
        return DDGS(timeout=8).text(query, max_results=max_results, timelimit=time_range)
    except DDGSException:
        return _run_sogou(query, max_results, time_range)


def _run_mihoyo_news(max_results: int) -> list[dict[str, Any]]:
    """复刻原神官网公开内容列表 XHR；只返回候选元数据，不把 API 正文当 snippet。"""
    endpoint = "https://act-api-takumi-static.mihoyo.com/content_v2_user/app/16471662a82d418a/getContentList"
    params = {
        "iAppId": 43,
        "iChanId": 719,
        "iPageSize": min(max_results, 30),
        "iPage": 1,
        "sLangKey": "zh-cn",
    }
    headers = {"User-Agent": "Mozilla/5.0 (compatible; DeerEverywhere/0.1)", "Referer": "https://ys.mihoyo.com/"}
    with httpx.Client(timeout=10, trust_env=False, headers=headers) as client:
        response = client.get(endpoint, params=params)
        response.raise_for_status()
        payload = response.json()
    if payload.get("retcode") != 0:
        raise httpx.HTTPError("MiHoYo public content API returned an error")
    rows: list[tuple[str, dict[str, str]]] = []
    for item in (payload.get("data") or {}).get("list") or []:
        content_id = item.get("iInfoId")
        title = str(item.get("sTitle") or "").strip()
        if not content_id or not title:
            continue
        published = str(item.get("dtStartTime") or "").strip()
        intro = str(item.get("sIntro") or "").strip()
        rows.append(
            (
                published,
                {
                    "title": title,
                    "href": f"https://ys.mihoyo.com/main/news/detail/{content_id}",
                    "body": f"发布时间：{published}；{intro}".strip("；"),
                },
            )
        )
    # 官网频道含置顶项，不能假设接口原顺序就是发布时间顺序。
    rows.sort(key=lambda row: (row[0], row[1]["href"]), reverse=True)
    return [row for _published, row in rows[:max_results]]


def _run_sogou(query: str, max_results: int, time_range: str | None) -> list[dict[str, Any]]:
    """仅作候选 URL 发现；摘要仍会在输出中明确标记为 snippet。"""
    del time_range  # 搜狗公开 HTML 没有稳定、可验证的时间范围参数。
    url = f"https://www.sogou.com/web?query={quote(query)}"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; DeerEverywhere/0.1)"}
    with httpx.Client(timeout=10, follow_redirects=True, trust_env=False, headers=headers) as client:
        response = client.get(url)
        response.raise_for_status()
        tree = HTMLParser(response.text)
        rows: list[dict[str, Any]] = []
        for node in tree.css(".vrwrap"):
            link = node.css_first("h3 a")
            if link is None or not link.attributes.get("href"):
                continue
            target = urljoin("https://www.sogou.com", link.attributes["href"])
            if urlsplit(target).hostname == "www.sogou.com" and urlsplit(target).path == "/link":
                try:
                    redirect_page = client.get(target)
                    match = re.search(r'window\.location\.replace\(["\'](https?://[^"\']+)', redirect_page.text)
                    if match:
                        target = match.group(1)
                except httpx.HTTPError:
                    continue
            summary = node.css_first(".fz-mid")
            rows.append(
                {
                    "title": link.text(strip=True),
                    "href": target,
                    "body": summary.text(separator=" ", strip=True) if summary is not None else "",
                }
            )
            if len(rows) >= max_results:
                break
    return rows


def _candidate_from_raw(raw: dict[str, Any], scope: SearchScope) -> SearchCandidate | None:
    """执行 _candidate_from_raw 对应的局部处理逻辑。"""
    raw_url = str(raw.get("href") or raw.get("url") or "").strip()
    title = str(raw.get("title") or "").strip()
    if not raw_url or not title:
        return None
    hostname = (urlsplit(raw_url).hostname or "").lower().removeprefix("www.")
    if not hostname:
        return None
    # DDGS 的 body 字段只是搜索摘要，统一映射为 snippet，禁止命名成正文。
    snippet = str(raw.get("body") or raw.get("snippet") or "").strip()
    return SearchCandidate(
        title=title,
        url=raw_url,
        snippet=snippet,
        source=SearchSource(name=hostname, domain=hostname, scope=scope),
    )


async def search_candidates(
    request: SearchInput,
    *,
    runner: SearchRunner = _run_ddgs,
    source_registry: SourceRegistry | None = None,
) -> SearchResponse:
    """并发执行查询计划并返回结构化候选或结构化错误。"""
    plans = build_search_plans(request.query, request.site)

    async def execute(plan: SearchPlan) -> tuple[SearchPlan, list[dict[str, Any]] | None, SearchError | None]:
        """执行单个受限任务并返回结构化结果。"""
        try:
            rows = await asyncio.to_thread(runner, plan.query, request.max_results, request.time_range)
            return plan, rows, None
        except (DDGSException, httpx.HTTPError, TimeoutError) as exc:
            return (
                plan,
                None,
                SearchError(
                    code="search_provider_error",
                    message=f"DDGS search failed ({type(exc).__name__})",
                    retryable=True,
                    search_query=plan.query,
                ),
            )

    executions = await asyncio.gather(*(execute(plan) for plan in plans))
    results: list[SearchCandidate] = []
    errors: list[SearchError] = []
    seen_urls: set[str] = set()
    if source_registry is not None:
        platform = "bilibili" if request.site and request.site.endswith("bilibili.com") else "website"
        cached = source_registry.find(request.query, platform)
        if cached is not None and cached.verified:
            cached_url = cached.profile_url
            if platform == "bilibili" and cached.publisher_id:
                cached_url = f"https://space.bilibili.com/{cached.publisher_id}/dynamic"
            candidate = SearchCandidate(
                title=f"{request.query} 已核验官方来源",
                url=cached_url,
                snippet="来源注册表缓存；抓取后仍需重新核对发布者和发布时间。",
                source=SearchSource(
                    name=urlsplit(cached_url).hostname or platform,
                    domain=urlsplit(cached_url).hostname or platform,
                    scope=plans[0].scope,
                    is_official_verified=True,
                ),
            )
            results.append(candidate)
            seen_urls.add(str(candidate.url))
    for plan, rows, error in executions:
        if error is not None:
            errors.append(error)
            continue
        for raw in rows or []:
            try:
                candidate = _candidate_from_raw(raw, plan.scope)
            except (TypeError, ValueError):
                continue
            if candidate is not None and str(candidate.url) not in seen_urls:
                seen_urls.add(str(candidate.url))
                results.append(candidate)

    results = results[: request.max_results]
    if results and errors:
        status: Literal["success", "partial", "error"] = "partial"
    elif results:
        status = "success"
    elif errors:
        status = "error"
    else:
        status = "success"

    return SearchResponse(
        status=status,
        query=request.query,
        executed_queries=[plan.query for plan in plans],
        results=results,
        errors=errors,
    )


@tool(args_schema=SearchInput)
async def web_search(
    query: str,
    max_results: int = 10,
    site: str | None = None,
    time_range: Literal["d", "w", "m", "y"] | None = None,
) -> str:
    """搜索公告候选 URL；只返回搜索摘要和来源，不抓取网页正文。"""
    request = SearchInput(query=query, max_results=max_results, site=site, time_range=time_range)
    settings = load_settings()
    response = await search_candidates(request, source_registry=SourceRegistry(settings.sqlite_path))
    return response.model_dump_json()
