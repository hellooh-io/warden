"""Codex: the repo's skills and MCP servers, written where Codex reads them (checked on codex-cli 0.153.4).

- Skills: Codex reads a project's ``.agents/skills/<name>/SKILL.md``. A native plugin's skills are linked in
  from the plugin's cache (Codex's own, else Claude Code's), unless Codex has the plugin enabled itself.
  An on-demand skill (one the repo marks so, or a workflow's step) gets a folder with a copy of its SKILL.md
  (a linked one does not load), links to the rest, and ``agents/openai.yaml`` with
  ``policy.allow_implicit_invocation: false``: out of the model's skill list, still loaded by ``$name``. A
  workflow's copy lists its steps' files, so the model can follow it. A hidden skill is not linked at all.
- MCP servers, and warden's own server when something sits behind it, go in a marked block of the
  project's ``.codex/config.toml``. Codex reads that file only in a project the person trusts in Codex.
- What Codex has no per-project switch for (a plugin Codex itself enables, a plugin's hooks, the / menu)
  is reported, not faked.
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


def _codex_enabled(ctx) -> set:
    try:
        d = tomllib.loads((_codex_home(ctx) / "config.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return set()
    return {k for k, v in (d.get("plugins") or {}).items() if isinstance(v, dict) and v.get("enabled")}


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
            ctx.warnings.append(f"codex: {key} is enabled in Codex itself, so its workflow steps stay in Codex's skill list")
        if p["state"] != "native" and key in enabled:
            ctx.warnings.append(f"codex: {key} is enabled in Codex itself, which has no per-project switch; "
                                f"it stays on here (`codex plugin remove {key}` takes it out everywhere)")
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
    if block:
        ctx.warnings.append("codex: Codex reads .codex/config.toml only once you trust this project in Codex")
    for key, p in cfg.plugins.items():
        if p["state"] == "warden" and ctx.cenv.plugin_hooks(key):
            ctx.warnings.append(f"codex: {key}'s hooks are Claude Code hooks; they do not run in Codex")
    return acts


def down(ctx) -> None:
    led = ctx.section(NAME)
    for name in list(led.get("skills", [])):
        _unplace(ctx, name)
    if led.get("config"):
        _write_block(ctx, "")
    ctx.ledger[NAME] = {}
