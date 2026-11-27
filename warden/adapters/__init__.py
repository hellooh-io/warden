"""One adapter per agent. Each one has ``detect(ctx)`` (is the agent here), ``plan(ctx)`` (the actions that
bring its own files in line with the repo's .warden/, none when they already are) and ``down(ctx)`` (take
out what its ledger says warden wrote). Adapters write only their agent's native files."""
from . import claude_code, codex

ADAPTERS = {"claude-code": claude_code, "codex": codex}
