"""The delegate engine: warden runs no model; the calling agent's subagent makes the pick.

Candidates are the fuzzy top hits merged with the model2vec top hits (when model2vec
is available), deduped; routing caps them at top_k and returns `chosen: None` with a
`delegate` instruction.
"""
from typing import Any

from . import Decision, check_no_options
from . import model2vec
from ..search import score

POOL = 20  # top_k's maximum: routing cuts the union to top_k, and its first top_k are the same

INSTRUCTION = ("Give the task and these candidates to a small, cheap subagent, "
               "then call the tool or Skill it picks.")


class Delegate:
    name = "delegate"
    summary = "Returns a short list and asks your agent to let a small, cheap subagent pick; no model in warden."

    def validate(self, options: dict[str, Any]) -> dict[str, Any]:
        return check_no_options(options)

    def available(self, options: dict[str, Any]) -> tuple[bool, str]:
        return True, "ok"

    def rank(self, task: str, entries: list[dict[str, Any]], options: dict[str, Any]) -> Decision:
        # The score is the fuzzy word overlap, for display only: the subagent decides.
        merged = model2vec.union(task, entries, POOL, POOL)
        return Decision([(float(score(e, task)), e) for e in merged], decided=True, delegate=INSTRUCTION)
