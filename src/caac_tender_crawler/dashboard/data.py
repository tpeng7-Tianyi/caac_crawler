from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import TypeVar

from ..config import (
    KeywordConfigError,
    RelevanceConfigError,
    load_dashboard_filter_rules,
    load_keyword_rules,
)
from ..models import DashboardFilterRules


T = TypeVar("T")

ROOT_DIR = Path(__file__).resolve().parents[3]
DEFAULT_KEYWORDS_PATH = ROOT_DIR / "config" / "keywords.toml"
DEFAULT_RELEVANCE_PATH = ROOT_DIR / "config" / "relevance.toml"

REQUIRED_COLUMNS = {
    "announcements": {
        "announcement_id",
        "announce_time",
        "announcement_type",
        "title",
        "project_name",
        "project_type",
        "region",
        "owner_name",
        "tender_name",
        "detail_url",
        "fetched_at",
        "is_match",
        "source",
        "canonical_group_id",
    },
    "announcement_matches": {
        "announcement_id",
        "keyword",
        "alias",
        "field",
        "snippet",
    },
    "crawl_runs": {
        "run_id",
        "run_kind",
        "status",
        "started_at",
        "finished_at",
        "errors_json",
        "source",
    },
}

RUN_STATUS_LABELS = {
    "completed": "同步正常",
    "partial": "部分成功",
    "failed": "同步失败",
    "running": "同步中",
}


class DashboardDataError(RuntimeError):
    """Dashboard data cannot be loaded safely."""


class DashboardSchemaError(DashboardDataError):
    """The SQLite database does not have the dashboard schema."""


@dataclass(frozen=True, slots=True)
class DashboardFilters:
    search: str = ""
    start_date: date | None = None
    end_date: date | None = None
    keywords: tuple[str, ...] = ()
    announcement_types: tuple[str, ...] = ()
    project_types: tuple[str, ...] = ()
    regions: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    only_matches: bool = True


@dataclass(frozen=True, slots=True)
class FilterOptions:
    keywords: tuple[str, ...]
    announcement_types: tuple[str, ...]
    project_types: tuple[str, ...]
    regions: tuple[str, ...]
    sources: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DashboardMetadata:
    database_total: int
    matched_total: int
    business_visible_total: int
    filtered_total: int
    earliest_date: date | None
    latest_date: date | None
    latest_fetched_at: str
    options: FilterOptions
    source_runs: tuple[RunSummary, ...] = ()


@dataclass(frozen=True, slots=True)
class AnnouncementRow:
    announcement_id: str
    announce_time: str
    announcement_type: str
    title: str
    project_name: str
    project_type: str
    region: str
    owner_name: str
    tender_name: str
    matched_keywords: tuple[str, ...]
    detail_url: str
    fetched_at: str
    is_match: bool
    source: str
    sources: tuple[str, ...]
    alternate_urls: tuple[str, ...]
    canonical_group_id: str


@dataclass(frozen=True, slots=True)
class CountPoint:
    label: str
    count: int


@dataclass(frozen=True, slots=True)
class DashboardMetrics:
    database_total: int
    visible_total: int
    visible_matched: int
    keyword_total: int
    region_total: int


@dataclass(frozen=True, slots=True)
class DashboardSnapshot:
    metrics: DashboardMetrics
    announcements: tuple[AnnouncementRow, ...]
    trend: tuple[CountPoint, ...]
    keyword_counts: tuple[CountPoint, ...]
    region_counts: tuple[CountPoint, ...]


@dataclass(frozen=True, slots=True)
class MatchDetail:
    keyword: str
    alias: str
    field: str
    snippet: str


@dataclass(frozen=True, slots=True)
class AnnouncementDetail:
    announcement_id: str
    announce_time: str
    announcement_type: str
    title: str
    project_name: str
    project_type: str
    region: str
    owner_name: str
    tender_name: str
    detail_url: str
    fetched_at: str
    matches: tuple[MatchDetail, ...]
    source: str = "caac"
    sources: tuple[str, ...] = ("caac",)
    alternate_urls: tuple[str, ...] = ()
    relevance_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RunSummary:
    run_id: int
    status: str
    status_label: str
    started_at: str
    finished_at: str
    error_count: int
    error_summary: str
    source: str = "caac"


