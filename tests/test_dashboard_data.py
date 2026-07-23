from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import pytest

from caac_tender_crawler.dashboard import data as dashboard_data
from caac_tender_crawler.dashboard.data import (
    DashboardDataError,
    DashboardFilters,
    format_datetime,
    is_allowed_detail_url,
    load_announcement_detail,
    load_dashboard_metadata,
    load_dashboard_snapshot,
    load_latest_run,
)
from caac_tender_crawler.dashboard.highlight import render_highlighted_html
from caac_tender_crawler.models import MatchOccurrence, TenderRecord
from caac_tender_crawler.sqlite_storage import SQLiteStore


def make_record(
    announcement_id: str,
    *,
    announce_time: str,
    title: str,
    project_name: str,
    project_type: str,
    region: str,
    owner_name: str,
    tender_name: str,
    matches: list[MatchOccurrence],
) -> TenderRecord:
    return TenderRecord(
        announcement_id=announcement_id,
        announce_time=announce_time,
        announcement_type="首次公告",
        title=title,
        project_name=project_name,
        project_type=project_type,
        region=region,
        owner_name=owner_name,
        tender_name=tender_name,
        funds_source="自筹",
        matched_keywords=list(dict.fromkeys(match.keyword for match in matches)),
        matched_fields=list(dict.fromkeys(match.field for match in matches)),
        match_occurrences=matches,
        detail_url=(
            "https://zbtb.caac.gov.cn/sys-content/initPage.html"
            f"?url=zbgg_init&id={announcement_id}"
        ),
        fetched_at="2026-07-15T10:41:00+08:00",
        raw_listing={"id": announcement_id, "announcementName": title},
        raw_detail={"biddingAnnouncement": {"id": announcement_id}},
    )


@pytest.fixture
def dashboard_db(tmp_path: Path) -> Path:
    path = tmp_path / "dashboard.sqlite3"
    with SQLiteStore(path) as store:
        run_id = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:40:00+08:00",
            requested_days=7,
        )
        records = [
            make_record(
                "a1",
                announce_time="2026-07-14T09:00:00+08:00",
                title="华北机场民航项目",
                project_name="机场建设一期",
                project_type="施工",
                region="华北地区",
                owner_name="甲方机场集团",
                tender_name="甲方招标人",
                matches=[
                    MatchOccurrence(
                        "机场", "机场", "listing.announcementName", "华北机场民航项目"
                    ),
                    MatchOccurrence("机场", "机场", "listing.projName", "机场建设一期"),
                    MatchOccurrence(
                        "民航", "民航", "listing.announcementName", "华北机场民航项目"
                    ),
                ],
            ),
            make_record(
                "a2",
                announce_time="2026-07-13T09:00:00+08:00",
                title="机场视频监控设备采购",
                project_name="机场安防系统更新",
                project_type="货物",
                region="华东地区",
                owner_name="",
                tender_name="乙方招标人",
                matches=[
                    MatchOccurrence(
                        "机场",
                        "机场",
                        "listing.announcementName",
                        "机场视频监控设备采购",
                    ),
                    MatchOccurrence(
                        "视频监控",
                        "视频监控",
                        "detail.biddingAnnouncement.proDesc",
                        "采购视频监控设备",
                    )
                ],
            ),
            make_record(
                "a3",
                announce_time="2026-07-12T09:00:00+08:00",
                title="普通道路项目",
                project_name="道路建设",
                project_type="施工",
                region="中南地区",
                owner_name="第三业主",
                tender_name="第三招标人",
                matches=[],
            ),
        ]
        for record in records:
            store.upsert_announcement(
                record,
                run_id=run_id,
                observed_at="2026-07-15T10:41:00+08:00",
            )
        store.finish_run(
            run_id,
            status="completed",
            finished_at="2026-07-15T10:42:00+08:00",
            stats={"scanned": 3},
            errors=[],
            export_status="skipped",
        )
    return path


def test_metadata_and_default_snapshot_use_real_database_values(
    dashboard_db: Path,
) -> None:
    metadata = load_dashboard_metadata(dashboard_db)
    snapshot = load_dashboard_snapshot(dashboard_db, DashboardFilters())

    assert metadata.database_total == 3
    assert metadata.matched_total == 2
    assert metadata.business_visible_total == 1
    assert metadata.filtered_total == 1
    assert metadata.earliest_date == date(2026, 7, 13)
    assert metadata.latest_date == date(2026, 7, 13)
    assert metadata.options.keywords == ("机场", "视频监控")
    assert metadata.options.sources == ("caac",)
    assert [row.announcement_id for row in snapshot.announcements] == ["a2"]
    assert snapshot.metrics.database_total == 3
    assert snapshot.metrics.visible_total == 1
    assert snapshot.metrics.visible_matched == 1
    assert snapshot.metrics.keyword_total == 2
    assert snapshot.metrics.region_total == 1
    assert [(point.label, point.count) for point in snapshot.keyword_counts] == [
        ("机场", 1),
        ("视频监控", 1),
    ]


