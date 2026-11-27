"""Claude Code: the repo's plugins, MCP servers, hooks and / menu, written into Claude Code's own files.

- Marketplaces and installs go through `claude plugin ... --scope local`, run in the repo, so the install
  and its ``enabledPlugins`` entry land in that repo's ``.claude/settings.local.json``.
- native/off is ``enabledPlugins`` in that file. warden: off there too, its hooks copied into that file
  (a disabled plugin's hooks stop) and its skills served by warden's MCP server, registered for the repo.
- MCP servers go into ``~/.claude.json``'s ``projects[<repo>]`` (Claude Code's local scope).
- A project or personal skill's visibility is ``skillOverrides`` (Claude Code ignores it for plugin skills,
  checked on 2.1.331). The / menu is the SKILL.md ``user-invocable`` line (warden/menu.py), and a native
  plugin's on-demand skill (a workflow step) a marked ``disable-model-invocation`` line, served by warden's
  MCP server instead (warden/steps.py). Both are reapplied by a SessionStart hook in the repo, so a session
  in another repo puts its own back.
"""
import importlib.util, json, pathlib, shlex

from .. import hooks as H
from ..up import Action, installed_entry, warden_command, warden_pythonpath

NAME = "claude-code"
SERVER = "warden"


def detect(ctx) -> bool:
    return (ctx.cenv.home / ".claude").is_dir()


def _local(ctx) -> pathlib.Path:
    return ctx.cfg.root / ".claude" / "settings.local.json"


def _read_local(ctx) -> dict:
    p = _local(ctx)
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    if not isinstance(d, dict):
        raise ValueError(f"{p} is not a JSON object")
    return d


def _write_local(ctx, d) -> None:
    p = _local(ctx)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
    _exclude(ctx.cfg.root, ".claude/settings.local.json")


def _exclude(root, rel) -> None:
    """Keep a file warden writes out of git without touching the repo's own .gitignore."""
    info = pathlib.Path(root) / ".git" / "info"
    if not info.is_dir():
        return
    ex = info / "exclude"
    lines = ex.read_text(encoding="utf-8").splitlines() if ex.exists() else []
    if rel not in lines:
        ex.write_text("\n".join([*lines, rel]) + "\n", encoding="utf-8")


def _claude_json(ctx) -> dict:
    return ctx.cenv._read_json(ctx.cenv.claude_json)


def _project_mcp(ctx) -> dict:
    return ((_claude_json(ctx).get("projects") or {}).get(str(ctx.cfg.root)) or {}).get("mcpServers") or {}


def _set_project_mcp(ctx, name, value) -> None:
    d = _claude_json(ctx)
    servers = d.setdefault("projects", {}).setdefault(str(ctx.cfg.root), {}).setdefault("mcpServers", {})
    if value is None:
        servers.pop(name, None)
    else:
        servers[name] = value
    ctx.cenv.claude_json.write_text(json.dumps(d, indent=2), encoding="utf-8")


def _mcp_value(m) -> dict:
    if "url" in m:
        return {"type": "http", "url": m["url"]}
    return {"command": m["command"], "args": list(m.get("args", [])), "env": dict(m.get("env", {}))}


def _warden_value(ctx) -> dict:
    cmd = warden_command("serve")
    return {"command": cmd[0], "args": cmd[1:],
            "env": {"PYTHONPATH": warden_pythonpath(), "WARDEN_REPO": str(ctx.cfg.root)}}


def session_hook(ctx) -> dict:
    """The SessionStart copy that reapplies this repo's / menu at every session start in it."""
    env = f"WARDEN_REPO={shlex.quote(str(ctx.cfg.root))} PYTHONPATH={shlex.quote(warden_pythonpath())}"
    cmd = " ".join(shlex.quote(a) for a in warden_command("menu", "apply"))
    return {"event": "SessionStart", "matcher": None,
            "hook": {"type": "command", "command": f"{env} {cmd} >/dev/null 2>&1 || true"}}


def _overrides(ctx) -> dict:
    """skillOverrides for the repo's project and personal skills (refs without a plugin)."""
    cfg, out = ctx.cfg, {}
    steps = {s for kids in cfg.workflows.values() for s in kids}
    for ref in steps:
        if ":" not in ref:
            out[ref] = "user-invocable-only"
    for ref, s in cfg.skills.items():
        if ":" in ref:
            continue
        v = s.get("visibility")
        if v == "on-demand":
            out[ref] = "user-invocable-only"
        elif v == "hidden":
            out[ref] = "off"
        elif v == "listed":
            out.pop(ref, None)
    return out


