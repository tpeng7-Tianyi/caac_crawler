from __future__ import annotations

import atexit
import logging
import re
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from .crawler import now_text
from .matcher import clean_display_text, match_payload
from .models import KeywordRule, RelevanceRules, TenderRecord
from .relevance import evaluate_relevance
from .sqlite_storage import SQLiteStore
from .sync_service import SyncOutcome


LOGGER = logging.getLogger(__name__)
CHINA_TZ = ZoneInfo("Asia/Shanghai")
SEARCH_HOME = "https://s.zhaobiao.cn/"
LOGIN_URL = "https://user.zhaobiao.cn/login.html"
SEARCH_ENDPOINT = "https://s.zhaobiao.cn/search/async/resultAjax"
AUTHENTICATED_USER_PATHS = {"/homepageuc.do"}

CHANNELS: dict[str, str] = {
    "bidding": "招标公告",
    "fore": "招标预告",
    "cgall": "采购公告",
    "purplan": "采购计划",
    "purchase": "采购信息",
    "epro": "电子采购",
}

# 站点使用六位行政区代码。香港、澳门、台湾也作为单独分片保留。
PROVINCE_CODES = (
    "110000", "120000", "130000", "140000", "150000", "210000",
    "220000", "230000", "310000", "320000", "330000", "340000",
    "350000", "360000", "370000", "410000", "420000", "430000",
    "440000", "450000", "460000", "500000", "510000", "520000",
    "530000", "540000", "610000", "620000", "630000", "640000",
    "650000", "710000", "810000", "820000",
)


class ZhaobiaoError(RuntimeError):
    """中国招标网采集失败。"""


class ZhaobiaoLoginCancelled(ZhaobiaoError):
    """用户关闭登录浏览器或取消运行。"""


@dataclass(frozen=True, slots=True)
class SearchShard:
    queryword: str
    channel: str
    start_date: date
    end_date: date
    province: str = ""


@dataclass(slots=True)
class SearchPage:
    items: list[dict[str, Any]]
    total_count: int
    total_pages: int
    max_pages: int


@dataclass(slots=True)
class SearchCollection:
    items: list[dict[str, Any]]
    query_count: int
    reported_total: int
    incomplete_errors: list[dict[str, Any]]


def build_search_form(shard: SearchShard, page: int) -> dict[str, str]:
    return {
        "currentpage": str(page),
        "queryword": shard.queryword,
        "searchtype": "sj",
        "provinces": shard.province,
        "leftday": "",
        "pstate": "",
        "channels": shard.channel,
        "starttime": shard.start_date.isoformat(),
        "endtime": shard.end_date.isoformat(),
        "attachment": "0",
        "field": "all",
        "searchModel": "",
        "associateModel": "",
        "correlation": "",
        "eliminate": "",
    }


def build_aviation_query(alias: str, anchors: Sequence[str]) -> str:
    cleaned_alias = alias.strip()
    cleaned_anchors = list(dict.fromkeys(item.strip() for item in anchors if item.strip()))
    if not cleaned_anchors:
        return cleaned_alias
    return f"({cleaned_alias})+({' '.join(cleaned_anchors)})"


def login_url_indicates_success(url: str) -> bool:
    parsed = urlparse(url)
    return (
        (parsed.hostname or "").lower() == "user.zhaobiao.cn"
        and parsed.path.rstrip("/").lower() in AUTHENTICATED_USER_PATHS
    )


def is_search_home_url(url: str) -> bool:
    parsed = urlparse(url)
    return (parsed.hostname or "").lower() == "s.zhaobiao.cn"


def login_html_indicates_success(html: str) -> bool:
    for tag in re.findall(r"<input\b[^>]*>", html, flags=re.I):
        is_login_field = re.search(
            r"\b(?:id|name)\s*=\s*[\"']isLogin[\"']", tag, flags=re.I
        )
        is_true = re.search(
            r"\bvalue\s*=\s*[\"'](?:true|1)[\"']", tag, flags=re.I
        )
        if is_login_field and is_true:
            return True
    return bool(
        re.search(
            r"\bisLogin\s*[:=]\s*[\"']?(?:true|1)(?:[\"']|\b)", html, flags=re.I
        )
    )


