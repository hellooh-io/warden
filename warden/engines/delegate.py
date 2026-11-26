"""The delegate engine: warden runs no model; the calling agent's subagent makes the pick.

Candidates are the fuzzy top hits merged with the model2vec top hits (when model2vec
is available), deduped, then padded with the remaining entries in catalog order. Routing
cuts them at top_k (default DEFAULT_TOP_K here) and returns them with their routing
descriptions, `chosen: None` and a `delegate` instruction. The order is decided, so the
tie window does not apply.
"""
from typing import Any

from . import Decision, label, union

DEFAULT_TOP_K = 20  # a subagent reads more candidates than routing's default 5
MAX = 100  # top_k's maximum: routing cuts this list, and its first top_k are the same

INSTRUCTION = ("Give the task and these candidates to a small, cheap subagent, "
               "then call the tool or Skill it picks.")


class Delegate:
    summary = "Returns a short list and asks your agent to let a small, cheap subagent pick; no model in warden."

    def validate(self, options: dict[str, Any]) -> dict[str, Any]:
        if options:
            raise ValueError(f"unknown key(s): {', '.join(sorted(options))} (delegate takes only top_k)")
        return {}

    def available(self, options: dict[str, Any]) -> tuple[bool, str]:
        return True, "ok"

    def rank(self, task: str, entries: list[dict[str, Any]], options: dict[str, Any]) -> Decision:
        ranked, ranked_by = union(task, entries, MAX, MAX)
        seen = {label(e) for e in ranked}
        rest = [e for e in entries if label(e) not in seen][:MAX - len(ranked)]
        merged = ranked + rest
        # Rank-based score (1.0 for the first, down to 1/n): the subagent decides, not this number.
        scores = [round(1 - i / len(merged), 4) for i in range(len(merged))]
        reasons = [f"ranked by {ranked_by}"] * len(ranked) + ["unranked (catalog order)"] * len(rest)
        return Decision(list(zip(scores, merged)), decided=True, delegate=INSTRUCTION, reasons=reasons)
