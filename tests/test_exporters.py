import zipfile
from pathlib import Path

from caac_tender_crawler.exporters import export_excel, export_jsonl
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


def test_excel_export_uses_public_python_runtime(tmp_path: Path) -> None:
    output = tmp_path / "matches.xlsx"
    rules = [KeywordRule("机场", ("机场",)), KeywordRule("视频监控", ("视频监控",))]
    metadata = export_excel(
        sample_result(),
        rules,
        output,
    )
    assert output.exists() and output.stat().st_size > 1000
    assert metadata["engine"] == "xlsxwriter"
    assert metadata["records"] == 1
    assert metadata["sheets"] == ["匹配结果", "关键词汇总", "运行摘要"]
    with zipfile.ZipFile(output) as archive:
        assert "xl/workbook.xml" in archive.namelist()
        workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
        assert all(name in workbook_xml for name in metadata["sheets"])
        summary_xml = archive.read("xl/worksheets/sheet2.xml").decode("utf-8")
        assert "'运行摘要'!$B$6" in summary_xml
        assert "xl/worksheets/_rels/sheet1.xml.rels" in archive.namelist()


def test_excel_export_keeps_legacy_arguments_without_using_node(tmp_path: Path) -> None:
    output = tmp_path / "legacy.xlsx"
    metadata = export_excel(
        sample_result(),
        [KeywordRule("机场", ("机场",))],
        output,
        node_bin=r"C:\missing\node.exe",
        qa_dir=tmp_path / "unused-qa",
    )
    assert metadata["engine"] == "xlsxwriter"
    assert output.exists()
    assert not (tmp_path / "unused-qa").exists()
