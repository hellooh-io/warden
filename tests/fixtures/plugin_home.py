"""A fake Claude home with installed plugins, for plugin features, migration and hooks tests."""
import json
import pathlib


def make_home(root) -> pathlib.Path:
    root = pathlib.Path(root)
    (root / ".claude" / "plugins" / "cache").mkdir(parents=True, exist_ok=True)
    (root / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": {}}, indent=2))
    (root / ".claude.json").write_text(json.dumps({}, indent=2))
    return root


def add_plugin(home, key, skills=("s1",), manifest=None, hooks=None, files=None, enabled=True,
               version="1.0.0"):
    """Install ``key`` (``name@market``) under ``cache/<market>/<name>/<version>``. Returns its root."""
    home = pathlib.Path(home)
    name, _, market = key.partition("@")
    root = home / ".claude" / "plugins" / "cache" / market / name / version
    for skill in skills:
        d = root / "skills" / skill
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(f"---\nname: {skill}\ndescription: {skill} things\n---\nBody of {skill}")
    if manifest is not None:
        (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name, **manifest}))
    if hooks is not None:
        (root / "hooks").mkdir(parents=True, exist_ok=True)
        (root / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hooks}))
    for rel, text in (files or {}).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    settings = home / ".claude" / "settings.json"
    d = json.loads(settings.read_text())
    d.setdefault("enabledPlugins", {})[key] = enabled
    settings.write_text(json.dumps(d, indent=2))
    inst = home / ".claude" / "plugins" / "installed_plugins.json"
    d = json.loads(inst.read_text()) if inst.exists() else {"version": 2, "plugins": {}}
    d["plugins"][key] = [{"scope": "user", "installPath": str(root), "version": version}]
    inst.write_text(json.dumps(d, indent=2))
    return root


def command_hook(command, matcher=None, event="PreToolUse"):
    group = {"hooks": [{"type": "command", "command": command}]}
    if matcher:
        group["matcher"] = matcher
    return {event: [group]}
