from __future__ import annotations

import hashlib
import html
import json
import os
from collections import OrderedDict
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

from .data import (
    AnnouncementDetail,
    DashboardDataError,
    DashboardFilters,
    DashboardMetadata,
    DashboardSnapshot,
    RunSummary,
    database_change_token,
    format_datetime,
    is_allowed_detail_url,
    load_announcement_detail,
    load_dashboard_metadata,
    load_dashboard_snapshot,
    load_latest_run,
)
from .highlight import render_highlighted_html


ROOT_DIR = Path(__file__).resolve().parents[3]
DEFAULT_DB_PATH = ROOT_DIR / "data" / "caac_tenders.sqlite3"
STYLE_PATH = Path(__file__).with_name("styles.css")
CHART_COLOR = "#0B6488"
RECENT_DAYS = 3
ALL_ANNOUNCEMENTS_DAYS = 30
TABLE_COLUMNS = [
    "命中关键词",
    "来源",
    "发布日期",
    "公告类型",
    "标题",
    "项目名称",
    "类型",
    "所属地区",
    "项目业主",
    "招标人",
    "详情链接",
    "抓取时间",
]
SELECTED_ANNOUNCEMENT_KEY = "dashboard_selected_announcement_id"
HIDDEN_ANNOUNCEMENT_IDS_KEY = "dashboard_hidden_announcement_ids"
DETAIL_SNIPPET_EXCLUDED_KEYWORDS = frozenset({"机场", "民航"})
FILTER_STATE_SUFFIXES = (
    "search",
    "dates",
    "keywords",
    "announcement_types",
    "project_types",
    "regions",
    "sources",
)
UI_LOCALIZATION_SCRIPT = """
<script>
  (() => {
    const localizeSelectAll = () => {
      document
        .querySelectorAll(
          '[data-testid="stSelectboxVirtualDropdown"] [role="option"]'
        )
        .forEach((option) => {
          const target = option.querySelector(
            '[data-testid="stTooltipHoverTarget"]'
          );
          if (!target || target.textContent.trim() !== 'Select all') return;
          const label = target.querySelector('div > div');
          if (label) label.textContent = '选择全部';
        });
    };

    if (window.__caacUiLocalizationObserver) {
      window.__caacUiLocalizationObserver.disconnect();
    }
    const observer = new MutationObserver(localizeSelectAll);
    observer.observe(document.body, { childList: true, subtree: true });
    window.__caacUiLocalizationObserver = observer;
    localizeSelectAll();
  })();
</script>
"""


@st.cache_data(ttl=60, show_spinner=False)
def _cached_metadata(
    db_path: str,
    _change_token: tuple[tuple[str, int, int], ...],
) -> DashboardMetadata:
    return load_dashboard_metadata(Path(db_path))


@st.cache_data(ttl=60, show_spinner=False)
def _cached_snapshot(
    db_path: str,
    filters: DashboardFilters,
    _change_token: tuple[tuple[str, int, int], ...],
) -> DashboardSnapshot:
    return load_dashboard_snapshot(Path(db_path), filters)


@st.cache_data(ttl=60, show_spinner=False)
def _cached_detail(
    db_path: str,
    announcement_id: str,
    _change_token: tuple[tuple[str, int, int], ...],
) -> AnnouncementDetail | None:
    return load_announcement_detail(Path(db_path), announcement_id)


@st.cache_data(ttl=60, show_spinner=False)
def _cached_latest_run(
    db_path: str,
    _change_token: tuple[tuple[str, int, int], ...],
) -> RunSummary | None:
    return load_latest_run(Path(db_path))


def _resolved_database_path() -> Path:
    configured = os.environ.get("CAAC_DB_PATH")
    return Path(configured).expanduser() if configured else DEFAULT_DB_PATH


def _default_date_range(metadata: DashboardMetadata) -> tuple[date, date]:
    today = date.today()
    return (
        metadata.earliest_date or metadata.latest_date or today,
        metadata.latest_date or metadata.earliest_date or today,
    )


def _recent_date_range(
    *,
    days: int = RECENT_DAYS,
    today: date | None = None,
) -> tuple[date, date]:
    """Return a rolling calendar-day range ending today."""
    end = today or date.today()
    return end - timedelta(days=days - 1), end


def _filter_key(scope: str, suffix: str) -> str:
    return f"dashboard_{scope}_{suffix}"


def _filter_defaults(default_dates: tuple[date, date]) -> dict[str, object]:
    return {
        "search": "",
        "dates": default_dates,
        "keywords": [],
        "announcement_types": [],
        "project_types": [],
        "regions": [],
        "sources": [],
    }


