from __future__ import annotations

import os
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import xlsxwriter
from xlsxwriter.exceptions import XlsxWriterException

from .models import CrawlResult, KeywordRule
from .storage import atomic_write_jsonl


class ExcelExportError(RuntimeError):
    """Excel 工作簿生成失败。"""


COLORS = {
    "navy": "#123B5D",
    "blue": "#1F6E8C",
    "pale": "#EAF3F7",
    "pale_green": "#E7F4EE",
    "pale_red": "#FDECEC",
    "gray": "#5B6573",
    "light_gray": "#DCE3E8",
    "highlight": "#F4B183",
    "highlight_text": "#7F6000",
    "link": "#0563C1",
    "white": "#FFFFFF",
}


def export_jsonl(result: CrawlResult, output_path: Path) -> None:
    atomic_write_jsonl(output_path, [record.to_dict() for record in result.records])


def _wall_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    normalized = value.replace("T", " ")[:19]
    try:
        return datetime.strptime(normalized, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _text(value: object) -> str:
    return "" if value is None else str(value)


def _write_text(
    worksheet: xlsxwriter.worksheet.Worksheet,
    row: int,
    column: int,
    value: object,
    cell_format: xlsxwriter.format.Format | None = None,
) -> None:
    text = _text(value)
    if not text:
        return
    worksheet.write_string(row, column, text, cell_format)


def _write_time(
    worksheet: xlsxwriter.worksheet.Worksheet,
    row: int,
    column: int,
    value: object,
    date_format: xlsxwriter.format.Format,
    text_format: xlsxwriter.format.Format,
) -> None:
    parsed = _wall_time(value)
    if parsed is None:
        _write_text(worksheet, row, column, value, text_format)
    else:
        worksheet.write_datetime(row, column, parsed, date_format)


def _write_url_or_text(
    worksheet: xlsxwriter.worksheet.Worksheet,
    row: int,
    column: int,
    value: object,
    link_format: xlsxwriter.format.Format,
) -> None:
    text = _text(value)
    if text.startswith(("http://", "https://")) and "\n" not in text:
        try:
            worksheet.write_url(row, column, text, link_format, string=text)
            return
        except XlsxWriterException:
            pass
    worksheet.write_string(row, column, text, link_format)


def _formats(workbook: xlsxwriter.Workbook) -> dict[str, xlsxwriter.format.Format]:
    return {
        "title": workbook.add_format(
            {
                "bg_color": COLORS["navy"],
                "font_color": COLORS["white"],
                "bold": True,
                "font_size": 18,
                "valign": "vcenter",
            }
        ),
        "subtitle": workbook.add_format(
            {
                "bg_color": COLORS["pale"],
                "font_color": COLORS["gray"],
                "font_size": 10,
                "valign": "vcenter",
                "text_wrap": True,
            }
        ),
        "highlight_note": workbook.add_format(
            {
                "bg_color": COLORS["pale"],
                "font_color": COLORS["highlight_text"],
                "font_size": 10,
                "valign": "vcenter",
                "text_wrap": True,
            }
        ),
        "header": workbook.add_format(
            {
                "bg_color": COLORS["blue"],
                "font_color": COLORS["white"],
                "bold": True,
                "align": "center",
                "valign": "vcenter",
                "text_wrap": True,
                "border": 1,
                "border_color": COLORS["navy"],
            }
        ),
        "body": workbook.add_format(
            {
                "valign": "top",
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "body_center": workbook.add_format(
            {
                "align": "center",
                "valign": "top",
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "body_wrap": workbook.add_format(
            {
                "valign": "top",
                "text_wrap": True,
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "date": workbook.add_format(
            {
                "num_format": "yyyy-mm-dd hh:mm:ss",
                "align": "center",
                "valign": "top",
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "link": workbook.add_format(
            {
                "font_color": COLORS["link"],
                "underline": True,
                "valign": "top",
                "text_wrap": True,
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "major": workbook.add_format(
            {
                "bg_color": COLORS["highlight"],
                "font_color": COLORS["highlight_text"],
                "bold": True,
                "valign": "top",
                "text_wrap": True,
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "summary_text": workbook.add_format(
            {"bottom": 1, "bottom_color": COLORS["light_gray"]}
        ),
        "summary_int": workbook.add_format(
            {"num_format": "#,##0", "bottom": 1, "bottom_color": COLORS["light_gray"]}
        ),
        "summary_pct": workbook.add_format(
            {"num_format": "0.0%", "bottom": 1, "bottom_color": COLORS["light_gray"]}
        ),
        "summary_major_text": workbook.add_format(
            {
                "bg_color": COLORS["highlight"],
                "font_color": COLORS["highlight_text"],
                "bold": True,
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "summary_major_int": workbook.add_format(
            {
                "bg_color": COLORS["highlight"],
                "font_color": COLORS["highlight_text"],
                "bold": True,
                "num_format": "#,##0",
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "summary_major_pct": workbook.add_format(
            {
                "bg_color": COLORS["highlight"],
                "font_color": COLORS["highlight_text"],
                "bold": True,
                "num_format": "0.0%",
                "bottom": 1,
                "bottom_color": COLORS["light_gray"],
            }
        ),
        "label": workbook.add_format(
            {"bg_color": COLORS["pale"], "bold": True, "valign": "top"}
        ),
        "value": workbook.add_format({"valign": "top", "text_wrap": True}),
        "value_int": workbook.add_format({"num_format": "#,##0", "valign": "top"}),
        "value_date": workbook.add_format(
            {"num_format": "yyyy-mm-dd hh:mm:ss", "valign": "top"}
        ),
        "value_link": workbook.add_format(
            {
                "font_color": COLORS["link"],
                "underline": True,
                "valign": "top",
                "text_wrap": True,
            }
        ),
        "error": workbook.add_format(
            {"bg_color": COLORS["pale_red"], "text_wrap": True, "valign": "top"}
        ),
        "success": workbook.add_format(
            {"bg_color": COLORS["pale_green"], "valign": "top"}
        ),
    }


def _keyword_counts(
    result: CrawlResult,
    keywords: list[str],
) -> tuple[dict[str, int], list[str]]:
    calculated = Counter(
        keyword
        for record in result.records
        for keyword in set(record.matched_keywords)
        if keyword in keywords
    )
    configured = result.stats.get("keyword_counts")
    counts = {
        keyword: int((configured if isinstance(configured, dict) else calculated).get(keyword, 0))
        for keyword in keywords
    }
    major = sorted(
        (keyword for keyword in keywords if keyword not in {"民航", "机场"} and counts[keyword] > 0),
        key=lambda keyword: (-counts[keyword], keywords.index(keyword)),
    )[:6]
    return counts, major


def _write_results_sheet(
    workbook: xlsxwriter.Workbook,
    formats: dict[str, xlsxwriter.format.Format],
    result: CrawlResult,
    records: list[dict[str, Any]],
    major_keywords: list[str],
) -> None:
    worksheet = workbook.add_worksheet("匹配结果")
    worksheet.hide_gridlines(2)
    worksheet.freeze_panes(4, 0)
    worksheet.set_zoom(80)
    worksheet.set_landscape()
    worksheet.set_row(0, 25.5)
    worksheet.set_row(1, 22.5)
    worksheet.set_row(2, 18)
    worksheet.set_row(3, 21)

    worksheet.merge_range("A1:S1", "民航招标公告关键词匹配结果", formats["title"])
    source_url = "CAAC https://zbtb.caac.gov.cn/ | 中国招标网 https://s.zhaobiao.cn/"
    stats = result.stats
    worksheet.merge_range(
        "A2:S2",
        f"来源：{source_url}　|　范围：{stats.get('scope_label', '')}　|　"
        f"生成时间：{stats.get('finished_at', '')}　|　扫描 {stats.get('scanned', 0)} 条，"
        f"匹配 {stats.get('matched', 0)} 条",
        formats["subtitle"],
    )
    worksheet.merge_range(
        "A3:S3",
        "高亮说明：橙色＝具体主要命中；宽泛词“机场”和“民航”不参与高亮。"
        f"当前主要命中：{'、'.join(major_keywords) or '无'}",
        formats["highlight_note"],
    )

    headers = [
        "序号", "来源", "公告ID", "发布时间", "公告类型", "公告标题", "项目名称", "项目类型", "所属地区",
        "项目业主", "招标人", "资金来源", "命中关键词", "命中字段", "命中片段", "相关性证据",
        "主链接", "备用链接", "抓取时间",
    ]
    for column, header in enumerate(headers):
        _write_text(worksheet, 3, column, header, formats["header"])

    major_set = set(major_keywords)
    for index, record in enumerate(records):
        row = index + 4
        worksheet.set_row(row, 72)
        worksheet.write_number(row, 0, index + 1, formats["body_center"])
        _write_text(
            worksheet,
            row,
            1,
            "中国招标网" if record.get("source") == "zhaobiao" else "CAAC",
            formats["body_center"],
        )
        _write_text(worksheet, row, 2, record.get("announcement_id"), formats["body_center"])
        _write_time(worksheet, row, 3, record.get("announce_time"), formats["date"], formats["body_center"])
        _write_text(worksheet, row, 4, record.get("announcement_type"), formats["body_center"])
        _write_text(worksheet, row, 5, record.get("title"), formats["body_wrap"])
        _write_text(worksheet, row, 6, record.get("project_name"), formats["body_wrap"])
        _write_text(worksheet, row, 7, record.get("project_type"), formats["body_center"])
        _write_text(worksheet, row, 8, record.get("region"), formats["body_center"])
        _write_text(worksheet, row, 9, record.get("owner_name"), formats["body_wrap"])
        _write_text(worksheet, row, 10, record.get("tender_name"), formats["body_wrap"])
        _write_text(worksheet, row, 11, record.get("funds_source"), formats["body_wrap"])
        matched_keywords = list(record.get("matched_keywords") or [])
        keyword_format = formats["major"] if major_set.intersection(matched_keywords) else formats["body_wrap"]
        _write_text(worksheet, row, 12, "；".join(matched_keywords), keyword_format)
        _write_text(worksheet, row, 13, "；".join(record.get("matched_fields") or []), formats["body_wrap"])
        _write_text(worksheet, row, 14, "\n".join(record.get("match_snippets") or []), formats["body_wrap"])
        _write_text(worksheet, row, 15, "\n".join(record.get("relevance_reasons") or []), formats["body_wrap"])
        primary_url = record.get("primary_url") or record.get("detail_url") or ""
        _write_url_or_text(worksheet, row, 16, primary_url, formats["link"])
        _write_text(worksheet, row, 17, "\n".join(record.get("alternate_urls") or []), formats["link"])
        _write_time(worksheet, row, 18, record.get("fetched_at"), formats["date"], formats["body_center"])

    widths = [7, 14, 30, 20, 12, 42, 38, 12, 12, 26, 26, 20, 24, 34, 56, 50, 45, 45, 20]
    for column, width in enumerate(widths):
        worksheet.set_column(column, column, width)
    if records:
        worksheet.add_table(
            3,
            0,
            3 + len(records),
            18,
            {
                "name": "TenderResultsTable",
                "style": "Table Style Medium 2",
                "columns": [{"header": header, "header_format": formats["header"]} for header in headers],
                "autofilter": True,
            },
        )


def _write_keyword_sheet(
    workbook: xlsxwriter.Workbook,
    formats: dict[str, xlsxwriter.format.Format],
    result: CrawlResult,
    keywords: list[str],
    counts: dict[str, int],
    major_keywords: list[str],
) -> None:
    worksheet = workbook.add_worksheet("关键词汇总")
    worksheet.hide_gridlines(2)
    worksheet.freeze_panes(3, 0)
    worksheet.set_row(0, 25.5)
    worksheet.set_row(1, 22.5)
    worksheet.set_row(2, 21)
    worksheet.merge_range("A1:C1", "关键词命中汇总", formats["title"])
    worksheet.merge_range(
        "A2:C2",
        "橙色＝具体主要命中；宽泛词“机场”和“民航”不参与高亮。"
        f"当前主要命中：{'、'.join(major_keywords) or '无'}",
        formats["highlight_note"],
    )
    headers = ["关键词", "命中公告数", "占匹配公告比例"]
    for column, header in enumerate(headers):
        _write_text(worksheet, 2, column, header, formats["header"])

    major_set = set(major_keywords)
    denominator = int(result.stats.get("matched") or 0)
    for index, keyword in enumerate(keywords):
        row = index + 3
        is_major = keyword in major_set
        text_format = formats["summary_major_text"] if is_major else formats["summary_text"]
        int_format = formats["summary_major_int"] if is_major else formats["summary_int"]
        pct_format = formats["summary_major_pct"] if is_major else formats["summary_pct"]
        count = counts[keyword]
        _write_text(worksheet, row, 0, keyword, text_format)
        worksheet.write_number(row, 1, count, int_format)
        excel_row = row + 1
        cached_value = count / denominator if denominator else 0
        worksheet.write_formula(
            row,
            2,
            f"=IF('运行摘要'!$B$6=0,0,B{excel_row}/'运行摘要'!$B$6)",
            pct_format,
            cached_value,
        )

    worksheet.set_column("A:A", 30)
    worksheet.set_column("B:C", 22)
    if keywords:
        worksheet.add_table(
            2,
            0,
            2 + len(keywords),
            2,
            {
                "name": "KeywordSummaryTable",
                "style": "Table Style Medium 4",
                "columns": [{"header": header, "header_format": formats["header"]} for header in headers],
                "autofilter": True,
            },
        )


def _write_run_sheet(
    workbook: xlsxwriter.Workbook,
    formats: dict[str, xlsxwriter.format.Format],
    result: CrawlResult,
) -> None:
    worksheet = workbook.add_worksheet("运行摘要")
    worksheet.hide_gridlines(2)
    worksheet.freeze_panes(3, 0)
    worksheet.set_row(0, 25.5)
    worksheet.merge_range("A1:E1", "抓取运行摘要", formats["title"])
    stats = result.stats

    for column, header in enumerate(["指标", "数值"]):
        _write_text(worksheet, 2, column, header, formats["header"])
    metrics = [
        ("抓取范围", stats.get("scope_label", "")),
        ("实际扫描公告数", stats.get("scanned", 0)),
        ("匹配公告数", stats.get("matched", 0)),
        ("本次联网抓取数", stats.get("fetched", 0)),
        ("缓存复用数", stats.get("cached", 0)),
        ("失败公告数", stats.get("failed", 0)),
        ("接口返回范围总数", stats.get("site_total", 0)),
    ]
    for index, (label, value) in enumerate(metrics, start=3):
        _write_text(worksheet, index, 0, label, formats["label"])
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            worksheet.write_number(index, 1, value, formats["value_int"])
        else:
            _write_text(worksheet, index, 1, value, formats["value"])

    for offset, header in enumerate(["运行信息", "内容"], start=3):
        _write_text(worksheet, 2, offset, header, formats["header"])
    run_info = [
        ("开始时间", stats.get("started_at", "")),
        ("完成时间", stats.get("finished_at", "")),
        ("数据来源", "CAAC https://zbtb.caac.gov.cn/ | 中国招标网 https://s.zhaobiao.cn/"),
    ]
    for index, (label, value) in enumerate(run_info, start=3):
        _write_text(worksheet, index, 3, label, formats["label"])
        if index < 5:
            _write_time(worksheet, index, 4, value, formats["value_date"], formats["value"])
        else:
            _write_text(worksheet, index, 4, value, formats["value_link"])

    error_headers = ["失败公告ID", "公告标题", "错误信息"]
    for column, header in enumerate(error_headers):
        _write_text(worksheet, 11, column, header, formats["header"])
    if result.errors:
        for index, error in enumerate(result.errors, start=12):
            _write_text(worksheet, index, 0, error.get("id", ""), formats["error"])
            _write_text(worksheet, index, 1, error.get("title", ""), formats["error"])
            _write_text(worksheet, index, 2, error.get("error", ""), formats["error"])
    else:
        _write_text(worksheet, 12, 0, "无", formats["success"])
        _write_text(worksheet, 12, 1, "本次运行无失败记录", formats["success"])
        _write_text(worksheet, 12, 2, "", formats["success"])

    worksheet.set_column("A:A", 26)
    worksheet.set_column("B:B", 24)
    worksheet.set_column("C:C", 52)
    worksheet.set_column("D:D", 18)
    worksheet.set_column("E:E", 56)


def export_excel(
    result: CrawlResult,
    rules: list[KeywordRule],
    output_path: Path,
    *,
    node_bin: str | None = None,
    qa_dir: Path | None = None,
) -> dict[str, Any]:
    """Export a styled XLSX using the public, cross-platform XlsxWriter runtime.

    ``node_bin`` and ``qa_dir`` remain accepted for compatibility with older callers;
    the Python exporter does not require either value.
    """

    del node_bin, qa_dir
    output_path.parent.mkdir(parents=True, exist_ok=True)
    records = [record.to_dict() for record in result.records]
    keywords = [rule.label for rule in rules]
    counts, major_keywords = _keyword_counts(result, keywords)
    with tempfile.NamedTemporaryFile(
        suffix=".xlsx",
        prefix="caac_excel_",
        dir=output_path.parent,
        delete=False,
    ) as handle:
        temporary_path = Path(handle.name)

    workbook: xlsxwriter.Workbook | None = None
    try:
        workbook = xlsxwriter.Workbook(temporary_path)
        workbook.set_properties(
            {
                "title": "民航招标公告关键词匹配结果",
                "subject": "CAAC 与中国招标网增量抓取结果",
                "author": "caac-tender-crawler",
                "comments": "Generated by the cross-platform Python XlsxWriter exporter.",
            }
        )
        formats = _formats(workbook)
        _write_results_sheet(workbook, formats, result, records, major_keywords)
        _write_keyword_sheet(workbook, formats, result, keywords, counts, major_keywords)
        _write_run_sheet(workbook, formats, result)
        workbook.close()
        workbook = None
        os.replace(temporary_path, output_path)
    except Exception as exc:
        if workbook is not None:
            try:
                workbook.close()
            except Exception:
                pass
        temporary_path.unlink(missing_ok=True)
        raise ExcelExportError(f"Excel 生成失败: {exc}") from exc

    return {
        "output": str(output_path),
        "records": len(records),
        "engine": "xlsxwriter",
        "sheets": ["匹配结果", "关键词汇总", "运行摘要"],
    }
