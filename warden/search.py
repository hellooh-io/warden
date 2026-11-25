"""Scores catalog entries (tools + skills) against a free-text or regex query.

One function handles both query styles (regex and plain-English keywords)
instead of exposing two separate search tools like Anthropic's
tool_search_tool_regex / tool_search_tool_bm25 split: we fully control the
matcher, so there's no need for the model to pick a mode up front.
"""
import re
from typing import Any


def _blob(entry: dict[str, Any]) -> str:
    parts = [entry.get("name", ""), entry.get("description", "")]
    schema = entry.get("input_schema") or {}
    parts += list(schema.get("properties", {}).keys())
    return " ".join(parts)


# Filler that appears in nearly every description and says nothing about intent.
_STOPWORDS = {"and", "the", "for", "with", "need", "want", "can", "you", "use", "this", "that", "from", "into", "how"}


def _term_hits(term: str, words: list[str]) -> int:
    # Shared prefix in either direction, so "dig" matches "digging" and "gardening" matches "garden".
    # The reverse side skips filler too, or "format"/"user" would hit every "for"/"use".
    return sum(
        w.startswith(term) or (len(w) >= 4 and w not in _STOPWORDS and term.startswith(w))
        for w in words
    )


def score(entry: dict[str, Any], query: str) -> int:
    blob = _blob(entry).lower()
    q = query.strip().lower()
    if not q:
        return 0

    total = 0
    try:
        total += len(re.findall(query, blob, re.IGNORECASE))
    except re.error:
        pass  # not a valid regex; keyword scoring below still applies

    # Whole-word matches only: raw substring counts let "a"/"i" hit every letter,
    # so the longest description won regardless of intent.
    words = re.findall(r"[a-z0-9]+", blob)
    terms = {t for t in re.findall(r"[a-z0-9]+", q) if len(t) >= 3 and t not in _STOPWORDS}
    total += sum(_term_hits(t, words) for t in terms)
    return total


def search_catalog(entries: list[dict[str, Any]], query: str, limit: int = 5) -> list[dict[str, Any]]:
    scored = [(score(e, query), e) for e in entries]
    scored = [(s, e) for s, e in scored if s > 0]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [e for _, e in scored[:limit]]
