"""Durable warden registry (mcp_servers + skill_dirs + migrations), plus hooks.json beside it."""
import json, pathlib, sys
from dataclasses import dataclass, field
from typing import Any
from .config import writable_config_path

@dataclass
class Registry:
    mcp_servers: dict[str, dict] = field(default_factory=dict)
    skill_dirs: list[str] = field(default_factory=list)
    migrations: list[dict] = field(default_factory=list)
    path: pathlib.Path = field(default_factory=lambda: writable_config_path())
    routing: dict = field(default_factory=dict)
    # Names of Skills that load at every session start (opt-in), instead of only
    # on demand through `search`. See warden/autostart.py.
    auto_start: list[str] = field(default_factory=list)
    # Workflow name -> child skill names; children are hidden from search and route
    # (warden/visibility.py). Never validated on load: a bad block must not lock out the fix.
    workflows: dict = field(default_factory=dict)
    # Plugins whose skills warden registered while the plugin stays enabled in Claude Code.
    skills_only_plugins: list[str] = field(default_factory=list)
    # Skill names (bare or plugin:name) hidden from search and route; use_skill still loads them.
    hidden: list[str] = field(default_factory=list)
    # Skill ref -> whether it shows in Claude Code's / menu, overriding the default (a workflow step hides).
    menu: dict = field(default_factory=dict)
    # Workflows that run ONE of their steps (a router, like a build entry point that picks an ending);
    # every other workflow runs its steps in order.
    routers: list[str] = field(default_factory=list)
    # Codex plugins the person handed to warden (`warden codex manage`): off in Codex itself, and linked
    # into each repo that declares them, so Codex gets them per project.
    codex_managed: list[str] = field(default_factory=list)
    # The repo's `.warden/` laid over this registry (registry.effective), for reading only.
    repo: Any = None
    # Skill refs a repo declares on-demand: out of the model's listing, loaded by name.
    on_demand: list[str] = field(default_factory=list)
    # The on-demand skills (a repo workflow's steps, and skills the repo marks on-demand) that a native
    # plugin ships: ref -> SKILL.md. warden serves them (use_skill, search) and takes them out of Claude
    # Code's skill list (warden/steps.py).
    native_steps: dict = field(default_factory=dict)

def load_registry(path=None) -> Registry:
    p = writable_config_path() if path is None else pathlib.Path(path)
    if not p.exists():
        return Registry(path=p)
    d = json.loads(p.read_text(encoding="utf-8"))
    return Registry(mcp_servers=d.get("mcp_servers", {}), skill_dirs=d.get("skill_dirs", []),
                    migrations=d.get("migrations", []), path=p,
                    routing=d.get("routing") or {},  # "routing": null reads as none
                    auto_start=d.get("auto_start", []),
                    workflows=d.get("workflows") if d.get("workflows") is not None else {},
                    skills_only_plugins=d.get("skills_only_plugins", []),
                    hidden=d.get("hidden") or [], menu=d.get("menu") or {},
                    routers=d.get("routers") or [], codex_managed=d.get("codex_managed") or [])

def save_registry(reg: Registry) -> None:
    if reg.repo is not None:  # repo entries live in the repo's .warden/, never in the personal file
        raise ValueError("refusing to save a registry with a repo's .warden/ laid over it")
    reg.path.parent.mkdir(parents=True, exist_ok=True)
    reg.path.write_text(json.dumps(
        {"mcp_servers": reg.mcp_servers, "skill_dirs": reg.skill_dirs,
         "migrations": reg.migrations, "routing": reg.routing,
         "auto_start": reg.auto_start, "workflows": reg.workflows,
         "skills_only_plugins": reg.skills_only_plugins, "hidden": reg.hidden, "menu": reg.menu,
         "routers": reg.routers, "codex_managed": reg.codex_managed},
        indent=2), encoding="utf-8")

# --------------------------------------------------------------------------- #
# hooks.json: written only by warden. "hooks" holds the hooks captured from fully
# migrated plugins; "written" holds the exact copies warden last put in
# ~/.claude/settings.json, so the next sync removes exactly those (warden/hooks.py).
# --------------------------------------------------------------------------- #
def hooks_path(reg) -> pathlib.Path:
    return reg.path.parent / "hooks.json"

def load_hooks(reg, strict=False) -> dict:
    """``strict`` (every write path): a malformed file raises, since reading it as empty would
    orphan the copies it lists in settings.json. Read-only callers get ``[]`` with a note."""
    p = hooks_path(reg)
    empty = {"hooks": [], "written": []}
    if not p.exists():
        return empty
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if not (isinstance(d, dict) and isinstance(d.get("hooks", []), list)
                and isinstance(d.get("written", []), list)):
            raise ValueError("not an object of hooks/written lists")
    except ValueError as exc:  # JSONDecodeError is a ValueError
        if strict:
            raise ValueError(f"{p} is malformed ({exc}); fix or remove it, then run the command again") from exc
        print(f"warden: {p} is malformed ({exc}); reading it as no managed hooks.", file=sys.stderr)
        return empty
    return {"hooks": list(d.get("hooks", [])), "written": list(d.get("written", []))}

