"""A repo workflow's steps that a native plugin ships, out of Claude Code's skill list with no mod.

Claude Code has no setting that drops a plugin skill from the model's list (``skillOverrides`` skips
plugin skills, checked on 2.1.331), so warden writes one marked line into the step's SKILL.md,
``disable-model-invocation: true``, which drops it from the list (the / menu keeps it). The Skill tool then
refuses it, so warden's MCP server serves the step instead (``registry.native_steps``), and the
workflow's SKILL.md gets a marked note naming each step to load with warden's ``use_skill``. Like the
/ menu line, this follows the repo a session starts in: `warden menu apply` (the repo's SessionStart
hook, and the mod) writes it for this repo and takes it out everywhere else.

Claude Code reads the mark on every Skill call (checked: a mark written mid-session refuses the next
call), so another session open at the same time in another repo, with no warden server, could not load
the step. That is why a repo turns this on with ``[agents."claude-code"] hide_plugin_steps = true``, and
why nothing is marked unless warden's MCP server is registered where the session runs.
"""
import pathlib

from .menu import _split
from .visibility import first_sentence

MARK = "disable-model-invocation: true  # warden: a workflow step, loaded through warden's use_skill"
NOTE_BEGIN = "<!-- warden:steps -->"
NOTE_END = "<!-- /warden:steps -->"


def note(steps) -> str:
    lines = [NOTE_BEGIN, "", "This workflow's steps are kept out of your skill list. When these instructions call for one, "
             "load it with the `use_skill` tool of the `warden` MCP server, by this exact name:"]
    lines += [f"- {ref}" + (f": {first_sentence(d)}" if d else "") for ref, d in steps]
    return "\n".join(lines + ["", NOTE_END])


def wanted(items, reg, served=True) -> tuple[set, dict]:
    """(SKILL.md paths to mark, workflow SKILL.md path -> note) for the effective registry ``reg``. With no
    warden server to load them (``served`` false) nothing is marked: a marked step would not load at all."""
    native = (getattr(reg, "native_steps", {}) or {}) if served else {}
    marks = set(native.values())
    skills = [i for i in items if i["kind"] == "skill"]
    notes = {}
    for i in skills:
        steps = [c for c in i.get("children") or [] if c in native]
        if steps and i.get("path"):
            desc = {s.get("ref"): s.get("description", "") for s in skills}
            notes[i["path"]] = note([(c, desc.get(c, "")) for c in steps])
    return marks, notes


def _strip_note(body: str) -> str:
    """``body`` without warden's note, byte for byte as it was before the note went in."""
    i, j = body.find("\n\n" + NOTE_BEGIN), body.find(NOTE_END)
    if i == -1 or j == -1:
        return body
    j += len(NOTE_END)
    return body[:i] + body[j + 1 if body[j:j + 1] == "\n" else j:]


def apply(items, reg, dry=False, served=True) -> list[str]:
    """Makes every listed SKILL.md carry exactly the marks and notes ``wanted`` asks for; returns the
    paths it changed (with ``dry``, would change)."""
    marks, notes = wanted(items, reg, served)
    paths = {i["path"] for i in items if i["kind"] == "skill" and i.get("path")} | marks | set(notes)
    changed = []
    for path in sorted(paths):
        f = pathlib.Path(path)
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        parts = _split(text)
        if parts is None or parts[0] is None:
            continue
        lines, rest = parts
        head, body = rest[:4], rest[4:]  # rest starts with "\n---"
        theirs = any(l.split(":", 1)[0].strip() == "disable-model-invocation" for l in lines if l != MARK)
        lines = [l for l in lines if l != MARK] + ([MARK] if path in marks and not theirs else [])
        body = _strip_note(body)
        if path in notes:
            body = body + "\n\n" + notes[path] + "\n"
        new = "---\n" + "\n".join(lines) + head + body
        if new == text:
            continue
        changed.append(path)
        if not dry:
            try:
                f.write_text(new, encoding="utf-8")
            except OSError:
                changed.pop()
    return changed
