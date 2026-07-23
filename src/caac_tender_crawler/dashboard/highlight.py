from __future__ import annotations

import html
import re
from collections.abc import Iterable

from ..matcher import clean_display_text, compact_with_map, normalize_for_match


def _match_spans(text: str, aliases: Iterable[str]) -> list[tuple[int, int]]:
    compact, positions = compact_with_map(text)
    spans: list[tuple[int, int]] = []
    for alias in dict.fromkeys(alias for alias in aliases if alias):
        needle = normalize_for_match(alias)
        if not needle:
            continue
        for match in re.finditer(re.escape(needle), compact):
            start = positions[match.start()]
            end = positions[match.end() - 1] + 1
            spans.append((start, end))
    if not spans:
        return []

    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def render_highlighted_html(text: str, aliases: Iterable[str]) -> str:
    """Return escaped display text with normalized keyword matches highlighted."""

    display_text = clean_display_text(text)
    spans = _match_spans(display_text, aliases)
    if not spans:
        return html.escape(display_text)

    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.append(html.escape(display_text[cursor:start]))
        parts.append(
            '<mark class="keyword-hit">'
            f"{html.escape(display_text[start:end])}"
            "</mark>"
        )
        cursor = end
    parts.append(html.escape(display_text[cursor:]))
    return "".join(parts)
