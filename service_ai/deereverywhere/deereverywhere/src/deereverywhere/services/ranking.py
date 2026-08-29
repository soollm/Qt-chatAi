"""公告确定性排序、去重与发布时间质量校验。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from deereverywhere.tools.schemas import Announcement, SourceType

_TRACKING_KEYS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "spm", "from"}
_OFFICIAL_PRIORITY = {
    SourceType.OFFICIAL_WEBSITE: 2,
    SourceType.OFFICIAL_SOCIAL: 1,
    SourceType.THIRD_PARTY: 0,
    SourceType.UNKNOWN: 0,
}


def normalize_url(url: str) -> str:
    """去掉片段、常见追踪参数和尾部斜杠，保留业务查询参数。"""
    parts = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in _TRACKING_KEYS
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), (parts.hostname or "").lower(), path, urlencode(query), ""))


def validate_published_at(value: datetime | None, *, now: datetime | None = None) -> tuple[bool, float, str | None]:
    """返回 (有效性, 日期证据置信度, 原因)，不为缺失日期猜测时间。"""
    if value is None:
        return False, 0.0, "missing"
    if value.tzinfo is None or value.utcoffset() is None:
        return False, 0.0, "missing_timezone"
    current = (now or datetime.now(UTC)).astimezone(UTC)
    normalized = value.astimezone(UTC)
    if normalized.year < 2000:
        return False, 0.15, "abnormal_old"
    if normalized > current:
        return False, 0.15, "future"
    return True, 1.0, None


def deduplicate_announcements(items: Iterable[Announcement]) -> list[Announcement]:
    """按规范化 URL 去重，优先保留置信度更高且正文更完整的记录。"""
    selected: dict[str, Announcement] = {}
    for item in items:
        key = normalize_url(str(item.url))
        previous = selected.get(key)
        if previous is None or (item.confidence, len(item.snippet or "")) > (
            previous.confidence,
            len(previous.snippet or ""),
        ):
            selected[key] = item
    content_selected: dict[tuple[str, str], Announcement] = {}
    without_content_key: list[Announcement] = []
    for item in selected.values():
        title_key = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", item.title.lower())
        if not title_key or item.published_at is None or item.published_at.tzinfo is None:
            without_content_key.append(item)
            continue
        date_key = item.published_at.astimezone(UTC).isoformat()
        key = (title_key, date_key)
        previous = content_selected.get(key)
        priority = (_OFFICIAL_PRIORITY[item.source_type], item.confidence, len(item.snippet or ""))
        previous_priority = (
            (_OFFICIAL_PRIORITY[previous.source_type], previous.confidence, len(previous.snippet or ""))
            if previous
            else (-1, -1.0, -1)
        )
        if previous is None or priority > previous_priority:
            content_selected[key] = item
    return [*content_selected.values(), *without_content_key]


def rank_announcements(items: Iterable[Announcement], *, now: datetime | None = None) -> list[Announcement]:
    """使用固定排序键：有效发布时间、官方来源、日期证据、置信度、URL。"""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    prepared: list[tuple[Announcement, bool, float, str]] = []
    for item in deduplicate_announcements(items):
        valid, date_confidence, reason = validate_published_at(item.published_at, now=current)
        confidence = item.confidence if valid else round(item.confidence * max(date_confidence, 0.2), 4)
        if confidence != item.confidence:
            item = item.model_copy(update={"confidence": confidence})
        prepared.append((item, valid, date_confidence, reason or ""))

    prepared.sort(
        key=lambda row: (
            row[1],
            row[0].published_at.timestamp() if row[1] and row[0].published_at else float("-inf"),
            _OFFICIAL_PRIORITY[row[0].source_type],
            row[2],
            row[0].confidence,
            normalize_url(str(row[0].url)),
        ),
        reverse=True,
    )
    return [row[0] for row in prepared]


def is_latest_eligible(announcement: Announcement, *, now: datetime | None = None) -> bool:
    """没有有效发布时间的公告不能直接标称“最新”。"""
    return validate_published_at(announcement.published_at, now=now)[0]