def _initialize_filter_state(
    scope: str,
    default_dates: tuple[date, date],
) -> None:
    defaults = _filter_defaults(default_dates)
    for suffix, value in defaults.items():
        key = _filter_key(scope, suffix)
        if key not in st.session_state:
            st.session_state[key] = value


def _reset_filters(
    scope: str,
    default_dates: tuple[date, date],
) -> None:
    defaults = _filter_defaults(default_dates)
    for suffix in FILTER_STATE_SUFFIXES:
        st.session_state[_filter_key(scope, suffix)] = defaults[suffix]


def _normalize_date_selection(value: object) -> tuple[date | None, date | None]:
    if isinstance(value, date):
        return value, value
    if isinstance(value, (tuple, list)):
        if len(value) == 2 and all(isinstance(item, date) for item in value):
            return value[0], value[1]
        if len(value) == 1 and isinstance(value[0], date):
            return value[0], value[0]
    return None, None


def _render_topbar(
    metadata: DashboardMetadata | None,
    latest_run: RunSummary | None,
) -> None:
    title_col, metadata_col = st.columns([6.5, 3.75], vertical_alignment="center")
    with title_col:
        st.html('<h1 class="dashboard-title">民航招标公告看板</h1>')
    source_names = {"caac": "CAAC", "zhaobiao": "中国招标网"}
    if metadata and metadata.source_runs:
        status_label = " · ".join(
            f"{source_names.get(run.source, run.source)} {run.status_label}"
            for run in metadata.source_runs
        )
    else:
        status_label = latest_run.status_label if latest_run else "暂无运行记录"
    status = latest_run.status if latest_run else "unknown"
    status_class = {
        "completed": "status-success",
        "partial": "status-warning",
        "failed": "status-error",
        "running": "status-running",
    }.get(status, "status-muted")
    latest = format_datetime(metadata.latest_fetched_at) if metadata else "—"
    with metadata_col:
        st.html(
            '<div class="topbar-meta">'
            '<div class="sync-status">'
            f'<span class="status-dot {status_class}"></span>'
            f"<span>{html.escape(status_label)}</span>"
            "</div>"
            '<div class="last-fetched">'
            '<span class="last-fetched-label">最近抓取</span>'
            f"<span>{html.escape(latest)}</span>"
            "</div>"
            "</div>"
        )
    if metadata is not None:
        st.html(
            '<div class="business-filter-summary">'
            '<span class="business-filter-rule">'
            "展示规则：核心业务字段至少命中 1 个机场/民航锚点和 1 个业务关键词"
            "</span>"
            '<span class="business-filter-counts">'
            f"初筛 {metadata.matched_total} 条 · "
            f"业务可见 {metadata.business_visible_total} 条 · "
            f"二次过滤 {metadata.filtered_total} 条"
            "</span>"
            "</div>"
        )
    st.html('<div class="topbar-rule"></div>')


def _render_page_navigation(
    pages: Mapping[str, Any],
) -> None:
    st.html(
        '<div class="sidebar-navigation-heading">'
        '<span>页面导航</span>'
        "</div>"
    )
    st.page_link(
        pages["home"],
        label="首页 · 近三日",
        icon=":material/home:",
        use_container_width=True,
    )
    st.page_link(
        pages["all"],
        label="全部公告",
        icon=":material/table_rows:",
        use_container_width=True,
    )


def _render_sidebar_footnote() -> None:
    st.html(
        '<div class="sidebar-footnote">'
        "页面只读 SQLite；业务筛选和手动隐藏都不会触发爬虫或修改公告。"
        "</div>"
    )


