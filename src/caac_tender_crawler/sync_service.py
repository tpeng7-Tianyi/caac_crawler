from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from filelock import FileLock, Timeout

from .crawler import build_record, normalize_time, now_text
from .http_client import CaacClient
from .models import CrawlResult, KeywordRule
from .sqlite_storage import SQLiteStore
from .storage import JsonlCache


class SyncAlreadyRunningError(RuntimeError):
    """已有同步进程持有运行锁。"""


@dataclass(slots=True)
class SyncOutcome:
    run_id: int
    status: str
    result: CrawlResult


@dataclass(slots=True)
class BatchOutcome:
    batch_id: str
    status: str
    outcomes: dict[str, SyncOutcome]
    errors: list[dict[str, str]]


@contextmanager
def process_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(path, timeout=0)
    try:
        with lock:
            yield
    except Timeout as exc:
        raise SyncAlreadyRunningError(f"已有同步任务正在运行：{path}") from exc


def run_batch(
    store: SQLiteStore,
    *,
    sources: Sequence[str],
    runners: Mapping[str, Callable[[str], SyncOutcome]],
    batch_id: str | None = None,
) -> BatchOutcome:
    actual_batch_id = batch_id or uuid.uuid4().hex
    started_at = now_text()
    store.start_batch(actual_batch_id, started_at=started_at, sources=list(sources))
    outcomes: dict[str, SyncOutcome] = {}
    errors: list[dict[str, str]] = []
    cancelled = False
    for source in sources:
        try:
            outcome = runners[source](actual_batch_id)
            outcomes[source] = outcome
            if outcome.status != "completed":
                errors.append({"source": source, "error": f"状态 {outcome.status}"})
        except KeyboardInterrupt:
            cancelled = True
            errors.append({"source": source, "error": "用户取消"})
            break
        except Exception as exc:
            errors.append({"source": source, "error": str(exc)})

    completed = sum(
        outcome.status == "completed" for outcome in outcomes.values()
    )
    if not errors and completed == len(sources):
        status = "success"
    elif outcomes and any(
        outcome.status in {"completed", "partial"} for outcome in outcomes.values()
    ):
        status = "partial"
    else:
        status = "failed"
    if cancelled and completed:
        status = "partial"
    store.finish_batch(
        actual_batch_id,
        status=status,
        finished_at=now_text(),
        run_ids=[outcome.run_id for outcome in outcomes.values()],
        errors=errors,
    )
    return BatchOutcome(actual_batch_id, status, outcomes, errors)


def import_jsonl_cache(
    store: SQLiteStore,
    *,
    cache_path: Path,
    rules: list[KeywordRule],
) -> SyncOutcome:
    started_at = now_text()
    run_id = store.start_run(
        run_kind="import-cache", started_at=started_at, requested_days=None, source="caac"
    )
    cache = JsonlCache(cache_path).load()
    imported = 0
    updated = 0
    unchanged = 0
    errors: list[dict[str, str]] = []
    for announcement_id, item in cache.items.items():
        try:
            listing = item.get("listing") or {"id": announcement_id}
            detail = item["detail"]
            record = build_record(
                listing,
                detail,
                str(item.get("fetched_at") or started_at),
                rules,
            )
            change = store.upsert_announcement(
                record, run_id=run_id, observed_at=started_at
            )
            if change == "new":
                imported += 1
            elif change == "updated":
                updated += 1
            else:
                unchanged += 1
        except Exception as exc:
            errors.append({"id": announcement_id, "error": str(exc)})

    finished_at = now_text()
    status = "partial" if errors else "completed"
    stats = {
        "scope_label": f"迁移缓存 {cache_path}",
        "scanned": len(cache.items),
        "fetched": 0,
        "matched": len(store.records_for_run(run_id)),
        "new": imported,
        "updated": updated,
        "unchanged": unchanged,
        "failed": len(errors),
        "started_at": started_at,
        "finished_at": finished_at,
        "keyword_counts": {},
    }
    store.finish_run(
        run_id,
        status=status,
        finished_at=finished_at,
        stats=stats,
        errors=errors,
        export_status="skipped",
    )
    return SyncOutcome(run_id, status, store.result_for_run(run_id))