def test_filters_are_or_within_facets_and_and_across_facets(
    dashboard_db: Path,
) -> None:
    all_rows = load_dashboard_snapshot(
        dashboard_db,
        DashboardFilters(only_matches=False),
    )
    assert [row.announcement_id for row in all_rows.announcements] == ["a2"]

    keyword_rows = load_dashboard_snapshot(
        dashboard_db,
        DashboardFilters(keywords=("机场", "视频监控")),
    )
    assert {row.announcement_id for row in keyword_rows.announcements} == {"a2"}

    narrowed = load_dashboard_snapshot(
        dashboard_db,
        DashboardFilters(
            start_date=date(2026, 7, 13),
            end_date=date(2026, 7, 13),
            project_types=("货物",),
            search="乙方",
        ),
    )
    assert [row.announcement_id for row in narrowed.announcements] == ["a2"]

    source_rows = load_dashboard_snapshot(
        dashboard_db,
        DashboardFilters(sources=("caac",)),
    )
    assert len(source_rows.announcements) == 1


def test_business_filter_ignores_ancillary_fields_and_requires_anchor(
    tmp_path: Path,
) -> None:
    path = tmp_path / "business-filter.sqlite3"
    with SQLiteStore(path) as store:
        run_id = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:00:00+08:00",
            requested_days=7,
            source="caac",
        )
        records = [
            make_record(
                "ancillary",
                announce_time="2026-07-15T09:00:00+08:00",
                title="机场普通施工",
                project_name="机场施工",
                project_type="施工",
                region="北京",
                owner_name="机场集团",
                tender_name="机场集团",
                matches=[
                    MatchOccurrence(
                        "机场", "机场", "listing.announcementName", "机场普通施工"
                    ),
                    MatchOccurrence(
                        "视频监控",
                        "视频监控",
                        "listing.projApprNumber",
                        "视频监控审批编号",
                    ),
                ],
            ),
            make_record(
                "business-only",
                announce_time="2026-07-15T08:00:00+08:00",
                title="ADSB雷达系统",
                project_name="ADSB雷达系统",
                project_type="货物",
                region="北京",
                owner_name="",
                tender_name="",
                matches=[
                    MatchOccurrence(
                        "ADSB", "ADSB", "listing.announcementName", "ADSB雷达系统"
                    ),
                    MatchOccurrence(
                        "雷达", "雷达", "listing.projName", "ADSB雷达系统"
                    ),
                ],
            ),
            make_record(
                "qualified",
                announce_time="2026-07-15T07:00:00+08:00",
                title="机场视频监控系统",
                project_name="机场视频监控系统",
                project_type="货物",
                region="北京",
                owner_name="机场集团",
                tender_name="机场集团",
                matches=[
                    MatchOccurrence(
                        "机场", "机场", "listing.announcementName", "机场视频监控系统"
                    ),
                    MatchOccurrence(
                        "机场", "机场", "listing.projName", "机场视频监控系统"
                    ),
                    MatchOccurrence(
                        "视频监控",
                        "视频监控",
                        "detail.biddingAnnouncement.proDesc",
                        "视频监控系统",
                    ),
                ],
            ),
        ]
        for record in records:
            store.upsert_announcement(
                record, run_id=run_id, observed_at=record.fetched_at
            )

    snapshot = load_dashboard_snapshot(
        path, DashboardFilters(only_matches=False)
    )
    metadata = load_dashboard_metadata(path)

    assert [row.announcement_id for row in snapshot.announcements] == ["qualified"]
    assert metadata.matched_total == 3
    assert metadata.business_visible_total == 1
    assert metadata.filtered_total == 2


