"""公告标题、正文、图片和发布时间提取工具。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from selectolax.parser import HTMLParser

from deereverywhere.services.readability import ContentBlock, ReadableDocument, clean_html


@dataclass(frozen=True)
class ExtractedAnnouncement:
    title: str | None
    text: str
    blocks: tuple[ContentBlock, ...]
    image_urls: tuple[str, ...]
    published_at_raw: str | None
    published_at_source: str | None
    published_at: datetime | None


DATE_KEYS = ("datePublished", "dateCreated", "uploadDate", "dateModified")
META_DATE_SELECTORS = (
    ('meta[property="article:published_time"]', "content", "open_graph:article:published_time"),
    ('meta[property="og:published_time"]', "content", "open_graph:published_time"),
    ('meta[name="date"]', "content", "meta:date"),
    ('meta[name="pubdate"]', "content", "meta:pubdate"),
    ('meta[name="publishdate"]', "content", "meta:publishdate"),
)


def _parse_datetime(value: str | None) -> datetime | None:
    """解析输入内容并返回规范化结果。"""
    if not value:
        return None
    candidate = value.strip().replace("Z", "+00:00")
    # Unix 秒/毫秒时间戳本身以 UTC 为基准，不需要猜测站点时区。
    if re.fullmatch(r"\d{10}|\d{13}", candidate):
        timestamp = int(candidate) / (1000 if len(candidate) == 13 else 1)
        try:
            return datetime.fromtimestamp(timestamp, tz=UTC)
        except (OSError, OverflowError, ValueError):
            return None
    chinese = re.fullmatch(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?\s*([+-]\d{2}:\d{2})",
        candidate,
    )
    if chinese:
        year, month, day, hour, minute, second, offset = chinese.groups()
        iso_value = f"{year}-{int(month):02d}-{int(day):02d}T{int(hour or 0):02d}:{int(minute or 0):02d}:{int(second or 0):02d}{offset}"
        try:
            return datetime.fromisoformat(iso_value)
        except ValueError:
            return None
    try:
        return datetime.fromisoformat(candidate)
    except ValueError:
        return None


def _jsonld_dates(value: Any) -> list[str]:
    """执行 _jsonld_dates 对应的局部处理逻辑。"""
    if isinstance(value, list):
        output: list[str] = []
        for item in value:
            output.extend(_jsonld_dates(item))
        return output
    if not isinstance(value, dict):
        return []
    output = [str(value[key]) for key in DATE_KEYS if value.get(key)]
    graph = value.get("@graph")
    if graph:
        output.extend(_jsonld_dates(graph))
    return output


def _find_date_metadata(tree: HTMLParser) -> tuple[str | None, str | None, datetime | None]:
    """按 JSON-LD -> OpenGraph -> time -> 常见 meta 的优先级选择日期。"""
    for node in tree.css('script[type="application/ld+json"]'):
        try:
            payload = json.loads(node.text())
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        for raw in _jsonld_dates(payload):
            parsed = _parse_datetime(raw)
            if parsed is not None:
                return raw, "json_ld", parsed
    for selector, attribute, source in META_DATE_SELECTORS:
        node = tree.css_first(selector)
        raw = node.attributes.get(attribute, "").strip() if node is not None else ""
        parsed = _parse_datetime(raw)
        if parsed is not None:
            return raw, source, parsed
    node = tree.css_first("time[datetime]")
    if node is not None:
        raw = node.attributes.get("datetime", "").strip()
        parsed = _parse_datetime(raw)
        if parsed is not None:
            return raw, "time:datetime", parsed
    node = tree.css_first("time")
    raw = node.text(strip=True) if node is not None else ""
    parsed = _parse_datetime(raw)
    if parsed is not None:
        return raw, "time:text", parsed
    return None, None, None


def extract_announcement(html: str, *, base_url: str) -> ExtractedAnnouncement:
    """同步提取公告内容；网络/异步入口应将本函数放入线程。"""
    tree = HTMLParser(html)
    raw_date, date_source, published_at = _find_date_metadata(tree)
    document: ReadableDocument = clean_html(html, base_url=base_url)
    return ExtractedAnnouncement(
        title=document.title,
        text=document.text,
        blocks=document.blocks,
        image_urls=document.image_urls,
        published_at_raw=raw_date,
        published_at_source=date_source,
        published_at=published_at,
    )