def _render_sidebar(
    metadata: DashboardMetadata,
    *,
    scope: str,
    pages: Mapping[str, Any],
    minimum: date,
    maximum: date,
    default_dates: tuple[date, date],
    only_matches_default: bool,
) -> DashboardFilters:
    _initialize_filter_state(scope, default_dates)
    with st.sidebar:
        st.html('<h2 class="sidebar-title">筛选</h2>')
        search = st.text_input(
            "搜索",
            placeholder="搜索标题、项目、业主或招标人",
            key=_filter_key(scope, "search"),
            label_visibility="collapsed",
        )
        selected_dates = st.date_input(
            "发布日期",
            min_value=minimum,
            max_value=maximum,
            key=_filter_key(scope, "dates"),
            format="YYYY-MM-DD",
        )
        sources = st.multiselect(
            "数据来源",
            metadata.options.sources,
            format_func=lambda value: {
                "caac": "CAAC 民航招标网",
                "zhaobiao": "中国招标网",
            }.get(value, value),
            placeholder="",
            key=_filter_key(scope, "sources"),
        )
        keywords = st.multiselect(
            "命中关键词",
            metadata.options.keywords,
            placeholder="",
            key=_filter_key(scope, "keywords"),
        )
        announcement_types = st.multiselect(
            "公告类型",
            metadata.options.announcement_types,
            placeholder="",
            key=_filter_key(scope, "announcement_types"),
        )
        project_types = st.multiselect(
            "项目类型",
            metadata.options.project_types,
            placeholder="",
            key=_filter_key(scope, "project_types"),
        )
        regions = st.multiselect(
            "所属地区",
            metadata.options.regions,
            placeholder="",
            key=_filter_key(scope, "regions"),
        )
        st.button(
            "重置筛选",
            key=_filter_key(scope, "reset"),
            on_click=_reset_filters,
            args=(scope, default_dates),
            type="tertiary",
        )
        _render_page_navigation(pages)
        _render_sidebar_footnote()
    start_date, end_date = _normalize_date_selection(selected_dates)
    return DashboardFilters(
        search=search,
        start_date=start_date,
        end_date=end_date,
        keywords=tuple(keywords),
        announcement_types=tuple(announcement_types),
        project_types=tuple(project_types),
        regions=tuple(regions),
        sources=tuple(sources),
        only_matches=only_matches_default,
    )


def _render_metrics(
    snapshot: DashboardSnapshot,
    *,
    date_range: tuple[date, date],
    first_metric_label: str,
    first_metric_value: int,
) -> None:
    start, end = (value.isoformat() for value in date_range)
    values = (
        (first_metric_label, first_metric_value),
        ("命中公告", snapshot.metrics.visible_matched),
        ("命中关键词", snapshot.metrics.keyword_total),
        ("涉及地区", snapshot.metrics.region_total),
    )
    metric_html = "".join(
        '<div class="metric-item">'
        f'<div class="metric-label">{label}</div>'
        f'<div class="metric-value">{value}</div>'
        "</div>"
        for label, value in values
    )
    st.html(
        '<section class="metrics-strip">'
        f"{metric_html}"
        '<div class="metric-item metric-range">'
        '<div class="metric-label">数据范围</div>'
        f'<div class="metric-range-value">{start} 至 {end}</div>'
        "</div>"
        "</section>"
    )


def _base_chart(chart: alt.Chart) -> alt.Chart:
    return (
        chart.configure_view(stroke=None)
        .configure_axis(
            labelColor="#111111",
            labelFontSize=11,
            titleColor="#111111",
            titleFontSize=11,
            gridColor="#E5E7EB",
            gridDash=[2, 3],
            domainColor="#D0D5DD",
            tickColor="#D0D5DD",
        )
    )


def _trend_chart(snapshot: DashboardSnapshot) -> alt.Chart:
    frame = pd.DataFrame(
        {"日期": [point.label for point in snapshot.trend], "公告数": [point.count for point in snapshot.trend]}
    )
    frame["日期"] = pd.to_datetime(frame["日期"])
    line = (
        alt.Chart(frame)
        .mark_line(color=CHART_COLOR, strokeWidth=2)
        .encode(
            x=alt.X(
                "日期:T",
                title=None,
                axis=alt.Axis(format="%m-%d", labelAngle=0, tickCount=6),
            ),
            y=alt.Y("公告数:Q", title=None, axis=alt.Axis(tickMinStep=1)),
            tooltip=[alt.Tooltip("日期:T", format="%Y-%m-%d"), "公告数:Q"],
        )
        .properties(height=172)
    )
    return _base_chart(line)


def _horizontal_bar_chart(points: tuple, *, limit: int) -> alt.Chart:
    selected = points[:limit]
    frame = pd.DataFrame(
        {"名称": [point.label for point in selected], "公告数": [point.count for point in selected]}
    )
    sort_order = [point.label for point in selected]
    base = alt.Chart(frame).encode(
        y=alt.Y(
            "名称:N",
            title=None,
            sort=sort_order,
            axis=alt.Axis(labelLimit=86, ticks=False, domain=False),
        ),
        x=alt.X("公告数:Q", title=None, axis=alt.Axis(tickMinStep=1)),
    )
    bars = base.mark_bar(color=CHART_COLOR, size=16)
    labels = base.mark_text(
        align="left",
        baseline="middle",
        dx=6,
        color="#111111",
        fontSize=11,
    ).encode(text="公告数:Q")
    return _base_chart((bars + labels).properties(height=172))


