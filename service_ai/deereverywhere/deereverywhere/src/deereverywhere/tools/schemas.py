"""搜索、抓取和排序阶段共享的公告数据结构。"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_serializer, field_validator


class SourceType(StrEnum):
    """公告来源的可核验类型。"""

    OFFICIAL_WEBSITE = "official_website"
    OFFICIAL_SOCIAL = "official_social"
    THIRD_PARTY = "third_party"
    UNKNOWN = "unknown"


def _normalize_datetime(value: datetime | None) -> datetime | None:
    """校验时区并统一转换为 UTC，避免不同站点时间直接比较。"""
    if value is None:
        return None
    # 无时区时间无法确定真实先后，禁止套用本地时区或猜测偏移量。
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must include timezone information")
    return value.astimezone(UTC)


class Announcement(BaseModel):
    """搜索候选与网页抓取结果共用的标准公告模型。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1)
    url: HttpUrl
    source_name: str = Field(min_length=1)
    source_type: SourceType = SourceType.UNKNOWN
    publisher_id: str | None = None
    official_evidence: list[str] = Field(default_factory=list)
    published_at_raw: str | None = None
    published_at: datetime | None = None
    snippet: str | None = None
    image_urls: list[HttpUrl] = Field(default_factory=list)
    fetched_at: datetime
    confidence: float = Field(ge=0, le=1)

    @field_validator("publisher_id", "published_at_raw", "snippet", mode="after")
    @classmethod
    def empty_optional_text_to_none(cls, value: str | None) -> str | None:
        # 空字符串不携带证据含义，统一成 None，避免后续误判为已有数据。
        """执行 empty_optional_text_to_none 对应的局部处理逻辑。"""
        return value or None

    @field_validator("official_evidence", mode="after")
    @classmethod
    def remove_empty_duplicate_evidence(cls, value: list[str]) -> list[str]:
        # 多个来源适配器可能提供相同证据，按首次出现顺序去重。
        """执行 remove_empty_duplicate_evidence 对应的局部处理逻辑。"""
        return list(dict.fromkeys(item for item in value if item))

    @field_validator("published_at", "fetched_at", mode="after")
    @classmethod
    def normalize_datetimes(cls, value: datetime | None) -> datetime | None:
        """校验并规范化输入参数。"""
        return _normalize_datetime(value)

    @field_serializer("published_at", "fetched_at", when_used="json")
    def serialize_datetime(self, value: datetime | None) -> str | None:
        """JSON 输出始终使用带偏移量的 ISO 8601。"""
        return value.isoformat() if value is not None else None
