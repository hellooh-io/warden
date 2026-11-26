"""warden-managed hooks: copies of migrated plugins' hooks in ~/.claude/settings.json.

A fully migrated plugin is disabled in Claude Code, and that stops its hooks
(checked by hand: a disabled plugin's SessionStart hook does not run). warden keeps
them running by copying each captured hook into the user's settings, where Claude
Code runs it natively with its own matcher, exit-code and JSON rules. warden owns
no dispatcher.

``hooks.json`` (registry.load_hooks) holds the captured hooks and the exact copies
warden last wrote. ``sync_hooks`` removes those copies and writes the current ones,
so it never touches an entry the user wrote and needs no tag key on the entries.
"""
import json
import shlex
from typing import Any

from .claude_env import plugin_data_dir

_POSIX_SHELLS = (None, "sh", "bash", "zsh")


def _expand(value, subs):
    if isinstance(value, str):
        for k, v in subs.items():
            value = value.replace(k, v)
        return value
    if isinstance(value, list):
        return [_expand(v, subs) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v, subs) for k, v in value.items()}
    return value


def copy_entry(record: dict[str, Any], home) -> dict[str, Any]:
    """The settings copy of one captured hook: ``{event, matcher, hook}``.

    ``${CLAUDE_PLUGIN_ROOT}`` and ``${CLAUDE_PLUGIN_DATA}`` are expanded in every string,
    because user settings hooks do not get those variables. A ``command`` hook also
    gets ``export CLAUDE_PLUGIN_ROOT=<root> CLAUDE_PLUGIN_DATA=<data>; `` in front, so
    a bare ``$CLAUDE_PLUGIN_ROOT`` and a script that reads the environment still work
    (Claude Code runs command hooks through ``sh -c``).
    """
    root = str(record["plugin_root"])
    data = str(plugin_data_dir(home, record["plugin"]))
    hook = _expand(record["hook"], {"${CLAUDE_PLUGIN_ROOT}": root, "${CLAUDE_PLUGIN_DATA}": data})
    # shortcut: the env prefix is POSIX-only; on Windows (PowerShell) and for exec-form hooks
    # (args) only the textual expansion applies. Upgrade if a Windows user migrates a plugin
    # whose script reads the environment.
    if (hook.get("type", "command") == "command" and isinstance(hook.get("command"), str)
            and "args" not in hook and hook.get("shell") in _POSIX_SHELLS):
        # export, not an assignment prefix: sh expands a bare $CLAUDE_PLUGIN_ROOT in the
        # command's own words before a `VAR=x cmd` prefix applies (seen in a real session).
        hook["command"] = (f"export CLAUDE_PLUGIN_ROOT={shlex.quote(root)} "
                           f"CLAUDE_PLUGIN_DATA={shlex.quote(data)}; {hook['command']}")
    return {"event": record["event"], "matcher": record.get("matcher"), "hook": hook}


def _remove(settings: dict, written: dict) -> bool:
    """Drop one handler equal to ``written`` from its event and matcher. True if found."""
    hooks = settings.get("hooks")
    groups = hooks.get(written["event"]) if isinstance(hooks, dict) else None
    if not isinstance(groups, list):
        return False
    for group in groups:
        if not isinstance(group, dict) or group.get("matcher") != written.get("matcher"):
            continue
        handlers = group.get("hooks")
        if isinstance(handlers, list) and written["hook"] in handlers:
            handlers.remove(written["hook"])
            if not handlers:
                groups.remove(group)
            if not groups:
                del hooks[written["event"]]
            return True
    return False


def apply_copies(settings: dict, remove: list, add: list) -> dict:
    """``settings`` with the ``remove`` copies taken out and the ``add`` copies put in (a new dict)."""
    out = json.loads(json.dumps(settings))
    removed = False
    for w in remove:
        removed = _remove(out, w) or removed
    if removed and out.get("hooks") == {}:
        del out["hooks"]
    for c in add:
        groups = out.setdefault("hooks", {}).setdefault(c["event"], [])
        group = next((g for g in groups if g.get("__warden_new__") and g.get("matcher") == c.get("matcher")), None)
        if group is None:
            group = {"__warden_new__": True, **({"matcher": c["matcher"]} if c.get("matcher") is not None else {}),
                     "hooks": []}
            groups.append(group)
        group["hooks"].append(c["hook"])
    for groups in (out.get("hooks") or {}).values():
        for g in groups if isinstance(groups, list) else []:
            if isinstance(g, dict):
                g.pop("__warden_new__", None)
    return out


def sync_hooks(env, store: dict, backup_dir, run_id, extra_remove=()) -> dict:
    """Make settings.json hold exactly the copies of ``store["hooks"]``; return the new store.

    Removes every copy in ``store["written"]`` (and ``extra_remove``), then writes the
    current copies under their event and matcher, through ``backup_then_write`` when
    ``backup_dir`` is given. Writes nothing when nothing changes.
    """
    current = env._read_json(env.settings)
    if not isinstance(current, dict):
        raise ValueError(f"{env.settings} is not a JSON object")
    copies = [copy_entry(r, env.home) for r in store.get("hooks", [])]
    new = apply_copies(current, list(store.get("written", [])) + list(extra_remove), copies)
    backup = ""
    if new != current:
        text = json.dumps(new, indent=2)
        if backup_dir is None:
            env.settings.parent.mkdir(parents=True, exist_ok=True)
            env.settings.write_text(text, encoding="utf-8")
        else:
            backup = env.backup_then_write(env.settings, text, backup_dir, run_id)
    # "backup" is the settings backup this call made, if any; save_hooks does not store it.
    return {"hooks": list(store.get("hooks", [])), "written": copies, "backup": backup}
