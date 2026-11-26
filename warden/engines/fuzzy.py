"""The fuzzy engine: warden's word-overlap scorer (search.score), the default.

It has no rank(): route() runs fuzzy as its own built-in lexical path, where priority
and rule boosts add to the text score. This class gives it a name, a summary and
availability for `warden engine list`.
"""
from typing import Any


class Fuzzy:
    name = "fuzzy"
    summary = "Word overlap with names and descriptions: no install, instant, needs shared words."

    def validate(self, options: dict[str, Any]) -> dict[str, Any]:
        if options:
            raise ValueError(f"unknown key(s): {', '.join(sorted(options))}")
        return {}

    def available(self, options: dict[str, Any]) -> tuple[bool, str]:
        return True, "ok"