def _split_date_range(shard: SearchShard) -> tuple[SearchShard, SearchShard]:
    days = (shard.end_date - shard.start_date).days
    midpoint = shard.start_date + timedelta(days=days // 2)
    return (
        SearchShard(
            shard.queryword, shard.channel, shard.start_date, midpoint, shard.province
        ),
        SearchShard(
            shard.queryword,
            shard.channel,
            midpoint + timedelta(days=1),
            shard.end_date,
            shard.province,
        ),
    )


def _extract_labeled_value(text: str, labels: Sequence[str]) -> str:
    for label in labels:
        match = re.search(
            rf"(?:^|\n)\s*{re.escape(label)}\s*[：:]\s*([^\n]+)",
            text,
            flags=re.MULTILINE,
        )
        if match:
            return clean_display_text(match.group(1))[:300]
    return ""


class ZhaobiaoBrowserClient:
    """Use a temporary, visible system-Chrome session for authenticated crawling."""

    def __init__(
        self,
        *,
        delay_seconds: float = 1.0,
        timeout_seconds: float = 60.0,
        login_poll_seconds: float = 2.0,
    ) -> None:
        self.delay_seconds = delay_seconds
        self.timeout_seconds = timeout_seconds
        self.login_poll_seconds = login_poll_seconds
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._login_page: Any = None
        self._detail_page: Any = None
        self._close_registered = False

    def __enter__(self) -> "ZhaobiaoBrowserClient":
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - depends on deployment env
            raise ZhaobiaoError(
                "缺少 Playwright，请先运行项目安装脚本或安装 browser 依赖"
            ) from exc
        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(
                channel="chrome",
                headless=False,
            )
            self._context = self._browser.new_context(locale="zh-CN")
            self._login_page = self._context.new_page()
            atexit.register(self.close)
            self._close_registered = True
        except Exception as exc:
            self.close()
            raise ZhaobiaoError(
                "无法启动系统 Google Chrome，请确认已安装稳定版 Chrome"
            ) from exc
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        browser = self._browser
        context = self._context
        playwright = self._playwright
        self._browser = self._context = self._playwright = None
        self._login_page = self._detail_page = None
        if self._close_registered:
            atexit.unregister(self.close)
            self._close_registered = False

        browser_closed = browser is None
        if browser is not None:
            try:
                browser.close()
                browser_closed = True
            except Exception as exc:
                LOGGER.warning("关闭Playwright Chrome进程失败，将回退关闭上下文: %s", exc)
        if not browser_closed and context is not None:
            try:
                context.close()
            except Exception as exc:
                LOGGER.warning("关闭Playwright Chrome上下文失败: %s", exc)
        if playwright is not None:
            try:
                playwright.stop()
            except Exception as exc:
                LOGGER.warning("停止Playwright驱动失败: %s", exc)

    def _is_logged_in(self) -> bool:
        if self._context is None:
            return False
        if (
            self._login_page is not None
            and not self._login_page.is_closed()
            and login_url_indicates_success(str(self._login_page.url))
        ):
            return True
        try:
            response = self._context.request.get(
                SEARCH_HOME,
                timeout=int(self.timeout_seconds * 1000),
            )
            html = response.text()
        except Exception:
            return False
        return login_html_indicates_success(html)

    def wait_for_login(self) -> None:
        if self._context is None:
            raise ZhaobiaoError("浏览器会话尚未启动")
        if self._login_page is None or self._login_page.is_closed():
            self._login_page = self._context.new_page()
        try:
            self._login_page.goto(
                LOGIN_URL,
                wait_until="domcontentloaded",
                timeout=int(self.timeout_seconds * 1000),
            )
        except Exception as exc:
            raise ZhaobiaoError(f"无法打开中国招标网登录页: {exc}") from exc
        print("请在弹出的 Chrome 中手动完成中国招标网登录和验证码。")
        print("程序检测到登录成功后会自动继续；关闭浏览器或按 Ctrl+C 可取消。")
        while True:
            if self._browser is None or not self._browser.is_connected():
                raise ZhaobiaoLoginCancelled("登录浏览器已关闭")
            if self._login_page.is_closed():
                raise ZhaobiaoLoginCancelled("登录页面已关闭")
            if self._is_logged_in():
                LOGGER.info("已检测到中国招标网登录成功")
                if not is_search_home_url(str(self._login_page.url)):
                    try:
                        self._login_page.goto(
                            SEARCH_HOME,
                            wait_until="domcontentloaded",
                            timeout=int(self.timeout_seconds * 1000),
                        )
                    except Exception as exc:
                        raise ZhaobiaoError(
                            f"登录成功，但无法打开中国招标网检索页: {exc}"
                        ) from exc
                print("已检测到中国招标网登录成功，已打开检索页，开始检索公告……")
                if self._detail_page is None or self._detail_page.is_closed():
                    self._detail_page = self._context.new_page()
                return
            time.sleep(self.login_poll_seconds)

    def _post_search(self, shard: SearchShard, page: int) -> dict[str, Any]:
        if self._context is None:
            raise ZhaobiaoError("浏览器会话尚未启动")
        for attempt in range(2):
            response = self._context.request.post(
                SEARCH_ENDPOINT,
                form=build_search_form(shard, page),
                timeout=int(self.timeout_seconds * 1000),
            )
            try:
                payload = response.json()
            except Exception as exc:
                raise ZhaobiaoError(
                    f"搜索接口返回非 JSON 数据（HTTP {response.status}）"
                ) from exc
            status = int(payload.get("status") or 0)
            if status == 300 and attempt == 0:
                LOGGER.warning("登录状态已失效，等待重新登录")
                self.wait_for_login()
                continue
            if status != 200:
                raise ZhaobiaoError(
                    f"搜索失败：{payload.get('msg') or f'状态 {status}'}"
                )
            if self.delay_seconds:
                time.sleep(self.delay_seconds)
            return payload
        raise ZhaobiaoError("重新登录后搜索仍未通过身份验证")

    def fetch_search_page(self, shard: SearchShard, page: int) -> SearchPage:
        payload = self._post_search(shard, page)
        page_info = payload.get("pageInfo") or {}
        return SearchPage(
            items=[dict(item) for item in payload.get("dataList") or []],
            total_count=int(page_info.get("totalCount") or 0),
            total_pages=int(
                page_info.get("relTotalPages") or page_info.get("totalPage") or 0
            ),
            max_pages=int(
                page_info.get("maxPages")
                or page_info.get("totalPage")
                or page_info.get("relTotalPages")
                or 0
            ),
        )

    def _collect_accessible_shard(
        self, shard: SearchShard, first: SearchPage
    ) -> list[dict[str, Any]]:
        items = list(first.items)
        accessible_pages = min(first.total_pages, first.max_pages)
        for page_number in range(2, accessible_pages + 1):
            items.extend(self.fetch_search_page(shard, page_number).items)
        return items

    def _collect_shard(
        self,
        shard: SearchShard,
        *,
        incomplete_errors: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], int, int]:
        first = self.fetch_search_page(shard, 1)
        query_count = 1
        if first.total_count <= 0:
            return [], query_count, 0
        if first.total_pages <= first.max_pages:
            items = self._collect_accessible_shard(shard, first)
            query_count += max(0, first.total_pages - 1)
            unique = {str(item.get("docid") or ""): item for item in items}
            if len(unique) < first.total_count:
                incomplete_errors.append(
                    {
                        "queryword": shard.queryword,
                        "channel": shard.channel,
                        "start": shard.start_date.isoformat(),
                        "end": shard.end_date.isoformat(),
                        "province": shard.province,
                        "expected": first.total_count,
                        "collected": len(unique),
                        "error": "可访问分页数量少于站点报告数量",
                    }
                )
            return list(unique.values()), query_count, first.total_count

        if shard.start_date < shard.end_date:
            combined: dict[str, dict[str, Any]] = {}
            for child in _split_date_range(shard):
                child_items, child_queries, _ = self._collect_shard(
                    child, incomplete_errors=incomplete_errors
                )
                query_count += child_queries
                combined.update(
                    {str(item.get("docid") or ""): item for item in child_items}
                )
            if len(combined) < first.total_count:
                incomplete_errors.append(
                    {
                        "queryword": shard.queryword,
                        "channel": shard.channel,
                        "start": shard.start_date.isoformat(),
                        "end": shard.end_date.isoformat(),
                        "expected": first.total_count,
                        "collected": len(combined),
                        "error": "按日期分片后无法覆盖父查询数量",
                    }
                )
            return list(combined.values()), query_count, first.total_count

        if not shard.province:
            combined = {}
            for province in PROVINCE_CODES:
                child = SearchShard(
                    shard.queryword,
                    shard.channel,
                    shard.start_date,
                    shard.end_date,
                    province,
                )
                child_items, child_queries, _ = self._collect_shard(
                    child, incomplete_errors=incomplete_errors
                )
                query_count += child_queries
                combined.update(
                    {str(item.get("docid") or ""): item for item in child_items}
                )
            if len(combined) < first.total_count:
                incomplete_errors.append(
                    {
                        "queryword": shard.queryword,
                        "channel": shard.channel,
                        "date": shard.start_date.isoformat(),
                        "expected": first.total_count,
                        "collected": len(combined),
                        "error": "按省份分片后仍无法覆盖父查询数量",
                    }
                )
            return list(combined.values()), query_count, first.total_count

        items = self._collect_accessible_shard(shard, first)
        query_count += max(0, min(first.total_pages, first.max_pages) - 1)
        incomplete_errors.append(
            {
                "queryword": shard.queryword,
                "channel": shard.channel,
                "date": shard.start_date.isoformat(),
                "province": shard.province,
                "expected": first.total_count,
                "collected": len(items),
                "error": "单日单省结果仍超过网站可访问页数",
            }
        )
        return items, query_count, first.total_count

    def search(
        self,
        rules: Sequence[KeywordRule],
        *,
        start_date: date,
        end_date: date,
        search_anchor_terms: Sequence[str] = (),
    ) -> SearchCollection:
        unique: dict[str, dict[str, Any]] = {}
        incomplete_errors: list[dict[str, Any]] = []
        query_count = 0
        reported_total = 0
        aliases = list(
            dict.fromkeys(alias for rule in rules for alias in rule.aliases if alias.strip())
        )
        total_shards = len(aliases) * len(CHANNELS)
        completed_shards = 0
        for alias in aliases:
            for channel in CHANNELS:
                completed_shards += 1
                LOGGER.info(
                    "中国招标网检索进度 %s/%s：%s / %s",
                    completed_shards,
                    total_shards,
                    alias,
                    CHANNELS[channel],
                )
                shard = SearchShard(
                    build_aviation_query(alias, search_anchor_terms),
                    channel,
                    start_date,
                    end_date,
                )
                items, queries, total = self._collect_shard(
                    shard, incomplete_errors=incomplete_errors
                )
                query_count += queries
                reported_total += total
                for item in items:
                    docid = str(item.get("docid") or "").strip()
                    if docid and docid not in unique:
                        normalized_item = dict(item)
                        normalized_item["_query_channel"] = channel
                        unique[docid] = normalized_item
        if reported_total > 0 and not unique:
            incomplete_errors.append(
                {
                    "expected": reported_total,
                    "collected": 0,
                    "error": "网站报告存在结果，但列表记录未能解析；本次不推进水位",
                }
            )
        return SearchCollection(
            items=list(unique.values()),
            query_count=query_count,
            reported_total=reported_total,
            incomplete_errors=incomplete_errors,
        )

    def fetch_detail(self, listing: dict[str, Any]) -> dict[str, Any]:
        if self._context is None:
            raise ZhaobiaoError("浏览器会话尚未启动")
        if self._browser is None or not self._browser.is_connected():
            raise ZhaobiaoLoginCancelled("浏览器已关闭")
        if self._detail_page is None or self._detail_page.is_closed():
            self._detail_page = self._context.new_page()
        url = str(listing.get("url") or "").strip()
        if not url.startswith("https://") or not url.endswith(".html"):
            raise ZhaobiaoError(f"公告详情链接无效: {url}")
        for attempt in range(2):
            try:
                response = self._detail_page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=int(self.timeout_seconds * 1000),
                )
                body = self._detail_page.locator("body").inner_text(timeout=10_000)
            except Exception as exc:
                if self._browser is None or not self._browser.is_connected():
                    raise ZhaobiaoLoginCancelled("浏览器已关闭") from exc
                raise ZhaobiaoError(f"读取公告详情失败: {exc}") from exc
            if (
                "user.zhaobiao.cn/login" in self._detail_page.url
                or "请登录" in body[:500]
                or (response is not None and response.status in {401, 403})
            ):
                if attempt == 0:
                    self.wait_for_login()
                    continue
                raise ZhaobiaoError("重新登录后仍无法读取公告详情")
            if self.delay_seconds:
                time.sleep(self.delay_seconds)
            return {
                "url": self._detail_page.url,
                "title": clean_display_text(str(listing.get("title") or "")),
                "body": clean_display_text(body),
                "purchaser": _extract_labeled_value(
                    body, ("采购人", "采购单位", "招标人", "建设单位")
                ),
                "owner": _extract_labeled_value(body, ("项目业主", "业主单位")),
                "issuer": _extract_labeled_value(body, ("发布机构", "招标代理机构")),
                "http_status": response.status if response is not None else None,
            }
        raise ZhaobiaoError("无法读取公告详情")


