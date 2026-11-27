"""The only module that touches Claude Code's on-disk config. Parameterized by
`home` so tests use a fake tree and never the real ~/.claude."""
import json, pathlib, re, shutil
from typing import Any

# Plugin components, checked against https://code.claude.com/docs/en/plugins-reference.md
# (manifest reference, 2026-11-25). warden carries only skills (the default skills/ dir)
# and hooks; every other component is a named feature that blocks a full migration.
CARRIED = {"skills", "hooks"}
_MANIFEST_META = {"$schema", "name", "displayName", "version", "description", "author", "homepage",
                  "repository", "license", "keywords", "metadata", "icon", "documentationUrl",
                  "supportUrl", "privacyPolicyUrl", "termsOfServiceUrl", "defaultEnabled", "engines",
                  "types"}
_MANIFEST_FEATURES = {"commands": "commands", "agents": "agents", "mcpServers": "mcp",
                      "lspServers": "lsp", "outputStyles": "output_styles", "workflows": "workflows",
                      "channels": "channels", "userConfig": "user_config", "dependencies": "dependencies",
                      "statusLine": "statusline", "hooks": "hooks"}
_EXPERIMENTAL = {"themes": "themes", "monitors": "monitors"}
_ROOT_DIRS = {"skills": "skills", "commands": "commands", "agents": "agents", "output-styles": "output_styles",
              "workflows": "workflows", "themes": "themes", "monitors": "monitors", "bin": "bin"}
_ROOT_FILES = {".mcp.json": "mcp", ".lsp.json": "lsp", "SKILL.md": "unknown:SKILL.md",
               "settings.json": "unknown:settings.json"}
_DEFAULT_SKILLS = {"skills", "./skills", "skills/", "./skills/"}
# Root dirs Claude Code never loads (repo furniture). Any other unrecognized dir still blocks.
_INERT_DIRS = {"tests", "test", "docs", "doc", "examples", "example", "assets", "images", "img", "media",
               "screenshots", "scripts", "src", "lib", "types", "node_modules", "dist", "benchmarks", "fixtures"}


def plugin_data_dir(home, key) -> pathlib.Path:
    """``~/.claude/plugins/data/<id>/``: each id character outside [A-Za-z0-9_-] becomes ``-``
    (plugins-reference; seen as ``plugins/data/probe-probe-mkt`` for ``probe@probe-mkt``)."""
    return pathlib.Path(home) / ".claude" / "plugins" / "data" / re.sub(r"[^A-Za-z0-9_-]", "-", key)