def plan(ctx) -> list:
    cfg, cenv, led = ctx.cfg, ctx.cenv, ctx.section(NAME)
    root = str(cfg.root)
    acts = []

    def run(argv):
        code, out = ctx.runner(argv, cwd=root)
        if code != 0:
            raise RuntimeError(out or f"{argv[0]} exited {code}")

    # Marketplaces and installs.
    known = set(cenv._read_json(cenv.plugins_cache.parent / "known_marketplaces.json"))
    for name, src in cfg.sources.items():
        if src["type"] == "marketplace" and name not in known:
            acts.append(Action(NAME, f"add marketplace {name} ({src['repo']})",
                               lambda s=src: run(["claude", "plugin", "marketplace", "add", s["repo"], "--scope", "local"]),
                               gated=True))
    for key, p in sorted(cfg.plugins.items()):
        if p["state"] != "off" and installed_entry(cenv, key, root) is None:
            acts.append(Action(NAME, f"install {key} for this repo", lambda k=key: _install(ctx, run, k), gated=True))

    # native / warden / off.
    have = cenv.enabled_plugins(cfg.root)
    for key, p in sorted(cfg.plugins.items()):
        want = p["state"] == "native"
        if have.get(key) is not want:
            acts.append(Action(NAME, f"{'enable' if want else 'disable'} {key} in this repo",
                               lambda k=key, w=want: _set_enabled(ctx, k, w), gated=want))

    # A plugin behind warden: its hooks, copied into the repo's settings.
    copies = [H.copy_entry(r, cenv.home) for key, p in sorted(cfg.plugins.items()) if p["state"] == "warden"
              for r in cenv.plugin_hooks(key)]
    if copies != led.get("hooks", []):
        acts.append(Action(NAME, f"copy {len(copies)} hook{'' if len(copies) == 1 else 's'} of plugins behind warden into this repo",
                           lambda: _sync_hooks(ctx, "hooks", copies), gated=bool(copies)))

    # warden's MCP server, where something sits behind it.
    behind = (any(p["state"] == "warden" for p in cfg.plugins.values())
              or any(m["visibility"] == "warden" for m in cfg.mcp.values())
              or any(s["type"] == "path" for s in cfg.sources.values())
              or bool(getattr(ctx.reg, "native_steps", {})))
    user_has = SERVER in (_claude_json(ctx).get("mcpServers") or {})
    current = _project_mcp(ctx).get(SERVER)
    can_serve = importlib.util.find_spec("mcp") is not None
    serves = user_has or current is not None or (behind and can_serve)
    if behind and not user_has and current != _warden_value(ctx):
        if not can_serve:
            ctx.warnings.append("warden's MCP server needs the `mcp` package in this Python (pip install warden); "
                                "not registered, so nothing waits on it")
        else:
            acts.append(Action(NAME, "register warden's MCP server for this repo",
                               lambda: _write_mcp(ctx, SERVER, _warden_value(ctx))))
    elif not behind and SERVER in led.get("mcp", {}):
        acts.append(Action(NAME, "remove warden's MCP server from this repo", lambda: _write_mcp(ctx, SERVER, None)))

    # The repo's own MCP servers.
    project = _project_mcp(ctx)
    for name, m in sorted(cfg.mcp.items()):
        want = _mcp_value(m) if m["visibility"] == "native" else None
        cur = project.get(name)
        if want is not None and cur != want:
            if cur is not None and name not in led.get("mcp", {}):
                ctx.warnings.append(f"MCP server {name} is already set for this repo; left as it is")
                continue
            acts.append(Action(NAME, f"set MCP server {name} for this repo", lambda n=name, v=want: _write_mcp(ctx, n, v), gated=True))
        elif want is None and name in led.get("mcp", {}):
            acts.append(Action(NAME, f"remove MCP server {name} from this repo", lambda n=name: _write_mcp(ctx, n, None)))
    for name in sorted(set(led.get("mcp", {})) - set(cfg.mcp) - {SERVER}):
        acts.append(Action(NAME, f"remove MCP server {name} (gone from .warden/)", lambda n=name: _write_mcp(ctx, n, None)))

    # Skill visibility: skillOverrides for project and personal skills; plugin skills say why not.
    want_over = _overrides(ctx)
    cur_over = _read_local(ctx).get("skillOverrides") or {}
    ours = led.get("overrides", {})
    if any(cur_over.get(k) != v for k, v in want_over.items()) or set(ours) - set(want_over):
        acts.append(Action(NAME, f"set skillOverrides for {', '.join(sorted(want_over)) or 'no skills'}",
                           lambda: _sync_overrides(ctx, want_over)))

    if not cfg.claude_hide_steps:
        steps_of = {r for kids in cfg.workflows.values() for r in kids} | {r for r, v in cfg.skills.items() if v.get("visibility") == "on-demand"}
        native = [r for r in sorted(steps_of) if ":" in r and (cfg.plugins.get(next((k for k in cfg.plugins if k.split("@")[0] == r.split(":")[0]), ""), {}) or {}).get("state", "native") == "native"]
        if native:
            ctx.warnings.append(f"{', '.join(native)} stay{'s' if len(native) == 1 else ''} in Claude Code's skill list unless the warden mod is loaded. "
                                '[agents."claude-code"] hide_plugin_steps = true takes them out with no mod, through the shared plugin cache, '
                                "so a session open in another repo at the same time cannot load them")
    elif not serves:
        ctx.warnings.append("hide_plugin_steps is on, but warden's MCP server cannot run here, so the steps stay listed")

    # The / menu: the SKILL.md lines now, and a SessionStart hook that puts this repo's back.
    wants_menu = bool(cfg.workflows) or any("menu" in s or "visibility" in s for s in cfg.skills.values())
    hook = [session_hook(ctx)] if wants_menu else []
    if hook != led.get("session_hook", []):
        acts.append(Action(NAME, "reapply this repo's / menu at each session start" if hook else "remove the / menu hook",
                           lambda: _sync_hooks(ctx, "session_hook", hook)))
    from .. import menu, steps
    from ..status import status
    items = status(ctx.reg, cenv)["items"]
    pending = set(menu.apply(items, dry=True)) | set(steps.apply(items, ctx.reg, dry=True, served=serves))
    if pending:
        def write():
            fresh = status(ctx.reg, cenv)["items"]
            menu.apply(fresh)
            steps.apply(fresh, ctx.reg, served=serves)
        acts.append(Action(NAME, f"update the / menu and on-demand lines in {len(pending)} SKILL.md file{'' if len(pending) == 1 else 's'}", write))
    return acts


