import json
from datetime import date

import httpx
import pytest

from caac_tender_crawler.http_client import CaacClient, CaacRequestError, build_list_payload


def make_client(handler):
    return httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="https://zbtb.caac.gov.cn",
        headers={"Content-Type": "application/json;charset=UTF-8"},
    )


def test_build_list_payload_matches_site_protocol() -> None:
    payload = build_list_payload(100)
    assert payload["iDisplayLength"] == 100
    assert payload["amDataProp"][2:5] == ["announcementName", "announceTime", "annoPubContent"]
    assert payload["asSearch"] == [
        "paType",
        "projType",
        "announceTime",
        "projName",
        "reglQuth",
        "fundsSource",
        "announceType",
    ]
    assert build_list_payload(100, days=30)["asSearchVal"][2] == "30"
    assert build_list_payload(100, days=10)["asSearchVal"][2] == "30"
    assert build_list_payload(100, days=31)["asSearchVal"][2] == "365"


def test_fetch_latest_sorts_and_deduplicates() -> None:
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "iTotalDisplayRecords": 7174,
                "aaData": [
                    {"id": "old", "announceTime": "2026-01-01 00:00:00"},
                    {"DT_RowId": "new", "announceTime": "2026-07-01 00:00:00"},
                    {"id": "old", "announceTime": "2026-01-01 00:00:00"},
                ],
            },
        )

    http_client = make_client(handler)
    client = CaacClient(client=http_client, delay_seconds=0)
    rows, total = client.fetch_latest_announcements(3)
    assert [row["id"] for row in rows] == ["new", "old"]
    assert total == 7174
    assert captured["iDisplayLength"] == 3
    http_client.close()


def test_fetch_days_paginates_all_filtered_rows() -> None:
    starts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        starts.append(payload["iDisplayStart"])
        assert payload["asSearchVal"][2] == "30"
        if payload["iDisplayStart"] == 0:
            rows = [
                {"id": "2", "announceTime": "2026-07-02 00:00:00"},
                {"id": "1", "announceTime": "2026-07-01 00:00:00"},
            ]
        else:
            rows = [{"id": "3", "announceTime": "2026-07-03 00:00:00"}]
        return httpx.Response(200, json={"iTotalDisplayRecords": 3, "aaData": rows})

    http_client = make_client(handler)
    client = CaacClient(client=http_client, delay_seconds=0)
    rows, total = client.fetch_announcements(days=30, page_size=2)
    assert starts == [0, 2]
    assert total == 3
    assert [row["id"] for row in rows] == ["3", "2", "1"]
    http_client.close()


def test_fetch_ten_days_uses_supported_bucket_then_filters_exact_window() -> None:
    captured_day_filters: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        captured_day_filters.append(payload["asSearchVal"][2])
        return httpx.Response(
            200,
            json={
                "iTotalDisplayRecords": 3,
                "aaData": [
                    {"id": "inside-new", "announceTime": "2026-07-22 10:00:00"},
                    {"id": "inside-edge", "announceTime": "2026-07-13 00:00:00"},
                    {"id": "outside", "announceTime": "2026-07-12 23:59:59"},
                ],
            },
        )

    http_client = make_client(handler)
    client = CaacClient(
        client=http_client,
        delay_seconds=0,
        today=lambda: date(2026, 7, 22),
    )
    rows, total = client.fetch_announcements(days=10)
    assert captured_day_filters == ["30"]
    assert [row["id"] for row in rows] == ["inside-new", "inside-edge"]
    assert total == 2
    http_client.close()


def test_empty_date_filter_fails_when_latest_announcement_is_in_window() -> None:
    day_filters: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        day_filter = payload["asSearchVal"][2]
        day_filters.append(day_filter)
        rows = (
            []
            if day_filter
            else [{"id": "latest", "announceTime": "2026-07-21 15:16:20"}]
        )
        return httpx.Response(
            200,
            json={"iTotalDisplayRecords": len(rows), "aaData": rows},
        )

    http_client = make_client(handler)
    client = CaacClient(
        client=http_client,
        delay_seconds=0,
        today=lambda: date(2026, 7, 22),
    )
    with pytest.raises(CaacRequestError, match="最新公告仍在请求窗口内"):
        client.fetch_announcements(days=7)
    assert day_filters == ["7", ""]
    http_client.close()


def test_detail_retries_500_then_succeeds() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(500, text="temporary")
        return httpx.Response(
            200,
            json={"success": True, "biddingAnnouncement": {"id": "abc"}},
        )

    http_client = make_client(handler)
    client = CaacClient(
        client=http_client,
        delay_seconds=0,
        sleep=lambda _: None,
        random_value=lambda: 0.0,
    )
    assert client.fetch_announcement_detail("abc")["success"] is True
    assert attempts == 2
    http_client.close()


def test_detail_does_not_retry_non_retryable_400() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(400, text="bad")

    http_client = make_client(handler)
    client = CaacClient(client=http_client, delay_seconds=0, sleep=lambda _: None)
    with pytest.raises(CaacRequestError):
        client.fetch_announcement_detail("abc")
    assert attempts == 1
    http_client.close()
