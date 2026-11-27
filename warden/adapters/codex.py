"""Codex: the repo's skills and MCP servers, written where Codex reads them (checked on codex-cli 0.153.4).

- Skills: Codex reads a project's ``.agents/skills/<name>/SKILL.md``. A native plugin's skills are linked in
  from the plugin's cache (Codex's own, else Claude Code's), unless Codex has the plugin enabled itself.
  An on-demand skill (one the repo marks so, or a workflow's step) gets a folder with a copy of its SKILL.md
  (a linked one does not load), links to the rest, and ``agents/openai.yaml`` with
  ``policy.allow_implicit_invocation: false``: out of the model's skill list, still loaded by ``$name``. A
  workflow's copy lists its steps' files, so the model can follow it. A hidden skill is not linked at all.
- MCP servers, and warden's own server when something sits behind it, go in a marked block of the
  project's ``.codex/config.toml``. Codex reads that file only in a project the person trusts in Codex.
- A plugin's hooks go in the project's ``.codex/hooks.json`` (Claude Code's shape; Codex gives them the
  same input). Codex runs them once the person approves them in Codex.
- A plugin Codex enables itself has no per-project switch in Codex (``[[skills.config]]`` works only in
  the user config, checked), so it stays on unless the person hands it over with `warden codex manage`.
  `warden allow --codex` also trusts the project in Codex, which it needs to read ``.codex/``.
Everything warden writes here holds machine paths, so it is kept out of git with ``.git/info/exclude``.
"""
import json, os, pathlib, shutil, tomllib

from ..up import Action, warden_command, warden_pythonpath
from .claude_code import _exclude

NAME = "codex"
BEGIN, END = "# warden:begin (written by `warden up`; edit .warden/ instead)", "# warden:end"


def _codex_home(ctx) -> pathlib.Path:
    return pathlib.Path(os.environ.get("CODEX_HOME") or (ctx.home / ".codex"))


def detect(ctx) -> bool:
    return _codex_home(ctx).is_dir()


def _user_config(home) -> pathlib.Path:
    return pathlib.Path(os.environ.get("CODEX_HOME") or (pathlib.Path(home) / ".codex")) / "config.toml"


