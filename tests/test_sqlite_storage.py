from pathlib import Path
import sqlite3

from caac_tender_crawler.models import MatchOccurrence, TenderRecord
from caac_tender_crawler.sqlite_storage import SQLiteStore


def make_record(
    announcement_id: str = "a1",
    *,
    title: str = "机场项目",
    announce_time: str = "2026-07-15T10:00:00+08:00",
    matched: bool = True,
) -> TenderRecord:
    occurrences = (
        [MatchOccurrence("机场", "机场", "detail.title", title)] if matched else []
    )
    return TenderRecord(
        announcement_id=announcement_id,
        announce_time=announce_time,
        announcement_type="首次公告",
        title=title,
        project_name="测试项目",
        project_type="施工",
        region="华北地区",
        owner_name="测试业主",
        tender_name="测试招标人",
        funds_source="自筹",
        matched_keywords=["机场"] if matched else [],
        matched_fields=["detail.title"] if matched else [],
        match_occurrences=occurrences,
        detail_url=f"https://example.test/{announcement_id}",
        fetched_at="2026-07-15T10:01:00+08:00",
        raw_listing={"id": announcement_id, "announcementName": title},
        raw_detail={"biddingAnnouncement": {"id": announcement_id, "title": title}},
    )


def test_database_init_and_upsert_are_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "tenders.sqlite3"
    with SQLiteStore(db_path) as store:
        run_id = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:00:00+08:00",
            requested_days=30,
        )
        assert store.upsert_announcement(
            make_record(), run_id=run_id, observed_at="2026-07-15T10:00:00+08:00"
        ) == "new"
        assert store.upsert_announcement(
            make_record(), run_id=run_id, observed_at="2026-07-15T10:02:00+08:00"
        ) == "unchanged"
        assert store.count_announcements() == 1
        assert store.count_changes(run_id) == 1

    with SQLiteStore(db_path) as reopened:
        assert reopened.count_announcements() == 1


def test_update_replaces_match_state_and_same_timestamp_keeps_distinct_ids(
    tmp_path: Path,
) -> None:
    with SQLiteStore(tmp_path / "tenders.sqlite3") as store:
        run_id = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:00:00+08:00",
            requested_days=7,
        )
        first = make_record("a1")
        second = make_record("a2", announce_time=first.announce_time)
        assert store.upsert_announcement(
            first, run_id=run_id, observed_at=first.fetched_at
        ) == "new"
        assert store.upsert_announcement(
            second, run_id=run_id, observed_at=second.fetched_at
        ) == "new"
        assert store.count_announcements() == 2

        next_run = store.start_run(
            run_kind="sync",
            started_at="2026-07-16T10:00:00+08:00",
            requested_days=7,
        )
        no_longer_matches = make_record("a1", title="普通项目", matched=False)
        assert store.upsert_announcement(
            no_longer_matches,
            run_id=next_run,
            observed_at="2026-07-16T10:00:00+08:00",
        ) == "updated"
        assert [record.announcement_id for record in store.all_matched_records()] == ["a2"]
        assert store.records_for_run(next_run) == []


def test_watermark_advances_only_when_requested(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "tenders.sqlite3") as store:
        run_id = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:00:00+08:00",
            requested_days=7,
        )
        store.finish_run(
            run_id,
            status="partial",
            finished_at="2026-07-15T10:01:00+08:00",
            stats={},
            errors=[{"error": "temporary"}],
            watermark_after="2026-07-15T09:00:00+08:00",
            advance_watermark=False,
        )
        assert store.get_state("last_successful_announce_time") is None

        successful_run = store.start_run(
            run_kind="sync",
            started_at="2026-07-16T10:00:00+08:00",
            requested_days=7,
        )
        store.finish_run(
            successful_run,
            status="completed",
            finished_at="2026-07-16T10:01:00+08:00",
            stats={},
            errors=[],
            watermark_after="2026-07-16T09:00:00+08:00",
            advance_watermark=True,
        )
        assert (
            store.get_state("last_successful_announce_time")
            == "2026-07-16T09:00:00+08:00"
        )


def test_v1_database_is_backed_up_and_migrated(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE announcements (
                announcement_id TEXT PRIMARY KEY, announce_time TEXT NOT NULL,
                announcement_type TEXT NOT NULL, title TEXT NOT NULL,
                project_name TEXT NOT NULL, project_type TEXT NOT NULL,
                region TEXT NOT NULL, owner_name TEXT NOT NULL,
                tender_name TEXT NOT NULL, funds_source TEXT NOT NULL,
                detail_url TEXT NOT NULL, fetched_at TEXT NOT NULL,
                raw_listing_json TEXT NOT NULL, raw_detail_json TEXT NOT NULL,
                content_hash TEXT NOT NULL, is_match INTEGER NOT NULL,
                first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE crawl_runs (
                run_id INTEGER PRIMARY KEY AUTOINCREMENT, run_kind TEXT NOT NULL,
                status TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
                requested_days INTEGER, watermark_before TEXT, watermark_after TEXT,
                stats_json TEXT NOT NULL DEFAULT '{}', errors_json TEXT NOT NULL DEFAULT '[]',
                export_status TEXT NOT NULL DEFAULT 'pending', export_error TEXT
            );
            CREATE TABLE crawler_state (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            PRAGMA user_version=1;
            """
        )
    with SQLiteStore(path) as store:
        assert store.migration_backup_path is not None
        assert store.migration_backup_path.exists()
        columns = {
            row["name"]
            for row in store.connection.execute("PRAGMA table_info(announcements)")
        }
        assert {"source", "external_id", "canonical_group_id"} <= columns
        assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 2


def test_cross_source_records_merge_without_deleting_source_rows(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "merged.sqlite3") as store:
        caac_run = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:00:00+08:00",
            requested_days=7,
            source="caac",
        )
        caac = make_record("caac-1", title="机场视频监控项目")
        store.upsert_announcement(caac, run_id=caac_run, observed_at=caac.fetched_at)

        z_run = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:02:00+08:00",
            requested_days=7,
            source="zhaobiao",
        )
        z_record = make_record("zhaobiao:99", title="机场视频监控项目")
        z_record.source = "zhaobiao"
        z_record.external_id = "99"
        z_record.detail_url = "https://zb.zhaobiao.cn/bidding_v_demo.html"
        store.upsert_announcement(z_record, run_id=z_run, observed_at=z_record.fetched_at)

        assert store.count_announcements() == 2
        merged = store.full_result().records
        assert len(merged) == 1
        assert merged[0].source == "caac"
        assert merged[0].alternate_urls == [z_record.detail_url]
