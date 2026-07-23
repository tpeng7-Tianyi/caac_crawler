import os
import zipfile
from pathlib import Path

import pytest

from caac_tender_crawler.exporters import _find_node, export_excel, export_jsonl
from caac_tender_crawler.models import (
    CrawlResult,
    KeywordRule,
    MatchOccurrence,
    TenderRecord,
)


def sample_result() -> CrawlResult:
    record = TenderRecord(
        announcement_id="abc",
        announce_time="2026-07-15 10:00:00",
        announcement_type="首次公告",
        title="机场视频监控项目",
        project_name="测试项目",
        project_type="施工",
        region="华北地区",
        owner_name="测试业主",
        tender_name="测试招标人",
        funds_source="企业自筹",
        matched_keywords=["机场", "视频监控"],
        matched_fields=["detail.proDesc"],
        match_occurrences=[
            MatchOccurrence("机场", "机场", "detail.proDesc", "机场视频监控系统建设"),
            MatchOccurrence("视频监控", "视频监控", "detail.proDesc", "机场视频监控系统建设"),
        ],
        detail_url="https://zbtb.caac.gov.cn/example",
        fetched_at="2026-07-15 10:01:00",
        raw_listing={"id": "abc"},
        raw_detail={"biddingAnnouncement": {"id": "abc"}},
    )
    stats = {
        "requested_limit": 100,
        "requested_days": None,
        "scope_label": "最新 100 条",
        "site_total": 7174,
        "scanned": 1,
        "fetched": 1,
        "cached": 0,
        "matched": 1,
        "failed": 0,
        "started_at": "2026-07-15 10:00:00",
        "finished_at": "2026-07-15 10:01:00",
        "keyword_counts": {"机场": 1, "视频监控": 1},
    }
    return CrawlResult(records=[record], stats=stats)


def test_jsonl_export(tmp_path: Path) -> None:
    output = tmp_path / "matches.jsonl"
    export_jsonl(sample_result(), output)
    text = output.read_text(encoding="utf-8")
    assert '"announcement_id":"abc"' in text
    assert '"raw_detail"' in text


def test_node_discovery_accepts_cross_platform_paths(monkeypatch) -> None:
    windows_node = r"C:\Program Files\nodejs\node.exe"
    monkeypatch.delenv("CAAC_NODE_BIN", raising=False)
    monkeypatch.setattr("caac_tender_crawler.exporters.shutil.which", lambda _: windows_node)
    assert _find_node() == windows_node
    assert _find_node("/opt/node/bin/node") == "/opt/node/bin/node"


@pytest.mark.skipif(not os.environ.get("CAAC_TEST_NODE"), reason="需要 artifact-tool Node 运行时")
def test_excel_export(tmp_path: Path) -> None:
    output = tmp_path / "matches.xlsx"
    qa_dir = tmp_path / "qa"
    rules = [KeywordRule("机场", ("机场",)), KeywordRule("视频监控", ("视频监控",))]
    export_excel(
        sample_result(),
        rules,
        output,
        node_bin=os.environ["CAAC_TEST_NODE"],
        qa_dir=qa_dir,
    )
    assert output.exists() and output.stat().st_size > 1000
    assert not output.with_name(f"{output.name}.inspect.ndjson").exists()
    assert {path.name for path in qa_dir.glob("*.png")} == {
        "匹配结果.png",
        "关键词汇总.png",
        "运行摘要.png",
    }
    with zipfile.ZipFile(output) as archive:
        assert "xl/workbook.xml" in archive.namelist()
