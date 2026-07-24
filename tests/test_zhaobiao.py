from __future__ import annotations

from datetime import date
from pathlib import Path

from caac_tender_crawler.config import load_relevance_rules
from caac_tender_crawler.models import KeywordRule
from caac_tender_crawler.sqlite_storage import SQLiteStore
from caac_tender_crawler.zhaobiao import (
    SearchCollection,
    SearchPage,
    SearchShard,
    ZhaobiaoBrowserClient,
    ZhaobiaoLoginCancelled,
    build_aviation_query,
    build_search_form,
    is_search_home_url,
    login_html_indicates_success,
    login_url_indicates_success,
    sync_zhaobiao_to_database,
)


ROOT = Path(__file__).resolve().parents[1]
RELEVANCE = load_relevance_rules(ROOT / "config" / "relevance.toml")
KEYWORDS = [KeywordRule("视频监控", ("视频监控",))]


def listing(docid: str = "99") -> dict[str, str]:
    return {
        "docid": docid,
        "oldType": "bidding",
        "channelName": "招标公告",
        "title": "首都机场集团视频监控系统采购公告",
        "url": f"https://zb.zhaobiao.cn/bidding_v_{docid}.html",
        "proName": "北京",
        "ipubtime": "2026-07-20",
    }


class FakeClient:
    def __init__(self, *, incomplete: bool = False, unrelated: bool = False) -> None:
        self.incomplete = incomplete
        self.unrelated = unrelated
        self.search_windows: list[tuple[date, date]] = []

    def wait_for_login(self):
        return None

    def search(self, rules, *, start_date, end_date, search_anchor_terms=()):
        self.search_windows.append((start_date, end_date))
        errors = [{"error": "coverage gap"}] if self.incomplete else []
        return SearchCollection([listing()], 1, 1, errors)

    def fetch_detail(self, item):
        if self.unrelated:
            return {
                "title": "机场路学校视频监控采购",
                "body": "某实验学校采购视频监控设备",
                "purchaser": "某实验学校",
                "owner": "",
                "issuer": "",
            }
        return {
            "title": item["title"],
            "body": "首都机场集团有限公司采购视频监控系统",
            "purchaser": "首都机场集团有限公司",
            "owner": "",
            "issuer": "",
        }


def test_search_form_uses_full_text_without_attachments() -> None:
    form = build_search_form(
        SearchShard("视频监控", "bidding", date(2026, 7, 1), date(2026, 7, 20)),
        2,
    )
    assert form["field"] == "all"
    assert form["attachment"] == "0"
    assert form["channels"] == "bidding"
    assert form["currentpage"] == "2"
    assert build_aviation_query("视频监控", ("机场", "民航")) == "(视频监控)+(机场 民航)"


def test_login_success_accepts_member_center_and_flexible_html_marker() -> None:
    assert login_url_indicates_success(
        "https://user.zhaobiao.cn/homePageUc.do"
    ) is True
    assert login_url_indicates_success(
        "https://user.zhaobiao.cn/login.html"
    ) is False
    assert is_search_home_url("https://s.zhaobiao.cn/") is True
    assert is_search_home_url("https://user.zhaobiao.cn/homePageUc.do") is False
    assert login_html_indicates_success(
        '<input value="true" name="isLogin" type="hidden">'
    ) is True
    assert login_html_indicates_success(
        '<input type="hidden" id="isLogin" value="false">'
    ) is False


def test_browser_client_recognizes_member_center_without_search_marker() -> None:
    class Page:
        url = "https://user.zhaobiao.cn/homePageUc.do"

        @staticmethod
        def is_closed():
            return False

    class Context:
        request = object()

    client = ZhaobiaoBrowserClient(delay_seconds=0)
    client._context = Context()
    client._login_page = Page()
    assert client._is_logged_in() is True


def test_login_wait_redirects_member_session_to_search_home(monkeypatch) -> None:
    class Page:
        def __init__(self) -> None:
            self.url = "about:blank"
            self.visited: list[str] = []

        @staticmethod
        def is_closed():
            return False

        def goto(self, url, **kwargs):
            self.visited.append(url)
            self.url = url

    class Browser:
        @staticmethod
        def is_connected():
            return True

    class Context:
        @staticmethod
        def new_page():
            return Page()

    page = Page()
    client = ZhaobiaoBrowserClient(delay_seconds=0)
    client._browser = Browser()
    client._context = Context()
    client._login_page = page
    monkeypatch.setattr(client, "_is_logged_in", lambda: True)

    client.wait_for_login()

    assert page.visited == [
        "https://user.zhaobiao.cn/login.html",
        "https://s.zhaobiao.cn/",
    ]


