"""A repo's declared environment: ``.warden/`` at the repo root, committed.

``.warden/warden.toml`` names the sources skills and MCP servers come from, the plugins to have and
where each is exposed, per-skill visibility, MCP servers and the agents to set up.
``.warden/workflows/<name>.toml`` holds one workflow each. Neither is ever copied into the personal
registry (``~/.config/warden``): ``registry.effective`` lays the repo over it for reading only.

The schema is agent-neutral. A Claude Code or Codex plugin is one kind of source (a marketplace);
the adapters (``warden/adapters``) turn the declaration into each agent's own files.
"""
import hashlib, os, pathlib, tomllib
from dataclasses import dataclass, field

DIR = ".warden"
GROUPS = ("required", "suggested")
PLUGIN_STATES = ("native", "warden", "off")
SKILL_VISIBILITY = ("listed", "on-demand", "hidden")
MCP_VISIBILITY = ("native", "warden", "off")
SOURCE_TYPES = ("marketplace", "git", "path")
AGENTS = ("claude-code", "codex")


@dataclass
class RepoConfig:
    root: pathlib.Path
    sources: dict = field(default_factory=dict)    # name -> {type, repo|path, group?}
    plugins: dict = field(default_factory=dict)    # "name@source" -> {state, group?}
    skills: dict = field(default_factory=dict)     # ref -> {visibility?, menu?}
    mcp: dict = field(default_factory=dict)        # name -> {command|url, args, env, visibility, group?}
    agents: list = field(default_factory=list)     # declared targets; empty means every detected agent
    # [agents."claude-code"] hide_plugin_steps: take a native plugin's on-demand skills out of Claude Code's
    # list with no mod (warden/steps.py). Off by default: the mark is in the shared plugin cache.
    claude_hide_steps: bool = False
    workflows: dict = field(default_factory=dict)  # workflow skill ref -> [step refs]
    routers: list = field(default_factory=list)    # workflows that run one of their steps
    files: list = field(default_factory=list)      # the files read, for the trust hash


def find(cwd=None, env=None):
    """The repo root holding ``.warden/warden.toml``: ``WARDEN_REPO`` when set, else the nearest
    one walking up from ``cwd``. None when there is none."""
    env = os.environ if env is None else env
    if env.get("WARDEN_REPO"):
        root = pathlib.Path(env["WARDEN_REPO"]).expanduser().resolve()
        return root if (root / DIR / "warden.toml").is_file() else None
    here = pathlib.Path(cwd or os.getcwd()).resolve()
    for d in (here, *here.parents):
        if (d / DIR / "warden.toml").is_file():
            return d
    return None


def load(root) -> RepoConfig:
    """Reads and checks ``.warden/``; a bad file raises ValueError naming it."""
    root = pathlib.Path(root)
    path = root / DIR / "warden.toml"
    d = _read(path)
    cfg = RepoConfig(root=root, files=[path])
    for name, value in (d.get("marketplaces") or {}).items():  # shorthand: name = "owner/repo"
        cfg.sources[name] = {"type": "marketplace", "repo": _str(value, path, f"marketplaces.{name}")}
    for name, s in (d.get("sources") or {}).items():
        where = f"sources.{name}"
        _table(s, path, where)
        kind = _choice(s.get("type", "marketplace"), SOURCE_TYPES, path, f"{where}.type")
        key = "path" if kind == "path" else "repo"
        cfg.sources[name] = {"type": kind, key: _str(s.get(key), path, f"{where}.{key}"),
                             **_group(s, path, where)}
    for key, p in (d.get("plugins") or {}).items():
        where = f'plugins."{key}"'
        _table(p, path, where)
        if "@" not in key:
            raise ValueError(f"{path}: {where} must be name@source")
        cfg.plugins[key] = {"state": _choice(p.get("state", "native"), PLUGIN_STATES, path, f"{where}.state"),
                            **_group(p, path, where)}
    for ref, s in (d.get("skills") or {}).items():
        where = f'skills."{ref}"'
        _table(s, path, where)
        entry = {}
        if "visibility" in s:
            entry["visibility"] = _choice(s["visibility"], SKILL_VISIBILITY, path, f"{where}.visibility")
        if "menu" in s:
            if not isinstance(s["menu"], bool):
                raise ValueError(f"{path}: {where}.menu must be true or false")
            entry["menu"] = s["menu"]
        cfg.skills[ref] = entry
    for name, m in (d.get("mcp") or {}).items():
        where = f"mcp.{name}"
        _table(m, path, where)
        if not (isinstance(m.get("command"), str) or isinstance(m.get("url"), str)):
            raise ValueError(f"{path}: {where} needs a command or a url")
        entry = {k: m[k] for k in ("command", "url") if k in m}
        entry["args"] = [str(a) for a in m.get("args", [])]
        entry["env"] = {str(k): str(v) for k, v in (m.get("env") or {}).items()}
        entry["visibility"] = _choice(m.get("visibility", "native"), MCP_VISIBILITY, path, f"{where}.visibility")
        cfg.mcp[name] = {**entry, **_group(m, path, where)}
    targets = (d.get("agents") or {}).get("targets", [])
    cc = (d.get("agents") or {}).get("claude-code") or {}
    _table(cc, path, 'agents."claude-code"')
    if not isinstance(cc.get("hide_plugin_steps", False), bool):
        raise ValueError(f'{path}: agents."claude-code".hide_plugin_steps must be true or false')
    cfg.claude_hide_steps = cc.get("hide_plugin_steps", False)
    if not isinstance(targets, list):
        raise ValueError(f"{path}: agents.targets must be a list")
    cfg.agents = [_choice(t, AGENTS, path, "agents.targets") for t in targets]
    _load_workflows(cfg, root / DIR / "workflows")
    return cfg


