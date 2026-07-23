from __future__ import annotations

import random
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx


BASE_URL = "https://zbtb.caac.gov.cn"
LIST_PATH = "/sys-content/tableZbgg.html"
DETAIL_PATH = "/sys-content/findAnnounceById.html"
LIST_PAGE_URL = f"{BASE_URL}/sys-content/index/zbggList.html"
CHINA_TZ = ZoneInfo("Asia/Shanghai")
SUPPORTED_DAY_FILTERS = (1, 3, 7, 30, 365)


class CaacRequestError(RuntimeError):
    """目标站请求失败或响应结构异常。"""


def _site_day_filter(days: int) -> int:
    return next(value for value in SUPPORTED_DAY_FILTERS if value >= days)


def build_list_payload(limit: int, start: int = 0, days: int | None = None) -> dict[str, Any]:
    payload = {
        "sEcho": 1,
        "iColumns": 15,
        "sColumns": "",
        "iDisplayStart": start,
        "iDisplayLength": limit,
        "amDataProp": [
            "id",
            "",
            "announcementName",
            "announceTime",
            "annoPubContent",
            "projType",
            "reglQuth",
            "signEndTime",
            "fundsSource",
            "announceType",
            "projId",
            "projName",
            "projApprDept",
            "projApprNumber",
            "projOwnerName",
        ],
        "abSortable": [
            True,
            False,
            False,
            False,
            False,
            False,
            True,
            True,
            True,
            True,
            True,
            True,
            True,
            True,
            True,
        ],
        "aiSortCol": [0],
        "asSortDir": ["asc"],
        "iSortingCols": 1,
        "asSearch": [
            "paType",
            "projType",
            "announceTime",
            "projName",
            "reglQuth",
            "fundsSource",
            "announceType",
        ],
        "asSearchVal": [
            "",
            "",
            str(_site_day_filter(days)) if days is not None else "",
            "",
            "",
            "",
            "",
        ],
    }
    return payload