def _install(ctx, run, key) -> None:
    run(["claude", "plugin", "install", key, "--scope", "local"])
    ctx.section(NAME).setdefault("installed", []).append(key)


def _set_enabled(ctx, key, want) -> None:
    sec = ctx.section(NAME)
    led = sec.setdefault("enabled", {})
    d = _read_local(ctx)
    ep = d.setdefault("enabledPlugins", {})
    if key not in led:  # an install warden ran wrote its own entry: down uninstalls it instead
        led[key] = None if key in sec.get("installed", []) else ep.get(key)  # what to put back on `warden down`; None: there was no entry
    ep[key] = want
    _write_local(ctx, d)


def _sync_hooks(ctx, slot, copies) -> None:
    led = ctx.section(NAME)
    d = H.apply_copies(_read_local(ctx), led.get(slot, []), copies)
    _write_local(ctx, d)
    led[slot] = copies


def _write_mcp(ctx, name, value) -> None:
    led = ctx.section(NAME).setdefault("mcp", {})
    _set_project_mcp(ctx, name, value)
    if value is None:
        led.pop(name, None)
    else:
        led[name] = value


def _sync_overrides(ctx, want) -> None:
    led = ctx.section(NAME).setdefault("overrides", {})
    d = _read_local(ctx)
    over = d.setdefault("skillOverrides", {})
    for ref in set(led) - set(want):
        if led[ref] is None:
            over.pop(ref, None)
        else:
            over[ref] = led[ref]
        del led[ref]
    for ref, v in want.items():
        if ref not in led:
            led[ref] = over.get(ref)
        over[ref] = v
    if not over:
        d.pop("skillOverrides")
    _write_local(ctx, d)


def down(ctx) -> None:
    led = ctx.section(NAME)
    d = _read_local(ctx) if _local(ctx).exists() else {}
    ep = d.get("enabledPlugins") or {}
    for key, prev in led.get("enabled", {}).items():
        if prev is None:
            ep.pop(key, None)
        else:
            ep[key] = prev
    if "enabledPlugins" in d and not ep:
        del d["enabledPlugins"]
    d = H.apply_copies(d, led.get("hooks", []) + led.get("session_hook", []), [])
    over = d.get("skillOverrides") or {}
    for ref, prev in led.get("overrides", {}).items():
        if prev is None:
            over.pop(ref, None)
        else:
            over[ref] = prev
    if "skillOverrides" in d and not over:
        del d["skillOverrides"]
    if _local(ctx).exists():
        _write_local(ctx, d)
    for name in list(led.get("mcp", {})):
        _set_project_mcp(ctx, name, None)
    for key in led.get("installed", []):
        code, out = ctx.runner(["claude", "plugin", "uninstall", key, "--scope", "local"], cwd=str(ctx.cfg.root))
        if code != 0:
            ctx.warnings.append(f"could not uninstall {key}: {out}")
    from .. import menu
    from ..status import status
    from .. import steps
    items = status(ctx.base, ctx.cenv)["items"]
    menu.apply(items)  # the / menu as the personal setup has it
    steps.apply(items + status(ctx.reg, ctx.cenv)["items"], ctx.base)  # and no on-demand lines
    ctx.ledger[NAME] = {}