def _codex_enabled(ctx) -> set:
    """Plugins Codex enables itself, less the ones the person handed to warden."""
    try:
        d = tomllib.loads(_user_config(ctx.home).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return set()
    managed = set(getattr(ctx.base, "codex_managed", []) or [])
    return {k for k, v in (d.get("plugins") or {}).items() if isinstance(v, dict) and v.get("enabled") and k not in managed}


def _trusted(ctx) -> bool:
    try:
        d = tomllib.loads(_user_config(ctx.home).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return False
    return ((d.get("projects") or {}).get(str(ctx.cfg.root)) or {}).get("trust_level") == "trusted"


def set_user_key(home, table, key, value) -> None:
    """Sets ``key = value`` (a TOML literal) in ``[table]`` of Codex's own config.toml, adding the table when
    it is not there; every other line stays as it is."""
    p = _user_config(home)
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []
    head = f"[{table}]"
    if head in (l.strip() for l in lines):
        start = next(i for i, l in enumerate(lines) if l.strip() == head)
        end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
        at = next((i for i in range(start + 1, end) if lines[i].split("=", 1)[0].strip() == key), None)
        if at is None:
            lines.insert(start + 1, f"{key} = {value}")
        else:
            lines[at] = f"{key} = {value}"
    else:
        lines += ([""] if lines and lines[-1].strip() else []) + [head, f"{key} = {value}"]
    new = "\n".join(lines) + "\n"
    tomllib.loads(new)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(new, encoding="utf-8")


def trust_project(home, root) -> None:
    """What answering yes to Codex's own "trust this project?" writes."""
    set_user_key(home, f'projects.{_toml_str(str(root))}', "trust_level", '"trusted"')


def manage(home, reg, key, on: bool) -> None:
    """Hands plugin ``key`` to warden in Codex (off in Codex itself; each repo that declares it gets its
    skills), or gives it back (on again in Codex)."""
    set_user_key(home, f"plugins.{_toml_str(key)}", "enabled", "false" if on else "true")
    reg.codex_managed = [k for k in reg.codex_managed if k != key] + ([key] if on else [])


def _plugin_skills_root(ctx, key):
    plugin, _, market = key.partition("@")
    base = _codex_home(ctx) / "plugins" / "cache" / market / plugin
    versions = sorted(d for d in base.iterdir() if d.is_dir()) if base.is_dir() else []
    root = versions[-1] if versions else ctx.cenv.plugin_root(key)
    return (root / "skills") if root and (root / "skills").is_dir() else None


def wanted_skills(ctx) -> dict:
    """``.agents/skills`` entry name -> {src, on_demand, text}. ``text`` is the SKILL.md to write as a real
    file (Codex does not load an on-demand skill through a linked SKILL.md, checked); None links the folder."""
    cfg, out, refs = ctx.cfg, {}, {}
    steps = {s for kids in cfg.workflows.values() for s in kids}
    enabled = _codex_enabled(ctx)
    for key, p in sorted(cfg.plugins.items()):
        if p["state"] != "native" or key in enabled:
            continue
        root = _plugin_skills_root(ctx, key)
        if root is None:
            ctx.warnings.append(f"codex: {key} is in no plugin cache here; install it (for Codex or Claude Code) first")
            continue
        bare = key.split("@")[0]
        for md in sorted(root.glob("*/SKILL.md")):
            ref = f"{bare}:{md.parent.name}"
            vis = (cfg.skills.get(ref) or {}).get("visibility")
            if vis == "hidden":
                continue
            name = f"{bare}-{md.parent.name}"
            od = vis == "on-demand" or (ref in steps and vis != "listed")
            out[name] = {"src": md.parent, "on_demand": od, "text": md.read_text(encoding="utf-8") if od else None}
            refs[ref] = name
    for parent, kids in cfg.workflows.items():  # a workflow names its steps' files, so Codex can follow it
        entry = out.get(refs.get(parent))
        listed = [(k, refs[k]) for k in kids if k in refs]
        if entry and listed:
            text = entry["text"] or (entry["src"] / "SKILL.md").read_text(encoding="utf-8")
            entry["text"] = (text.rstrip("\n") + "\n\n---\nThis workflow's steps are kept out of your skill list. "
                             "When it calls for one, read that step's SKILL.md and follow it:\n"
                             + "".join(f"- {k}: .agents/skills/{n}/SKILL.md\n" for k, n in listed))
    for key, p in cfg.plugins.items():
        bare = key.split("@")[0]
        if p["state"] == "native" and key in enabled and any(r.startswith(bare + ":") for r in steps):
            ctx.warnings.append(f"codex: {key} is enabled in Codex itself, so its workflow steps stay in Codex's skill list; "
                                f"`warden codex manage {key}` hands it to warden, per repo")
        if p["state"] != "native" and key in enabled:
            ctx.warnings.append(f"codex: {key} is enabled in Codex itself, which has no per-project switch, so it stays "
                                f"on here; `warden codex manage {key}` hands it to warden, per repo")
    return out


def _entry_ok(dest, w) -> bool:
    if w["text"] is None:
        return dest.is_symlink() and dest.resolve() == w["src"].resolve()
    md = dest / "SKILL.md"
    return (dest.is_dir() and not dest.is_symlink() and md.is_file() and not md.is_symlink()
            and md.read_text(encoding="utf-8") == w["text"]
            and (not w["on_demand"] or (dest / "agents" / "openai.yaml").is_file()))


def _place(ctx, name, w) -> None:
    dest = ctx.cfg.root / ".agents" / "skills" / name
    src = w["src"]
    _remove_entry(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if w["text"] is None:
        dest.symlink_to(src.resolve(), target_is_directory=True)
    else:
        dest.mkdir()
        for child in src.iterdir():
            if child.name not in ("agents", "SKILL.md"):
                (dest / child.name).symlink_to(child.resolve())
        (dest / "SKILL.md").write_text(w["text"], encoding="utf-8")
        theirs = src / "agents" / "openai.yaml"
        base = theirs.read_text(encoding="utf-8").rstrip() + "\n" if theirs.is_file() else ""
        if w["on_demand"] and "policy:" in base:
            ctx.warnings.append(f"codex: {name} sets its own policy; left as the skill has it")
        elif w["on_demand"]:
            base += "policy:\n  allow_implicit_invocation: false\n"
        if base:
            (dest / "agents").mkdir()
            (dest / "agents" / "openai.yaml").write_text(base, encoding="utf-8")
    ctx.section(NAME).setdefault("skills", [])
    if name not in ctx.section(NAME)["skills"]:
        ctx.section(NAME)["skills"].append(name)
    _exclude(ctx.cfg.root, f".agents/skills/{name}")


def _remove_entry(dest) -> None:
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.is_dir():
        shutil.rmtree(dest)  # only ever a folder warden made (it is in the ledger)


def _unplace(ctx, name) -> None:
    _remove_entry(ctx.cfg.root / ".agents" / "skills" / name)
    ctx.section(NAME)["skills"] = [n for n in ctx.section(NAME).get("skills", []) if n != name]


# --------------------------------------------------------------------------- #
# .codex/config.toml: one marked block, rewritten whole, the rest of the file untouched.
# --------------------------------------------------------------------------- #
def _config(ctx) -> pathlib.Path:
    return ctx.cfg.root / ".codex" / "config.toml"


def _split(text):
    if BEGIN in text and END in text:
        a, rest = text.split(BEGIN, 1)
        block, b = rest.split(END, 1)
        return a, block, b
    return text, None, ""


def _toml_str(s) -> str:
    return json.dumps(str(s))  # a JSON string is a valid TOML basic string


def _toml_key(k) -> str:
    return k if k.replace("-", "").replace("_", "").isalnum() else _toml_str(k)


def wanted_block(ctx) -> str:
    cfg = ctx.cfg
    servers = {}
    for name, m in sorted(cfg.mcp.items()):
        if m["visibility"] == "native":
            servers[name] = ({"url": m["url"]} if "url" in m else
                             {"command": m["command"], "args": m.get("args", []), "env": m.get("env", {})})
    if (any(p["state"] == "warden" for p in cfg.plugins.values())
            or any(m["visibility"] == "warden" for m in cfg.mcp.values())
            or any(s["type"] == "path" for s in cfg.sources.values()) or cfg.workflows):
        cmd = warden_command("serve")
        servers["warden"] = {"command": cmd[0], "args": cmd[1:],
                             "env": {"PYTHONPATH": warden_pythonpath(), "WARDEN_REPO": str(cfg.root)}}
    lines = []
    for name, s in servers.items():
        lines += ["", f"[mcp_servers.{_toml_key(name)}]"]
        for k, v in s.items():
            if isinstance(v, list):
                lines.append(f"{k} = [{', '.join(_toml_str(x) for x in v)}]")
            elif isinstance(v, dict):
                lines.append(f"{k} = {{ {', '.join(f'{_toml_key(a)} = {_toml_str(b)}' for a, b in v.items())} }}")
            else:
                lines.append(f"{k} = {_toml_str(v)}")
    return "\n".join(lines) + "\n" if lines else ""


def _write_block(ctx, block) -> None:
    p = _config(ctx)
    existed = p.exists()
    text = p.read_text(encoding="utf-8") if existed else ""
    a, _old, b = _split(text)
    parts = [a.strip("\n"), f"{BEGIN}{block}{END}" if block else "", b.strip("\n")]
    new = "\n\n".join(x for x in parts if x)
    new = new + "\n" if new else ""
    tomllib.loads(new)  # a clash with a table the person wrote raises here, before anything is written
    if not new.strip():
        if existed:
            p.unlink()
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(new, encoding="utf-8")
    sec = ctx.section(NAME)
    sec["config"] = bool(block)
    if not existed:
        sec["created_config"] = True
    if sec.get("created_config"):
        _exclude(ctx.cfg.root, ".codex/config.toml")


def plan(ctx) -> list:
    cfg, led = ctx.cfg, ctx.section(NAME)
    acts = []
    want = wanted_skills(ctx)
    base = cfg.root / ".agents" / "skills"
    for name, w in sorted(want.items()):
        dest = base / name
        if _entry_ok(dest, w):
            continue
        if (dest.exists() or dest.is_symlink()) and name not in led.get("skills", []):
            ctx.warnings.append(f"codex: .agents/skills/{name} is already there and not warden's; left as it is")
            continue
        acts.append(Action(NAME, f"link skill {name} into .agents/skills{' (on demand)' if w['on_demand'] else ''}",
                           lambda n=name, w=w: _place(ctx, n, w), gated=True))
    for name in sorted(set(led.get("skills", [])) - set(want)):
        acts.append(Action(NAME, f"remove skill {name} from .agents/skills", lambda n=name: _unplace(ctx, n)))

    block = wanted_block(ctx)
    text = _config(ctx).read_text(encoding="utf-8") if _config(ctx).exists() else ""
    current = _split(text)[1] or ""
    if current != block:
        acts.append(Action(NAME, "write MCP servers into .codex/config.toml" if block else "remove warden's block from .codex/config.toml",
                           lambda: _write_block(ctx, block), gated=bool(block)))
    copies = wanted_hooks(ctx)
    if (block or copies) and not _trusted(ctx):
        ctx.warnings.append("codex: Codex reads .codex/ only in a project you trust in Codex; `warden allow --codex` trusts this one")
    if copies != led.get("hooks", []):
        acts.append(Action(NAME, f"copy {len(copies)} plugin hook{'' if len(copies) == 1 else 's'} into .codex/hooks.json",
                           lambda: _sync_hooks(ctx, copies), gated=bool(copies)))
    if copies:
        ctx.warnings.append("codex: Codex runs a project's hooks once you approve them in Codex (it asks; /hooks lists them)")
    return acts


# Hook events Codex has (codex-cli 0.153.4). Its hooks.json has Claude Code's shape and its hooks get the same input.
CODEX_EVENTS = {"PreToolUse", "PermissionRequest", "PostToolUse", "PreCompact", "PostCompact", "SessionStart",
                "SessionEnd", "UserPromptSubmit", "SubagentStart", "SubagentStop", "Stop"}
TOOL_EVENTS = {"PreToolUse", "PostToolUse", "PermissionRequest"}


def _hooks_file(ctx) -> pathlib.Path:
    return ctx.cfg.root / ".codex" / "hooks.json"


def wanted_hooks(ctx) -> list:
    """The repo's plugins' hooks (native or behind warden: Codex runs none of them on its own), as copies
    for .codex/hooks.json. A Claude Code-only event is left out, and a tool matcher reported."""
    from .. import hooks as H
    out, enabled = [], _codex_enabled(ctx)
    for key, p in sorted(ctx.cfg.plugins.items()):
        if p["state"] == "off" or key in enabled:
            continue
        noted = False
        for r in ctx.cenv.plugin_hooks(key):
            if r["event"] not in CODEX_EVENTS:
                ctx.warnings.append(f"codex: {key}'s {r['event']} hook has no Codex event; left out")
                continue
            if r["event"] in TOOL_EVENTS and r.get("matcher") not in (None, "", "*") and not noted:
                noted = True
                ctx.warnings.append(f"codex: {key}'s tool hooks match Claude Code tool names ({r['matcher']}); "
                                    "Codex's tools are named differently, so those may not fire")
            out.append(H.copy_entry(r, ctx.cenv.home))
    return out


def _sync_hooks(ctx, copies) -> None:
    from .. import hooks as H
    p, sec = _hooks_file(ctx), ctx.section(NAME)
    existed = p.exists()
    d = json.loads(p.read_text(encoding="utf-8")) if existed else {}
    new = H.apply_copies(d, sec.get("hooks", []), copies)
    sec["hooks"] = copies
    if not new and not existed:
        return
    if not new or new == {"hooks": {}}:
        if sec.get("created_hooks"):
            p.unlink(missing_ok=True)
            return
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")
    if not existed:
        sec["created_hooks"] = True
    if sec.get("created_hooks"):
        _exclude(ctx.cfg.root, ".codex/hooks.json")


def down(ctx) -> None:
    led = ctx.section(NAME)
    for name in list(led.get("skills", [])):
        _unplace(ctx, name)
    if led.get("config"):
        _write_block(ctx, "")
    if led.get("hooks"):
        _sync_hooks(ctx, [])
    ctx.ledger[NAME] = {}
