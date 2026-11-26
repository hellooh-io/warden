"""The fuzzy engine: warden's word-overlap scorer (search.score), the default.

route() never calls this rank(): it runs fuzzy through its own lexical path, where
priority and rule boosts add to the text score. rank() is the plain score, for code
that calls engines directly.
"""
from typing import Any

from . import Decision, check_no_options
from ..search import score


class Fuzzy:
    name = "fuzzy"
    summary = "Word overlap with names and descriptions: no install, instant, needs shared words."

    def validate(self, options: dict[str, Any]) -> dict[str, Any]:
        return check_no_options(options)

    def available(self, options: dict[str, Any]) -> tuple[bool, str]:
        return True, "ok"

    def rank(self, task: str, entries: list[dict[str, Any]], options: dict[str, Any]) -> Decision:
        scored = [(float(score(e, task)), e) for e in entries]
        return Decision(sorted([p for p in scored if p[0] > 0], key=lambda p: p[0], reverse=True))
