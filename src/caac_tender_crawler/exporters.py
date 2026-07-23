from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .models import CrawlResult, KeywordRule
from .storage import atomic_write_jsonl


class ExcelExportError(RuntimeError):
    """Excel 工作簿生成失败。"""


def export_jsonl(result: CrawlResult, output_path: Path) -> None:
    atomic_write_jsonl(output_path, [record.to_dict() for record in result.records])


def _find_node(explicit: str | None = None) -> str:
    candidate = explicit or os.environ.get("CAAC_NODE_BIN") or shutil.which("node")
    if not candidate:
        raise ExcelExportError(
            "未找到 Node.js。请安装 Node.js，或通过 --node-bin / CAAC_NODE_BIN 指定可执行文件。"
        )
    return candidate


def export_excel(
    result: CrawlResult,
    rules: list[KeywordRule],
    output_path: Path,
    *,
    node_bin: str | None = None,
    qa_dir: Path | None = None,
) -> dict[str, Any]:
    builder = Path(__file__).with_name("build_excel.mjs")
    if not builder.exists():
        raise ExcelExportError(f"Excel 构建脚本不存在: {builder}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source_url": (
            "CAAC https://zbtb.caac.gov.cn/ | "
            "中国招标网 https://s.zhaobiao.cn/"
        ),
        "records": [record.to_dict() for record in result.records],
        "stats": result.stats,
        "errors": result.errors,
        "keywords": [rule.label for rule in rules],
    }
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        suffix=".json",
        prefix="caac_excel_",
        delete=False,
        dir=output_path.parent,
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False)
        payload_path = Path(handle.name)

    command = [_find_node(node_bin), str(builder), str(payload_path), str(output_path)]
    if qa_dir is not None:
        command.append(str(qa_dir))
    try:
        completed = subprocess.run(
            command,
            check=False,
            text=True,
            capture_output=True,
            cwd=builder.parents[2],
        )
    finally:
        payload_path.unlink(missing_ok=True)
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "未知错误").strip()
        raise ExcelExportError(f"Excel 生成失败: {message}")
    output_path.with_name(f"{output_path.name}.inspect.ndjson").unlink(missing_ok=True)
    try:
        return json.loads(completed.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return {"builder_output": completed.stdout.strip()}
