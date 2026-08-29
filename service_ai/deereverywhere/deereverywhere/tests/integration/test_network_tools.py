from __future__ import annotations

import ipaddress
import json
from pathlib import Path

import httpx
import pytest
import respx

from deereverywhere.config import Settings
from deereverywhere.services.source_registry import SourceCandidate, SourceRegistry
from deereverywhere.tools.extract import extract_announcement
from deereverywhere.tools.fetch import FetchInput, URLSource, fetch_page
from deereverywhere.tools.search import SearchInput, _run_mihoyo_news, _run_sogou, search_candidates

FIXTURES = Path(__file__).parents[1] / "fixtures"


async def public_resolver(_hostname: str, _port: int):
    return {ipaddress.ip_address("93.184.216.34")}


def settings(**overrides) -> Settings:
    return Settings(
        deepseek_api_key="integration-test-key",
        browser_cookie_enabled=False,
        request_timeout_seconds=2,
        max_body_bytes=1024,
        _env_file=None,
        **overrides,
    )


@respx.mock
def test_sogou_fallback_returns_discovery_rows_without_treating_snippet_as_body():
    html = """<div class="vrwrap"><h3><a href="/link?url=abc">官方公告</a></h3>
    <div class="fz-mid">这里只是搜索摘要</div></div>"""
    respx.route(method="GET", host="www.sogou.com", path="/web").mock(return_value=httpx.Response(200, text=html))
    respx.get("https://www.sogou.com/link?url=abc").mock(
        return_value=httpx.Response(
            200,
            text='<script>window.location.replace("https://game.example.test/news/1")</script>',
        )
    )
    rows = _run_sogou("示例游戏", 5, None)
    assert rows == [
        {
            "title": "官方公告",
            "href": "https://game.example.test/news/1",
            "body": "这里只是搜索摘要",
        }
    ]


@respx.mock
def test_mihoyo_public_xhr_discovers_candidates_without_returning_full_body():
    endpoint = "https://act-api-takumi-static.mihoyo.com/content_v2_user/app/16471662a82d418a/getContentList"
    respx.get(endpoint).mock(
        return_value=httpx.Response(
            200,
            json={
                "retcode": 0,
                "data": {
                    "list": [
                        {
                            "iInfoId": 1,
                            "sTitle": "置顶旧公告",
                            "sIntro": "旧候选",
                            "sContent": "旧正文",
                            "dtStartTime": "2026-08-01 10:20:00",
                        },
                        {
                            "iInfoId": 165690,
                            "sTitle": "原神最新公告",
                            "sIntro": "候选摘要",
                            "sContent": "不得进入搜索结果的完整正文",
                            "dtStartTime": "2026-08-24 10:20:00",
                        },
                    ]
                },
            },
        )
    )
    rows = _run_mihoyo_news(5)
    assert rows[0]["href"] == "https://ys.mihoyo.com/main/news/detail/165690"
    assert "2026-08-24 10:20:00" in rows[0]["body"]
    assert "完整正文" not in rows[0]["body"]


@pytest.mark.asyncio
@respx.mock
async def test_redirect_is_followed_only_after_each_public_url_validation():
    html = (FIXTURES / "generic_site" / "announcement.html").read_text(encoding="utf-8")
    respx.get("https://game.example.test/start").mock(
        return_value=httpx.Response(302, headers={"location": "https://game.example.test/news/1"})
    )
    respx.get("https://game.example.test/news/1").mock(
        return_value=httpx.Response(200, headers={"content-type": "text/html"}, text=html)
    )
    result = await fetch_page(
        FetchInput(url="https://game.example.test/start", url_source=URLSource.USER),
        settings(),
        resolver=public_resolver,
    )
    assert result.status == "success"
    assert result.final_url == "https://game.example.test/news/1"
    assert result.title == "通用游戏官网公告"