def _requested_window(
    store: SQLiteStore,
    *,
    today: date,
    bootstrap_days: int,
    overlap_days: int,
    forced_days: int | None = None,
) -> tuple[date, date]:
    if forced_days is not None:
        return today - timedelta(days=forced_days - 1), today
    last_success = store.get_source_state("zhaobiao", "last_successful_run_at")
    if not last_success:
        return today - timedelta(days=bootstrap_days - 1), today
    try:
        last_date = datetime.fromisoformat(last_success).date()
    except ValueError:
        return today - timedelta(days=bootstrap_days - 1), today
    overlap_start = last_date - timedelta(days=overlap_days - 1)
    normal_start = today - timedelta(days=overlap_days - 1)
    return min(overlap_start, normal_start), today


def _record_from_detail(
    listing: dict[str, Any],
    detail: dict[str, Any],
    *,
    keyword_rules: Sequence[KeywordRule],
    relevance_rules: RelevanceRules,
    batch_id: str,
) -> tuple[TenderRecord | None, str]:
    payload = {
        "title": detail.get("title") or listing.get("title") or "",
        "body": detail.get("body") or "",
        "purchaser": detail.get("purchaser") or "",
        "owner": detail.get("owner") or "",
        "issuer": detail.get("issuer") or "",
    }
    occurrences = match_payload(
        payload,
        keyword_rules,
        preferred_field_patterns=("title", "body"),
    )
    if not occurrences:
        return None, "无关键词命中"
    relevance = evaluate_relevance(payload, relevance_rules)
    if not relevance.accepted:
        return None, relevance.rejection_reason

    docid = str(listing.get("docid") or "").strip()
    published = str(listing.get("ipubtime") or "").strip()
    try:
        announce_time = datetime.fromisoformat(published).replace(
            tzinfo=CHINA_TZ
        ).isoformat()
    except ValueError:
        announce_time = published
    title = clean_display_text(str(listing.get("title") or detail.get("title") or ""))
    return (
        TenderRecord(
            announcement_id=f"zhaobiao:{docid}",
            announce_time=announce_time,
            announcement_type=clean_display_text(
                str(
                    listing.get("channelName")
                    or CHANNELS.get(str(listing.get("oldType")), "")
                    or CHANNELS.get(str(listing.get("_query_channel")), "")
                )
            ),
            title=title,
            project_name=title,
            project_type="",
            region=clean_display_text(str(listing.get("proName") or "")),
            owner_name=clean_display_text(str(detail.get("owner") or detail.get("purchaser") or "")),
            tender_name=clean_display_text(str(detail.get("purchaser") or detail.get("issuer") or "")),
            funds_source="",
            matched_keywords=list(dict.fromkeys(item.keyword for item in occurrences)),
            matched_fields=list(dict.fromkeys(item.field for item in occurrences)),
            match_occurrences=occurrences,
            detail_url=str(listing.get("url") or detail.get("url") or ""),
            fetched_at=now_text(),
            raw_listing=dict(listing),
            raw_detail=dict(detail),
            source="zhaobiao",
            external_id=docid,
            batch_id=batch_id,
            relevance_reasons=list(relevance.reasons),
        ),
        "",
    )


