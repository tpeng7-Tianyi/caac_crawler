from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class JsonlCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.items: dict[str, dict[str, Any]] = {}

    def load(self) -> "JsonlCache":
        self.items = {}
        if not self.path.exists():
            return self
        with self.path.open("r", encoding="utf-8") as handle:
            lines = handle.readlines()
            last_nonempty = max(
                (index for index, line in enumerate(lines, start=1) if line.strip()),
                default=0,
            )
            for line_number, line in enumerate(lines, start=1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError as exc:
                    if line_number == last_nonempty:
                        # 进程在追加过程中被终止时，只忽略可能不完整的最后一行。
                        break
                    raise ValueError(f"缓存第 {line_number} 行不是有效 JSON: {exc}") from exc
                announcement_id = str(item.get("id") or "")
                if announcement_id and isinstance(item.get("detail"), dict):
                    self.items[announcement_id] = item
        return self

    def get(self, announcement_id: str) -> dict[str, Any] | None:
        return self.items.get(announcement_id)

    def append(self, item: dict[str, Any]) -> None:
        announcement_id = str(item.get("id") or "")
        if not announcement_id:
            raise ValueError("缓存项缺少 id")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(encoded + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self.items[announcement_id] = item


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.tmp")
    temp_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(temp_path, path)


def atomic_write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, path)