def _render_charts(snapshot: DashboardSnapshot) -> None:
    if not snapshot.announcements:
        st.html(
            '<div class="empty-state">当前筛选条件下没有公告，请调整筛选条件。</div>'
        )
        return
    columns = st.columns(3, gap="small")
    chart_specs = (
        ("发布日期趋势", _trend_chart(snapshot)),
        ("关键词排行", _horizontal_bar_chart(snapshot.keyword_counts, limit=5)),
        ("地区分布", _horizontal_bar_chart(snapshot.region_counts, limit=7)),
    )
    for column, (title, chart) in zip(columns, chart_specs, strict=True):
        with column:
            st.html(f'<h3 class="chart-title">{title}</h3>')
            st.altair_chart(chart, width="stretch", theme=None)
    st.html('<div class="section-rule"></div>')


def _announcement_dataframe(snapshot: DashboardSnapshot) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "announcement_id": row.announcement_id,
                "来源": " / ".join(
                    "CAAC" if source == "caac" else "中国招标网"
                    for source in row.sources
                ),
                "发布日期": format_datetime(row.announce_time, date_only=True),
                "公告类型": row.announcement_type or "—",
                "标题": row.title or "—",
                "项目名称": row.project_name or "—",
                "类型": row.project_type or "—",
                "所属地区": row.region or "—",
                "项目业主": row.owner_name or "—",
                "招标人": row.tender_name or "—",
                "命中关键词": list(row.matched_keywords),
                "详情链接": row.detail_url if is_allowed_detail_url(row.detail_url) else "",
                "抓取时间": format_datetime(row.fetched_at),
            }
            for row in snapshot.announcements
        ]
    )


def _table_selection_generation_key(scope: str) -> str:
    return f"dashboard_{scope}_table_selection_generation"


def _table_reset_anchor_key(scope: str) -> str:
    return f"dashboard_{scope}_table_reset_anchor_id"


def _table_scroll_storage_key(filters: DashboardFilters, *, scope: str) -> str:
    digest = hashlib.sha1(repr(filters).encode("utf-8")).hexdigest()[:12]
    return f"announcement_table_scroll_{scope}_{digest}"


def _table_key(
    filters: DashboardFilters,
    *,
    scope: str,
    generation: int = 0,
) -> str:
    digest = hashlib.sha1(repr(filters).encode("utf-8")).hexdigest()[:12]
    return f"announcement_table_{scope}_{digest}_{generation}"


def _reset_table_selection(scope: str, anchor_id: str | None = None) -> None:
    key = _table_selection_generation_key(scope)
    current = int(st.session_state.get(key, 0))
    st.session_state[key] = current + 1
    if anchor_id:
        st.session_state[_table_reset_anchor_key(scope)] = anchor_id


def _render_table_scroll_keeper(
    storage_key: str,
    *,
    fallback_row: int | None = None,
) -> None:
    """Persist a Glide dataframe viewport across Streamlit widget remounts."""
    fallback = "null" if fallback_row is None else str(fallback_row)
    script = f"""
    <script>
      (() => {{
        const host = window;
        const storageKey = {json.dumps(storage_key)};
        const fallbackRow = {fallback};
        const rowHeight = 52;
        const headerHeight = 36;
        const state = host.__caacTenderTableScroll ||= {{}};

        const connect = () => {{
          const tables = host.document.querySelectorAll('[data-testid="stDataFrame"]');
          if (tables.length !== 1) return false;
          const scroller = tables[0].querySelector('.dvn-scroller');
          if (!scroller || scroller.scrollHeight <= scroller.clientHeight) return false;

          const saved = state[storageKey];
          if (saved) {{
            scroller.scrollTop = saved.top;
            scroller.scrollLeft = saved.left;
          }} else if (fallbackRow !== null) {{
            const centered = headerHeight + fallbackRow * rowHeight
              - (scroller.clientHeight - rowHeight) / 2;
            scroller.scrollTop = Math.max(0, centered);
          }}

          if (scroller.__caacScrollKeeper) {{
            scroller.removeEventListener('scroll', scroller.__caacScrollKeeper);
          }}
          const remember = () => {{
            state[storageKey] = {{
              top: scroller.scrollTop,
              left: scroller.scrollLeft,
            }};
          }};
          scroller.__caacScrollKeeper = remember;
          scroller.addEventListener('scroll', remember, {{ passive: true }});
          remember();
          return true;
        }};

        let attempts = 0;
        const retry = () => {{
          if (connect() || attempts++ >= 20) return;
          host.requestAnimationFrame(retry);
        }};
        retry();
      }})();
    </script>
    """
    st.html(script, unsafe_allow_javascript=True)


