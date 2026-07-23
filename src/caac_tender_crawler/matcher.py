from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from fnmatch import fnmatchcase
from html.parser import HTMLParser
from typing import Any

from .models import KeywordRule, MatchOccurrence


_IGNORED_CHARS = frozenset(" \t\r\n\f\v-_‐‑‒–—―")
_WHITESPACE_RE = re.compile(r"\s+")


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def clean_display_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    parser = _TextExtractor()
    try:
        parser.feed(text)
        parser.close()
        text = " ".join(parser.parts)
    except Exception:
        pass
    text = html.unescape(text)
    text = unicodedata.normalize("NFKC", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def compact_with_map(text: str) -> tuple[str, list[int]]:
    compact: list[str] = []
    positions: list[int] = []
    normalized = unicodedata.normalize("NFKC", text)
    for index, char in enumerate(normalized):
        if char in _IGNORED_CHARS or char.isspace():
            continue
        folded = char.casefold()
        compact.extend(folded)
        positions.extend([index] * len(folded))
    return "".join(compact), positions


def normalize_for_match(text: str) -> str:
    return compact_with_map(clean_display_text(text))[0]


def iter_text_fields(value: Any, prefix: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        cleaned = clean_display_text(value)
        if cleaned:
            yield prefix or "value", cleaned
        return
    if isinstance(value, Mapping):
        for key, child in value.items():
            child_prefix = f"{prefix}.{key}" if prefix else str(key)
            yield from iter_text_fields(child, child_prefix)
        return
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        for index, child in enumerate(value):
            child_prefix = f"{prefix}[{index}]" if prefix else f"[{index}]"
            yield from iter_text_fields(child, child_prefix)


def _make_snippet(text: str, positions: list[int], start: int, length: int) -> str:
    if not positions:
        return text[:240]
    original_start = positions[start]
    end_index = min(start + max(length - 1, 0), len(positions) - 1)
    original_end = positions[end_index] + 1
    left = max(0, original_start - 70)
    right = min(len(text), original_end + 110)
    prefix = "…" if left else ""
    suffix = "…" if right < len(text) else ""
    return f"{prefix}{text[left:right].strip()}{suffix}"


def match_payload(
    payload: Mapping[str, Any],
    rules: Sequence[KeywordRule],
    *,
    max_occurrences_per_keyword: int = 3,
    preferred_field_patterns: Sequence[str] = (),
) -> list[MatchOccurrence]:
    fields = []
    for field, text in iter_text_fields(payload):
        compact, positions = compact_with_map(text)
        if compact:
            fields.append((field, text, compact, positions))
    if preferred_field_patterns:
        fields.sort(
            key=lambda item: not any(
                fnmatchcase(item[0], pattern)
                for pattern in preferred_field_patterns
            )
        )

    occurrences: list[MatchOccurrence] = []
    for rule in rules:
        rule_hits = 0
        seen_fields: set[str] = set()
        for field, text, compact, positions in fields:
            if field in seen_fields:
                continue
            for alias in rule.aliases:
                alias_compact = normalize_for_match(alias)
                if not alias_compact:
                    continue
                start = compact.find(alias_compact)
                if start < 0:
                    continue
                occurrences.append(
                    MatchOccurrence(
                        keyword=rule.label,
                        alias=alias,
                        field=field,
                        snippet=_make_snippet(text, positions, start, len(alias_compact)),
                    )
                )
                seen_fields.add(field)
                rule_hits += 1
                break
            if rule_hits >= max_occurrences_per_keyword:
                break
    return occurrences