@pytest.mark.asyncio
@respx.mock
async def test_network_failures_have_expected_structured_codes():
    respx.get("https://game.example.test/forbidden").mock(return_value=httpx.Response(403))
    respx.get("https://game.example.test/rate").mock(return_value=httpx.Response(429))
    respx.get("https://game.example.test/large").mock(
        return_value=httpx.Response(
            200,
            headers={"content-type": "text/html", "content-length": "1025"},
            content=b"x" * 1025,
        )
    )
    respx.get("https://game.example.test/timeout").mock(side_effect=httpx.ReadTimeout("simulated timeout"))
    expected = {
        "forbidden": ("forbidden", False),
        "rate": ("rate_limited", True),
        "large": ("response_too_large", False),
        "timeout": ("timeout", True),
    }
    for path, (code, retryable) in expected.items():
        result = await fetch_page(
            FetchInput(url=f"https://game.example.test/{path}", url_source=URLSource.SEARCH),
            settings(),
            resolver=public_resolver,
        )
        assert result.status == "error"
        assert result.error is not None
        assert (result.error.code, result.error.retryable) == (code, retryable)
        assert "simulated timeout" not in result.model_dump_json()


@pytest.mark.asyncio
@respx.mock
async def test_bilibili_video_uses_public_json_and_verifies_publisher_uid():
    respx.get("https://www.bilibili.com").mock(return_value=httpx.Response(200, text="home"))
    respx.get("https://api.bilibili.com/x/web-interface/view?bvid=BV1TEST123").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "title": "官方版本公告",
                    "desc": "完整公告说明",
                    "pubdate": 1787275800,
                    "pic": "https://i.example.test/cover.jpg",
                    "owner": {"mid": 222, "name": "逆战未来"},
                },
            },
        )
    )
    respx.get("https://api.bilibili.com/x/web-interface/search/type").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "result": [
                        {
                            "mid": 222,
                            "uname": "逆战未来",
                            "official_verify": {"type": 1, "desc": "逆战未来官方账号"},
                        }
                    ]
                },
            },
        )
    )
    result = await fetch_page(
        FetchInput(url="https://www.bilibili.com/video/BV1TEST123", url_source=URLSource.SEARCH),
        settings(),
        resolver=public_resolver,
    )
    assert result.status == "success"
    assert result.title == "官方版本公告"
    assert result.publisher_id == "222"
    assert result.published_at_source == "bilibili_api:pubdate"
    assert "逆战未来官方账号" in result.official_evidence[0]


@pytest.mark.asyncio
@respx.mock
async def test_verified_account_whose_name_only_contains_product_is_not_official(tmp_path):
    respx.get("https://www.bilibili.com").mock(return_value=httpx.Response(200, text="home"))
    respx.get("https://api.bilibili.com/x/web-interface/view?bvid=BV1COPY123").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "title": "搬运更新",
                    "desc": "普通账号内容",
                    "pubdate": 1787275800,
                    "owner": {"mid": 29035106, "name": "王者荣耀小鞠"},
                },
            },
        )
    )
    respx.get("https://api.bilibili.com/x/web-interface/search/type").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "result": [
                        {
                            "mid": 29035106,
                            "official_verify": {"type": 1, "desc": "王者荣耀小鞠官方账号"},
                        }
                    ]
                },
            },
        )
    )
    registry = SourceRegistry(tmp_path / "test.sqlite3")
    result = await fetch_page(
        FetchInput(
            url="https://www.bilibili.com/video/BV1COPY123",
            url_source=URLSource.SEARCH,
            product_name="王者荣耀",
        ),
        settings(),
        resolver=public_resolver,
        source_registry=registry,
    )
    assert result.status == "success"
    assert result.official_evidence == []
    assert registry.get("王者荣耀", "bilibili") is None