def test_browser_close_terminates_browser_before_stopping_playwright() -> None:
    events: list[str] = []

    class Browser:
        @staticmethod
        def close():
            events.append("browser")

    class Context:
        @staticmethod
        def close():
            events.append("context")

    class Playwright:
        @staticmethod
        def stop():
            events.append("playwright")

    client = ZhaobiaoBrowserClient(delay_seconds=0)
    client._browser = Browser()
    client._context = Context()
    client._playwright = Playwright()
    client.close()

    assert events == ["browser", "playwright"]
    assert client._browser is None
    assert client._context is None


def test_browser_close_falls_back_to_context_when_browser_close_fails() -> None:
    events: list[str] = []

    class Browser:
        @staticmethod
        def close():
            events.append("browser")
            raise RuntimeError("close failed")

    class Context:
        @staticmethod
        def close():
            events.append("context")

    class Playwright:
        @staticmethod
        def stop():
            events.append("playwright")

    client = ZhaobiaoBrowserClient(delay_seconds=0)
    client._browser = Browser()
    client._context = Context()
    client._playwright = Playwright()
    client.close()

    assert events == ["browser", "context", "playwright"]


def test_page_cap_splits_dates_and_checks_parent_coverage() -> None:
    class ShardingClient(ZhaobiaoBrowserClient):
        def __init__(self, parent_total: int) -> None:
            super().__init__(delay_seconds=0)
            self.parent_total = parent_total

        def fetch_search_page(self, shard, page):
            if shard.start_date != shard.end_date:
                return SearchPage([], self.parent_total, 100, 1)
            docid = shard.start_date.isoformat()
            return SearchPage([{"docid": docid}], 1, 1, 1)

    shard = SearchShard(
        "机场", "bidding", date(2026, 7, 20), date(2026, 7, 21)
    )
    complete_errors: list[dict] = []
    complete_items, _, _ = ShardingClient(2)._collect_shard(
        shard, incomplete_errors=complete_errors
    )
    assert len(complete_items) == 2
    assert complete_errors == []

    incomplete_errors: list[dict] = []
    ShardingClient(3)._collect_shard(shard, incomplete_errors=incomplete_errors)
    assert any("日期分片" in item["error"] for item in incomplete_errors)


def test_search_keeps_items_when_site_old_type_uses_an_unknown_code() -> None:
    class SiteTypeClient(ZhaobiaoBrowserClient):
        def __init__(self) -> None:
            super().__init__(delay_seconds=0)

        def _collect_shard(self, shard, *, incomplete_errors):
            return ([{"docid": "site-1", "oldType": "01"}], 1, 1)

    collection = SiteTypeClient().search(
        [KeywordRule("机场", ("机场",))],
        start_date=date(2026, 7, 21),
        end_date=date(2026, 7, 21),
    )
    assert len(collection.items) == 1
    assert collection.items[0]["docid"] == "site-1"
    assert collection.items[0]["_query_channel"] == "bidding"


def test_search_cannot_report_success_when_results_have_no_document_id() -> None:
    class MissingIdClient(ZhaobiaoBrowserClient):
        def __init__(self) -> None:
            super().__init__(delay_seconds=0)

        def _collect_shard(self, shard, *, incomplete_errors):
            return ([{"oldType": "01"}], 1, 1)

    collection = MissingIdClient().search(
        [KeywordRule("机场", ("机场",))],
        start_date=date(2026, 7, 21),
        end_date=date(2026, 7, 21),
    )
    assert collection.items == []
    assert any("不推进水位" in item["error"] for item in collection.incomplete_errors)


def test_sync_accepts_relevant_record_and_advances_source_watermark(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "z.sqlite3") as store:
        outcome = sync_zhaobiao_to_database(
            FakeClient(),
            store,
            keyword_rules=KEYWORDS,
            relevance_rules=RELEVANCE,
            batch_id="batch-z",
            today=date(2026, 7, 21),
        )
        assert outcome.status == "completed"
        assert outcome.result.stats["new"] == 1
        record = store.all_matched_records()[0]
        assert record.announcement_id == "zhaobiao:99"
        assert record.source == "zhaobiao"
        assert record.relevance_reasons
        assert store.get_source_state("zhaobiao", "last_successful_run_at")

        repeated = sync_zhaobiao_to_database(
            FakeClient(),
            store,
            keyword_rules=KEYWORDS,
            relevance_rules=RELEVANCE,
            batch_id="batch-z-next",
            today=date(2026, 7, 21),
        )
        assert repeated.result.stats["new"] == 0
        assert repeated.result.stats["updated"] == 0
        assert repeated.result.stats["unchanged"] == 1


