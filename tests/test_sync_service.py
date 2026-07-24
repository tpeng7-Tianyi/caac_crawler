import json
import multiprocessing
from pathlib import Path

import pytest

from caac_tender_crawler.models import KeywordRule
from caac_tender_crawler.models import CrawlResult
from caac_tender_crawler.sqlite_storage import SQLiteStore
from caac_tender_crawler.sync_service import (
    SyncAlreadyRunningError,
    import_jsonl_cache,
    process_lock,
    run_batch,
    sync_to_database,
)
from caac_tender_crawler.sync_service import SyncOutcome


class FakeSyncClient:
    def __init__(self, rows, *, failing_ids=()) -> None:
        self.rows = rows
        self.failing_ids = set(failing_ids)
        self.requested_days: list[int | None] = []

    def fetch_announcements(self, *, limit=None, days=None):
        self.requested_days.append(days)
        return self.rows, len(self.rows)

    def fetch_announcement_detail(self, announcement_id: str):
        if announcement_id in self.failing_ids:
            raise RuntimeError("temporary detail failure")
        row = next(item for item in self.rows if item["id"] == announcement_id)
        return {
            "success": True,
            "biddingAnnouncement": {
                "id": announcement_id,
                "announcementName": row["announcementName"],
                "announceTime": row["announceTime"],
            },
        }


RULES = [KeywordRule("机场", ("机场",))]


def _hold_process_lock(lock_path: str, ready, release) -> None:
    with process_lock(Path(lock_path)):
        ready.set()
        release.wait(timeout=10)


def row(announcement_id: str, title: str, announce_time: str):
    return {
        "id": announcement_id,
        "announcementName": title,
        "announceTime": announce_time,
    }


def test_three_sync_runs_bootstrap_noop_then_change(tmp_path: Path) -> None:
    first_rows = [row("a1", "机场项目", "2026-07-15 09:00:00")]
    with SQLiteStore(tmp_path / "tenders.sqlite3") as store:
        first_client = FakeSyncClient(first_rows)
        first = sync_to_database(first_client, store, rules=RULES)
        assert first_client.requested_days == [30]
        assert first.result.stats["new"] == 1

        second_client = FakeSyncClient(first_rows)
        second = sync_to_database(second_client, store, rules=RULES)
        assert second_client.requested_days == [7]
        assert second.result.stats["new"] == 0
        assert second.result.stats["updated"] == 0
        assert second.result.records == []

        changed_rows = [
            row("a1", "机场项目（变更）", "2026-07-15 09:00:00"),
            row("a2", "机场新项目", "2026-07-15 09:00:00"),
        ]
        third = sync_to_database(FakeSyncClient(changed_rows), store, rules=RULES)
        assert third.result.stats["new"] == 1
        assert third.result.stats["updated"] == 1
        assert {record.announcement_id for record in third.result.records} == {"a1", "a2"}
        assert store.count_announcements() == 2


def test_existing_short_caac_history_is_backfilled_once(tmp_path: Path) -> None:
    existing_rows = [row("a1", "机场项目", "2026-07-15 09:00:00")]
    with SQLiteStore(tmp_path / "tenders.sqlite3") as store:
        short_client = FakeSyncClient(existing_rows)
        first = sync_to_database(
            short_client,
            store,
            rules=RULES,
            bootstrap_days=10,
        )
        assert first.status == "completed"
        assert short_client.requested_days == [10]

        backfill_client = FakeSyncClient(existing_rows)
        second = sync_to_database(backfill_client, store, rules=RULES)
        assert second.status == "completed"
        assert backfill_client.requested_days == [30]

        overlap_client = FakeSyncClient(existing_rows)
        third = sync_to_database(overlap_client, store, rules=RULES)
        assert third.status == "completed"
        assert overlap_client.requested_days == [7]


def test_forced_days_bypasses_caac_bootstrap_and_catchup(tmp_path: Path) -> None:
    existing_rows = [row("a1", "机场项目", "2026-07-15 09:00:00")]
    with SQLiteStore(tmp_path / "tenders.sqlite3") as store:
        client = FakeSyncClient(existing_rows)
        outcome = sync_to_database(
            client,
            store,
            rules=RULES,
            forced_days=1,
        )

    assert outcome.status == "completed"
    assert client.requested_days == [1]
    assert outcome.result.stats["requested_days"] == 1


