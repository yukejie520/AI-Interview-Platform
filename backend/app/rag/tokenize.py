"""Deterministic tokenizer shared by BM25 and the local hash embedder.

Handles mixed Chinese/English technical text: English/API identifiers are kept
intact (so ``containsKey`` / ``ConcurrentHashMap`` stay meaningful), CJK runs
are indexed as character bigrams.
"""
from __future__ import annotations

import re

_WORD_RE = re.compile(r"[a-zA-Z0-9_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")

_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "to", "of",
    "and", "or", "in", "on", "for", "with", "that", "this", "it", "its", "as", "at",
    "by", "from", "not", "can", "will", "would", "should", "could", "if", "then",
    "else", "than", "so", "but", "what", "how", "why", "when", "which", "who",
    "does", "do", "did", "has", "have", "had", "into", "about", "there", "their",
}
_CJK_STOP = {"的是", "了什", "么是", "是什", "什么", "怎么", "如何", "为什么", "可以", "我们", "你们", "他们", "一个", "这个", "那个", "以及", "或者", "如果", "因为", "所以", "但是", "然后", "就是", "还是", "不是", "有哪", "哪些"}


def tokenize(text: str) -> list[str]:
    if not text:
        return []
    lowered = text.lower()
    tokens: list[str] = []
    for m in _WORD_RE.finditer(lowered):
        w = m.group(0)
        if len(w) < 2 and not w.isdigit():
            continue
        if w in _STOPWORDS:
            continue
        tokens.append(w)
    for m in _CJK_RE.finditer(lowered):
        seg = m.group(0)
        if len(seg) == 1:
            tokens.append(seg)
            continue
        for i in range(len(seg) - 1):
            bg = seg[i : i + 2]
            if bg not in _CJK_STOP:
                tokens.append(bg)
    return tokens