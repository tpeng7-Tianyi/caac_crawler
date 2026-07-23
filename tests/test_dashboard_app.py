from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
from streamlit.testing.v1 import AppTest

from caac_tender_crawler.dashboard.app import (
    ALL_ANNOUNCEMENTS_DAYS,
    STYLE_PATH,
    TABLE_COLUMNS,
    UI_LOCALIZATION_SCRIPT,
    _csv_export_bytes,
    _exclude_hidden_announcements,
    _group_matches,
    _next_visible_announcement_id,
    _recent_date_range,
    _render_detail,
    _table_key,
    _table_scroll_storage_key,
)
from caac_tender_crawler.dashboard import app as dashboard_app
from caac_tender_crawler.dashboard.data import (
    AnnouncementDetail,
    MatchDetail,
    load_dashboard_metadata,
)
from test_dashboard_data import dashboard_db  # noqa: F401


ROOT_DIR = Path(__file__).resolve().parents[1]


def test_streamlit_dashboard_renders_and_filters(
    dashboard_db: Path,
    monkeypatch,
) -> None:
    class FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return cls(2026, 7, 14)

    monkeypatch.setattr(dashboard_app, "date", FixedDate)
    monkeypatch.setenv("CAAC_DB_PATH", str(dashboard_db))
    app = AppTest.from_file(
        str(ROOT_DIR / "streamlit_app.py"),
        default_timeout=20,
    ).run()

    assert not app.exception
    assert len(app.dataframe) == 1
    assert len(app.toggle) == 0
    assert len(app.get("vega_lite_chart")) == 3
    assert len(app.get("page_link")) == 2
    assert len(app.dataframe[0].value) == 1
    assert len(app.multiselect) == 5
    assert all(select.placeholder == " " for select in app.multiselect)
    assert app.date_input[0].value == (
        date(2026, 7, 12),
        date(2026, 7, 14),
    )
    assert any("导出全部" in button.label for button in app.get("download_button"))
    hide_button = next(button for button in app.button if button.label == "隐藏已选")
    assert hide_button.disabled
    assert any(button.label == "重置选中" for button in app.button)
    assert all(button.label != "重新读取" for button in app.button)
    assert all("切换视图" not in str(element.proto) for element in app.get("html"))
    assert any("topbar-meta" in str(element.proto) for element in app.get("html"))
    assert any(
        "初筛 2 条" in str(element.proto)
        and "业务可见 1 条" in str(element.proto)
        and "二次过滤 1 条" in str(element.proto)
        for element in app.get("html")
    )


def test_home_recent_range_uses_today_instead_of_latest_database_day(
    dashboard_db: Path,
) -> None:
    metadata = load_dashboard_metadata(dashboard_db)
    assert metadata.latest_date == date(2026, 7, 13)

    assert _recent_date_range(today=date(2026, 7, 17)) == (
        date(2026, 7, 15),
        date(2026, 7, 17),
    )
    assert ALL_ANNOUNCEMENTS_DAYS == 30
    assert _recent_date_range(days=ALL_ANNOUNCEMENTS_DAYS, today=date(2026, 7, 17)) == (
        date(2026, 6, 18),
        date(2026, 7, 17),
    )


def test_calendar_visible_labels_are_chinese() -> None:
    styles = STYLE_PATH.read_text(encoding="utf-8")

    assert 'content: "7月"' in styles
    assert '[alt="Monday"]::after' in styles
    assert 'content: "一"' in styles
    assert '[role="option"]:nth-child(1)::after' in styles
    assert '[role="option"]:nth-child(12)::after' in styles
    assert 'content: "12月"' in styles


def test_multiselect_select_all_label_is_chinese() -> None:
    assert "Select all" in UI_LOCALIZATION_SCRIPT
    assert "选择全部" in UI_LOCALIZATION_SCRIPT
    assert 'data-testid="stSelectboxVirtualDropdown"' in UI_LOCALIZATION_SCRIPT
    assert "MutationObserver" in UI_LOCALIZATION_SCRIPT


def test_sidebar_removes_streamlit_bottom_padding() -> None:
    styles = STYLE_PATH.read_text(encoding="utf-8")

    assert '[data-testid="stSidebarUserContent"]' in styles
    assert "padding-bottom: 0 !important;" in styles
    assert "margin-top: 0;" in styles
    assert "padding: 0.45rem 0;" in styles


