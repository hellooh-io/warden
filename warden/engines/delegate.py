"""The delegate engine: warden runs no model; the calling agent's subagent makes the pick.

Candidates are the fuzzy top hits merged with the model2vec top hits (when model2vec
is available), deduped, then padded with the remaining entries in catalog order, up to
`max_candidates`. Routing returns them with their routing descriptions, `chosen: None`
and a `delegate` instruction.
"""
from typing import Any

from . import Decision, label, union

DEFAULT_MAX = 20

INSTRUCTION = ("Give the task and these candidates to a small, cheap subagent, "
               "then call the tool or Skill it picks.")


class Delegate:
    name = "delegate"
    summary = "Returns a short list and asks your agent to let a small, cheap subagent pick; no model in warden."
    shared_keys = ()  # no tie window, and max_candidates in place of top_k

    def validate(self, options: dict[str, Any]) -> dict[str, Any]:
        shared = sorted({"tie_window", "top_k"} & set(options))
        if shared:
            raise ValueError(f"delegate does not use {' or '.join(shared)}; "
                             "set max_candidates (1 to 100) instead")
        unknown = sorted(set(options) - {"max_candidates"})
        if unknown:
            raise ValueError(f"unknown key(s): {', '.join(unknown)}")
        n = options.get("max_candidates", DEFAULT_MAX)
        if isinstance(n, str) and n.isdigit():
            n = int(n)  # `warden engine use delegate --option max_candidates=10` passes a string
        if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 100:
            raise ValueError("max_candidates must be an integer from 1 to 100")
        return {**options, "max_candidates": n} if "max_candidates" in options else {}

    def available(self, options: dict[str, Any]) -> tuple[bool, str]:
        return True, "ok"

    def rank(self, task: str, entries: list[dict[str, Any]], options: dict[str, Any]) -> Decision:
        cap = options.get("max_candidates", DEFAULT_MAX)
        ranked, ranked_by = union(task, entries, cap, cap)
        seen = {label(e) for e in ranked}
        rest = [e for e in entries if label(e) not in seen][:cap - len(ranked)]
        merged = ranked + rest
        # Rank-based score (1.0 for the first, down to 1/n): the subagent decides, not this number.
        scores = [round(1 - i / len(merged), 4) for i in range(len(merged))]
        reasons = [f"ranked by {ranked_by}"] * len(ranked) + ["unranked (catalog order)"] * len(rest)
        return Decision(list(zip(scores, merged)), decided=True, delegate=INSTRUCTION, reasons=reasons)