class CaacClient:
    def __init__(
        self,
        *,
        delay_seconds: float = 1.0,
        timeout_seconds: float = 60.0,
        max_attempts: int = 4,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        random_value: Callable[[], float] = random.random,
        today: Callable[[], date] | None = None,
    ) -> None:
        self.delay_seconds = max(0.0, delay_seconds)
        self.max_attempts = max(1, max_attempts)
        self._sleep = sleep
        self._monotonic = monotonic
        self._random_value = random_value
        self._today = today or (lambda: datetime.now(CHINA_TZ).date())
        self._last_request_at: float | None = None
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=BASE_URL,
            follow_redirects=True,
            timeout=httpx.Timeout(timeout_seconds, connect=min(15.0, timeout_seconds)),
            headers={
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Content-Type": "application/json;charset=UTF-8",
                "Referer": LIST_PAGE_URL,
                "User-Agent": (
                    "Mozilla/5.0 (compatible; CAAC-Tender-Keyword-Crawler/0.1; "
                    "+https://zbtb.caac.gov.cn/)"
                ),
                "X-Requested-With": "XMLHttpRequest",
            },
        )

    def __enter__(self) -> "CaacClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _throttle(self) -> None:
        if self._last_request_at is None or not self.delay_seconds:
            return
        elapsed = self._monotonic() - self._last_request_at
        remaining = self.delay_seconds - elapsed
        if remaining > 0:
            self._sleep(remaining)

    def _backoff(self, attempt: int, response: httpx.Response | None = None) -> None:
        retry_after = response.headers.get("Retry-After") if response is not None else None
        if retry_after:
            try:
                self._sleep(min(float(retry_after), 60.0))
                return
            except ValueError:
                pass
        delay = min(2 ** (attempt - 1) + self._random_value(), 30.0)
        self._sleep(delay)

    def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        last_error: Exception | None = None
        attempts_used = 0
        for attempt in range(1, self.max_attempts + 1):
            attempts_used = attempt
            response: httpx.Response | None = None
            try:
                self._throttle()
                response = self._client.request(method, path, **kwargs)
                self._last_request_at = self._monotonic()
                if response.status_code == 429 or response.status_code >= 500:
                    raise CaacRequestError(f"HTTP {response.status_code}")
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    raise CaacRequestError("响应 JSON 不是对象")
                return data
            except (httpx.RequestError, httpx.HTTPStatusError, ValueError, CaacRequestError) as exc:
                last_error = exc
                retryable = (
                    isinstance(exc, (httpx.RequestError, ValueError, CaacRequestError))
                    or response is None
                    or response.status_code == 429
                    or response.status_code >= 500
                )
                if attempt >= self.max_attempts or not retryable:
                    break
                self._backoff(attempt, response)
        raise CaacRequestError(f"请求 {path} 失败（已尝试 {attempts_used} 次）: {last_error}") from last_error

    @staticmethod
    def _parse_list_rows(data: dict[str, Any]) -> tuple[list[dict[str, Any]], int, int]:
        rows = data.get("aaData")
        if not isinstance(rows, list):
            raise CaacRequestError("列表响应缺少 aaData")
        parsed: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            announcement_id = str(item.get("id") or item.get("DT_RowId") or "").strip()
            if announcement_id:
                item = dict(item)
                item["id"] = announcement_id
                parsed.append(item)
        total = int(data.get("iTotalDisplayRecords") or data.get("iTotalRecords") or len(rows))
        return parsed, total, len(rows)

    def fetch_announcements(
        self,
        *,
        limit: int | None = None,
        days: int | None = None,
        page_size: int = 100,
    ) -> tuple[list[dict[str, Any]], int]:
        if limit is None and days is None:
            raise ValueError("limit 和 days 至少需要指定一个")
        if limit is not None and not 1 <= limit <= 500:
            raise ValueError("limit 必须在 1 到 500 之间")
        if days is not None and not 1 <= days <= 365:
            raise ValueError("days 必须在 1 到 365 之间")
        if not 1 <= page_size <= 500:
            raise ValueError("page_size 必须在 1 到 500 之间")

        requested_page_size = limit if days is None else page_size
        cutoff = self._today() - timedelta(days=days - 1) if days is not None else None
        start = 0
        total = 0
        collected: list[dict[str, Any]] = []
        while True:
            data = self._request_json(
                "POST",
                LIST_PATH,
                json=build_list_payload(requested_page_size, start=start, days=days),
            )
            rows, total, raw_count = self._parse_list_rows(data)
            collected.extend(rows)
            if days is None or raw_count == 0 or start + raw_count >= total:
                break
            start += raw_count

        unique: dict[str, dict[str, Any]] = {}
        for item in collected:
            announcement_id = item["id"]
            if announcement_id not in unique:
                unique[announcement_id] = item
        ordered = sorted(
            unique.values(),
            key=lambda item: str(item.get("announceTime") or ""),
            reverse=True,
        )
        if days is not None and _site_day_filter(days) != days:
            filtered: list[dict[str, Any]] = []
            for item in ordered:
                raw_date = str(item.get("announceTime") or "")[:10]
                try:
                    announce_date = date.fromisoformat(raw_date)
                except ValueError as exc:
                    raise CaacRequestError(
                        f"无法按日期精确过滤公告，announceTime={raw_date!r}"
                    ) from exc
                if cutoff is not None and announce_date >= cutoff:
                    filtered.append(item)
            ordered = filtered
            total = len(ordered)
        if days is not None and total == 0:
            latest_data = self._request_json(
                "POST",
                LIST_PATH,
                json=build_list_payload(1),
            )
            latest_rows, _, _ = self._parse_list_rows(latest_data)
            if latest_rows:
                raw_latest_date = str(latest_rows[0].get("announceTime") or "")[:10]
                try:
                    latest_date = date.fromisoformat(raw_latest_date)
                except ValueError as exc:
                    raise CaacRequestError(
                        f"无法校验日期筛选结果，announceTime={raw_latest_date!r}"
                    ) from exc
                if cutoff is not None and latest_date >= cutoff:
                    raise CaacRequestError(
                        "CAAC日期筛选返回0条，但最新公告仍在请求窗口内"
                    )
        if limit is not None:
            ordered = ordered[:limit]
        if total > 0 and not ordered:
            raise CaacRequestError("站点存在公告，但列表接口未返回有效公告记录")
        return ordered, total

    def fetch_latest_announcements(self, limit: int) -> tuple[list[dict[str, Any]], int]:
        return self.fetch_announcements(limit=limit)

    def fetch_announcement_detail(self, announcement_id: str) -> dict[str, Any]:
        data = self._request_json(
            "GET",
            DETAIL_PATH,
            params={"id": announcement_id, "countNum": f"{self._random_value():.16f}"},
        )
        if data.get("success") is not True:
            raise CaacRequestError(f"详情接口返回 success={data.get('success')!r}")
        announcement = data.get("biddingAnnouncement")
        if not isinstance(announcement, dict):
            raise CaacRequestError("详情响应缺少 biddingAnnouncement")
        response_id = str(announcement.get("id") or "")
        if response_id and response_id != announcement_id:
            raise CaacRequestError(f"详情公告 ID 不一致: {response_id}")
        return data
