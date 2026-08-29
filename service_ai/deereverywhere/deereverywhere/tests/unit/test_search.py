from __future__ import annotations

import json
from threading import current_thread, main_thread

import pytest
from pydantic import ValidationError

from deereverywhere.tools.search import SearchInput, SearchScope, build_search_plans, search_candidates


def test_bilibili_query_is_dynamic_and_not_bound_to_one_game() -> None:
    request = SearchInput(query="逆战未来", site="https://www.bilibili.com")

    plans = build_search_plans(request.query, request.site)

    assert len(plans) == 1
    assert plans[0].query == "site:bilibili.com 逆战未来 官方 动态"
    assert "王者荣耀" not in plans[0].query


def test_no_site_builds_website_and_social_discovery_queries() -> None:
    plans = build_search_plans("示例游戏")

    assert [plan.scope for plan in plans] == [
        SearchScope.OFFICIAL_WEBSITE_DISCOVERY,
        SearchScope.OFFICIAL_SOCIAL_DISCOVERY,
    ]
    assert all("示例游戏" in plan.query for plan in plans)


def test_site_rejects_search_syntax_injection() -> None:
    with pytest.raises(ValidationError, match="domain name"):
        SearchInput(query="示例游戏", site="bilibili.com 王者荣耀")


@pytest.mark.asyncio
async def test_search_returns_fixed_candidates_without_body_field() -> None:
    calls: list[tuple[str, int, str | None]] = []

    def fake_runner(query: str, max_results: int, time_range: str | None) -> list[dict[str, str]]:
        assert current_thread() is not main_thread()
        calls.append((query, max_results, time_range))
        return [
            {
                "title": "官方更新动态",
                "href": "https://www.bilibili.com/opus/123",
                "body": "这是搜索引擎摘要，不是公告正文。",
            }
        ]

    response = await search_candidates(
        SearchInput(query="逆战未来", max_results=5, site="bilibili.com", time_range="m"),
        runner=fake_runner,
    )
    payload = json.loads(response.model_dump_json())

    assert response.status == "success"
    assert calls == [("site:bilibili.com 逆战未来 官方 动态", 5, "m")]
    assert payload["results"][0] == {
        "title": "官方更新动态",
        "url": "https://www.bilibili.com/opus/123",
        "snippet": "这是搜索引擎摘要，不是公告正文。",
        "source": {
            "name": "bilibili.com",
            "domain": "bilibili.com",
            "scope": "site",
            "is_official_verified": False,
            "usage": "discovery_only",
        },
    }
    assert "body" not in payload["results"][0]
    assert "content" not in payload["results"][0]


@pytest.mark.asyncio
async def test_search_deduplicates_candidates_across_default_scopes() -> None:
    def fake_runner(query: str, max_results: int, time_range: str | None) -> list[dict[str, str]]:
        del query, max_results, time_range
        return [{"title": "同一入口", "href": "https://game.example.com/", "body": "入口摘要"}]

    response = await search_candidates(SearchInput(query="示例游戏"), runner=fake_runner)

    assert len(response.executed_queries) == 2
    assert len(response.results) == 1
    assert response.results[0].source.is_official_verified is False
    assert response.results[0].source.usage == "discovery_only"


@pytest.mark.asyncio
async def test_search_failure_returns_structured_retryable_error() -> None:
    def failing_runner(query: str, max_results: int, time_range: str | None) -> list[dict[str, str]]:
        del query, max_results, time_range
        raise TimeoutError("sensitive provider detail")

    response = await search_candidates(SearchInput(query="示例游戏", site="example.com"), runner=failing_runner)

    assert response.status == "error"
    assert response.results == []
    assert response.errors[0].code == "search_provider_error"
    assert response.errors[0].retryable is True
    assert response.errors[0].message == "DDGS search failed (TimeoutError)"
    assert "sensitive provider detail" not in response.model_dump_json()
