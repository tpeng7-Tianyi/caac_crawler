from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from .matcher import normalize_for_match
from .models import CrawlResult, MatchOccurrence, TenderRecord


ChangeType = Literal["new", "updated", "unchanged"]
CURRENT_SCHEMA_VERSION = 2


SCHEMA = """
CREATE TABLE IF NOT EXISTS announcements (
    announcement_id TEXT PRIMARY KEY,
    announce_time TEXT NOT NULL,
    announcement_type TEXT NOT NULL,
    title TEXT NOT NULL,
    project_name TEXT NOT NULL,
    project_type TEXT NOT NULL,
    region TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    tender_name TEXT NOT NULL,
    funds_source TEXT NOT NULL,
    detail_url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    raw_listing_json TEXT NOT NULL,
    raw_detail_json TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    is_match INTEGER NOT NULL CHECK (is_match IN (0, 1)),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'caac',
    external_id TEXT NOT NULL DEFAULT '',
    batch_id TEXT NOT NULL DEFAULT '',
    canonical_group_id TEXT NOT NULL DEFAULT '',
    relevance_reasons_json TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_announcements_announce_time
ON announcements(announce_time DESC);

CREATE INDEX IF NOT EXISTS idx_announcements_is_match_time
ON announcements(is_match, announce_time DESC);

CREATE INDEX IF NOT EXISTS idx_announcements_source_time
ON announcements(source, announce_time DESC);

CREATE INDEX IF NOT EXISTS idx_announcements_canonical_group
ON announcements(canonical_group_id);

CREATE TABLE IF NOT EXISTS announcement_matches (
    match_id INTEGER PRIMARY KEY AUTOINCREMENT,
    announcement_id TEXT NOT NULL REFERENCES announcements(announcement_id) ON DELETE CASCADE,
    keyword TEXT NOT NULL,
    alias TEXT NOT NULL,
    field TEXT NOT NULL,
    snippet TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_matches_announcement
ON announcement_matches(announcement_id);

CREATE INDEX IF NOT EXISTS idx_matches_keyword
ON announcement_matches(keyword);

CREATE TABLE IF NOT EXISTS crawl_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_kind TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    requested_days INTEGER,
    watermark_before TEXT,
    watermark_after TEXT,
    stats_json TEXT NOT NULL DEFAULT '{}',
    errors_json TEXT NOT NULL DEFAULT '[]',
    export_status TEXT NOT NULL DEFAULT 'pending',
    export_error TEXT,
    source TEXT NOT NULL DEFAULT 'caac',
    batch_id TEXT NOT NULL DEFAULT '',
    rejection_stats_json TEXT NOT NULL DEFAULT '{}',
    incomplete INTEGER NOT NULL DEFAULT 0 CHECK (incomplete IN (0, 1))
);

CREATE INDEX IF NOT EXISTS idx_crawl_runs_source_started
ON crawl_runs(source, started_at DESC);

CREATE TABLE IF NOT EXISTS crawl_batches (
    batch_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    sources_json TEXT NOT NULL DEFAULT '[]',
    run_ids_json TEXT NOT NULL DEFAULT '[]',
    errors_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS crawl_run_changes (
    run_id INTEGER NOT NULL REFERENCES crawl_runs(run_id) ON DELETE CASCADE,
    announcement_id TEXT NOT NULL REFERENCES announcements(announcement_id) ON DELETE CASCADE,
    change_type TEXT NOT NULL CHECK (change_type IN ('new', 'updated')),
    is_match INTEGER NOT NULL CHECK (is_match IN (0, 1)),
    PRIMARY KEY (run_id, announcement_id)
);

CREATE TABLE IF NOT EXISTS crawler_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _content_hash(record: TenderRecord) -> str:
    payload = record.to_dict()
    for runtime_field in ("fetched_at", "batch_id", "primary_url", "alternate_urls"):
        payload.pop(runtime_field, None)
    return hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()


def canonical_group_id(title: str, announce_time: str) -> str:
    date_text = announce_time[:10]
    digest = hashlib.sha256(
        f"{normalize_for_match(title)}|{date_text}".encode("utf-8")
    ).hexdigest()[:24]
    return f"canonical:{digest}"


class SQLiteStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        had_database = path.exists() and path.stat().st_size > 0
        self.connection = sqlite3.connect(path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA busy_timeout = 30000")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.migration_backup_path: Path | None = None
        if had_database and self._table_exists("announcements"):
            self._migrate_existing_database()
        self.connection.executescript(SCHEMA)
        self._backfill_v2_fields()
        self.connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
        self.connection.commit()

    def _table_exists(self, name: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return row is not None

    def _columns(self, table: str) -> set[str]:
        return {
            str(row["name"])
            for row in self.connection.execute(f"PRAGMA table_info({table})").fetchall()
        }

    def _backup_before_migration(self) -> None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = self.path.with_name(f"{self.path.name}.v1.{timestamp}.bak")
        with sqlite3.connect(backup_path) as backup:
            self.connection.backup(backup)
        self.migration_backup_path = backup_path

    def _migrate_existing_database(self) -> None:
        announcement_columns = self._columns("announcements")
        run_columns = self._columns("crawl_runs") if self._table_exists("crawl_runs") else set()
        required_announcement_columns = {
            "source": "TEXT NOT NULL DEFAULT 'caac'",
            "external_id": "TEXT NOT NULL DEFAULT ''",
            "batch_id": "TEXT NOT NULL DEFAULT ''",
            "canonical_group_id": "TEXT NOT NULL DEFAULT ''",
            "relevance_reasons_json": "TEXT NOT NULL DEFAULT '[]'",
        }
        required_run_columns = {
            "source": "TEXT NOT NULL DEFAULT 'caac'",
            "batch_id": "TEXT NOT NULL DEFAULT ''",
            "rejection_stats_json": "TEXT NOT NULL DEFAULT '{}'",
            "incomplete": "INTEGER NOT NULL DEFAULT 0",
        }
        needs_migration = any(
            name not in announcement_columns for name in required_announcement_columns
        ) or any(name not in run_columns for name in required_run_columns)
        if not needs_migration:
            return
        self._backup_before_migration()
        with self.connection:
            for name, definition in required_announcement_columns.items():
                if name not in announcement_columns:
                    self.connection.execute(
                        f"ALTER TABLE announcements ADD COLUMN {name} {definition}"
                    )
            for name, definition in required_run_columns.items():
                if name not in run_columns:
                    self.connection.execute(
                        f"ALTER TABLE crawl_runs ADD COLUMN {name} {definition}"
                    )

    def _backfill_v2_fields(self) -> None:
        if not self._table_exists("announcements"):
            return
        with self.connection:
            self.connection.execute(
                "UPDATE announcements SET external_id=announcement_id WHERE external_id=''"
            )
            rows = self.connection.execute(
                """
                SELECT announcement_id, title, announce_time FROM announcements
                WHERE canonical_group_id=''
                """
            ).fetchall()
            self.connection.executemany(
                "UPDATE announcements SET canonical_group_id=? WHERE announcement_id=?",
                [
                    (canonical_group_id(str(row["title"]), str(row["announce_time"])), row["announcement_id"])
                    for row in rows
                ],
            )
            for key in ("last_successful_announce_time", "last_successful_run_at"):
                legacy = self.get_state(key)
                if legacy and self.get_state(f"caac.{key}") is None:
                    self._set_state(f"caac.{key}", legacy, legacy)

    def __enter__(self) -> "SQLiteStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self.connection.close()

    def get_state(self, key: str) -> str | None:
        row = self.connection.execute(
            "SELECT value FROM crawler_state WHERE key = ?", (key,)
        ).fetchone()
        return str(row["value"]) if row is not None else None

    def _set_state(self, key: str, value: str, updated_at: str) -> None:
        self.connection.execute(
            """
            INSERT INTO crawler_state(key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (key, value, updated_at),
        )

    def start_run(
        self,
        *,
        run_kind: str,
        started_at: str,
        requested_days: int | None,
        source: str = "caac",
        batch_id: str = "",
    ) -> int:
        watermark = self.get_source_state(source, "last_successful_announce_time")
        cursor = self.connection.execute(
            """
            INSERT INTO crawl_runs(
                run_kind, status, started_at, requested_days, watermark_before,
                export_status, source, batch_id
            ) VALUES (?, 'running', ?, ?, ?, 'pending', ?, ?)
            """,
            (run_kind, started_at, requested_days, watermark, source, batch_id),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        finished_at: str,
        stats: dict[str, Any],
        errors: list[dict[str, Any]],
        watermark_after: str | None = None,
        advance_watermark: bool = False,
        export_status: str | None = None,
        rejection_stats: dict[str, int] | None = None,
        incomplete: bool = False,
    ) -> None:
        run_row = self.connection.execute(
            "SELECT source FROM crawl_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        if run_row is None:
            raise ValueError(f"运行批次不存在: {run_id}")
        source = str(run_row["source"])
        with self.connection:
            self.connection.execute(
                """
                UPDATE crawl_runs
                SET status=?, finished_at=?, stats_json=?, errors_json=?,
                    watermark_after=?, export_status=COALESCE(?, export_status),
                    rejection_stats_json=?, incomplete=?
                WHERE run_id=?
                """,
                (
                    status,
                    finished_at,
                    _json(stats),
                    _json(errors),
                    watermark_after,
                    export_status,
                    _json(rejection_stats or {}),
                    int(incomplete),
                    run_id,
                ),
            )
            if advance_watermark:
                if watermark_after:
                    self._set_source_state(
                        source, "last_successful_announce_time", watermark_after, finished_at
                    )
                self._set_source_state(
                    source, "last_successful_run_at", finished_at, finished_at
                )

    def get_source_state(self, source: str, key: str) -> str | None:
        value = self.get_state(f"{source}.{key}")
        if value is None and source == "caac":
            value = self.get_state(key)
        return value

    def has_successful_window(self, source: str, minimum_days: int) -> bool:
        row = self.connection.execute(
            """
            SELECT 1
            FROM crawl_runs
            WHERE source=? AND status='completed' AND requested_days>=?
            LIMIT 1
            """,
            (source, minimum_days),
        ).fetchone()
        return row is not None

    def _set_source_state(
        self, source: str, key: str, value: str, updated_at: str
    ) -> None:
        self._set_state(f"{source}.{key}", value, updated_at)
        if source == "caac":
            self._set_state(key, value, updated_at)

    def start_batch(
        self, batch_id: str, *, started_at: str, sources: list[str]
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO crawl_batches(batch_id, status, started_at, sources_json)
            VALUES (?, 'running', ?, ?)
            """,
            (batch_id, started_at, _json(sources)),
        )
        self.connection.commit()

    def finish_batch(
        self,
        batch_id: str,
        *,
        status: str,
        finished_at: str,
        run_ids: list[int],
        errors: list[dict[str, Any]],
    ) -> None:
        self.connection.execute(
            """
            UPDATE crawl_batches
            SET status=?, finished_at=?, run_ids_json=?, errors_json=?
            WHERE batch_id=?
            """,
            (status, finished_at, _json(run_ids), _json(errors), batch_id),
        )
        self.connection.commit()

    def upsert_announcement(
        self,
        record: TenderRecord,
        *,
        run_id: int,
        observed_at: str,
    ) -> ChangeType:
        record.external_id = record.external_id or record.announcement_id
        record.canonical_group_id = record.canonical_group_id or canonical_group_id(
            record.title, record.announce_time
        )
        digest = _content_hash(record)
        existing = self.connection.execute(
            "SELECT content_hash FROM announcements WHERE announcement_id=?",
            (record.announcement_id,),
        ).fetchone()
        if existing is None:
            change: ChangeType = "new"
        elif str(existing["content_hash"]) != digest:
            change = "updated"
        else:
            change = "unchanged"

        values = (
            record.announcement_id,
            record.announce_time,
            record.announcement_type,
            record.title,
            record.project_name,
            record.project_type,
            record.region,
            record.owner_name,
            record.tender_name,
            record.funds_source,
            record.detail_url,
            record.fetched_at,
            _json(record.raw_listing),
            _json(record.raw_detail),
            digest,
            int(bool(record.match_occurrences)),
            observed_at,
            observed_at,
            observed_at,
            record.source,
            record.external_id,
            record.batch_id,
            record.canonical_group_id,
            _json(record.relevance_reasons),
        )
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO announcements(
                    announcement_id, announce_time, announcement_type, title, project_name,
                    project_type, region, owner_name, tender_name, funds_source, detail_url,
                    fetched_at, raw_listing_json, raw_detail_json, content_hash, is_match,
                    first_seen_at, last_seen_at, updated_at, source, external_id,
                    batch_id, canonical_group_id, relevance_reasons_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(announcement_id) DO UPDATE SET
                    announce_time=excluded.announce_time,
                    announcement_type=excluded.announcement_type,
                    title=excluded.title,
                    project_name=excluded.project_name,
                    project_type=excluded.project_type,
                    region=excluded.region,
                    owner_name=excluded.owner_name,
                    tender_name=excluded.tender_name,
                    funds_source=excluded.funds_source,
                    detail_url=excluded.detail_url,
                    fetched_at=excluded.fetched_at,
                    raw_listing_json=excluded.raw_listing_json,
                    raw_detail_json=excluded.raw_detail_json,
                    source=excluded.source,
                    external_id=excluded.external_id,
                    batch_id=excluded.batch_id,
                    canonical_group_id=excluded.canonical_group_id,
                    relevance_reasons_json=excluded.relevance_reasons_json,
                    content_hash=excluded.content_hash,
                    is_match=excluded.is_match,
                    last_seen_at=excluded.last_seen_at,
                    updated_at=CASE
                        WHEN announcements.content_hash != excluded.content_hash
                        THEN excluded.updated_at ELSE announcements.updated_at END
                """,
                values,
            )
            if change != "unchanged":
                self.connection.execute(
                    "DELETE FROM announcement_matches WHERE announcement_id=?",
                    (record.announcement_id,),
                )
                self.connection.executemany(
                    """
                    INSERT INTO announcement_matches(
                        announcement_id, keyword, alias, field, snippet
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            record.announcement_id,
                            occurrence.keyword,
                            occurrence.alias,
                            occurrence.field,
                            occurrence.snippet,
                        )
                        for occurrence in record.match_occurrences
                    ],
                )
                self.connection.execute(
                    """
                    INSERT INTO crawl_run_changes(run_id, announcement_id, change_type, is_match)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(run_id, announcement_id) DO UPDATE SET
                        change_type=excluded.change_type, is_match=excluded.is_match
                    """,
                    (
                        run_id,
                        record.announcement_id,
                        change,
                        int(bool(record.match_occurrences)),
                    ),
                )
        return change

    def _record_from_row(self, row: sqlite3.Row) -> TenderRecord:
        match_rows = self.connection.execute(
            """
            SELECT keyword, alias, field, snippet
            FROM announcement_matches WHERE announcement_id=? ORDER BY match_id
            """,
            (row["announcement_id"],),
        ).fetchall()
        occurrences = [
            MatchOccurrence(
                keyword=str(match["keyword"]),
                alias=str(match["alias"]),
                field=str(match["field"]),
                snippet=str(match["snippet"]),
            )
            for match in match_rows
        ]
        group_id = str(row["canonical_group_id"])
        link_rows = self.connection.execute(
            """
            SELECT source, detail_url FROM announcements
            WHERE canonical_group_id=? AND is_match=1
            ORDER BY CASE source WHEN 'caac' THEN 0 ELSE 1 END, announcement_id
            """,
            (group_id,),
        ).fetchall()
        urls = list(dict.fromkeys(str(item["detail_url"]) for item in link_rows))
        primary_url = urls[0] if urls else str(row["detail_url"])
        return TenderRecord(
            announcement_id=str(row["announcement_id"]),
            announce_time=str(row["announce_time"]),
            announcement_type=str(row["announcement_type"]),
            title=str(row["title"]),
            project_name=str(row["project_name"]),
            project_type=str(row["project_type"]),
            region=str(row["region"]),
            owner_name=str(row["owner_name"]),
            tender_name=str(row["tender_name"]),
            funds_source=str(row["funds_source"]),
            matched_keywords=list(dict.fromkeys(item.keyword for item in occurrences)),
            matched_fields=list(dict.fromkeys(item.field for item in occurrences)),
            match_occurrences=occurrences,
            detail_url=str(row["detail_url"]),
            fetched_at=str(row["fetched_at"]),
            raw_listing=json.loads(str(row["raw_listing_json"])),
            raw_detail=json.loads(str(row["raw_detail_json"])),
            source=str(row["source"]),
            external_id=str(row["external_id"]),
            batch_id=str(row["batch_id"]),
            canonical_group_id=group_id,
            relevance_reasons=json.loads(str(row["relevance_reasons_json"])),
            primary_url=primary_url,
            alternate_urls=[url for url in urls if url != primary_url],
        )

    def records_for_run(self, run_id: int) -> list[TenderRecord]:
        rows = self.connection.execute(
            """
            SELECT a.* FROM announcements a
            JOIN crawl_run_changes c ON c.announcement_id=a.announcement_id
            WHERE c.run_id=? AND c.is_match=1 AND a.is_match=1
            ORDER BY a.announce_time DESC, a.announcement_id
            """,
            (run_id,),
        ).fetchall()
        return [self._record_from_row(row) for row in rows]

    def records_for_batch(self, batch_id: str) -> list[TenderRecord]:
        rows = self.connection.execute(
            """
            SELECT DISTINCT a.* FROM announcements a
            JOIN crawl_run_changes c ON c.announcement_id=a.announcement_id
            JOIN crawl_runs r ON r.run_id=c.run_id
            WHERE r.batch_id=? AND c.is_match=1 AND a.is_match=1
            ORDER BY a.announce_time DESC, a.announcement_id
            """,
            (batch_id,),
        ).fetchall()
        return self._merge_canonical_records(
            [self._record_from_row(row) for row in rows]
        )

    @staticmethod
    def _merge_canonical_records(records: list[TenderRecord]) -> list[TenderRecord]:
        grouped: dict[str, TenderRecord] = {}
        for record in records:
            key = record.canonical_group_id or record.announcement_id
            existing = grouped.get(key)
            if existing is None or (record.source == "caac" and existing.source != "caac"):
                grouped[key] = record
        return sorted(
            grouped.values(),
            key=lambda record: (record.announce_time, record.announcement_id),
            reverse=True,
        )

    def all_matched_records(self) -> list[TenderRecord]:
        rows = self.connection.execute(
            """
            SELECT * FROM announcements WHERE is_match=1
            ORDER BY announce_time DESC, announcement_id
            """
        ).fetchall()
        return self._merge_canonical_records(
            [self._record_from_row(row) for row in rows]
        )

    def result_for_run(self, run_id: int) -> CrawlResult:
        row = self.connection.execute(
            "SELECT stats_json, errors_json FROM crawl_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"运行批次不存在: {run_id}")
        return CrawlResult(
            records=self.records_for_run(run_id),
            stats=json.loads(str(row["stats_json"])),
            errors=json.loads(str(row["errors_json"])),
        )

    def result_for_batch(self, batch_id: str) -> CrawlResult:
        rows = self.connection.execute(
            "SELECT stats_json, errors_json FROM crawl_runs WHERE batch_id=? ORDER BY run_id",
            (batch_id,),
        ).fetchall()
        if not rows:
            raise ValueError(f"统一批次不存在: {batch_id}")
        records = self.records_for_batch(batch_id)
        errors = [
            error
            for row in rows
            for error in json.loads(str(row["errors_json"]))
        ]
        return CrawlResult(
            records=records,
            stats={
                "scope_label": f"统一批次 {batch_id}",
                "scanned": sum(
                    int(json.loads(str(row["stats_json"])).get("scanned", 0))
                    for row in rows
                ),
                "matched": len(records),
                "failed": len(errors),
                "keyword_counts": dict(
                    Counter(
                        keyword
                        for record in records
                        for keyword in record.matched_keywords
                    )
                ),
            },
            errors=errors,
        )

    def full_result(self) -> CrawlResult:
        records = self.all_matched_records()
        keyword_counts = Counter(
            keyword for record in records for keyword in record.matched_keywords
        )
        return CrawlResult(
            records=records,
            stats={
                "scope_label": "SQLite 全部历史命中公告",
                "scanned": self.count_announcements(),
                "matched": len(records),
                "failed": 0,
                "keyword_counts": dict(keyword_counts),
            },
        )

    def pending_export_run_ids(self, *, batch_id: str | None = None) -> list[int]:
        query = """
        SELECT run_id FROM crawl_runs
        WHERE run_kind='sync' AND status IN ('completed', 'partial')
          AND export_status IN ('pending', 'failed')
        """
        params: tuple[object, ...] = ()
        if batch_id is not None:
            query += " AND batch_id=?"
            params = (batch_id,)
        query += " ORDER BY run_id"
        rows = self.connection.execute(query, params).fetchall()
        return [int(row["run_id"]) for row in rows]

    def set_export_status(
        self, run_id: int, status: str, error: str | None = None
    ) -> None:
        self.connection.execute(
            "UPDATE crawl_runs SET export_status=?, export_error=? WHERE run_id=?",
            (status, error, run_id),
        )
        self.connection.commit()

    def count_announcements(self) -> int:
        row = self.connection.execute("SELECT COUNT(*) AS count FROM announcements").fetchone()
        return int(row["count"])

    def count_changes(self, run_id: int, change_type: str | None = None) -> int:
        if change_type is None:
            row = self.connection.execute(
                "SELECT COUNT(*) AS count FROM crawl_run_changes WHERE run_id=?",
                (run_id,),
            ).fetchone()
        else:
            row = self.connection.execute(
                """
                SELECT COUNT(*) AS count FROM crawl_run_changes
                WHERE run_id=? AND change_type=?
                """,
                (run_id, change_type),
            ).fetchone()
        return int(row["count"])
