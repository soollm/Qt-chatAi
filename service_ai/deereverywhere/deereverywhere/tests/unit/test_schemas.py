from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from deereverywhere.tools.schemas import Announcement, SourceType


def test_search_result_converts_to_announcement_without_guessing_date() -> None:
    result = {
        "title": "搜索到的公告候选",
        "url": "https://example.com/news/1",
        "source_name": "示例搜索结果",
        "source_type": "unknown",
        "published_at_raw": None,
        "published_at": None,
        "snippet": "搜索摘要",
        "fetched_at": "2026-08-21T10:00:00+08:00",
        "confidence": 0.35,
    }

    announcement = Announcement.model_validate(result)

    assert announcement.source_type is SourceType.UNKNOWN
    assert announcement.published_at is None
    assert announcement.published_at_raw is None
    assert announcement.image_urls == []
    assert announcement.fetched_at == datetime(2026, 8, 21, 2, 0, tzinfo=UTC)


def test_fetch_result_converts_to_same_announcement_structure() -> None:
    china_timezone = timezone(timedelta(hours=8))
    result = {
        "title": "官网更新公告",
        "url": "https://game.example.com/announcement/2",
        "source_name": "示例游戏官网",
        "source_type": "official_website",
        "publisher_id": "game-example-cn",
        "official_evidence": ["官网域名匹配", "官网域名匹配", "主体名称一致"],
        "published_at_raw": "2026年8月21日 09:30",
        "published_at": datetime(2026, 8, 21, 9, 30, tzinfo=china_timezone),
        "snippet": "完整页面提取后的有限摘要",
        "image_urls": ["https://game.example.com/images/update.png"],
        "fetched_at": datetime(2026, 8, 21, 10, 0, tzinfo=china_timezone),
        "confidence": 0.95,
    }

    announcement = Announcement.model_validate(result)
    serialized = announcement.model_dump(mode="json")

    assert isinstance(announcement, Announcement)
    assert announcement.source_type is SourceType.OFFICIAL_WEBSITE
    assert announcement.official_evidence == ["官网域名匹配", "主体名称一致"]
    assert announcement.published_at == datetime(2026, 8, 21, 1, 30, tzinfo=UTC)
    assert serialized["published_at"] == "2026-08-21T01:30:00+00:00"
    assert serialized["fetched_at"] == "2026-08-21T02:00:00+00:00"


@pytest.mark.parametrize("field", ["published_at", "fetched_at"])
def test_datetime_without_timezone_is_rejected(field: str) -> None:
    data = {
        "title": "无时区公告",
        "url": "https://example.com/news/3",
        "source_name": "示例站点",
        "published_at": None,
        "fetched_at": datetime(2026, 8, 21, 10, 0),  # noqa: DTZ001 - 故意构造无时区反例
        "confidence": 0.5,
    }
    data[field] = datetime(2026, 8, 21, 9, 0)  # noqa: DTZ001 - 故意构造无时区反例

    with pytest.raises(ValidationError, match="timezone"):
        Announcement.model_validate(data)


def test_confidence_must_be_between_zero_and_one() -> None:
    with pytest.raises(ValidationError):
        Announcement.model_validate(
            {
                "title": "置信度错误",
                "url": "https://example.com/news/4",
                "source_name": "示例站点",
                "fetched_at": "2026-08-21T10:00:00Z",
                "confidence": 1.1,
            }
        )