@pytest.mark.asyncio
@respx.mock
async def test_bilibili_space_dynamic_uses_public_xhr_without_playwright():
    respx.get("https://www.bilibili.com").mock(return_value=httpx.Response(200, text="home"))
    respx.get("https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "items": [
                        {
                            "id_str": "123456",
                            "modules": {
                                "module_author": {
                                    "mid": 57863910,
                                    "name": "王者荣耀",
                                    "pub_ts": 1787275800,
                                },
                                "module_dynamic": {
                                    "desc": {"text": "正式服更新公告正文"},
                                    "major": {
                                        "opus": {
                                            "title": "正式服更新公告",
                                            "summary": {"text": "正式服更新公告完整正文"},
                                            "pics": [{"url": "https://i2.hdslb.com/update.jpg"}],
                                        }
                                    },
                                },
                            },
                        }
                    ]
                },
            },
        )
    )
    respx.get("https://api.bilibili.com/x/web-interface/search/type").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "result": [
                        {
                            "mid": 57863910,
                            "official_verify": {"type": 1, "desc": "王者荣耀官方"},
                        }
                    ]
                },
            },
        )
    )
    result = await fetch_page(
        FetchInput(url="https://space.bilibili.com/57863910/dynamic", url_source=URLSource.USER),
        settings(),
        resolver=public_resolver,
    )
    assert result.status == "success"
    assert result.final_url == "https://www.bilibili.com/opus/123456"
    assert result.title == "正式服更新公告"
    assert result.publisher_id == "57863910"
    assert result.content_blocks[0]["value"] == "正式服更新公告完整正文"
    assert "王者荣耀官方" in result.official_evidence[0]


@pytest.mark.asyncio
@respx.mock
async def test_bilibili_image_only_dynamic_keeps_draw_images_without_guessing_title():
    respx.get("https://www.bilibili.com").mock(return_value=httpx.Response(200, text="home"))
    respx.get("https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "items": [
                        {
                            "id_str": "draw-1",
                            "modules": {
                                "module_author": {"mid": 57863910, "name": "王者荣耀", "pub_ts": 1787275800},
                                "module_dynamic": {
                                    "desc": None,
                                    "major": {"draw": {"items": [{"src": "https://i0.hdslb.com/draw.jpg"}]}},
                                },
                            },
                        }
                    ]
                },
            },
        )
    )
    respx.get("https://api.bilibili.com/x/web-interface/search/type").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"result": [{"mid": 57863910, "official_verify": {"type": 1, "desc": "王者荣耀官方"}}]},
            },
        )
    )
    result = await fetch_page(
        FetchInput(url="https://space.bilibili.com/57863910/dynamic", url_source=URLSource.USER),
        settings(),
        resolver=public_resolver,
    )
    assert result.title == "王者荣耀动态（原文未提供文本标题）"
    assert result.content_blocks == [{"kind": "image", "value": "https://i0.hdslb.com/draw.jpg"}]


@pytest.mark.asyncio
@respx.mock
async def test_verified_bilibili_source_is_cached_and_reused_without_manual_uid(tmp_path):
    respx.get("https://www.bilibili.com").mock(return_value=httpx.Response(200, text="home"))
    respx.get("https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "items": [
                        {
                            "id_str": "88",
                            "modules": {
                                "module_author": {"mid": 6131035, "name": "逆战：未来", "pub_ts": 1787275800},
                                "module_dynamic": {
                                    "desc": {"text": "逆战未来公告正文"},
                                    "major": {"opus": {"title": "逆战未来公告", "summary": {"text": "完整正文"}}},
                                },
                            },
                        }
                    ]
                },
            },
        )
    )
    respx.get("https://api.bilibili.com/x/web-interface/search/type").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "result": [
                        {
                            "mid": 6131035,
                            "official_verify": {"type": 1, "desc": "《逆战：未来》官方账号"},
                        }
                    ]
                },
            },
        )
    )
    configured = settings()
    registry = SourceRegistry(tmp_path / "test.sqlite3")
    result = await fetch_page(
        FetchInput(
            url="https://space.bilibili.com/6131035/dynamic",
            url_source=URLSource.SEARCH,
            product_name="逆战未来",
        ),
        configured,
        resolver=public_resolver,
        source_registry=registry,
    )
    assert result.status == "success"
    cached = registry.get("逆战未来", "bilibili")
    assert cached is not None and cached.verified and cached.publisher_id == "6131035"

    def unavailable_search(_query: str, _max_results: int, _time_range: str | None):
        raise httpx.ConnectTimeout("offline")

    searched = await search_candidates(
        SearchInput(query="逆战未来 最新公告", site="bilibili.com"),
        runner=unavailable_search,
        source_registry=registry,
    )
    assert searched.status == "partial"
    assert str(searched.results[0].url) == "https://space.bilibili.com/6131035/dynamic"
    assert searched.results[0].source.is_official_verified