def test_rejected_record_is_not_stored(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "z.sqlite3") as store:
        outcome = sync_zhaobiao_to_database(
            FakeClient(unrelated=True),
            store,
            keyword_rules=KEYWORDS,
            relevance_rules=RELEVANCE,
            today=date(2026, 7, 21),
        )
        assert outcome.result.stats["rejected"] == 1
        assert store.count_announcements() == 0


def test_forced_days_limits_zhaobiao_to_today(tmp_path: Path) -> None:
    client = FakeClient()
    today = date(2026, 7, 21)
    with SQLiteStore(tmp_path / "z.sqlite3") as store:
        outcome = sync_zhaobiao_to_database(
            client,
            store,
            keyword_rules=KEYWORDS,
            relevance_rules=RELEVANCE,
            today=today,
            forced_days=1,
        )

    assert outcome.status == "completed"
    assert outcome.result.stats["requested_days"] == 1
    assert client.search_windows == [(today, today)]


def test_incomplete_search_does_not_advance_watermark(tmp_path: Path) -> None:
    with SQLiteStore(tmp_path / "z.sqlite3") as store:
        outcome = sync_zhaobiao_to_database(
            FakeClient(incomplete=True),
            store,
            keyword_rules=KEYWORDS,
            relevance_rules=RELEVANCE,
            today=date(2026, 7, 21),
        )
        assert outcome.status == "partial"
        assert store.get_source_state("zhaobiao", "last_successful_run_at") is None


def test_login_cancel_is_recorded_and_does_not_advance_watermark(tmp_path: Path) -> None:
    class CancelledClient(FakeClient):
        def wait_for_login(self):
            raise ZhaobiaoLoginCancelled("登录页面已关闭")

    with SQLiteStore(tmp_path / "z.sqlite3") as store:
        outcome = sync_zhaobiao_to_database(
            CancelledClient(),
            store,
            keyword_rules=KEYWORDS,
            relevance_rules=RELEVANCE,
            today=date(2026, 7, 21),
        )
        assert outcome.status == "failed"
        assert outcome.result.errors[0]["error"] == "登录页面已关闭"
        assert store.get_source_state("zhaobiao", "last_successful_run_at") is None


def test_browser_close_stops_remaining_details_and_keeps_watermark(tmp_path: Path) -> None:
    class BrowserClosedClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.detail_calls = 0

        def search(self, rules, *, start_date, end_date, search_anchor_terms=()):
            return SearchCollection([listing("1"), listing("2")], 1, 2, [])

        def fetch_detail(self, item):
            self.detail_calls += 1
            raise ZhaobiaoLoginCancelled("浏览器已关闭")

    client = BrowserClosedClient()
    with SQLiteStore(tmp_path / "z.sqlite3") as store:
        outcome = sync_zhaobiao_to_database(
            client,
            store,
            keyword_rules=KEYWORDS,
            relevance_rules=RELEVANCE,
            today=date(2026, 7, 21),
        )
        assert outcome.status == "partial"
        assert client.detail_calls == 1
        assert store.get_source_state("zhaobiao", "last_successful_run_at") is None


def test_status_300_waits_for_relogin_then_retries(monkeypatch) -> None:
    class Response:
        def __init__(self, status: int) -> None:
            self.status = 200
            self._status = status

        def json(self):
            return {
                "status": self._status,
                "pageInfo": {"totalCount": 0},
                "dataList": [],
            }

    class Requests:
        def __init__(self) -> None:
            self.responses = [Response(300), Response(200)]

        def post(self, *args, **kwargs):
            return self.responses.pop(0)

    class Context:
        request = Requests()

    client = ZhaobiaoBrowserClient(delay_seconds=0)
    client._context = Context()
    relogins: list[bool] = []
    monkeypatch.setattr(client, "wait_for_login", lambda: relogins.append(True))
    payload = client._post_search(
        SearchShard("机场", "bidding", date(2026, 7, 21), date(2026, 7, 21)), 1
    )
    assert payload["status"] == 200
    assert relogins == [True]
