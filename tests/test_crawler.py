from pathlib import Path

from caac_tender_crawler.crawler import crawl
from caac_tender_crawler.models import KeywordRule
from caac_tender_crawler.storage import JsonlCache


class FakeClient:
    def __init__(self) -> None:
        self.detail_calls: list[str] = []

    def fetch_announcements(self, *, limit: int | None = None, days: int | None = None):
        assert limit is not None or days is not None
        return (
            [
                {
                    "id": "1",
                    "announcementName": "普通项目",
                    "announceTime": "2026-07-02 00:00:00",
                },
                {
                    "id": "2",
                    "announcementName": "机场集成项目",
                    "announceTime": "2026-07-01 00:00:00",
                },
            ],
            7174,
        )

    def fetch_announcement_detail(self, announcement_id: str):
        self.detail_calls.append(announcement_id)
        return {
            "success": True,
            "biddingAnnouncement": {
                "id": announcement_id,
                "announcementName": "机场集成项目" if announcement_id == "2" else "普通项目",
                "projName": "测试项目",
                "announceTime": "2026-07-01 00:00:00",
                "announceType": "new",
                "projType": "sg",
                "reglQuth": "HBDQGLJ",
            },
        }


def test_crawl_matches_and_reuses_cache(tmp_path: Path) -> None:
    rules = [KeywordRule("机场", ("机场",)), KeywordRule("集成", ("集成",))]
    cache = tmp_path / "cache.jsonl"
    checkpoint = tmp_path / "checkpoint.json"
    first_client = FakeClient()
    first = crawl(
        first_client,
        rules=rules,
        limit=2,
        cache_path=cache,
        checkpoint_path=checkpoint,
    )
    assert first_client.detail_calls == ["1", "2"]
    assert len(first.records) == 1
    assert first.records[0].matched_keywords == ["机场", "集成"]
    assert first.stats["fetched"] == 2

    second_client = FakeClient()
    second = crawl(
        second_client,
        rules=rules,
        limit=2,
        cache_path=cache,
        checkpoint_path=checkpoint,
    )
    assert second_client.detail_calls == []
    assert second.stats["cached"] == 2
    assert len(second.records) == 1


def test_refresh_existing_refetches_cache(tmp_path: Path) -> None:
    rules = [KeywordRule("机场", ("机场",))]
    cache = tmp_path / "cache.jsonl"
    checkpoint = tmp_path / "checkpoint.json"
    first_client = FakeClient()
    crawl(first_client, rules=rules, limit=2, cache_path=cache, checkpoint_path=checkpoint)
    refreshed_client = FakeClient()
    crawl(
        refreshed_client,
        rules=rules,
        limit=2,
        cache_path=cache,
        checkpoint_path=checkpoint,
        refresh_existing=True,
    )
    assert refreshed_client.detail_calls == ["1", "2"]


def test_cache_ignores_only_truncated_last_line(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache.jsonl"
    cache_path.write_text(
        '{"id":"ok","detail":{"success":true}}\n{"id":"broken"',
        encoding="utf-8",
    )
    cache = JsonlCache(cache_path).load()
    assert cache.get("ok") is not None


def test_crawl_records_days_scope(tmp_path: Path) -> None:
    result = crawl(
        FakeClient(),
        rules=[KeywordRule("机场", ("机场",))],
        limit=None,
        days=30,
        cache_path=tmp_path / "cache.jsonl",
        checkpoint_path=tmp_path / "checkpoint.json",
    )
    assert result.stats["scope_label"] == "近 30 天"
    assert result.stats["requested_days"] == 30
