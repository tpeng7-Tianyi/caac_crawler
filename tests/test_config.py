from pathlib import Path

import pytest

from caac_tender_crawler.config import (
    KeywordConfigError,
    RelevanceConfigError,
    load_dashboard_filter_rules,
    load_keyword_rules,
)


def test_default_keyword_config_has_27_unique_groups() -> None:
    rules = load_keyword_rules(Path("config/keywords.toml"))
    assert len(rules) == 27
    assert len({rule.label for rule in rules}) == 27
    assert next(rule for rule in rules if rule.label == "ACDM").aliases == (
        "ACDM",
        "A-CDM",
        "A CDM",
    )


def test_duplicate_keyword_label_is_rejected(tmp_path: Path) -> None:
    config = tmp_path / "keywords.toml"
    config.write_text(
        '[[keywords]]\nlabel="机场"\naliases=["机场"]\n'
        '[[keywords]]\nlabel="机场"\naliases=["机场"]\n',
        encoding="utf-8",
    )
    with pytest.raises(KeywordConfigError, match="重复"):
        load_keyword_rules(config)


def test_dashboard_filter_rules_use_known_context_and_source_fields() -> None:
    keyword_rules = load_keyword_rules(Path("config/keywords.toml"))
    rules = load_dashboard_filter_rules(
        Path("config/relevance.toml"), keyword_rules
    )

    assert rules.min_distinct_keywords == 2
    assert rules.anchor_keywords == ("机场", "民航")
    assert set(rules.context_only_keywords) == {
        "机场",
        "民航",
        "南京",
        "江苏省机场集团",
        "集成",
    }
    assert {source for source, _ in rules.core_fields} == {"caac", "zhaobiao"}


def test_dashboard_filter_rejects_unknown_keyword(tmp_path: Path) -> None:
    config = tmp_path / "relevance.toml"
    config.write_text(
        """
[dashboard_filter]
min_distinct_keywords = 2
anchor_keywords = ["不存在"]
context_only_keywords = ["不存在"]

[dashboard_filter.core_fields]
caac = ["listing.announcementName"]
zhaobiao = ["title"]
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(RelevanceConfigError, match="未知关键词"):
        load_dashboard_filter_rules(config, load_keyword_rules(Path("config/keywords.toml")))
