"""Codex: filled in by the next change."""
NAME = "codex"


def detect(ctx) -> bool:
    return False


def plan(ctx) -> list:
    return []


def down(ctx) -> None:
    ctx.ledger[NAME] = {}