def test_detail_and_run_summary_are_loaded_read_only(dashboard_db: Path) -> None:
    before_count = sqlite3.connect(dashboard_db).execute(
        "SELECT COUNT(*) FROM announcements"
    ).fetchone()[0]
    detail = load_announcement_detail(dashboard_db, "a1")
    run = load_latest_run(dashboard_db)
    after_count = sqlite3.connect(dashboard_db).execute(
        "SELECT COUNT(*) FROM announcements"
    ).fetchone()[0]

    assert detail is not None
    assert detail.owner_name == "甲方机场集团"
    assert len(detail.matches) == 3
    assert run is not None
    assert run.status_label == "同步正常"
    assert run.error_count == 0
    assert before_count == after_count == 3


def test_cross_source_group_uses_caac_primary_and_keeps_source_filter(
    tmp_path: Path,
) -> None:
    path = tmp_path / "cross-source.sqlite3"
    with SQLiteStore(path) as store:
        caac_run = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:00:00+08:00",
            requested_days=7,
            source="caac",
        )
        caac = make_record(
            "caac-1",
            announce_time="2026-07-14T09:00:00+08:00",
            title="机场视频监控项目",
            project_name="机场视频监控项目",
            project_type="货物",
            region="北京",
            owner_name="机场集团",
            tender_name="机场集团",
            matches=[
                MatchOccurrence(
                    "机场",
                    "机场",
                    "listing.announcementName",
                    "机场视频监控项目",
                )
            ],
        )
        store.upsert_announcement(caac, run_id=caac_run, observed_at=caac.fetched_at)

        z_run = store.start_run(
            run_kind="sync",
            started_at="2026-07-15T10:01:00+08:00",
            requested_days=7,
            source="zhaobiao",
        )
        z_record = make_record(
            "zhaobiao:1",
            announce_time=caac.announce_time,
            title=caac.title,
            project_name=caac.project_name,
            project_type="",
            region="北京",
            owner_name="机场集团",
            tender_name="机场集团",
            matches=[MatchOccurrence("视频监控", "视频监控", "body", "视频监控")],
        )
        z_record.source = "zhaobiao"
        z_record.external_id = "1"
        z_record.detail_url = "https://zb.zhaobiao.cn/bidding_v_demo.html"
        store.upsert_announcement(z_record, run_id=z_run, observed_at=z_record.fetched_at)

    snapshot = load_dashboard_snapshot(path, DashboardFilters())
    assert len(snapshot.announcements) == 1
    assert snapshot.announcements[0].source == "caac"
    assert snapshot.announcements[0].sources == ("caac", "zhaobiao")
    assert snapshot.announcements[0].alternate_urls == (z_record.detail_url,)

    filtered = load_dashboard_snapshot(
        path, DashboardFilters(sources=("zhaobiao",))
    )
    assert len(filtered.announcements) == 1
    assert filtered.announcements[0].source == "caac"


def test_missing_database_and_schema_have_actionable_errors(tmp_path: Path) -> None:
    with pytest.raises(DashboardDataError, match="数据库不存在"):
        load_dashboard_metadata(tmp_path / "missing.sqlite3")

    empty_db = tmp_path / "empty.sqlite3"
    sqlite3.connect(empty_db).close()
    with pytest.raises(DashboardDataError, match="缺少必要数据表"):
        load_dashboard_metadata(empty_db)


def test_locked_database_retries_once(
    monkeypatch: pytest.MonkeyPatch,
    dashboard_db: Path,
) -> None:
    calls = 0

    def locked(_: Path) -> sqlite3.Connection:
        nonlocal calls
        calls += 1
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(dashboard_data, "_connect_readonly", locked)
    monkeypatch.setattr(dashboard_data.time, "sleep", lambda _: None)
    with pytest.raises(DashboardDataError, match="database is locked"):
        load_dashboard_metadata(dashboard_db)
    assert calls == 2


def test_keyword_highlighting_handles_alias_variants_and_escapes_html() -> None:
    rendered = render_highlighted_html(
        "A-CDM 与 ADS B <script>alert(1)</script> 民航机场",
        ["ACDM", "ADSB", "机场"],
    )

    assert '<mark class="keyword-hit">A-CDM</mark>' in rendered
    assert '<mark class="keyword-hit">ADS B</mark>' in rendered
    assert '<mark class="keyword-hit">机场</mark>' in rendered
    assert "<script>" not in rendered


def test_formatting_and_detail_url_guard() -> None:
    assert format_datetime("2026-07-15T10:41:00+08:00") == "2026-07-15 10:41"
    assert format_datetime("not-a-date") == "not-a-date"
    assert is_allowed_detail_url("https://zbtb.caac.gov.cn/path") is True
    assert is_allowed_detail_url("https://example.com/path") is False