def _load_workflows(cfg, folder) -> None:
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.toml")):
        d = _read(path)
        skill = _str(d.get("skill", path.stem), path, "skill")
        steps = d.get("steps")
        if not (isinstance(steps, list) and all(isinstance(s, str) for s in steps)):
            raise ValueError(f"{path}: steps must be a list of skill names")
        if _choice(d.get("runs", "all"), ("one", "all"), path, "runs") == "one":
            cfg.routers.append(skill)
        cfg.workflows[skill] = list(steps)
        cfg.files.append(path)


def trust_hash(cfg) -> str:
    """What `warden allow` approves: every part that can run code or install something (sources,
    plugins, MCP servers, agents and the lock). Skill visibility, menus and workflows are left
    out, so changing only those never asks again."""
    lock = cfg.root / DIR / "warden.lock"
    body = repr((sorted(cfg.sources.items()), sorted(cfg.plugins.items()), sorted(cfg.mcp.items()),
                 cfg.agents, lock.read_bytes() if lock.is_file() else b""))
    return hashlib.sha256(body.encode()).hexdigest()


def group_of(cfg, kind, name, plugin=None) -> str:
    """required, suggested or other: the item's own group, else its plugin's."""
    table = {"plugin": cfg.plugins, "mcp": cfg.mcp}.get(kind, {})
    g = (table.get(name) or {}).get("group")
    if g is None and plugin:
        g = (cfg.plugins.get(plugin) or {}).get("group")
    return g or "other"


def _read(path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def _table(v, path, where):
    if not isinstance(v, dict):
        raise ValueError(f"{path}: {where} must be a table")


def _str(v, path, where) -> str:
    if not isinstance(v, str) or not v:
        raise ValueError(f"{path}: {where} must be a non-empty string")
    return v


def _choice(v, allowed, path, where):
    if v not in allowed:
        raise ValueError(f"{path}: {where} is {v!r}; use one of {', '.join(allowed)}")
    return v


def _group(t, path, where) -> dict:
    return {"group": _choice(t["group"], GROUPS, path, f"{where}.group")} if "group" in t else {}


def set_plugin(root, key, state="native", group=None) -> None:
    """Declares plugin ``key`` in ``.warden/warden.toml``: a new table at the end, or its own table rewritten
    in place (the rest of the file, comments included, is left as it is)."""
    if "@" not in key:
        raise ValueError(f"{key}: a plugin is name@source")
    path = pathlib.Path(root) / DIR / "warden.toml"
    _choice(state, PLUGIN_STATES, path, "state")
    if group is not None:
        _choice(group, GROUPS, path, "group")
    head = f'[plugins."{key}"]'
    body = [head] + ([f'group = "{group}"'] if group else []) + [f'state = "{state}"']
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if head in (l.strip() for l in lines):
        start = next(i for i, l in enumerate(lines) if l.strip() == head)
        end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
        if group is None:  # keep the group it had
            body[1:1] = [l for l in lines[start + 1:end] if l.split("=", 1)[0].strip() == "group"]
        tail = [""] if end < len(lines) else []
        lines[start:end] = body + tail
    else:
        lines += ([""] if lines and lines[-1].strip() else []) + body
    path.parent.mkdir(parents=True, exist_ok=True)
    new = "\n".join(lines) + "\n"
    tomllib.loads(new)
    path.write_text(new, encoding="utf-8")