def _hidden_announcement_ids() -> set[str]:
    value = st.session_state.get(HIDDEN_ANNOUNCEMENT_IDS_KEY, ())
    if not isinstance(value, (list, tuple, set, frozenset)):
        return set()
    return {str(item) for item in value if str(item)}


def _hide_announcements(
    scope: str,
    announcement_ids: tuple[str, ...],
    anchor_id: str | None = None,
) -> None:
    hidden_ids = _hidden_announcement_ids()
    hidden_ids.update(str(item) for item in announcement_ids if str(item))
    st.session_state[HIDDEN_ANNOUNCEMENT_IDS_KEY] = tuple(sorted(hidden_ids))
    st.session_state.pop(SELECTED_ANNOUNCEMENT_KEY, None)
    for table_scope in ("home", "all"):
        _reset_table_selection(
            table_scope,
            anchor_id if table_scope == scope else None,
        )


def _restore_hidden_announcements(
    scope: str,
    anchor_id: str | None = None,
) -> None:
    st.session_state[HIDDEN_ANNOUNCEMENT_IDS_KEY] = ()
    st.session_state.pop(SELECTED_ANNOUNCEMENT_KEY, None)
    for table_scope in ("home", "all"):
        _reset_table_selection(
            table_scope,
            anchor_id if table_scope == scope else None,
        )


def _exclude_hidden_announcements(
    frame: pd.DataFrame,
    hidden_ids: set[str],
) -> pd.DataFrame:
    if frame.empty or not hidden_ids:
        return frame
    visible = frame.loc[
        ~frame["announcement_id"].astype(str).isin(hidden_ids)
    ]
    return visible.reset_index(drop=True)


def _next_visible_announcement_id(
    frame: pd.DataFrame,
    selected_rows: list[int],
) -> str | None:
    """Return the closest remaining row at or below the first selection."""
    if frame.empty or not selected_rows:
        return None
    selected_set = set(selected_rows)
    first_selected = min(selected_rows)
    remaining = [index for index in range(len(frame)) if index not in selected_set]
    if not remaining:
        return None
    anchor_index = next(
        (index for index in remaining if index >= first_selected),
        remaining[-1],
    )
    return str(frame.iloc[anchor_index]["announcement_id"])


def _csv_export_bytes(frame: pd.DataFrame) -> bytes:
    """Return an Excel-friendly UTF-8 CSV without internal dashboard columns."""
    export_frame = frame.loc[:, TABLE_COLUMNS].copy()
    export_frame["命中关键词"] = export_frame["命中关键词"].map(
        lambda value: "、".join(str(item) for item in value)
        if isinstance(value, (list, tuple))
        else value
    )
    csv_text = export_frame.to_csv(index=False, lineterminator="\n")
    return b"\xef\xbb\xbf" + csv_text.encode("utf-8")