def database_change_token(path: Path) -> tuple[tuple[str, int, int], ...]:
    """Return a hashable token that changes for the database or its WAL."""

    resolved = path.expanduser().resolve(strict=False)
    states: list[tuple[str, int, int]] = []
    for candidate in (resolved, Path(f"{resolved}-wal")):
        try:
            stat = candidate.stat()
        except FileNotFoundError:
            states.append((candidate.name, 0, 0))
        else:
            states.append((candidate.name, stat.st_mtime_ns, stat.st_size))
    return tuple(states)


@lru_cache(maxsize=1)
def default_dashboard_filter_rules() -> DashboardFilterRules:
    return load_dashboard_filter_rules(
        DEFAULT_RELEVANCE_PATH,
        load_keyword_rules(DEFAULT_KEYWORDS_PATH),
    )


def _resolved_filter_rules(
    rules: DashboardFilterRules | None,
) -> DashboardFilterRules:
    if rules is not None:
        return rules
    try:
        return default_dashboard_filter_rules()
    except (KeywordConfigError, RelevanceConfigError) as exc:
        raise DashboardDataError(f"看板筛选配置无效：{exc}") from exc


def _business_eligible_groups_cte(
    rules: DashboardFilterRules,
) -> tuple[str, list[str | int]]:
    source_clauses: list[str] = []
    params: list[str | int] = []
    for source, field_patterns in rules.core_fields:
        pattern_clauses = " OR ".join("matches.field GLOB ?" for _ in field_patterns)
        source_clauses.append(f"(announcement.source = ? AND ({pattern_clauses}))")
        params.extend([source, *field_patterns])

    anchor_placeholders = ",".join("?" for _ in rules.anchor_keywords)
    context_placeholders = ",".join("?" for _ in rules.context_only_keywords)
    params.extend(
        [
            rules.min_distinct_keywords,
            *rules.anchor_keywords,
            *rules.context_only_keywords,
        ]
    )
    return (
        f"""
        business_eligible_groups AS (
            SELECT announcement.canonical_group_id
            FROM announcements announcement
            JOIN announcement_matches matches
              ON matches.announcement_id=announcement.announcement_id
            WHERE announcement.is_match=1
              AND ({' OR '.join(source_clauses)})
            GROUP BY announcement.canonical_group_id
            HAVING COUNT(DISTINCT matches.keyword) >= ?
               AND COUNT(DISTINCT CASE
                       WHEN matches.keyword IN ({anchor_placeholders})
                       THEN matches.keyword END
                   ) >= 1
               AND COUNT(DISTINCT CASE
                       WHEN matches.keyword NOT IN ({context_placeholders})
                       THEN matches.keyword END
                   ) >= 1
        )
        """,
        params,
    )