class ClaudeEnv:
    def __init__(self, home: pathlib.Path = None):
        self.home = pathlib.Path(home) if home else pathlib.Path.home()
        self.claude_json = self.home / ".claude.json"
        self.settings = self.home / ".claude" / "settings.json"
        self.skills_dir = self.home / ".claude" / "skills"
        self.plugins_cache = self.home / ".claude" / "plugins" / "cache"
        self.installed_plugins = self.home / ".claude" / "plugins" / "installed_plugins.json"

    def _read_json(self, p: pathlib.Path) -> dict:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def discover_mcp_servers(self) -> dict[str, dict]:
        d = self._read_json(self.claude_json)
        out: dict[str, Any] = dict(d.get("mcpServers") or {})
        for proj in (d.get("projects") or {}).values():
            out.update(proj.get("mcpServers") or {})
        return out

    def discover_personal_skills(self) -> list[dict]:
        out = []
        if self.skills_dir.exists():
            for md in sorted(self.skills_dir.glob("*/SKILL.md")):
                out.append({"name": md.parent.name, "path": str(md.parent), "skill_md": str(md)})
        return out

    def _active_plugin_dirs(self) -> dict[str, set]:
        """Map plugin_key -> set of active hash-dir names, from installed_plugins.json.
        A plugin may be installed under multiple scopes, so the value is a list; we
        union across entries. Only the basename of installPath is used (it is absolute
        against the recorded home and never collides with a temp fixture); version is a
        usable secondary signal (sometimes literally "unknown", which is also the dir)."""
        d = self._read_json(self.installed_plugins)
        out: dict[str, set] = {}
        for key, entries in (d.get("plugins") or {}).items():
            dirs: set = set()
            for e in (entries or []):
                ip = e.get("installPath")
                if ip:
                    dirs.add(pathlib.Path(ip).name)
                v = e.get("version")
                if v:
                    dirs.add(v)
            if dirs:
                out[key] = dirs
        return out

    def discover_plugin_skills(self) -> list[dict]:
        if not self.plugins_cache.exists():
            return []
        active = self._active_plugin_dirs()
        # A plugin can have several cached <hash> version dirs, each with the same
        # SKILL.md path shape, so the glob yields duplicate (plugin_key, name) pairs.
        # Group them and keep one: prefer the hash recorded active in
        # installed_plugins.json (a stale max-sorting dir can hold an older commit
        # with different skills/descriptions); otherwise fall back to the max hash.
        groups: dict[tuple, list[dict]] = {}
        for md in sorted(self.plugins_cache.glob("*/*/*/skills/*/SKILL.md")):
            # cache/<marketplace>/<plugin>/<hash>/skills/<name>/SKILL.md
            marketplace = md.parents[4].name
            plugin = md.parents[3].name
            hash_dir = md.parents[2].name
            skills_root = md.parents[1]
            plugin_key = f"{plugin}@{marketplace}"
            name = md.parent.name
            groups.setdefault((plugin_key, name), []).append(
                {"name": name, "plugin_key": plugin_key, "skills_root": str(skills_root),
                 "skill_md": str(md), "_hash": hash_dir})
        out = []
        for (plugin_key, _name), cands in groups.items():
            active_dirs = active.get(plugin_key)
            chosen = None
            if active_dirs:
                active_cands = [c for c in cands if c["_hash"] in active_dirs]
                if active_cands:
                    chosen = max(active_cands, key=lambda c: c["_hash"])
            if chosen is None:
                chosen = max(cands, key=lambda c: c["_hash"])
            chosen = {k: v for k, v in chosen.items() if k != "_hash"}
            out.append(chosen)
        out.sort(key=lambda c: (c["plugin_key"], c["name"]))
        return out

    # ------------------------------------------------------------------ plugins
    def plugin_root(self, key) -> pathlib.Path | None:
        """The plugin's active version dir in the cache (``cache/<marketplace>/<plugin>/<version>``)."""
        plugin, _, market = key.partition("@")
        base = self.plugins_cache / market / plugin
        dirs = sorted(d for d in base.iterdir() if d.is_dir()) if base.is_dir() else []
        if not dirs:
            return None
        active = [d for d in dirs if d.name in self._active_plugin_dirs().get(key, set())]
        return (active or dirs)[-1]

    def plugin_manifest(self, root) -> dict:
        try:
            d = self._read_json(pathlib.Path(root) / ".claude-plugin" / "plugin.json")
        except ValueError:
            return {"__malformed__": True}
        return d if isinstance(d, dict) else {"__malformed__": True}

    def marketplace_entry(self, key) -> dict | None:
        plugin, _, market = key.partition("@")
        known = self._read_json(self.home / ".claude" / "plugins" / "known_marketplaces.json")
        loc = (known.get(market) or {}).get("installLocation") or str(
            self.home / ".claude" / "plugins" / "marketplaces" / market)
        try:
            d = self._read_json(pathlib.Path(loc) / ".claude-plugin" / "marketplace.json")
        except ValueError:
            return None
        return next((p for p in d.get("plugins") or [] if isinstance(p, dict) and p.get("name") == plugin), None)

    def _hook_sources(self, root, manifest) -> list:
        """Every hooks object the plugin declares: hooks/hooks.json and the manifest's ``hooks``."""
        root = pathlib.Path(root)
        out = []
        default = root / "hooks" / "hooks.json"
        paths = [default] if default.exists() else []
        decl = manifest.get("hooks")
        for item in ([decl] if isinstance(decl, (str, dict)) else decl if isinstance(decl, list) else []):
            if isinstance(item, dict):
                out.append(item)
            elif isinstance(item, str):
                path = (root / item).resolve()
                if path != default.resolve() and path.exists():
                    paths.append(path)
        for path in paths:
            try:
                out.append(self._read_json(path))
            except (ValueError, OSError):
                out.append(None)  # plugin_features reports it; plugin_hooks skips it
        return out

    def plugin_hooks(self, key) -> list[dict]:
        """``[{plugin, plugin_root, event, matcher, hook}]``; ``hook`` is the handler, verbatim."""
        root = self.plugin_root(key)
        if root is None:
            return []
        out = []
        for src in self._hook_sources(root, self.plugin_manifest(root)):
            if not isinstance(src, dict):
                continue
            events = src.get("hooks") if isinstance(src.get("hooks"), dict) else src
            for event, groups in (events or {}).items():
                if not isinstance(groups, list):
                    continue
                for group in groups:
                    if not isinstance(group, dict):
                        continue
                    for hook in group.get("hooks") or []:
                        if isinstance(hook, dict):
                            out.append({"plugin": key, "plugin_root": str(root), "event": event,
                                        "matcher": group.get("matcher"), "hook": hook})
        return out

    def _dependents(self, key) -> list[str]:
        plugin, _, market = key.partition("@")
        out = []
        for other in (self._read_json(self.installed_plugins).get("plugins") or {}):
            root = self.plugin_root(other) if other != key else None
            if root is None:
                continue
            for dep in self.plugin_manifest(root).get("dependencies") or []:
                name, mkt = (dep.partition("@")[::2] if isinstance(dep, str)
                             else (dep.get("name"), dep.get("marketplace")) if isinstance(dep, dict) else (None, None))
                if name == plugin and (not mkt or mkt == market):
                    out.append(other)
        return out

    def plugin_features(self, key) -> set[str]:
        """What the plugin ships. ``CARRIED`` features move with warden; any other entry blocks a
        full migration. ``unknown:<what>`` names anything warden does not recognize."""
        root = self.plugin_root(key)
        if root is None:
            return {"unknown:not-installed"}
        feats: set[str] = set()
        manifest = self.plugin_manifest(root)
        hooks = self.plugin_hooks(key)
        hook_text = json.dumps([h["hook"] for h in hooks])
        if any(not isinstance(src, dict) for src in self._hook_sources(root, manifest)):
            feats.add("unknown:malformed hooks")
        for k, v in manifest.items():
            if k in _MANIFEST_META:
                continue
            if k == "__malformed__":
                feats.add("unknown:malformed plugin.json")
            elif k == "skills":
                vals = [v] if isinstance(v, str) else v if isinstance(v, list) else [None]
                if not all(isinstance(x, str) and x in _DEFAULT_SKILLS for x in vals):
                    feats.add("unknown:skills paths")
            elif k == "experimental" and isinstance(v, dict):
                feats.update(_EXPERIMENTAL.get(sub, f"unknown:experimental.{sub}") for sub in v)
            else:
                feats.add(_MANIFEST_FEATURES.get(k, f"unknown:{k}"))
        for child in root.iterdir():
            name = child.name
            if child.is_dir():
                if name == "hooks":
                    if (child / "hooks.json").exists():
                        feats.add("hooks")
                elif name in _ROOT_DIRS:
                    if any(child.iterdir()):
                        feats.add(_ROOT_DIRS[name])
                elif (not name.startswith(".") and name not in _INERT_DIRS
                      and f"${{CLAUDE_PLUGIN_ROOT}}/{name}" not in hook_text):
                    feats.add(f"unknown:{name}/")  # a dir a copied hook script uses is carried with it
            elif name in _ROOT_FILES:
                feats.add(_ROOT_FILES[name])
        entry = self.marketplace_entry(key) or {}
        if entry.get("strict") is False:
            feats.add("unknown:marketplace strict false")
        for k in ("commands", "agents", "skills", "hooks", "mcpServers", "lspServers", "outputStyles", "themes"):
            if k in entry:  # a marketplace entry adds components the plugin dir does not show
                feats.add(f"unknown:marketplace {k}" if k in ("skills", "hooks") else
                          _MANIFEST_FEATURES.get(k, _EXPERIMENTAL.get(k, f"unknown:{k}")))
        if hooks:
            feats.add("hooks")
        if "${user_config." in hook_text or "CLAUDE_PLUGIN_OPTION_" in hook_text:
            feats.add("user_config")  # copied hooks get neither the expansion nor the exported options
        if self._dependents(key):
            feats.add("dependents")
        return feats

    def project_enables(self, key) -> list[str]:
        """Project or local settings files that set ``enabledPlugins[key]`` true (from the
        ``projects`` keys in ~/.claude.json): disabling only the user setting would not stop it."""
        out = []
        user = self.settings.resolve()
        for proj in (self._read_json(self.claude_json).get("projects") or {}):
            for name in ("settings.json", "settings.local.json"):
                p = pathlib.Path(proj) / ".claude" / name
                if p.resolve() == user:  # the home dir listed as a project: that is the user file itself
                    continue
                try:
                    if (self._read_json(p).get("enabledPlugins") or {}).get(key) is True:
                        out.append(str(p))
                except (ValueError, OSError):
                    continue
        return out

    def enabled_plugins(self, project=None) -> dict[str, bool]:
        """``enabledPlugins`` as Claude Code resolves it: the user file, then (in a project) its
        ``.claude/settings.json`` and ``.claude/settings.local.json``, the later one winning."""
        out = dict(self._read_json(self.settings).get("enabledPlugins") or {})
        if project is not None:
            for name in ("settings.json", "settings.local.json"):
                try:
                    out.update(self._read_json(pathlib.Path(project) / ".claude" / name).get("enabledPlugins") or {})
                except ValueError:
                    continue
        return out

    def backup_then_write(self, path, new_text, backup_dir, run_id) -> str:
        backup_dir = pathlib.Path(backup_dir); backup_dir.mkdir(parents=True, exist_ok=True)
        bpath = ""
        if pathlib.Path(path).exists():
            bpath = str(backup_dir / f"{pathlib.Path(path).name}.bak-{run_id}")
            # Back up each file at most once per run so the first (pristine) copy is
            # never overwritten by a later same-file mutation within the same run.
            if not pathlib.Path(bpath).exists():
                shutil.copy2(path, bpath)
        pathlib.Path(path).write_text(new_text, encoding="utf-8")
        return bpath

    def disable_plugin(self, key, backup_dir, run_id) -> dict:
        d = self._read_json(self.settings)
        ep = d.get("enabledPlugins") or {}; d["enabledPlugins"] = ep
        prev = ep.get(key, True); ep[key] = False
        b = self.backup_then_write(self.settings, json.dumps(d, indent=2), backup_dir, run_id)
        return {"type": "disable_plugin", "key": key, "prev": prev, "backup": b}

    def enable_plugin(self, key, enabled=True) -> None:
        d = self._read_json(self.settings)
        ep = d.get("enabledPlugins") or {}; d["enabledPlugins"] = ep
        ep[key] = enabled
        self.settings.write_text(json.dumps(d, indent=2), encoding="utf-8")

    def remove_mcp_server(self, name, backup_dir, run_id) -> dict:
        d = self._read_json(self.claude_json)
        scope, value = None, None
        if name in (d.get("mcpServers") or {}):
            scope, value = "user", d["mcpServers"].pop(name)
        else:
            for proj_path, proj in (d.get("projects") or {}).items():
                if name in (proj.get("mcpServers") or {}):
                    scope, value = proj_path, proj["mcpServers"].pop(name); break
        b = self.backup_then_write(self.claude_json, json.dumps(d, indent=2), backup_dir, run_id)
        return {"type": "remove_mcp_server", "name": name, "scope": scope, "value": value, "backup": b}

    def add_mcp_server_raw(self, name, value, scope) -> None:
        d = self._read_json(self.claude_json)
        if scope == "user":
            d.setdefault("mcpServers", {})[name] = value
        else:
            d.setdefault("projects", {}).setdefault(scope, {}).setdefault("mcpServers", {})[name] = value
        self.claude_json.write_text(json.dumps(d, indent=2), encoding="utf-8")

    def move_personal_skill(self, name, dest_dir, backup_dir, run_id) -> dict:
        src = self.skills_dir / name; dest = pathlib.Path(dest_dir) / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            raise FileExistsError(f"destination already exists: {dest}")
        shutil.move(str(src), str(dest))
        return {"type": "move_personal_skill", "name": name, "from": str(src), "to": str(dest)}

    def move_native_skill_copy(self, name, dest_dir) -> dict:
        """Move a personal skill that warden also serves out of ~/.claude/skills (cleanup)."""
        a = self.move_personal_skill(name, dest_dir, None, None)
        return {**a, "type": "move_native_skill_copy"}

    def move_back(self, frm, to) -> None:
        to_p = pathlib.Path(to)
        to_p.parent.mkdir(parents=True, exist_ok=True)
        # Symmetric with move_personal_skill: refuse to clobber/nest into an existing dest.
        if to_p.exists():
            raise FileExistsError(f"destination already exists: {to_p}")
        shutil.move(str(frm), str(to))
