from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class KeywordRule:
    label: str
    aliases: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MatchOccurrence:
    keyword: str
    alias: str
    field: str
    snippet: str


@dataclass(slots=True)
class TenderRecord:
    announcement_id: str
    announce_time: str
    announcement_type: str
    title: str
    project_name: str
    project_type: str
    region: str
    owner_name: str
    tender_name: str
    funds_source: str
    matched_keywords: list[str]
    matched_fields: list[str]
    match_occurrences: list[MatchOccurrence]
    detail_url: str
    fetched_at: str
    raw_listing: dict[str, Any]
    raw_detail: dict[str, Any]
    source: str = "caac"
    external_id: str = ""
    batch_id: str = ""
    canonical_group_id: str = ""
    relevance_reasons: list[str] = field(default_factory=list)
    primary_url: str = ""
    alternate_urls: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["external_id"] = value["external_id"] or self.announcement_id
        value["primary_url"] = value["primary_url"] or self.detail_url
        value["match_snippets"] = list(
            dict.fromkeys(occurrence["snippet"] for occurrence in value["match_occurrences"])
        )
        return value


@dataclass(slots=True)
class CrawlResult:
    records: list[TenderRecord]
    stats: dict[str, Any]
    errors: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RelevanceRules:
    search_anchor_terms: tuple[str, ...]
    strong_terms: tuple[str, ...]
    organization_field_terms: tuple[str, ...]
    organization_field_hints: tuple[str, ...]
    excluded_contexts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DashboardFilterRules:
    min_distinct_keywords: int
    anchor_keywords: tuple[str, ...]
    context_only_keywords: tuple[str, ...]
    core_fields: tuple[tuple[str, tuple[str, ...]], ...]


@dataclass(frozen=True, slots=True)
class RelevanceDecision:
    accepted: bool
    reasons: tuple[str, ...] = ()
    rejection_reason: str = ""