@pytest.mark.asyncio
@respx.mock
async def test_generic_first_party_metadata_can_verify_official_website(tmp_path):
    html = (FIXTURES / "generic_site" / "announcement.html").read_text(encoding="utf-8")
    respx.get("https://game.example.test/news/42").mock(
        return_value=httpx.Response(200, headers={"content-type": "text/html"}, text=html)
    )
    configured = settings()
    registry = SourceRegistry(tmp_path / "test.sqlite3")
    result = await fetch_page(
        FetchInput(
            url="https://game.example.test/news/42",
            url_source=URLSource.SEARCH,
            product_name="通用游戏",
        ),
        configured,
        resolver=public_resolver,
        source_registry=registry,
    )
    assert result.status == "success"
    assert result.publisher_id == "game.example.test"
    assert "官网元数据" in result.official_evidence[0]
    cached = registry.get("通用游戏", "website")
    assert cached is not None and cached.verified


@pytest.mark.asyncio
@respx.mock
async def test_mihoyo_spa_detail_uses_public_content_api_and_keeps_full_blocks(tmp_path):
    endpoint = "https://act-api-takumi-static.mihoyo.com/content_v2_user/app/16471662a82d418a/getContent"
    respx.get(endpoint).mock(
        return_value=httpx.Response(
            200,
            json={
                "retcode": 0,
                "data": {
                    "iInfoId": 165690,
                    "sTitle": "原神官网公告",
                    "sContent": '<p>完整正文</p><img src="https://fastcdn.mihoyo.com/body.png">',
                    "dtStartTime": "2026-08-24 10:20:00",
                },
            },
        )
    )
    registry = SourceRegistry(tmp_path / "test.sqlite3")
    result = await fetch_page(
        FetchInput(
            url="https://ys.mihoyo.com/main/news/detail/165690",
            url_source=URLSource.SEARCH,
            product_name="原神",
        ),
        settings(),
        resolver=public_resolver,
        source_registry=registry,
    )
    assert result.status == "success"
    assert result.text == "完整正文"
    assert result.published_at_raw == "2026-08-24T10:20:00+08:00"
    assert result.published_at_source == "mihoyo_content_api:dtStartTime"
    assert result.official_evidence == ["米哈游原神官网公开内容 API；域名=ys.mihoyo.com"]
    assert result.image_urls == ["https://fastcdn.mihoyo.com/body.png"]
    assert registry.get("原神", "website").verified


@pytest.mark.asyncio
@respx.mock
async def test_respx_search_and_fetch_remain_separate_tools():
    page_url = "https://game.example.test/news/42"
    snippet = "搜索摘要不是公告正文"
    respx.get("https://search.test/results").mock(
        return_value=httpx.Response(200, json=[{"title": "候选公告", "href": page_url, "body": snippet}])
    )
    html = (FIXTURES / "generic_site" / "announcement.html").read_text(encoding="utf-8")
    respx.get(page_url).mock(return_value=httpx.Response(200, headers={"content-type": "text/html"}, text=html))

    def http_search_runner(_query: str, _max_results: int, _time_range: str | None):
        return httpx.get("https://search.test/results").json()

    searched = await search_candidates(
        SearchInput(query="通用游戏", site="game.example.test"), runner=http_search_runner
    )
    assert searched.results[0].snippet == snippet
    fetched = await fetch_page(
        FetchInput(url=searched.results[0].url, url_source=URLSource.SEARCH),
        settings(),
        resolver=public_resolver,
    )
    assert fetched.status == "success"
    assert "非 Bilibili 游戏官网抓取的完整正文" in fetched.text
    assert snippet not in fetched.text


def test_fixed_bilibili_html_and_json_fixtures_are_offline_and_verifiable(tmp_path):
    html = (FIXTURES / "bilibili" / "profile.html").read_text(encoding="utf-8")
    payload = json.loads((FIXTURES / "bilibili" / "profile.json").read_text(encoding="utf-8"))
    extracted = extract_announcement(html, base_url=payload["profile_url"])
    assert "Bilibili 固定公告正文" in extracted.text
    candidate = SourceCandidate(**payload)
    result = SourceRegistry(tmp_path / "sources.sqlite3").discover_and_cache([candidate])[0]
    assert result.verified and result.publisher_id == "222"