def test_partial_run_does_not_advance_watermark(tmp_path: Path) -> None:
    initial_rows = [row("a1", "机场项目", "2026-07-15 09:00:00")]
    with SQLiteStore(tmp_path / "tenders.sqlite3") as store:
        sync_to_database(FakeSyncClient(initial_rows), store, rules=RULES)
        watermark = store.get_state("last_successful_announce_time")
        failed_rows = [row("a2", "机场迟到项目", "2026-07-14 09:00:00")]
        outcome = sync_to_database(
            FakeSyncClient(failed_rows, failing_ids={"a2"}), store, rules=RULES
        )
        assert outcome.status == "partial"
        assert store.get_state("last_successful_announce_time") == watermark
        assert outcome.run_id in store.pending_export_run_ids()

        recovered = sync_to_database(FakeSyncClient(failed_rows), store, rules=RULES)
        assert recovered.result.stats["new"] == 1
        assert store.count_announcements() == 2


def test_jsonl_cache_import_is_idempotent(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache.jsonl"
    item = {
        "id": "a1",
        "fetched_at": "2026-07-15 10:00:00",
        "listing": row("a1", "机场项目", "2026-07-15 09:00:00"),
        "detail": {
            "success": True,
            "biddingAnnouncement": {
                "id": "a1",
                "announcementName": "机场项目",
                "announceTime": "2026-07-15 09:00:00",
            },
        },
    }
    cache_path.write_text(json.dumps(item, ensure_ascii=False) + "\n", encoding="utf-8")
    with SQLiteStore(tmp_path / "tenders.sqlite3") as store:
        first = import_jsonl_cache(store, cache_path=cache_path, rules=RULES)
        second = import_jsonl_cache(store, cache_path=cache_path, rules=RULES)
        assert first.result.stats["new"] == 1
        assert second.result.stats["new"] == 0
        assert second.result.stats["unchanged"] == 1
        assert store.count_announcements() == 1


def test_process_lock_rejects_concurrent_sync(tmp_path: Path) -> None:
    lock_path = tmp_path / "sync.lock"
    with process_lock(lock_path):
        with pytest.raises(SyncAlreadyRunningError):
            with process_lock(lock_path):
                pass


def test_process_lock_rejects_a_spawned_process_on_windows_and_mac(
    tmp_path: Path,
) -> None:
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    release = context.Event()
    lock_path = tmp_path / "spawn.lock"
    process = context.Process(
        target=_hold_process_lock,
        args=(str(lock_path), ready, release),
    )
    process.start()
    try:
        assert ready.wait(timeout=10)
        with pytest.raises(SyncAlreadyRunningError):
            with process_lock(lock_path):
                pass
    finally:
        release.set()
        process.join(timeout=10)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
    assert process.exitcode == 0


def test_batch_continues_after_one_source_fails(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "batch.sqlite3") as store:
        def failed(_: str) -> SyncOutcome:
            raise RuntimeError("caac unavailable")

        def completed(batch_id: str) -> SyncOutcome:
            run_id = store.start_run(
                run_kind="sync",
                started_at="2026-07-15T10:00:00+08:00",
                requested_days=7,
                source="zhaobiao",
                batch_id=batch_id,
            )
            store.finish_run(
                run_id,
                status="completed",
                finished_at="2026-07-15T10:01:00+08:00",
                stats={},
                errors=[],
                export_status="skipped",
            )
            return SyncOutcome(run_id, "completed", CrawlResult([], {}))

        batch = run_batch(
            store,
            sources=["caac", "zhaobiao"],
            runners={"caac": failed, "zhaobiao": completed},
            batch_id="batch-test",
        )
        assert batch.status == "partial"
        assert list(batch.outcomes) == ["zhaobiao"]
        row = store.connection.execute(
            "SELECT status FROM crawl_batches WHERE batch_id='batch-test'"
        ).fetchone()
        assert row["status"] == "partial"