def _render_table(
    snapshot: DashboardSnapshot,
    filters: DashboardFilters,
    *,
    scope: str,
    heading: str,
) -> str | None:
    reset_anchor = st.session_state.pop(_table_reset_anchor_key(scope), None)
    current_detail_anchor = st.session_state.get(SELECTED_ANNOUNCEMENT_KEY)
    hidden_ids = _hidden_announcement_ids()
    frame = _exclude_hidden_announcements(
        _announcement_dataframe(snapshot),
        hidden_ids,
    )
    heading_col, actions_col = st.columns(
        [4.6, 1.4],
        vertical_alignment="center",
    )
    with heading_col:
        st.html(
            '<div class="table-heading">'
            f"<h2>{html.escape(heading)}</h2>"
            f'<span class="table-count">· {len(frame)} 条</span>'
            "</div>"
        )
    with actions_col:
        actions_placeholder = st.empty()

    if frame.empty:
        with actions_placeholder.container(
            horizontal=True,
            horizontal_alignment="right",
            vertical_alignment="center",
        ):
            st.button(
                f"恢复隐藏 {len(hidden_ids)} 条",
                key=f"dashboard_{scope}_restore_hidden_empty",
                on_click=_restore_hidden_announcements,
                args=(scope, current_detail_anchor),
                disabled=not hidden_ids,
                help="恢复当前浏览会话中隐藏的全部公告。",
            )
        message = (
            "当前筛选结果已全部隐藏，可点击右上角恢复。"
            if snapshot.announcements and hidden_ids
            else "当前筛选条件下没有公告，请调整筛选条件。"
        )
        st.html(f'<div class="empty-state">{message}</div>')
        return None

    keyword_options = sorted(
        {
            keyword
            for values in frame["命中关键词"]
            if isinstance(values, list)
            for keyword in values
        }
    )
    generation = int(
        st.session_state.get(_table_selection_generation_key(scope), 0)
    )
    table_key = _table_key(filters, scope=scope, generation=generation)
    table_event = st.dataframe(
        frame,
        column_order=TABLE_COLUMNS,
        column_config={
            "发布日期": st.column_config.TextColumn(width="small"),
            "来源": st.column_config.TextColumn(width="medium"),
            "公告类型": st.column_config.TextColumn(width="small"),
            "标题": st.column_config.TextColumn(width="large"),
            "项目名称": st.column_config.TextColumn(width="large"),
            "类型": st.column_config.TextColumn(width="small"),
            "所属地区": st.column_config.TextColumn(width="small"),
            "项目业主": st.column_config.TextColumn(width="medium"),
            "招标人": st.column_config.TextColumn(width="medium"),
            "命中关键词": st.column_config.MultiselectColumn(
                width=230,
                options=keyword_options,
                color="#FEF0B8",
            ),
            "详情链接": st.column_config.LinkColumn(
                width="small",
                display_text="查看原文 ↗",
            ),
            "抓取时间": st.column_config.TextColumn(width="small"),
        },
        hide_index=True,
        width="stretch",
        height=min(430, max(260, 56 + len(frame) * 52)),
        row_height=52,
        key=table_key,
        on_select="rerun",
        selection_mode="multi-row",
        placeholder="—",
    )
    selected = [
        row_index
        for row_index in table_event.selection.rows
        if 0 <= row_index < len(frame)
    ]
    selected_ids = tuple(
        str(frame.iloc[row_index]["announcement_id"])
        for row_index in selected
    )
    hide_anchor_id = _next_visible_announcement_id(frame, selected)
    reset_anchor_row = None
    if reset_anchor:
        matching_rows = frame.index[
            frame["announcement_id"].astype(str) == str(reset_anchor)
        ].tolist()
        if matching_rows:
            reset_anchor_row = int(matching_rows[0])
    restore_anchor_id = (
        str(frame.iloc[reset_anchor_row]["announcement_id"])
        if reset_anchor_row is not None
        else current_detail_anchor
    )
    _render_table_scroll_keeper(
        _table_scroll_storage_key(filters, scope=scope),
        fallback_row=reset_anchor_row,
    )
    with actions_placeholder.container(
        horizontal=True,
        horizontal_alignment="right",
        vertical_alignment="center",
    ):
        st.button(
            f"隐藏已选 {len(selected)} 条" if selected else "隐藏已选",
            key=f"{table_key}_hide_selection",
            on_click=_hide_announcements,
            args=(scope, selected_ids, hide_anchor_id),
            disabled=not selected,
            help="仅在当前浏览会话中隐藏，不会删除或修改数据库记录。",
        )
        if hidden_ids:
            st.button(
                f"恢复隐藏 {len(hidden_ids)} 条",
                key=f"{table_key}_restore_hidden",
                on_click=_restore_hidden_announcements,
                args=(scope, restore_anchor_id),
                help="恢复当前浏览会话中隐藏的全部公告。",
            )
    export_frame = frame.iloc[selected] if selected else frame
    selection_note = (
        f"已选择 {len(selected)} 条；导出所选公告，详情显示第一条已选公告。"
        if selected
        else f"未勾选时导出当前筛选的全部 {len(frame)} 条；可勾选多条批量导出。"
    )
    note_col, reset_col, export_col = st.columns(
        [4.2, 0.9, 1.35],
        vertical_alignment="center",
    )
    with note_col:
        st.html(f'<div class="table-export-note">{selection_note}</div>')
    with reset_col:
        st.button(
            "重置选中",
            key=f"{table_key}_reset_selection",
            on_click=_reset_table_selection,
            args=(scope, selected_ids[0] if selected_ids else None),
            disabled=not selected,
            use_container_width=True,
        )
    with export_col:
        export_label = (
            f"导出已选 {len(selected)} 条 CSV"
            if selected
            else f"导出全部 {len(frame)} 条 CSV"
        )
        st.download_button(
            export_label,
            data=_csv_export_bytes(export_frame),
            file_name=f"民航招标公告_{date.today().isoformat()}.csv",
            mime="text/csv;charset=utf-8",
            key=f"{table_key}_export_{len(selected)}",
            use_container_width=True,
        )

    if selected:
        selected_id = str(frame.iloc[selected[0]]["announcement_id"])
    elif reset_anchor_row is not None:
        selected_id = str(frame.iloc[reset_anchor_row]["announcement_id"])
    else:
        selected_id = str(frame.iloc[0]["announcement_id"])
    st.session_state[SELECTED_ANNOUNCEMENT_KEY] = selected_id
    return selected_id