def sync_to_database(
    client: CaacClient,
    store: SQLiteStore,
    *,
    rules: list[KeywordRule],
    bootstrap_days: int = 30,
    overlap_days: int = 7,
    batch_id: str = "",
    forced_days: int | None = None,
) -> SyncOutcome:
    started_at = now_text()
    watermark_before = store.get_source_state("caac", "last_successful_announce_time")
    last_success = store.get_source_state("caac", "last_successful_run_at")
    if forced_days is not None:
        requested_days = forced_days
    else:
        is_bootstrap = last_success is None or not store.has_successful_window(
            "caac", bootstrap_days
        )
        requested_days = bootstrap_days if is_bootstrap else overlap_days
        if last_success and not is_bootstrap:
            try:
                elapsed_days = max(
                    0,
                    (
                        datetime.fromisoformat(started_at)
                        - datetime.fromisoformat(last_success)
                    ).days,
                )
                requested_days = min(
                    365, max(overlap_days, elapsed_days + overlap_days)
                )
            except ValueError:
                pass
    run_id = store.start_run(
        run_kind="sync",
        started_at=started_at,
        requested_days=requested_days,
        source="caac",
        batch_id=batch_id,
    )
    errors: list[dict[str, str]] = []
    fetched = 0
    unchanged = 0
    try:
        listings, site_total = client.fetch_announcements(days=requested_days)
    except Exception as exc:
        finished_at = now_text()
        errors.append({"id": "", "error": str(exc)})
        stats = {
            "scope_label": f"近 {requested_days} 天增量同步",
            "scanned": 0,
            "fetched": 0,
            "matched": 0,
            "new": 0,
            "updated": 0,
            "unchanged": 0,
            "failed": 1,
            "started_at": started_at,
            "finished_at": finished_at,
            "keyword_counts": {},
        }
        store.finish_run(
            run_id,
            status="failed",
            finished_at=finished_at,
            stats=stats,
            errors=errors,
            export_status="skipped",
        )
        return SyncOutcome(run_id, "failed", store.result_for_run(run_id))

    announce_times: list[str] = []
    for listing in listings:
        announcement_id = str(listing["id"])
        try:
            detail = client.fetch_announcement_detail(announcement_id)
            fetched_at = now_text()
            record = build_record(listing, detail, fetched_at, rules)
            record.source = "caac"
            record.external_id = announcement_id
            record.batch_id = batch_id
            change = store.upsert_announcement(
                record, run_id=run_id, observed_at=fetched_at
            )
            if change == "unchanged":
                unchanged += 1
            fetched += 1
            if record.announce_time:
                announce_times.append(record.announce_time)
        except Exception as exc:
            errors.append(
                {
                    "id": announcement_id,
                    "title": str(listing.get("announcementName") or ""),
                    "error": str(exc),
                }
            )

    finished_at = now_text()
    status = "partial" if errors else "completed"
    new_count = store.count_changes(run_id, "new")
    updated_count = store.count_changes(run_id, "updated")
    changed_records = store.records_for_run(run_id)
    keyword_counts = Counter(
        keyword for record in changed_records for keyword in record.matched_keywords
    )
    watermark_candidates = announce_times + ([watermark_before] if watermark_before else [])
    watermark = max(watermark_candidates, default=None)
    stats = {
        "requested_days": requested_days,
        "scope_label": f"近 {requested_days} 天增量同步",
        "site_total": site_total,
        "scanned": len(listings),
        "fetched": fetched,
        "matched": len(changed_records),
        "new": new_count,
        "updated": updated_count,
        "unchanged": unchanged,
        "failed": len(errors),
        "started_at": started_at,
        "finished_at": finished_at,
        "keyword_counts": dict(keyword_counts),
    }
    store.finish_run(
        run_id,
        status=status,
        finished_at=finished_at,
        stats=stats,
        errors=errors,
        watermark_after=normalize_time(watermark),
        advance_watermark=not errors,
        export_status="pending",
    )
    return SyncOutcome(run_id, status, store.result_for_run(run_id))
