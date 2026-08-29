"""通用官方来源发现、核验与 SQLite 缓存。"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DEFAULT_TTL_DAYS = 30
VERIFICATION_THRESHOLD = 0.65


@dataclass(frozen=True)
class SourceCandidate:
    product_name: str
    platform: str
    profile_url: str
    publisher_id: str | None = None
    display_name: str | None = None
    official_bio: str | None = None
    verification_type: str | None = None
    verification_description: str | None = None
    website_links: tuple[str, ...] = ()
    social_links: tuple[str, ...] = ()
    website_backlink: bool = False
    identity_match: bool = False
    discovery_only: bool = False


@dataclass(frozen=True)
class VerificationResult:
    verified: bool
    status: str
    confidence: float
    publisher_id: str | None
    profile_url: str
    evidence: dict[str, Any]


def build_discovery_queries(product_name: str, platform: str | None = None) -> list[str]:
    """按产品名动态生成查询词，不内置任何具体游戏白名单。"""
    name = " ".join(product_name.split())
    if platform:
        return [f"{name} {platform} 官方 账号", f"{name} {platform} 官网"]
    return [f"{name} 官方网站", f"{name} 官方 社交账号"]


def extract_publisher_id(platform: str, url: str, page_data: dict[str, Any] | None = None) -> str | None:
    """从稳定 URL 或页面元数据提取账号 ID，避免依赖昵称。"""
    data = page_data or {}
    for key in ("publisher_id", "uid", "mid", "account_id", "channel_id"):
        value = data.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    path = urlsplit(url).path
    platform_name = platform.lower()
    patterns = {
        "bilibili": r"(?:/space/|/h5/space/)?(\d+)(?:/|$)",
        "youtube": r"/channel/(UC[\w-]+)",
        "twitter": r"/i/user/(\d+)",
        "weibo": r"/u/(\d+)",
    }
    pattern = next((p for key, p in patterns.items() if key in platform_name), None)
    match = re.search(pattern, path, re.IGNORECASE) if pattern else None
    return match.group(1) if match else None


def score_source_candidate(candidate: SourceCandidate) -> tuple[float, dict[str, Any]]:
    """确定性评分；昵称一致本身只记录证据，不足以通过核验。"""
    evidence = {
        "verification": bool(candidate.verification_type),
        "stable_uid": bool(candidate.publisher_id),
        "website_backlink": bool(candidate.website_backlink),
        "profile_website_link": bool(candidate.social_links),
        "identity_match": bool(candidate.identity_match),
        "official_bio": bool(candidate.official_bio),
        "verification_type": candidate.verification_type,
        "verification_description": candidate.verification_description,
        "discovery_only": candidate.discovery_only,
    }
    weights = {
        "verification": 0.30,
        "stable_uid": 0.20,
        "website_backlink": 0.20,
        "profile_website_link": 0.15,
        "identity_match": 0.10,
        "official_bio": 0.05,
    }
    score = round(sum(weights[key] for key, value in evidence.items() if key in weights and value), 4)
    if candidate.discovery_only:
        score = min(score, 0.20)
    return score, evidence


def verify_source_candidate(
    candidate: SourceCandidate, *, threshold: float = VERIFICATION_THRESHOLD
) -> VerificationResult:
    """执行 verify_source_candidate 对应的局部处理逻辑。"""
    score, evidence = score_source_candidate(candidate)
    # 没有稳定 ID 或只有同名线索时，明确拒绝而不是猜测。
    verified = score >= threshold and bool(candidate.publisher_id)
    status = "verified" if verified else "官方身份未确认"
    return VerificationResult(verified, status, score, candidate.publisher_id, candidate.profile_url, evidence)


class SourceRegistry:
    """保存已核验账号；Cookie、原始 HTML 等敏感数据不会进入此表。"""

    def __init__(self, db_path: str | Path, *, ttl_days: int = DEFAULT_TTL_DAYS) -> None:
        """初始化当前对象及其运行依赖。"""
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.ttl_days = ttl_days
        with self._connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS source_registry (
                product_name TEXT NOT NULL, platform TEXT NOT NULL,
                publisher_id TEXT, profile_url TEXT NOT NULL,
                evidence_json TEXT NOT NULL, confidence REAL NOT NULL,
                verified INTEGER NOT NULL, last_verified_at TEXT NOT NULL,
                expires_at TEXT NOT NULL, override_json TEXT,
                PRIMARY KEY (product_name, platform, profile_url))"""
            )

    def _connect(self) -> sqlite3.Connection:
        """创建 SQLite 数据库连接。"""
        return sqlite3.connect(self.db_path)

    def save(self, candidate: SourceCandidate, result: VerificationResult, *, now: datetime | None = None) -> None:
        """执行 save 对应的局部处理逻辑。"""
        checked = (now or datetime.now(UTC)).astimezone(UTC)
        expires = checked + timedelta(days=self.ttl_days)
        with self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO source_registry
                (product_name, platform, publisher_id, profile_url, evidence_json,
                 confidence, verified, last_verified_at, expires_at, override_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE((SELECT override_json FROM source_registry
                 WHERE product_name=? AND platform=? AND profile_url=?), NULL))""",
                (
                    candidate.product_name,
                    candidate.platform,
                    result.publisher_id,
                    result.profile_url,
                    json.dumps(result.evidence, ensure_ascii=False),
                    result.confidence,
                    int(result.verified),
                    checked.isoformat(),
                    expires.isoformat(),
                    candidate.product_name,
                    candidate.platform,
                    result.profile_url,
                ),
            )

    def get(self, product_name: str, platform: str, *, now: datetime | None = None) -> VerificationResult | None:
        """执行 get 对应的局部处理逻辑。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM source_registry WHERE product_name=? AND platform=? ORDER BY confidence DESC LIMIT 1",
                (product_name, platform),
            ).fetchone()
        if not row:
            return None
        expires = datetime.fromisoformat(row[8])
        if expires <= (now or datetime.now(UTC)).astimezone(UTC):
            return None
        evidence = json.loads(row[4])
        return VerificationResult(
            bool(row[6]), "verified" if row[6] else "官方身份未确认", row[5], row[2], row[3], evidence
        )

    def find(self, product_hint: str, platform: str, *, now: datetime | None = None) -> VerificationResult | None:
        """允许模型在产品名后附带“最新公告”等意图词时仍命中已核验来源。"""
        exact = self.get(product_hint, platform, now=now)
        if exact is not None:
            return exact

        def compact(value: str) -> str:
            """执行 compact 对应的局部处理逻辑。"""
            return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", value.lower())

        hint = compact(product_hint)
        with self._connect() as conn:
            names = [
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT product_name FROM source_registry WHERE platform=?",
                    (platform,),
                ).fetchall()
            ]
        matches = [name for name in names if compact(name) and compact(name) in hint]
        if not matches:
            return None
        # 更长的产品名更具体，避免短名称误命中同系列游戏。
        return self.get(max(matches, key=lambda name: len(compact(name))), platform, now=now)

    def set_override(
        self, product_name: str, platform: str, profile_url: str, *, publisher_id: str, reason: str
    ) -> None:
        """执行 set_override 对应的局部处理逻辑。"""
        payload = json.dumps({"publisher_id": publisher_id, "reason": reason}, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                "UPDATE source_registry SET override_json=?, publisher_id=?, verified=1 WHERE product_name=? AND platform=? AND profile_url=?",
                (payload, publisher_id, product_name, platform, profile_url),
            )

    def discover_and_cache(
        self,
        candidates: Iterable[SourceCandidate],
        *,
        now: datetime | None = None,
        threshold: float = VERIFICATION_THRESHOLD,
    ) -> list[VerificationResult]:
        """执行 discover_and_cache 对应的局部处理逻辑。"""
        results = []
        for candidate in candidates:
            # 搜索发现阶段只需要主页 URL；稳定 ID 由注册表按平台规则自动解析。
            if not candidate.publisher_id:
                candidate = replace(
                    candidate,
                    publisher_id=extract_publisher_id(candidate.platform, candidate.profile_url),
                )
            result = verify_source_candidate(candidate, threshold=threshold)
            self.save(candidate, result, now=now)
            results.append(result)
        return results