def _group_matches(detail: AnnouncementDetail) -> list[dict[str, object]]:
    grouped: OrderedDict[str, dict[str, object]] = OrderedDict()
    for match in detail.matches:
        if match.keyword in DETAIL_SNIPPET_EXCLUDED_KEYWORDS:
            continue
        item = grouped.setdefault(
            match.snippet,
            {"aliases": [], "keywords": [], "fields": []},
        )
        for key, value in (
            ("aliases", match.alias),
            ("keywords", match.keyword),
            ("fields", match.field),
        ):
            values = item[key]
            if isinstance(values, list) and value not in values:
                values.append(value)
    return [{"snippet": snippet, **values} for snippet, values in grouped.items()]


def _detail_field(label: str, value: str) -> str:
    return (
        '<div class="detail-field">'
        f'<span class="detail-label">{html.escape(label)}</span>'
        f'<span class="detail-value">{html.escape(value or "—")}</span>'
        "</div>"
    )


def _render_detail(detail: AnnouncementDetail) -> None:
    source_label = " / ".join(
        "CAAC" if source == "caac" else "中国招标网" for source in detail.sources
    )
    primary_fields = (
        ("数据来源", source_label),
        ("公告类型", detail.announcement_type),
        ("项目类型", detail.project_type),
        ("所属地区", detail.region),
        ("项目业主", detail.owner_name),
    )
    secondary_fields = (
        ("招标人", detail.tender_name),
        ("发布日期", format_datetime(detail.announce_time)),
        ("抓取时间", format_datetime(detail.fetched_at)),
    )
    groups = _group_matches(detail)
    if not groups:
        snippets = (
            '<div class="empty-snippet">'
            '该公告没有除“机场”“民航”以外的关键词命中片段。'
            "</div>"
        )
    else:
        snippet_html: list[str] = []
        for group in groups:
            aliases = group["aliases"]
            keywords = group["keywords"]
            keyword_text = "、".join(keywords) if isinstance(keywords, list) else ""
            snippet_html.append(
                '<article class="snippet-item">'
                '<div class="snippet-meta">'
                f'<span class="snippet-keywords">{html.escape(keyword_text)}</span>'
                "</div>"
                '<div class="snippet-text">'
                f'{render_highlighted_html(str(group["snippet"]), aliases)}'
                "</div>"
                "</article>"
            )
        snippets = '<div class="snippet-list">' + "".join(snippet_html) + "</div>"

    link_items: list[str] = []
    for index, url in enumerate((detail.detail_url, *detail.alternate_urls)):
        if not is_allowed_detail_url(url):
            continue
        safe_url = html.escape(url, quote=True)
        label = "打开主来源 ↗" if index == 0 else "打开备用来源 ↗"
        link_items.append(
            f'<a class="detail-link" href="{safe_url}" target="_blank" '
            f'rel="noopener noreferrer">{label}</a>'
        )
    detail_link = (
        '<div class="detail-link-row">' + "".join(link_items) + "</div>"
        if link_items
        else ""
    )
    st.html(
        '<section class="detail-section">'
        '<h2 class="detail-heading">公告详情</h2>'
        '<div class="detail-layout">'
        '<div class="detail-primary">'
        '<div class="detail-title-line">'
        '<span class="detail-label">标题</span>'
        f'<h3 class="detail-title">{html.escape(detail.title or "—")}</h3>'
        "</div>"
        '<div class="detail-project">'
        '<span class="detail-label">项目名称</span>'
        f'<span>{html.escape(detail.project_name or "—")}</span>'
        "</div>"
        '<div class="detail-grid">'
        '<div class="detail-field-column">'
        f'{"".join(_detail_field(label, value) for label, value in primary_fields)}'
        "</div>"
        '<div class="detail-field-column">'
        f'{"".join(_detail_field(label, value) for label, value in secondary_fields)}'
        "</div>"
        "</div>"
        "</div>"
        '<aside class="detail-snippets">'
        '<h3 class="snippet-heading">关键词命中片段</h3>'
        f"{snippets}"
        f"{detail_link}"
        "</aside>"
        "</div>"
        "</section>"
    )


