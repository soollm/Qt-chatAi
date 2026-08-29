from datetime import UTC, datetime, timedelta

from deereverywhere.services.source_registry import (
    SourceCandidate,
    SourceRegistry,
    build_discovery_queries,
    extract_publisher_id,
    verify_source_candidate,
)


def official(product: str, platform: str = "bilibili") -> SourceCandidate:
    return SourceCandidate(
        product_name=product,
        platform=platform,
        profile_url="https://space.bilibili.com/123456",
        publisher_id="123456",
        official_bio=f"{product} 官方账号",
        verification_type="企业认证",
        verification_description="平台认证主体",
        website_backlink=True,
        social_links=(f"https://{product}.example.com",),
        identity_match=True,
    )


def test_generic_discovery_and_uid_extraction():
    assert build_discovery_queries("逆战未来", "bilibili")[0].startswith("逆战未来")
    assert extract_publisher_id("bilibili", "https://space.bilibili.com/9988") == "9988"
    assert verify_source_candidate(official("王者荣耀")).verified
    assert verify_source_candidate(official("逆战未来")).verified


def test_games_are_verified_and_cached_without_manually_supplied_uid(tmp_path):
    registry = SourceRegistry(tmp_path / "sources.sqlite3")
    candidates = []
    for product, uid in (("王者荣耀", "111"), ("逆战未来", "222")):
        item = official(product)
        candidates.append(
            SourceCandidate(
                **{
                    **item.__dict__,
                    "profile_url": f"https://space.bilibili.com/{uid}",
                    "publisher_id": None,
                }
            )
        )
    results = registry.discover_and_cache(candidates)
    assert [result.publisher_id for result in results] == ["111", "222"]
    assert all(result.verified for result in results)
    assert registry.get("王者荣耀", "bilibili").publisher_id == "111"


def test_same_name_account_is_rejected():
    candidate = SourceCandidate(
        "王者荣耀", "bilibili", "https://space.bilibili.com/42", publisher_id="42", identity_match=True
    )
    result = verify_source_candidate(candidate)
    assert not result.verified
    assert result.status == "官方身份未确认"


def test_third_party_discovery_cannot_verify():
    candidate = SourceCandidate(
        "某产品", "web", "https://news.example/article", discovery_only=True, publisher_id="x", website_backlink=True
    )
    assert not verify_source_candidate(candidate).verified


def test_sqlite_cache_expiry_and_override(tmp_path):
    db = tmp_path / "sources.sqlite3"
    registry = SourceRegistry(db, ttl_days=1)
    checked = datetime(2025, 1, 1, tzinfo=UTC)
    candidate = official("游戏官网", "website")
    registry.save(candidate, verify_source_candidate(candidate), now=checked)
    assert registry.get("游戏官网", "website", now=checked + timedelta(hours=12)) is not None
    assert registry.get("游戏官网", "website", now=checked + timedelta(days=2)) is None
    registry.save(candidate, verify_source_candidate(candidate), now=checked)
    registry.set_override("游戏官网", "website", candidate.profile_url, publisher_id="override", reason="人工复核")
    assert registry.get("游戏官网", "website", now=checked).publisher_id == "override"
