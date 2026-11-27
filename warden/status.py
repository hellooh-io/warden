"""`warden status`: one JSON listing of every plugin, skill and MCP server, and where each one is exposed.

Each item's ``state`` is one of:

- ``native``: Claude Code loads it directly (in context every session).
- ``warden``: behind warden; found through ``search`` and ``route``.
- ``hidden``: behind warden, but kept out of ``search`` and ``route`` (the ``hidden`` list or
  a workflow child); ``use_skill`` still loads it.
- ``off``: a plugin that is installed but disabled, and not behind warden.

The editor mods (the warden pane, a host's tab) read this; every change goes through the other
CLI commands (``migrate``, ``restore``, ``hide``, ``unhide``, ``auto-start``).
"""
import pathlib
from typing import Any

from .catalog import load_skills
from .visibility import hidden_paths, matches_for, validate_workflows


def _migration_for(reg, kind: str, name: str):
    """The id of the migration that moved ``name`` behind warden, or None."""
    for m in reversed(reg.migrations):
        reg_part = m.get("registered") or {}
        if kind == "mcp" and name in (reg_part.get("mcp_servers") or []):
            return m.get("id")
        if kind == "plugin" and name in (reg_part.get("skills_only_plugins") or []):
            return m.get("id")
        for a in m.get("claude_actions") or []:
            if kind == "plugin" and a.get("type") == "disable_plugin" and a.get("key") == name:
                return m.get("id")
            if kind == "skill" and a.get("type") == "move_personal_skill" and a.get("name") == name:
                return m.get("id")
    return None


def _description(skill_md) -> str:
    from .catalog import _parse_frontmatter
    try:
        return _parse_frontmatter(pathlib.Path(skill_md).read_text(encoding="utf-8")).get("description", "")
    except OSError:
        return ""


def _plugin_of(path: str, roots: dict[str, str]):
    p = pathlib.Path(path)
    for key, root in roots.items():
        if pathlib.Path(root) in p.parents:
            return key
    return None


def status(reg, cenv) -> dict[str, Any]:
    cfg = getattr(reg, "repo", None)
    enabled = cenv.enabled_plugins(cfg.root if cfg is not None else None)
    native_plugin_skills = cenv.discover_plugin_skills()
    roots = {s["plugin_key"]: str(pathlib.Path(s["skills_root"]).resolve()) for s in native_plugin_skills}
    installed = set(cenv._read_json(cenv.installed_plugins).get("plugins") or {})
    skills = load_skills(reg.skill_dirs)
    try:
        wf = validate_workflows(reg.workflows, skills)
    except ValueError:
        wf = {}
    hidden = hidden_paths(skills, wf, warn=False) if wf else set()
    hidden |= {s["path"] for n in reg.hidden for s in matches_for(skills, n)}
    auto = set(reg.auto_start)

    items: list[dict[str, Any]] = []
    registered_roots = {str(pathlib.Path(d).resolve()) for d in reg.skill_dirs}

    for key in sorted(installed | set(enabled) | set(roots)):
        behind = roots.get(key) in registered_roots
        if key in reg.skills_only_plugins:
            state = "warden"
        elif behind and not enabled.get(key, True):
            state = "warden"
        elif enabled.get(key, key in installed):
            state = "native"
        else:
            state = "off"
        items.append({"kind": "plugin", "name": key, "state": state,
                      "skills_only": key in reg.skills_only_plugins,
                      "migration": _migration_for(reg, "plugin", key) if state == "warden" else None})

    seen_paths = set()
    for s in skills:
        seen_paths.add(str(pathlib.Path(s["path"]).resolve()))
        plugin = _plugin_of(s["path"], roots)
        bare = plugin.split("@")[0] if plugin else None
        items.append({"kind": "skill", "name": s["name"], "plugin": plugin,
                      "ref": f"{bare}:{s['name']}" if bare else s["name"],
                      "state": "hidden" if s["path"] in hidden else "warden",
                      "auto_start": s["name"] in auto or (bare is not None and f"{bare}:{s['name']}" in auto),
                      "description": s["description"], "path": s["path"],
                      "migration": None if plugin else _migration_for(reg, "skill", s["name"])})

    for s in native_plugin_skills:
        key = s["plugin_key"]
        if str(pathlib.Path(s["skill_md"]).resolve()) in seen_paths or not enabled.get(key, key in installed):
            continue
        items.append({"kind": "skill", "name": s["name"], "plugin": key,
                      "ref": f"{key.split('@')[0]}:{s['name']}", "state": "native",
                      "auto_start": False, "description": _description(s["skill_md"]), "migration": None,
                      "path": s["skill_md"]})
    for s in cenv.discover_personal_skills():
        items.append({"kind": "skill", "name": s["name"], "plugin": None, "ref": s["name"],
                      "state": "native", "auto_start": False, "description": _description(s["skill_md"]),
                      "migration": None, "path": s["skill_md"]})

    native_mcp = cenv.discover_mcp_servers()
    for name in sorted(set(native_mcp) | set(reg.mcp_servers)):
        warden = name in reg.mcp_servers
        items.append({"kind": "mcp", "name": name, "state": "warden" if warden else "native",
                      "migration": _migration_for(reg, "mcp", name) if warden else None})

    _mark_workflows(items, reg.workflows if isinstance(reg.workflows, dict) else {}, reg.menu)
    for i in items:
        if i["kind"] == "skill" and i["children"]:
            i["runs"] = "one" if (i["ref"] in reg.routers or i["name"] in reg.routers) else "all"
    _mark_repo(items, cfg, reg)
    return {"registry": str(reg.path), "repo": str(cfg.root) if cfg is not None else None, "items": items}


