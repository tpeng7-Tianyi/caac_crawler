from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .http_client import BASE_URL, CaacClient
from .matcher import match_payload
from .models import CrawlResult, KeywordRule, TenderRecord
from .storage import JsonlCache, atomic_write_json


CHINA_TZ = ZoneInfo("Asia/Shanghai")
CAAC_CORE_MATCH_FIELDS = (
    "listing.announcementName",
    "listing.projName",
    "listing.annoPubContent",
    "detail.*.proDesc",
    "detail.*.announceDescribe",
)
ANNOUNCEMENT_TYPES = {
    "new": "首次公告",
    "change": "公告变更",
    "again": "重新公告",
    "terminal": "终止公告",
}
PROJECT_TYPES = {
    "zcb": "总承包",
    "kc": "勘察",
    "sj": "设计",
    "sg": "施工",
    "jl": "监理",
    "hw": "货物",
    "qt": "其他",
}
REGIONS = {
    "HBDQGLJ": "华北地区",
    "DBDQGLJ": "东北地区",
    "HDDQGLJ": "华东地区",
    "ZNDQGLJ": "中南地区",
    "XNDQGLJ": "西南地区",
    "XBDQGLJ": "西北地区",
    "XJGLJ": "新疆",
}


def now_text() -> str:
    return datetime.now(CHINA_TZ).isoformat(timespec="seconds")


def normalize_time(value: Any) -> str:
    text = _text(value)
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=CHINA_TZ)
    return parsed.astimezone(CHINA_TZ).isoformat(timespec="seconds")


def _text(*values: Any) -> str:
    for value in values:
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def build_record(
    listing: dict[str, Any],
    detail: dict[str, Any],
    fetched_at: str,
    rules: list[KeywordRule],
) -> TenderRecord:
    announcement = detail.get("biddingAnnouncement") or {}
    scheme = detail.get("biddingScheme") or {}
    occurrences = match_payload(
        {"listing": listing, "detail": detail},
        rules,
        preferred_field_patterns=CAAC_CORE_MATCH_FIELDS,
    )
    matched_keywords = list(dict.fromkeys(item.keyword for item in occurrences))
    matched_fields = list(dict.fromkeys(item.field for item in occurrences))
    announcement_id = _text(announcement.get("id"), listing.get("id"))
    announce_type_code = _text(announcement.get("announceType"), listing.get("announceType"))
    project_type_code = _text(announcement.get("projType"), listing.get("projType"))
    region_code = _text(announcement.get("reglQuth"), listing.get("reglQuth"))
    return TenderRecord(
        announcement_id=announcement_id,
        announce_time=normalize_time(
            _text(announcement.get("announceTime"), listing.get("announceTime"))
        ),
        announcement_type=ANNOUNCEMENT_TYPES.get(announce_type_code, announce_type_code),
        title=_text(announcement.get("announcementName"), listing.get("announcementName")),
        project_name=_text(announcement.get("projName"), scheme.get("projName"), listing.get("projName")),
        project_type=PROJECT_TYPES.get(project_type_code, project_type_code),
        region=REGIONS.get(region_code, region_code),
        owner_name=_text(announcement.get("projOwnerName"), listing.get("projOwnerName")),
        tender_name=_text(announcement.get("tendName"), announcement.get("tendName1")),
        funds_source=_text(announcement.get("fundsSource"), listing.get("fundsSource")),
        matched_keywords=matched_keywords,
        matched_fields=matched_fields,
        match_occurrences=occurrences,
        detail_url=(
            f"{BASE_URL}/sys-content/initPage.html?url=zbgg_init&id={announcement_id}"
        ),
        fetched_at=normalize_time(fetched_at),
        raw_listing=listing,
        raw_detail=detail,
    )


def _make_record(
    listing: dict[str, Any],
    detail: dict[str, Any],
    fetched_at: str,
    rules: list[KeywordRule],
) -> TenderRecord | None:
    record = build_record(listing, detail, fetched_at, rules)
    return record if record.match_occurrences else None


def crawl(
    client: CaacClient,
    *,
    rules: list[KeywordRule],
    limit: int | None,
    days: int | None = None,
    cache_path: Path,
    checkpoint_path: Path,
    refresh_existing: bool = False,
) -> CrawlResult:
    started_at = now_text()
    cache = JsonlCache(cache_path).load()
    listings, site_total = client.fetch_announcements(limit=limit, days=days)
    scope_label = f"近 {days} 天" if days is not None else f"最新 {limit} 条"
    records: list[TenderRecord] = []
    errors: list[dict[str, Any]] = []
    fetched = 0
    cached = 0

    checkpoint: dict[str, Any] = {
        "status": "running",
        "started_at": started_at,
        "requested_limit": limit,
        "requested_days": days,
        "scope_label": scope_label,
        "site_total": site_total,
        "completed_ids": [],
        "failed_ids": [],
    }
    atomic_write_json(checkpoint_path, checkpoint)

    for index, listing in enumerate(listings, start=1):
        announcement_id = str(listing["id"])
        cached_item = None if refresh_existing else cache.get(announcement_id)
        if cached_item is not None:
            detail = cached_item["detail"]
            fetched_at = str(cached_item.get("fetched_at") or "")
            cached += 1
        else:
            try:
                detail = client.fetch_announcement_detail(announcement_id)
                fetched_at = now_text()
                cache.append(
                    {
                        "id": announcement_id,
                        "fetched_at": fetched_at,
                        "listing": listing,
                        "detail": detail,
                    }
                )
                fetched += 1
            except Exception as exc:
                error = {
                    "id": announcement_id,
                    "title": _text(listing.get("announcementName")),
                    "error": str(exc),
                }
                errors.append(error)
                checkpoint["failed_ids"].append(announcement_id)
                checkpoint["last_index"] = index
                checkpoint["updated_at"] = now_text()
                atomic_write_json(checkpoint_path, checkpoint)
                continue

        record = _make_record(listing, detail, fetched_at, rules)
        if record is not None:
            records.append(record)
        checkpoint["completed_ids"].append(announcement_id)
        checkpoint["last_index"] = index
        checkpoint["updated_at"] = now_text()
        atomic_write_json(checkpoint_path, checkpoint)

    records.sort(key=lambda record: record.announce_time, reverse=True)
    keyword_counts = Counter(
        keyword for record in records for keyword in record.matched_keywords
    )
    finished_at = now_text()
    stats: dict[str, Any] = {
        "requested_limit": limit,
        "requested_days": days,
        "scope_label": scope_label,
        "site_total": site_total,
        "scanned": len(listings),
        "fetched": fetched,
        "cached": cached,
        "matched": len(records),
        "failed": len(errors),
        "started_at": started_at,
        "finished_at": finished_at,
        "keyword_counts": dict(keyword_counts),
    }
    checkpoint.update(
        {
            "status": "completed_with_errors" if errors else "completed",
            "finished_at": finished_at,
            "stats": stats,
        }
    )
    atomic_write_json(checkpoint_path, checkpoint)
    return CrawlResult(records=records, stats=stats, errors=errors)