def sync_zhaobiao_to_database(
    client: ZhaobiaoBrowserClient,
    store: SQLiteStore,
    *,
    keyword_rules: list[KeywordRule],
    relevance_rules: RelevanceRules,
    batch_id: str = "",
    bootstrap_days: int = 10,
    overlap_days: int = 7,
    today: date | None = None,
    forced_days: int | None = None,
) -> SyncOutcome:
    started_at = now_text()
    start_date, end_date = _requested_window(
        store,
        today=today or datetime.now(CHINA_TZ).date(),
        bootstrap_days=bootstrap_days,
        overlap_days=overlap_days,
        forced_days=forced_days,
    )
    requested_days = (end_date - start_date).days + 1
    run_id = store.start_run(
        run_kind="sync",
        started_at=started_at,
        requested_days=requested_days,
        source="zhaobiao",
        batch_id=batch_id,
    )
    errors: list[dict[str, Any]] = []
    rejection_counts: Counter[str] = Counter()
    fetched = unchanged = 0
    try:
        client.wait_for_login()
        collection = client.search(
            keyword_rules,
            start_date=start_date,
            end_date=end_date,
            search_anchor_terms=relevance_rules.search_anchor_terms,
        )
    except Exception as exc:
        finished_at = now_text()
        errors.append({"id": "", "error": str(exc)})
        store.finish_run(
            run_id,
            status="failed",
            finished_at=finished_at,
            stats={
                "scope_label": f"{start_date} 至 {end_date} 中国招标网同步",
                "requested_days": requested_days,
                "scanned": 0,
                "fetched": 0,
                "matched": 0,
                "new": 0,
                "updated": 0,
                "unchanged": 0,
                "rejected": 0,
                "failed": 1,
                "started_at": started_at,
                "finished_at": finished_at,
                "keyword_counts": {},
            },
            errors=errors,
            export_status="skipped",
        )
        return SyncOutcome(run_id, "failed", store.result_for_run(run_id))

    errors.extend(collection.incomplete_errors)
    for listing in collection.items:
        docid = str(listing.get("docid") or "")
        try:
            detail = client.fetch_detail(listing)
            fetched += 1
            record, rejection = _record_from_detail(
                listing,
                detail,
                keyword_rules=keyword_rules,
                relevance_rules=relevance_rules,
                batch_id=batch_id,
            )
            if record is None:
                rejection_counts[rejection] += 1
                continue
            change = store.upsert_announcement(
                record,
                run_id=run_id,
                observed_at=record.fetched_at,
            )
            if change == "unchanged":
                unchanged += 1
        except ZhaobiaoLoginCancelled as exc:
            errors.append(
                {
                    "id": docid,
                    "title": str(listing.get("title") or ""),
                    "error": str(exc),
                }
            )
            break
        except Exception as exc:
            errors.append(
                {
                    "id": docid,
                    "title": str(listing.get("title") or ""),
                    "error": str(exc),
                }
            )

    finished_at = now_text()
    incomplete = bool(collection.incomplete_errors)
    status = "partial" if errors else "completed"
    records = store.records_for_run(run_id)
    keyword_counts = Counter(
        keyword for record in records for keyword in record.matched_keywords
    )
    stats = {
        "scope_label": f"{start_date} 至 {end_date} 中国招标网同步",
        "requested_days": requested_days,
        "search_queries": collection.query_count,
        "reported_total": collection.reported_total,
        "scanned": len(collection.items),
        "fetched": fetched,
        "matched": len(records),
        "new": store.count_changes(run_id, "new"),
        "updated": store.count_changes(run_id, "updated"),
        "unchanged": unchanged,
        "rejected": sum(rejection_counts.values()),
        "failed": len(errors),
        "started_at": started_at,
        "finished_at": finished_at,
        "keyword_counts": dict(keyword_counts),
        "rejection_counts": dict(rejection_counts),
    }
    watermark_after = datetime.combine(end_date, datetime.min.time(), CHINA_TZ).isoformat()
    store.finish_run(
        run_id,
        status=status,
        finished_at=finished_at,
        stats=stats,
        errors=errors,
        watermark_after=watermark_after,
        advance_watermark=not errors and not incomplete,
        export_status="pending",
        rejection_stats=dict(rejection_counts),
        incomplete=incomplete,
    )
    return SyncOutcome(run_id, status, store.result_for_run(run_id))