def _load_dashboard_context(
    pages: Mapping[str, Any],
) -> tuple[
    Path,
    tuple[tuple[str, int, int], ...],
    DashboardMetadata,
    RunSummary | None,
]:
    db_path = _resolved_database_path()
    token = database_change_token(db_path)
    try:
        metadata = _cached_metadata(str(db_path), token)
        latest_run = _cached_latest_run(str(db_path), token)
    except DashboardDataError as exc:
        _render_topbar(None, None)
        with st.sidebar:
            st.html('<h2 class="sidebar-title">页面</h2>')
            _render_page_navigation(pages)
            _render_sidebar_footnote()
        st.error(str(exc))
        st.caption(f"数据库路径：{db_path.expanduser().resolve(strict=False)}")
        st.stop()
    return db_path, token, metadata, latest_run


def _load_snapshot_or_stop(
    db_path: Path,
    filters: DashboardFilters,
    token: tuple[tuple[str, int, int], ...],
) -> DashboardSnapshot:
    try:
        return _cached_snapshot(str(db_path), filters, token)
    except DashboardDataError as exc:
        st.error(str(exc))
        st.stop()


def _render_page_intro(title: str) -> None:
    st.html(
        '<div class="page-intro">'
        f"<h2>{html.escape(title)}</h2>"
        "</div>"
    )


def _render_home_page(pages: Mapping[str, Any]) -> None:
    db_path, token, metadata, latest_run = _load_dashboard_context(pages)
    _render_topbar(metadata, latest_run)

    recent_dates = _recent_date_range()
    filters = _render_sidebar(
        metadata,
        scope="home",
        pages=pages,
        minimum=recent_dates[0],
        maximum=recent_dates[1],
        default_dates=recent_dates,
        only_matches_default=True,
    )
    snapshot = _load_snapshot_or_stop(db_path, filters, token)

    _render_metrics(
        snapshot,
        date_range=recent_dates,
        first_metric_label="近三日公告",
        first_metric_value=snapshot.metrics.visible_total,
    )
    _render_charts(snapshot)
    selected_id = _render_table(
        snapshot,
        filters,
        scope="home",
        heading="近三日公告明细",
    )
    if selected_id is None:
        return
    try:
        detail = _cached_detail(str(db_path), selected_id, token)
    except DashboardDataError as exc:
        st.error(str(exc))
        return
    if detail is not None:
        _render_detail(detail)


def _render_all_announcements_page(pages: Mapping[str, Any]) -> None:
    db_path, token, metadata, latest_run = _load_dashboard_context(pages)
    _render_topbar(metadata, latest_run)

    database_dates = _default_date_range(metadata)
    all_dates = _recent_date_range(days=ALL_ANNOUNCEMENTS_DAYS)
    filters = _render_sidebar(
        metadata,
        scope="all",
        pages=pages,
        minimum=min(database_dates[0], all_dates[0]),
        maximum=max(database_dates[1], all_dates[1]),
        default_dates=all_dates,
        only_matches_default=False,
    )
    snapshot = _load_snapshot_or_stop(db_path, filters, token)

    _render_page_intro("全部公告")
    selected_id = _render_table(
        snapshot,
        filters,
        scope="all",
        heading="公告明细",
    )
    if selected_id is None:
        return
    try:
        detail = _cached_detail(str(db_path), selected_id, token)
    except DashboardDataError as exc:
        st.error(str(exc))
        return
    if detail is not None:
        _render_detail(detail)


def render_dashboard() -> None:
    st.set_page_config(
        page_title="民航招标公告看板",
        page_icon="📋",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    st.html(STYLE_PATH)
    st.html(UI_LOCALIZATION_SCRIPT, unsafe_allow_javascript=True)

    pages: dict[str, Any] = {}
    pages["home"] = st.Page(
        lambda: _render_home_page(pages),
        title="首页 · 近三日",
        icon=":material/home:",
        default=True,
    )
    pages["all"] = st.Page(
        lambda: _render_all_announcements_page(pages),
        title="全部公告",
        icon=":material/table_rows:",
        url_path="announcements",
    )
    navigation = st.navigation(list(pages.values()), position="hidden")
    navigation.run()