def test_detail_title_and_project_values_share_the_same_start_column() -> None:
    styles = STYLE_PATH.read_text(encoding="utf-8")

    assert ".detail-title-line" in styles
    assert ".detail-project" in styles
    assert styles.count("grid-template-columns: 76px minmax(0, 1fr);") >= 2


def test_snippet_keyword_label_is_readable_without_internal_field_path() -> None:
    styles = STYLE_PATH.read_text(encoding="utf-8")

    assert ".snippet-keywords" in styles
    assert "font-size: 13px;" in styles


def test_csv_export_uses_visible_columns_and_utf8_bom() -> None:
    assert TABLE_COLUMNS[0] == "命中关键词"

    row = {column: f"值-{column}" for column in TABLE_COLUMNS}
    row["命中关键词"] = ["雷达", "机场", "民航"]
    frame = pd.DataFrame([{"announcement_id": "internal-id", **row}])

    payload = _csv_export_bytes(frame)

    assert payload.startswith(b"\xef\xbb\xbf")
    decoded = payload.decode("utf-8-sig")
    assert "announcement_id" not in decoded
    assert decoded.splitlines()[0] == ",".join(TABLE_COLUMNS)
    assert "值-标题" in decoded
    assert "雷达、机场、民航" in decoded
    assert "['雷达'" not in decoded


def test_table_scroll_storage_is_filter_and_page_scoped() -> None:
    from caac_tender_crawler.dashboard.data import DashboardFilters

    filters = DashboardFilters(search="机场")
    other_filters = DashboardFilters(search="雷达")
    scroll_key = _table_scroll_storage_key(filters, scope="all")

    assert scroll_key not in {
        _table_key(filters, scope="all", generation=0),
        _table_key(filters, scope="all", generation=1),
    }
    assert scroll_key != _table_scroll_storage_key(other_filters, scope="all")
    assert scroll_key != _table_scroll_storage_key(filters, scope="home")


def test_hide_selection_anchors_to_nearest_remaining_row() -> None:
    frame = pd.DataFrame(
        {"announcement_id": ["a", "b", "c", "d", "e"]}
    )

    assert _next_visible_announcement_id(frame, [1, 2]) == "d"
    assert _next_visible_announcement_id(frame, [3, 4]) == "c"
    assert _next_visible_announcement_id(frame, [0, 1, 2, 3, 4]) is None


def test_exclude_hidden_announcements_removes_only_frontend_rows() -> None:
    frame = pd.DataFrame(
        [
            {"announcement_id": "keep", "标题": "保留公告"},
            {"announcement_id": "hide", "标题": "无关公告"},
        ]
    )

    visible = _exclude_hidden_announcements(frame, {"hide"})

    assert visible["announcement_id"].tolist() == ["keep"]
    assert frame["announcement_id"].tolist() == ["keep", "hide"]


def test_detail_snippets_exclude_airport_and_civil_aviation_keywords(
    monkeypatch,
) -> None:
    detail = AnnouncementDetail(
        announcement_id="a1",
        announce_time="2026-07-16T09:00:00+08:00",
        announcement_type="首次公告",
        title="机场视频监控项目",
        project_name="民航机场视频监控建设",
        project_type="施工",
        region="华北地区",
        owner_name="项目业主",
        tender_name="招标人",
        detail_url="https://zbtb.caac.gov.cn/example",
        fetched_at="2026-07-16T09:30:00+08:00",
        matches=(
            MatchDetail("机场", "机场", "listing.title", "机场视频监控项目"),
            MatchDetail("视频监控", "视频监控", "listing.title", "机场视频监控项目"),
            MatchDetail("民航", "民航", "listing.project", "民航机场建设"),
        ),
        relevance_reasons=("强机构词:title:国际机场",),
    )

    groups = _group_matches(detail)

    assert groups == [
        {
            "snippet": "机场视频监控项目",
            "aliases": ["视频监控"],
            "keywords": ["视频监控"],
            "fields": ["listing.title"],
        }
    ]

    rendered: list[str] = []
    monkeypatch.setattr(
        "caac_tender_crawler.dashboard.app.st.html",
        rendered.append,
    )
    _render_detail(detail)

    detail_html = "".join(rendered)
    assert "视频监控" in detail_html
    assert "listing.title" not in detail_html
    assert "相关性依据" not in detail_html
    assert "强机构词:title:国际机场" not in detail_html
