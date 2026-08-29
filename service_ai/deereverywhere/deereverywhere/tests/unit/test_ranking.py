from datetime import UTC, datetime, timedelta

from deereverywhere.services.ranking import is_latest_eligible, normalize_url, rank_announcements
from deereverywhere.tools.schemas import Announcement, SourceType

NOW = datetime(2025, 1, 10, tzinfo=UTC)


def announcement(url: str, published_at, source_type=SourceType.UNKNOWN, confidence=0.8):
    return Announcement(
        title="公告",
        url=url,
        source_name="source",
        source_type=source_type,
        published_at=published_at,
        fetched_at=NOW,
        confidence=confidence,
    )


def test_normalize_and_deduplicate_urls():
    assert normalize_url("HTTPS://Example.com/a/?utm_source=x#part") == "https://example.com/a"
    ranked = rank_announcements(
        [
            announcement("https://example.com/a?utm_source=x", NOW, confidence=0.5),
            announcement("https://example.com/a", NOW, confidence=0.9),
        ],
        now=NOW,
    )
    assert len(ranked) == 1 and ranked[0].confidence == 0.9


def test_repost_with_same_title_and_time_keeps_official_source():
    official = announcement(
        "https://official.example.com/news/1",
        NOW,
        SourceType.OFFICIAL_WEBSITE,
        confidence=0.8,
    )
    repost = announcement(
        "https://news.example.com/repost/9",
        NOW,
        SourceType.THIRD_PARTY,
        confidence=0.95,
    )
    ranked = rank_announcements([repost, official], now=NOW)
    assert [str(item.url) for item in ranked] == ["https://official.example.com/news/1"]


def test_valid_date_then_official_then_confidence():
    dated = announcement("https://example.com/dated", NOW - timedelta(days=1), SourceType.THIRD_PARTY)
    official = announcement("https://example.com/official", NOW - timedelta(days=2), SourceType.OFFICIAL_WEBSITE)
    missing = announcement("https://example.com/missing", None, SourceType.OFFICIAL_WEBSITE)
    ranked = rank_announcements([missing, official, dated], now=NOW)
    assert [item.url for item in ranked] == [dated.url, official.url, missing.url]
    assert not is_latest_eligible(missing, now=NOW)


def test_future_and_old_dates_are_deprioritized_and_penalized():
    future = announcement("https://example.com/future", NOW + timedelta(days=1), confidence=0.9)
    normal = announcement("https://example.com/normal", NOW, confidence=0.5)
    ranked = rank_announcements([future, normal], now=NOW)
    assert ranked[0].url == normal.url
    assert ranked[-1].url == future.url
    assert ranked[-1].confidence < 0.9