def _connect_readonly(path: Path) -> sqlite3.Connection:
    resolved = path.expanduser().resolve(strict=False)
    if not resolved.exists():
        raise DashboardDataError(f"SQLite 数据库不存在：{resolved}")
    if not resolved.is_file():
        raise DashboardDataError(f"SQLite 路径不是文件：{resolved}")

    try:
        connection = sqlite3.connect(
            f"{resolved.as_uri()}?mode=ro",
            uri=True,
            timeout=5,
        )
    except sqlite3.Error as exc:
        raise DashboardDataError(f"无法只读打开 SQLite 数据库：{exc}") from exc
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def _validate_schema(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    tables = {str(row["name"]) for row in rows}
    missing_tables = set(REQUIRED_COLUMNS) - tables
    if missing_tables:
        names = "、".join(sorted(missing_tables))
        raise DashboardSchemaError(f"SQLite 缺少必要数据表：{names}")

    for table, required in REQUIRED_COLUMNS.items():
        columns = {
            str(row["name"])
            for row in connection.execute(f'PRAGMA table_info("{table}")').fetchall()
        }
        missing = required - columns
        if missing:
            names = "、".join(sorted(missing))
            raise DashboardSchemaError(f"数据表 {table} 缺少字段：{names}")


def _read_with_retry(path: Path, operation: Callable[[sqlite3.Connection], T]) -> T:
    last_error: sqlite3.Error | None = None
    for attempt in range(2):
        connection: sqlite3.Connection | None = None
        try:
            connection = _connect_readonly(path)
            _validate_schema(connection)
            connection.execute("BEGIN")
            result = operation(connection)
            connection.rollback()
            return result
        except (DashboardDataError, DashboardSchemaError):
            raise
        except sqlite3.OperationalError as exc:
            last_error = exc
            message = str(exc).lower()
            if attempt == 0 and ("locked" in message or "busy" in message):
                time.sleep(0.15)
                continue
            raise DashboardDataError(f"读取 SQLite 失败：{exc}") from exc
        except sqlite3.Error as exc:
            raise DashboardDataError(f"读取 SQLite 失败：{exc}") from exc
        finally:
            if connection is not None:
                connection.close()
    raise DashboardDataError(f"读取 SQLite 失败：{last_error}")


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _option_values(
    connection: sqlite3.Connection,
    column: str,
    rules: DashboardFilterRules,
) -> tuple[str, ...]:
    allowed = {"announcement_type", "project_type", "region", "source"}
    if column not in allowed:
        raise ValueError(f"不支持的筛选字段：{column}")
    eligible_cte, eligible_params = _business_eligible_groups_cte(rules)
    rows = connection.execute(
        f"""
        WITH {eligible_cte}
        SELECT DISTINCT announcement.{column} AS value
        FROM announcements announcement
        JOIN business_eligible_groups eligible
          ON eligible.canonical_group_id=announcement.canonical_group_id
        WHERE TRIM(announcement.{column}) != ''
        ORDER BY announcement.{column}
        """,
        eligible_params,
    ).fetchall()
    return tuple(str(row["value"]) for row in rows)


def load_dashboard_metadata(
    db_path: Path,
    rules: DashboardFilterRules | None = None,
) -> DashboardMetadata:
    actual_rules = _resolved_filter_rules(rules)

    def operation(connection: sqlite3.Connection) -> DashboardMetadata:
        eligible_cte, eligible_params = _business_eligible_groups_cte(actual_rules)
        totals = connection.execute(
            f"""
            WITH {eligible_cte}
            SELECT
                (SELECT COUNT(DISTINCT canonical_group_id)
                 FROM announcements) AS database_total,
                (SELECT COUNT(DISTINCT canonical_group_id)
                 FROM announcements WHERE is_match=1) AS matched_total,
                (SELECT COUNT(*) FROM business_eligible_groups)
                    AS business_visible_total,
                (SELECT MIN(SUBSTR(announcement.announce_time, 1, 10))
                 FROM announcements announcement
                 JOIN business_eligible_groups eligible
                   ON eligible.canonical_group_id=announcement.canonical_group_id)
                    AS earliest_date,
                (SELECT MAX(SUBSTR(announcement.announce_time, 1, 10))
                 FROM announcements announcement
                 JOIN business_eligible_groups eligible
                   ON eligible.canonical_group_id=announcement.canonical_group_id)
                    AS latest_date,
                (SELECT MAX(fetched_at) FROM announcements) AS latest_fetched_at
            """,
            eligible_params,
        ).fetchone()
        matched_total = int(totals["matched_total"])
        business_visible_total = int(totals["business_visible_total"])
        keyword_rows = connection.execute(
            f"""
            WITH {eligible_cte}
            SELECT DISTINCT matches.keyword
            FROM announcement_matches matches
            JOIN announcements announcement
              ON announcement.announcement_id=matches.announcement_id
            JOIN business_eligible_groups eligible
              ON eligible.canonical_group_id=announcement.canonical_group_id
            WHERE TRIM(matches.keyword) != ''
            ORDER BY matches.keyword
            """,
            eligible_params,
        ).fetchall()
        run_rows = connection.execute(
            """
            WITH ranked AS (
                SELECT run_id, source, status, started_at, finished_at, errors_json,
                       ROW_NUMBER() OVER (PARTITION BY source ORDER BY run_id DESC) AS rn
                FROM crawl_runs WHERE run_kind='sync'
            )
            SELECT * FROM ranked WHERE rn=1 ORDER BY source
            """
        ).fetchall()
        source_runs = tuple(_run_summary_from_row(row) for row in run_rows)
        return DashboardMetadata(
            database_total=int(totals["database_total"]),
            matched_total=matched_total,
            business_visible_total=business_visible_total,
            filtered_total=max(0, matched_total - business_visible_total),
            earliest_date=_parse_date(totals["earliest_date"]),
            latest_date=_parse_date(totals["latest_date"]),
            latest_fetched_at=str(totals["latest_fetched_at"] or ""),
            options=FilterOptions(
                keywords=tuple(str(row["keyword"]) for row in keyword_rows),
                announcement_types=_option_values(
                    connection, "announcement_type", actual_rules
                ),
                project_types=_option_values(
                    connection, "project_type", actual_rules
                ),
                regions=_option_values(connection, "region", actual_rules),
                sources=_option_values(connection, "source", actual_rules),
            ),
            source_runs=source_runs,
        )

    return _read_with_retry(db_path, operation)


def _in_clause(column: str, values: Sequence[str]) -> tuple[str, list[str]]:
    placeholders = ",".join("?" for _ in values)
    return f"{column} IN ({placeholders})", list(values)


def _build_where(filters: DashboardFilters) -> tuple[str, list[str]]:
    clauses: list[str] = []
    params: list[str] = []
    if filters.only_matches:
        clauses.append("a.is_match = 1")
    if filters.start_date is not None:
        clauses.append("SUBSTR(a.announce_time, 1, 10) >= ?")
        params.append(filters.start_date.isoformat())
    if filters.end_date is not None:
        clauses.append("SUBSTR(a.announce_time, 1, 10) <= ?")
        params.append(filters.end_date.isoformat())
    if filters.search.strip():
        clauses.append(
            """
            (
                INSTR(LOWER(a.title), LOWER(?)) > 0 OR
                INSTR(LOWER(a.project_name), LOWER(?)) > 0 OR
                INSTR(LOWER(a.owner_name), LOWER(?)) > 0 OR
                INSTR(LOWER(a.tender_name), LOWER(?)) > 0
            )
            """
        )
        query = filters.search.strip()
        params.extend([query, query, query, query])
    for column, values in (
        ("a.announcement_type", filters.announcement_types),
        ("a.project_type", filters.project_types),
        ("a.region", filters.regions),
        ("a.source", filters.sources),
    ):
        if values:
            clause, values_params = _in_clause(column, values)
            clauses.append(clause)
            params.extend(values_params)
    if filters.keywords:
        placeholders = ",".join("?" for _ in filters.keywords)
        clauses.append(
            f"""
            EXISTS (
                SELECT 1 FROM announcement_matches selected_match
                WHERE selected_match.announcement_id = a.announcement_id
                  AND selected_match.keyword IN ({placeholders})
            )
            """
        )
        params.extend(filters.keywords)
    return (" AND ".join(clauses) if clauses else "1 = 1"), params


def _row_to_announcement(row: sqlite3.Row) -> AnnouncementRow:
    keywords = tuple(
        value for value in str(row["matched_keywords"] or "").split("\x1f") if value
    )
    source_links = [
        value for value in str(row["source_links"] or "").split("\x1f") if value
    ]
    sources = tuple(
        dict.fromkeys(value.split("|", 1)[0] for value in source_links if "|" in value)
    )
    urls = list(
        dict.fromkeys(value.split("|", 1)[1] for value in source_links if "|" in value)
    )
    detail_url = str(row["detail_url"])
    return AnnouncementRow(
        announcement_id=str(row["announcement_id"]),
        announce_time=str(row["announce_time"]),
        announcement_type=str(row["announcement_type"]),
        title=str(row["title"]),
        project_name=str(row["project_name"]),
        project_type=str(row["project_type"]),
        region=str(row["region"]),
        owner_name=str(row["owner_name"]),
        tender_name=str(row["tender_name"]),
        matched_keywords=keywords,
        detail_url=detail_url,
        fetched_at=str(row["fetched_at"]),
        is_match=bool(row["is_match"]),
        source=str(row["source"]),
        sources=sources or (str(row["source"]),),
        alternate_urls=tuple(url for url in urls if url != detail_url),
        canonical_group_id=str(row["canonical_group_id"]),
    )


def load_dashboard_snapshot(
    db_path: Path,
    filters: DashboardFilters,
    rules: DashboardFilterRules | None = None,
) -> DashboardSnapshot:
    actual_rules = _resolved_filter_rules(rules)
    where_sql, filter_params = _build_where(filters)
    eligible_cte, eligible_params = _business_eligible_groups_cte(actual_rules)

    def operation(connection: sqlite3.Connection) -> DashboardSnapshot:
        database_total = int(
            connection.execute("SELECT COUNT(DISTINCT canonical_group_id) AS total FROM announcements").fetchone()[
                "total"
            ]
        )
        rows = connection.execute(
            f"""
            WITH {eligible_cte}, filtered_groups AS (
                SELECT DISTINCT a.canonical_group_id
                FROM announcements a
                JOIN business_eligible_groups business_eligible
                  ON business_eligible.canonical_group_id=a.canonical_group_id
                WHERE {where_sql}
            ), ranked AS (
                SELECT a.*,
                       ROW_NUMBER() OVER (
                           PARTITION BY a.canonical_group_id
                           ORDER BY CASE a.source WHEN 'caac' THEN 0 ELSE 1 END,
                                    a.announcement_id
                       ) AS rn
                FROM announcements a
                JOIN filtered_groups e ON e.canonical_group_id=a.canonical_group_id
            )
            SELECT a.announcement_id, a.announce_time, a.announcement_type,
                   a.title, a.project_name, a.project_type, a.region,
                   a.owner_name, a.tender_name, a.detail_url, a.fetched_at,
                   a.is_match, a.source, a.canonical_group_id,
                   COALESCE((
                       SELECT GROUP_CONCAT(keyword, CHAR(31))
                       FROM (
                           SELECT DISTINCT match_row.keyword AS keyword
                           FROM announcement_matches match_row
                           JOIN announcements member
                             ON member.announcement_id=match_row.announcement_id
                           WHERE member.canonical_group_id=a.canonical_group_id
                           ORDER BY match_row.keyword
                       )
                   ), '') AS matched_keywords,
                   COALESCE((
                       SELECT GROUP_CONCAT(source_link, CHAR(31))
                       FROM (
                           SELECT DISTINCT member.source || '|' || member.detail_url AS source_link
                           FROM announcements member
                           WHERE member.canonical_group_id=a.canonical_group_id
                             AND member.is_match=1
                           ORDER BY CASE member.source WHEN 'caac' THEN 0 ELSE 1 END
                       )
                   ), '') AS source_links
            FROM ranked a
            WHERE a.rn=1
            ORDER BY a.announce_time DESC, a.announcement_id
            """,
            [*eligible_params, *filter_params],
        ).fetchall()
        announcements = tuple(_row_to_announcement(row) for row in rows)
        trend_counts = Counter(row.announce_time[:10] for row in announcements)
        keyword_counts = Counter(
            keyword for row in announcements for keyword in row.matched_keywords
        )
        region_counts = Counter(row.region or "未标注" for row in announcements)

        distinct_keywords = {
            keyword
            for announcement in announcements
            for keyword in announcement.matched_keywords
        }
        distinct_regions = {
            announcement.region or "未标注" for announcement in announcements
        }
        return DashboardSnapshot(
            metrics=DashboardMetrics(
                database_total=database_total,
                visible_total=len(announcements),
                visible_matched=sum(row.is_match for row in announcements),
                keyword_total=len(distinct_keywords),
                region_total=len(distinct_regions) if announcements else 0,
            ),
            announcements=announcements,
            trend=tuple(
                CountPoint(label, count) for label, count in sorted(trend_counts.items())
            ),
            keyword_counts=tuple(
                CountPoint(label, count)
                for label, count in sorted(
                    keyword_counts.items(), key=lambda item: (-item[1], item[0])
                )
            ),
            region_counts=tuple(
                CountPoint(label, count)
                for label, count in sorted(
                    region_counts.items(), key=lambda item: (-item[1], item[0])
                )
            ),
        )

    return _read_with_retry(db_path, operation)


def load_announcement_detail(
    db_path: Path,
    announcement_id: str,
) -> AnnouncementDetail | None:
    def operation(connection: sqlite3.Connection) -> AnnouncementDetail | None:
        row = connection.execute(
            """
            SELECT announcement_id, announce_time, announcement_type, title,
                   project_name, project_type, region, owner_name, tender_name,
                   detail_url, fetched_at, source, canonical_group_id,
                   relevance_reasons_json
            FROM announcements
            WHERE announcement_id = ?
            """,
            (announcement_id,),
        ).fetchone()
        if row is None:
            return None
        match_rows = connection.execute(
            """
            SELECT matches.keyword, matches.alias, matches.field, matches.snippet
            FROM announcement_matches matches
            JOIN announcements member
              ON member.announcement_id=matches.announcement_id
            WHERE member.canonical_group_id = ?
            ORDER BY matches.match_id
            """,
            (row["canonical_group_id"],),
        ).fetchall()
        link_rows = connection.execute(
            """
            SELECT source, detail_url FROM announcements
            WHERE canonical_group_id=? AND is_match=1
            ORDER BY CASE source WHEN 'caac' THEN 0 ELSE 1 END, announcement_id
            """,
            (row["canonical_group_id"],),
        ).fetchall()
        sources = tuple(dict.fromkeys(str(item["source"]) for item in link_rows))
        urls = tuple(dict.fromkeys(str(item["detail_url"]) for item in link_rows))
        reason_rows = connection.execute(
            """
            SELECT relevance_reasons_json FROM announcements
            WHERE canonical_group_id=? AND relevance_reasons_json!='[]'
            """,
            (row["canonical_group_id"],),
        ).fetchall()
        relevance_reasons = tuple(
            dict.fromkeys(
                reason
                for reason_row in reason_rows
                for reason in json.loads(str(reason_row["relevance_reasons_json"] or "[]"))
            )
        )
        return AnnouncementDetail(
            announcement_id=str(row["announcement_id"]),
            announce_time=str(row["announce_time"]),
            announcement_type=str(row["announcement_type"]),
            title=str(row["title"]),
            project_name=str(row["project_name"]),
            project_type=str(row["project_type"]),
            region=str(row["region"]),
            owner_name=str(row["owner_name"]),
            tender_name=str(row["tender_name"]),
            detail_url=str(row["detail_url"]),
            fetched_at=str(row["fetched_at"]),
            matches=tuple(
                MatchDetail(
                    keyword=str(match["keyword"]),
                    alias=str(match["alias"]),
                    field=str(match["field"]),
                    snippet=str(match["snippet"]),
                )
                for match in match_rows
            ),
            source=str(row["source"]),
            sources=sources or (str(row["source"]),),
            alternate_urls=tuple(url for url in urls if url != str(row["detail_url"])),
            relevance_reasons=relevance_reasons,
        )

    return _read_with_retry(db_path, operation)


def _parse_errors(value: str) -> tuple[int, str]:
    try:
        payload = json.loads(value or "[]")
    except json.JSONDecodeError:
        return 1, "运行错误信息格式无效"
    if not isinstance(payload, list):
        return 1, "运行错误信息格式无效"
    messages: list[str] = []
    for item in payload:
        if isinstance(item, dict) and item.get("error"):
            messages.append(str(item["error"]))
    return len(payload), "；".join(messages[:2])


def load_latest_run(db_path: Path) -> RunSummary | None:
    def operation(connection: sqlite3.Connection) -> RunSummary | None:
        row = connection.execute(
            """
            SELECT run_id, status, started_at, finished_at, errors_json
            FROM crawl_runs
            WHERE run_kind = 'sync'
            ORDER BY run_id DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            row = connection.execute(
                """
                SELECT run_id, status, started_at, finished_at, errors_json
                FROM crawl_runs
                ORDER BY run_id DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        return _run_summary_from_row(row)

    return _read_with_retry(db_path, operation)


def format_datetime(value: str, *, date_only: bool = False) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return value
    return parsed.strftime("%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M")


def is_allowed_detail_url(value: str) -> bool:
    return value.startswith(("https://zbtb.caac.gov.cn/", "https://zb.zhaobiao.cn/"))


def _run_summary_from_row(row: sqlite3.Row) -> RunSummary:
    error_count, error_summary = _parse_errors(str(row["errors_json"] or "[]"))
    status = str(row["status"])
    keys = set(row.keys())
    return RunSummary(
        run_id=int(row["run_id"]),
        status=status,
        status_label=RUN_STATUS_LABELS.get(status, status or "状态未知"),
        started_at=str(row["started_at"] or ""),
        finished_at=str(row["finished_at"] or ""),
        error_count=error_count,
        error_summary=error_summary,
        source=str(row["source"] or "caac") if "source" in keys else "caac",
    )
