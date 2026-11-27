"""Keeps hidden skills out of Claude Code's / menu with the skill's own `user-invocable: false`.

A skill hides when it is a workflow's step or the registry's ``menu`` says so (``warden status``'s
``in_menu``). warden writes one marked line into that SKILL.md's frontmatter and removes only its own
line when the skill shows again; a skill that sets ``user-invocable`` itself is left alone. Claude can
still load a hidden skill (the Skill tool, its workflow). A plugin update rewrites its files, so this
runs again after every change and at each session start (the warden mod).
"""
import pathlib

MARK = "user-invocable: false  # warden: hidden from the / menu (warden menu show <name> brings it back)"


def _split(text: str):
    """(frontmatter lines, rest) of a SKILL.md, or None when it has no frontmatter."""
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    return text[4:end].split("\n") if text[3:4] == "\n" else None, text[end:]


def apply(items, dry=False) -> list[str]:
    """Sets each skill's marker to match its ``in_menu``; returns the SKILL.md paths it changed (with
    ``dry``, would change, writing nothing)."""
    changed, done = [], set()
    for item in items:
        path = item.get("path")
        if item.get("kind") != "skill" or not path or path in done:
            continue
        done.add(path)
        f = pathlib.Path(path)
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        parts = _split(text)
        if parts is None or parts[0] is None:
            continue
        lines, rest = parts
        ours = MARK in lines
        theirs = any(l.split(":", 1)[0].strip() == "user-invocable" for l in lines if l != MARK)
        hide = item.get("in_menu") is False
        if hide and not ours and not theirs:
            lines = lines + [MARK]
        elif not hide and ours:
            lines = [l for l in lines if l != MARK]
        else:
            continue
        if dry:
            changed.append(path)
            continue
        try:
            f.write_text("---\n" + "\n".join(lines) + rest, encoding="utf-8")
            changed.append(path)
        except OSError:
            continue
    return changed