def save_hooks(reg, store: dict) -> None:
    p = hooks_path(reg)
    if not p.exists() and not store.get("hooks") and not store.get("written"):
        return  # nothing managed: never create the file
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"hooks": store.get("hooks", []), "written": store.get("written", [])},
                            indent=2), encoding="utf-8")

def add_mcp_server(reg, name, command, args=None, env=None) -> bool:
    if name in reg.mcp_servers:
        return False
    reg.mcp_servers[name] = {"command": command, "args": args or [], "env": env or {}}
    return True

def add_skill_dir(reg, path) -> bool:
    ap = str(pathlib.Path(path).resolve())
    existing = {str(pathlib.Path(p).resolve()) for p in reg.skill_dirs}
    if ap in existing:
        return False
    reg.skill_dirs.append(ap)
    return True

def remove(reg, kind, name) -> bool:
    if kind == "mcp":
        return reg.mcp_servers.pop(name, None) is not None
    if kind == "skill":
        target = str(pathlib.Path(name).resolve())
        before = len(reg.skill_dirs)
        reg.skill_dirs = [p for p in reg.skill_dirs if str(pathlib.Path(p).resolve()) != target]
        return len(reg.skill_dirs) != before
    raise ValueError(f"unknown kind: {kind}")

def set_auto_start(reg, name, enabled=True) -> bool:
    """Add or remove a skill name from auto_start. Returns True if it changed.

    The list preserves order and holds no duplicates. It stores the skill name
    (the same name that `use_skill` and `search` report), not a path.
    """
    present = name in reg.auto_start
    if enabled and not present:
        reg.auto_start.append(name)
        return True
    if not enabled and present:
        reg.auto_start = [n for n in reg.auto_start if n != name]
        return True
    return False

def summary(reg) -> dict[str, Any]:
    return {"mcp_servers": sorted(reg.mcp_servers), "skill_dirs": list(reg.skill_dirs),
            "migrations": [m.get("id") for m in reg.migrations],
            "auto_start": list(reg.auto_start),
            "workflows": reg.workflows, "skills_only_plugins": list(reg.skills_only_plugins),
            "hidden_skills": list(reg.hidden)}


def effective(reg: Registry, cfg, cenv=None) -> Registry:
    """``reg`` with the repo's ``.warden/`` laid over it, for reading: the repo's workflows replace the
    personal ones, its hidden, menu and on-demand skills and its warden-side MCP servers add to them, and a
    plugin it puts behind warden adds that plugin's skills. ``save_registry`` refuses the result."""
    if cfg is None:
        return reg
    import copy
    out = copy.deepcopy(reg)
    out.repo = cfg
    if cfg.workflows:
        out.workflows, out.routers = dict(cfg.workflows), list(cfg.routers)
    for ref, s in cfg.skills.items():
        if s.get("visibility") == "hidden" and ref not in out.hidden:
            out.hidden.append(ref)
        if s.get("visibility") == "on-demand":
            out.on_demand.append(ref)
        if "menu" in s:
            out.menu[ref] = s["menu"]
    for name, m in cfg.mcp.items():
        if m["visibility"] == "warden":
            out.mcp_servers[name] = {k: m[k] for k in ("command", "url", "args", "env") if k in m}
    for name, src in cfg.sources.items():
        if src["type"] == "path":
            d = str((cfg.root / src["path"]).resolve())
            if d not in out.skill_dirs:
                out.skill_dirs.append(d)
    if cenv is not None and getattr(cfg, "claude_hide_steps", False):
        _add_native_steps(out, cfg, cenv)
        for key, p in cfg.plugins.items():
            root = cenv.plugin_root(key) if p["state"] == "warden" else None
            if root and (root / "skills").is_dir() and str((root / "skills").resolve()) not in out.skill_dirs:
                out.skill_dirs.append(str((root / "skills").resolve()))
    return out


def _add_native_steps(out, cfg, cenv) -> None:
    """Each on-demand skill (a repo workflow's step, or one the repo marks on-demand) that a native
    (enabled, not behind warden) plugin ships: its folder joins the skill dirs, so warden's use_skill
    loads it, and its ref joins ``native_steps``."""
    enabled = cenv.enabled_plugins(cfg.root)
    installed = set(cenv._read_json(cenv.installed_plugins).get("plugins") or {}) | set(cfg.plugins) | set(enabled)
    by_bare = {k.split("@")[0]: k for k in sorted(installed)}
    wanted = {s for kids in cfg.workflows.values() for s in kids if (cfg.skills.get(s) or {}).get("visibility") != "listed"}
    wanted |= {r for r, s in cfg.skills.items() if s.get("visibility") == "on-demand"}
    for step in wanted:
        bare, _, name = step.partition(":")
        key = by_bare.get(bare) if name else None
        if key is None or (cfg.plugins.get(key) or {}).get("state", "native") != "native" or enabled.get(key) is False:
            continue
        root = cenv.plugin_root(key)
        md = root / "skills" / name / "SKILL.md" if root else None
        if md is not None and md.is_file():
            out.native_steps[step] = str(md)
            if str(md.parent) not in out.skill_dirs:
                out.skill_dirs.append(str(md.parent))
