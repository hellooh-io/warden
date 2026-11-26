"""`warden import`: an interactive front end over migrate, workflows and cleanup.

It writes nothing before a confirmation, and every choice it offers also exists as
a plain command (`warden migrate`, `warden workflow set`, `warden cleanup`), so it
has no `--yes`.
"""
import re

from . import cleanup as C
from . import migrate as M
from . import registry as R
from .catalog import load_skills
from .claude_env import CARRIED
from .visibility import matches_for, validate_workflows

# Only marked mentions count: `name`, plugin:name, /name. Bare words never do,
# since skill names like "build" are ordinary words.
_REFS = (re.compile(r"`([A-Za-z0-9_.:-]+)`"),
         re.compile(r"(?<![\w/.:-])([A-Za-z0-9_-]+:[A-Za-z0-9_-]+)\b"),
         re.compile(r"(?<![\w/.:-])/([A-Za-z0-9_-]+)\b"))


def suggest_workflows(skills) -> dict[str, list[str]]:
    """``{wrapper: [children]}`` for every skill whose SKILL.md names other registered skills."""
    out: dict[str, list[str]] = {}
    for skill in skills:
        kids: list[str] = []
        for pattern in _REFS:
            for ref in pattern.findall(skill.get("content", "")):
                hits = matches_for(skills, ref)
                if hits and hits[0].get("path") != skill.get("path") and ref not in kids:
                    kids.append(ref)
        if kids:
            out.setdefault(skill["name"], kids)
    return out


def _choose(ask, text, choices, default):
    while True:
        got = (ask(f"{text} [{default}]: ", default) or default).strip().lower()[:1]
        if got in choices:
            return got
        print(f"  choose one of: {', '.join(choices)}")


def run_import(env, reg, now, ask) -> int:
    # 1. Discover.
    plugins: dict[str, dict] = {}
    for p in env.discover_plugin_skills():
        plugins.setdefault(p["plugin_key"], {"skills_root": p["skills_root"], "count": 0})["count"] += 1
    enabled = env.enabled_plugins()
    registered = {C._resolved(d) for d in reg.skill_dirs}
    served = {s["name"] for s in load_skills(reg.skill_dirs)}
    print("Plugins:")
    todo_plugins = []
    for key in sorted(plugins):
        if not enabled.get(key):
            continue
        feats = env.plugin_features(key)
        if C._resolved(plugins[key]["skills_root"]) in registered or key in reg.skills_only_plugins:
            print(f"  {key}: already in warden, skipped")
            continue
        print(f"  {key}: {plugins[key]['count']} skill(s); ships {', '.join(sorted(feats))}")
        todo_plugins.append((key, feats))
    personal = [s for s in env.discover_personal_skills()]
    print("Personal skills:")
    todo_skills = []
    for s in personal:
        if s["name"] in served:
            print(f"  {s['name']}: already in warden, skipped")
        else:
            print(f"  {s['name']}")
            todo_skills.append(s["name"])

    # 2. Choose per item.
    targets = {"mcp": [], "plugins": [], "plugins_skills_only": [], "personal_skills": []}
    for key, feats in todo_plugins:
        blocking = sorted(feats - CARRIED)
        if blocking:
            print(f"  {key} has {', '.join(blocking)}: warden can't carry that, so full migration is not offered")
            got = _choose(ask, f"{key}: [s]kills-only / [k]eep native?", "sk", "s")
        else:
            got = _choose(ask, f"{key}: [f]ull / [s]kills-only / [k]eep native?", "fsk", "f")
        if got == "f":
            targets["plugins"].append(key)
        elif got == "s":
            targets["plugins_skills_only"].append(key)
    for name in todo_skills:
        if _choose(ask, f"{name}: [m]ove / [k]eep?", "mk", "m") == "m":
            targets["personal_skills"].append(name)

    # 3. Dry run, one confirmation, one migration run.
    if targets["plugins"] or targets["plugins_skills_only"] or targets["personal_skills"]:
        plan = M.plan_migration(env, reg, targets)
        print(M.render_plan(plan))
        if (ask("Apply this migration? [y/N]: ", "n") or "n").lower() in ("y", "yes"):
            run_id, ts = now()
            man = M.apply_migration(env, reg, plan, run_id, ts)
            print(f"migrated (id={man['id']}). Restart Claude Code to apply. "
                  f"Restore with: warden restore --id {man['id']}")
        else:
            print("no migration applied")

    # 4. Suggest workflows; each one needs a yes.
    current = reg.workflows if isinstance(reg.workflows, dict) else {}
    for name, kids in suggest_workflows(load_skills(reg.skill_dirs)).items():
        if name in current:
            continue
        print(f"{name} wraps: {', '.join(kids)}")
        got = _choose(ask, "Hide them behind it? [y]es / [n]o / [e]dit", "yne", "n")
        if got == "n":
            continue
        if got == "e":
            kids = (ask(f"Children of {name} (space-separated) [{' '.join(kids)}]: ", " ".join(kids))
                    or "").split()
            if not kids:
                continue
        try:
            current = validate_workflows({**current, name: kids})
        except ValueError as exc:
            print(f"  skipped: {exc}")
            continue
        reg.workflows = current
        R.save_registry(reg)
        print(f"  workflow {name}: {', '.join(kids)}")

    # 5. Clean up.
    issues = C.find_issues(reg, env, load_skills(reg.skill_dirs), R.load_hooks(reg))
    print(C.render(issues))
    run_id, _ = now()
    for group in C.GROUPS:
        if not any(i["group"] == group for i in issues):
            continue
        extra = " This deletes files permanently." if group == "backups" else ""
        if (ask(f"Apply the {group} fixes?{extra} [y/N]: ", "n") or "n").lower() in ("y", "yes"):
            for line in C.apply_group(group, reg, env, issues, f"{run_id}{group[0]}"):
                print(f"  {line}")
    return 0
