from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .matcher import clean_display_text, iter_text_fields, normalize_for_match
from .models import RelevanceDecision, RelevanceRules


def _without_excluded_contexts(text: str, rules: RelevanceRules) -> str:
    normalized = normalize_for_match(text)
    for phrase in rules.excluded_contexts:
        normalized = normalized.replace(normalize_for_match(phrase), "")
    return normalized


def evaluate_relevance(
    payload: Mapping[str, Any],
    rules: RelevanceRules,
) -> RelevanceDecision:
    """Return a deterministic aviation-organization relevance decision."""
    reasons: list[str] = []
    fields = list(iter_text_fields(payload))
    for field, raw_text in fields:
        text = clean_display_text(raw_text)
        if not text:
            continue
        normalized = _without_excluded_contexts(text, rules)
        if not normalized:
            continue

        field_name = normalize_for_match(field)
        is_organization_field = any(
            normalize_for_match(hint) in field_name
            for hint in rules.organization_field_hints
        )
        candidates = (
            rules.organization_field_terms if is_organization_field else rules.strong_terms
        )
        for term in candidates:
            if normalize_for_match(term) in normalized:
                label = "机构字段" if is_organization_field else "强机构词"
                reason = f"{label}:{field}:{term}"
                if reason not in reasons:
                    reasons.append(reason)

    if reasons:
        return RelevanceDecision(accepted=True, reasons=tuple(reasons))
    return RelevanceDecision(
        accepted=False,
        rejection_reason="无民航机构信号",
    )
