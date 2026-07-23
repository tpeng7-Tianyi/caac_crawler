from __future__ import annotations

import tomllib
from pathlib import Path

from .models import DashboardFilterRules, KeywordRule, RelevanceRules


class KeywordConfigError(ValueError):
    """关键词配置无效。"""


class RelevanceConfigError(ValueError):
    """民航相关性配置无效。"""


def load_keyword_rules(path: Path) -> list[KeywordRule]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise KeywordConfigError(f"无法读取关键词配置 {path}: {exc}") from exc

    raw_rules = data.get("keywords")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise KeywordConfigError("关键词配置必须包含至少一个 [[keywords]]")

    rules: list[KeywordRule] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_rules, start=1):
        if not isinstance(item, dict):
            raise KeywordConfigError(f"第 {index} 个关键词配置不是对象")
        label = str(item.get("label", "")).strip()
        raw_aliases = item.get("aliases")
        if not label or not isinstance(raw_aliases, list):
            raise KeywordConfigError(f"第 {index} 个关键词缺少 label 或 aliases")
        if label in seen:
            raise KeywordConfigError(f"关键词标签重复: {label}")
        aliases = tuple(dict.fromkeys(str(alias).strip() for alias in raw_aliases if str(alias).strip()))
        if not aliases:
            raise KeywordConfigError(f"关键词 {label} 没有有效别名")
        seen.add(label)
        rules.append(KeywordRule(label=label, aliases=aliases))
    return rules


def load_relevance_rules(path: Path) -> RelevanceRules:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RelevanceConfigError(f"无法读取相关性配置 {path}: {exc}") from exc

    section = data.get("relevance")
    if not isinstance(section, dict):
        raise RelevanceConfigError("相关性配置必须包含 [relevance]")

    def values(name: str) -> tuple[str, ...]:
        raw = section.get(name)
        if not isinstance(raw, list):
            raise RelevanceConfigError(f"relevance.{name} 必须是字符串数组")
        result = tuple(
            dict.fromkeys(str(item).strip() for item in raw if str(item).strip())
        )
        if not result:
            raise RelevanceConfigError(f"relevance.{name} 不能为空")
        return result

    return RelevanceRules(
        search_anchor_terms=values("search_anchor_terms"),
        strong_terms=values("strong_terms"),
        organization_field_terms=values("organization_field_terms"),
        organization_field_hints=values("organization_field_hints"),
        excluded_contexts=values("excluded_contexts"),
    )


def load_dashboard_filter_rules(
    path: Path,
    keyword_rules: list[KeywordRule],
) -> DashboardFilterRules:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RelevanceConfigError(f"无法读取相关性配置 {path}: {exc}") from exc

    section = data.get("dashboard_filter")
    if not isinstance(section, dict):
        raise RelevanceConfigError("相关性配置必须包含 [dashboard_filter]")

    min_distinct_keywords = section.get("min_distinct_keywords")
    if not isinstance(min_distinct_keywords, int) or min_distinct_keywords < 2:
        raise RelevanceConfigError(
            "dashboard_filter.min_distinct_keywords 必须是大于等于 2 的整数"
        )

    def values(name: str) -> tuple[str, ...]:
        raw = section.get(name)
        if not isinstance(raw, list):
            raise RelevanceConfigError(
                f"dashboard_filter.{name} 必须是字符串数组"
            )
        result = tuple(
            dict.fromkeys(str(item).strip() for item in raw if str(item).strip())
        )
        if not result:
            raise RelevanceConfigError(f"dashboard_filter.{name} 不能为空")
        return result

    anchor_keywords = values("anchor_keywords")
    context_only_keywords = values("context_only_keywords")
    keyword_labels = {rule.label for rule in keyword_rules}
    unknown = (set(anchor_keywords) | set(context_only_keywords)) - keyword_labels
    if unknown:
        raise RelevanceConfigError(
            "看板筛选配置包含未知关键词: " + "、".join(sorted(unknown))
        )
    if not set(anchor_keywords).issubset(context_only_keywords):
        raise RelevanceConfigError("看板锚点关键词必须同时属于背景关键词")

    raw_core_fields = section.get("core_fields")
    if not isinstance(raw_core_fields, dict) or not raw_core_fields:
        raise RelevanceConfigError(
            "dashboard_filter.core_fields 必须包含来源字段配置"
        )
    core_fields: list[tuple[str, tuple[str, ...]]] = []
    for source, raw_patterns in raw_core_fields.items():
        if not isinstance(raw_patterns, list):
            raise RelevanceConfigError(
                f"dashboard_filter.core_fields.{source} 必须是字符串数组"
            )
        patterns = tuple(
            dict.fromkeys(
                str(pattern).strip()
                for pattern in raw_patterns
                if str(pattern).strip()
            )
        )
        if not patterns:
            raise RelevanceConfigError(
                f"dashboard_filter.core_fields.{source} 不能为空"
            )
        core_fields.append((str(source), patterns))

    configured_sources = {source for source, _ in core_fields}
    missing_sources = {"caac", "zhaobiao"} - configured_sources
    if missing_sources:
        raise RelevanceConfigError(
            "看板核心字段缺少来源: " + "、".join(sorted(missing_sources))
        )

    return DashboardFilterRules(
        min_distinct_keywords=min_distinct_keywords,
        anchor_keywords=anchor_keywords,
        context_only_keywords=context_only_keywords,
        core_fields=tuple(core_fields),
    )
