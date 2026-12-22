"""Heading/paragraph-aware chunker with Unicode-codepoint offsets."""
from __future__ import annotations

import re
from dataclasses import dataclass

_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;])|\n+")


@dataclass
class ChunkDraft:
    index: int
    text: str
    char_start: int
    char_end: int
    heading: str | None


def _segments(text: str, max_seg: int) -> list[tuple[int, int]]:
    """Return non-overlapping (start, end) spans covering text, split on sentences."""
    spans: list[tuple[int, int]] = []
    pos = 0
    for m in _SENT_SPLIT.finditer(text):
        end = m.end()
        if end > pos:
            spans.append((pos, end))
        pos = end
    if pos < len(text):
        spans.append((pos, len(text)))
    # hard-split overlong spans
    out: list[tuple[int, int]] = []
    for s, e in spans:
        while e - s > max_seg:
            out.append((s, s + max_seg))
            s += max_seg
        if e > s:
            out.append((s, e))
    return out


def chunk_text(
    text: str,
    *,
    target_chars: int = 380,
    overlap_chars: int = 60,
    max_chars: int = 800,
) -> list[ChunkDraft]:
    text = text.replace("\r\n", "\n").strip()
    if not text:
        return []
    heading = text.splitlines()[0].strip()[:120] if text.splitlines()[0].strip() and len(text.splitlines()[0]) <= 120 else None
    segs = _segments(text, max_chars)
    chunks: list[ChunkDraft] = []
    i = 0
    while i < len(segs):
        start_idx = i
        start = segs[i][0]
        end = segs[i][1]
        j = i + 1
        while j < len(segs) and (segs[j][1] - start) <= target_chars:
            end = segs[j][1]
            j += 1
        body = text[start:end].strip()
        if body:
            chunks.append(
                ChunkDraft(
                    index=len(chunks),
                    text=body,
                    char_start=start,
                    char_end=end,
                    heading=heading,
                )
            )
        if j >= len(segs):
            break
        # overlap: step back to include trailing segment(s) up to overlap_chars
        back = j - 1
        while back > start_idx and (end - segs[back][0]) <= overlap_chars and back > i:
            back -= 1
        i = max(back, start_idx + 1)
    return chunks