def _mark_repo(items, cfg, reg) -> None:
    """Give each item ``source`` (repo: the repo's .warden/ declares it or its plugin; personal),
    ``group`` (required, suggested or other) and ``agents`` (the agents warden sets it up for), and each
    skill ``visibility`` (listed, on-demand or hidden)."""
    from .repo_config import group_of
    agents = (cfg.agents or ["claude-code"]) if cfg is not None else ["claude-code"]
    on_demand = set(getattr(reg, "on_demand", []))
    native_steps = getattr(reg, "native_steps", {}) or {}
    hidden_names = set(getattr(reg, "hidden", []))
    for i in items:
        plugin = i.get("plugin") if i["kind"] == "skill" else None
        declared = cfg is not None and (
            (i["kind"] == "plugin" and i["name"] in cfg.plugins)
            or (i["kind"] == "mcp" and i["name"] in cfg.mcp)
            or (i["kind"] == "skill" and (plugin in cfg.plugins or bool(_names(i) & (set(cfg.skills) | set(cfg.workflows))))))
        i["source"] = "repo" if declared else "personal"
        i["group"] = group_of(cfg, i["kind"], i["name"], plugin) if cfg is not None else "other"
        i["agents"] = list(agents) if declared else ["claude-code"]
        if i["kind"] == "skill":
            if i.get("ref") in native_steps:  # a native plugin's skill warden serves on demand (warden/steps.py)
                i["state"] = "native"
            i["visibility"] = ("hidden" if _names(i) & hidden_names
                               else "on-demand" if (_names(i) & on_demand or i["workflows"]) else "listed")


def _names(item) -> set:
    return {item["name"], item.get("ref") or item["name"]}


def _mark_workflows(items, workflows, menu=None) -> None:
    """Give each skill the ``workflows`` it is a step of (one skill may serve several), each workflow its
    ``children``, and each skill ``in_menu``: whether it shows in Claude Code's / menu (a step hides unless
    the registry's ``menu`` says otherwise). Native skills included."""
    menu = menu if isinstance(menu, dict) else {}
    skills = [i for i in items if i["kind"] == "skill"]
    for i in skills:
        i["workflows"], i["children"] = [], []
    for parent, kids in workflows.items():
        if not isinstance(kids, list):
            continue
        owner = next((i for i in skills if parent in _names(i)), None)
        for kid in kids:
            child = next((i for i in skills if kid in _names(i)), None)
            if child is None:
                continue
            child["workflows"].append(owner["ref"] if owner else parent)
            if owner:
                owner["children"].append(child["ref"])
    for i in skills:
        set_to = menu.get(i["ref"], menu.get(i["name"]))
        i["in_menu"] = set_to if isinstance(set_to, bool) else not i["workflows"]

def suggest(reg, cenv) -> list[dict[str, Any]]:
    """Workflows the skills imply: each skill whose SKILL.md names other skills (`name`, plugin:name,
    /name), with those as its steps, by ref. Native skills count. Ones the registry already has are left out."""
    from .importer import _REFS
    roots = {s["plugin_key"]: str(pathlib.Path(s["skills_root"]).resolve()) for s in cenv.discover_plugin_skills()
             if cenv.enabled_plugins().get(s["plugin_key"], True)}
    dirs = list(dict.fromkeys([*reg.skill_dirs, *roots.values(), str(cenv.skills_dir)]))
    skills, seen_paths = [], set()
    for s in load_skills([d for d in dirs if pathlib.Path(d).exists()]):
        key = str(pathlib.Path(s["path"]).resolve())
        if key not in seen_paths:
            seen_paths.add(key)
            skills.append(s)

    def ref(s):
        plugin = _plugin_of(str(pathlib.Path(s["path"]).resolve()), roots)
        return f"{plugin.split('@')[0]}:{s['name']}" if plugin else s["name"]

    have = reg.workflows if isinstance(reg.workflows, dict) else {}
    out = []
    for s in skills:
        steps, seen = [], {s["path"]}
        for pattern in _REFS:
            for mention in pattern.findall(s.get("content", "")):
                hits = matches_for(skills, mention)
                if hits and hits[0]["path"] not in seen:
                    seen.add(hits[0]["path"])
                    steps.append(ref(hits[0]))
        name = ref(s)
        if steps and not set(steps) <= set(have.get(name, [])):
            out.append({"workflow": name, "steps": steps, "description": s.get("description", "")})
    return out
