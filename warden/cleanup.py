"""`warden cleanup`: keep the registry and Claude Code in sync.

``find_issues`` only reads. It returns findings in four groups:

- ``stale``: skill dirs that are gone, workflow and auto_start names no skill
  provides, plugin dirs and hook roots to repoint after a plugin update, and hook
  roots that are gone. This is the registry check the roadmap planned as
  ``warden doctor``.
- ``duplicates``: one skill name in several registered dirs.
- ``native``: a personal skill still in ~/.claude/skills that warden also serves,
  and an enabled plugin whose skills warden serves but that is not skills-only.
- ``backups``: backup files no manifest references, and manifests beyond the
  ``keep`` newest.

``apply_group`` fixes one group. The CLI asks before each group; nothing is
deleted without a yes. There is no admin action: cleanup deletes files and
edits Claude settings, so it stays CLI-only.
"""
import pathlib
import shutil

from . import hooks as H
from . import migrate as M
from . import registry as R
from .catalog import load_skills
from .visibility import resolve_names

GROUPS = ("stale", "duplicates", "native", "backups")


def _resolved(p) -> str:
    return str(pathlib.Path(p).resolve())


def _plugin_of_dir(env, d):
    """``(key, version_dir)`` when ``d`` is a plugin's ``<version>/skills`` dir in the cache."""
    try:
        rel = pathlib.Path(d).resolve().relative_to(env.plugins_cache.resolve())
    except ValueError:
        return None
    parts = rel.parts  # <marketplace>/<plugin>/<version>/skills
    if len(parts) == 4 and parts[3] == "skills":
        return f"{parts[1]}@{parts[0]}", parts[2]
    return None


def backup_dir(reg) -> pathlib.Path:
    return reg.path.parent / "backups"


def _all_copied(mine, others) -> bool:
    """Every skill in ``mine`` has a same-name, same-content copy in ``others``."""
    have = {(s["name"], s.get("content")) for s in others}
    return all((s["name"], s.get("content")) in have for s in mine)


def _referenced_backups(manifests) -> set:
    out = set()
    for m in manifests:
        out.update(_resolved(b) for b in (m.get("backups") or {}).values() if b)
        for a in m.get("claude_actions") or []:
            if a.get("type") == "move_native_skill_copy":
                out.add(_resolved(a["to"]))
    return out


def _manifest_files(m) -> list[str]:
    files = [b for b in (m.get("backups") or {}).values() if b]
    files += [a["to"] for a in m.get("claude_actions") or [] if a.get("type") == "move_native_skill_copy"]
    return files


def find_issues(reg, env, skills, hooks, keep: int = 5) -> list[dict]:
    issues: list[dict] = []
    add = lambda group, kind, msg, **kw: issues.append({"group": group, "kind": kind, "message": msg, **kw})

    # -- stale registry -------------------------------------------------------
    for d in reg.skill_dirs:
        if not pathlib.Path(d).is_dir():
            add("stale", "missing_dir", f"skill dir does not exist: {d}", dir=d)
    workflows = reg.workflows if isinstance(reg.workflows, dict) else {}
    wf_names = list(workflows) + [c for kids in workflows.values() if isinstance(kids, list) for c in kids
                                  if isinstance(c, str)]
    _, missing, _ = resolve_names(skills, [n for n in wf_names if isinstance(n, str)])
    for name in missing:
        add("stale", "missing_workflow_name", f"workflow name no skill provides: {name}", name=name)
    _, missing, _ = resolve_names(skills, list(reg.auto_start))
    for name in missing:
        add("stale", "missing_auto_start", f"auto_start name no skill provides: {name}", name=name)
    for d in reg.skill_dirs:
        hit = _plugin_of_dir(env, d)
        if hit:
            key, version = hit
            root = env.plugin_root(key)
            if root is not None and root.name != version and (root / "skills").is_dir():
                add("stale", "repoint_dir", f"{key} updated: repoint {d} -> {root / 'skills'}",
                    dir=d, new=str(root / "skills"))
    roots = {}
    for h in hooks.get("hooks", []):
        roots.setdefault((h.get("plugin"), h.get("plugin_root")), 0)
        roots[(h.get("plugin"), h.get("plugin_root"))] += 1
    for (key, old), n in roots.items():
        root = env.plugin_root(key) if key else None
        if root is not None and str(root) != old:
            add("stale", "repoint_hooks", f"{key} updated: repoint {n} hook(s) {old} -> {root}",
                plugin=key, old=old, new=str(root))
        elif not pathlib.Path(old or "").is_dir():
            add("stale", "missing_hook_root", f"{key}: hook root is gone ({old}); its {n} copied hook(s) "
                "will fail like a missing script. Reinstall the plugin, then run cleanup again.",
                plugin=key, old=old)

    # -- duplicates -----------------------------------------------------------
    _, _, ambiguous = resolve_names(skills, [s["name"] for s in skills])
    for name in ambiguous:
        paths = [s["path"] for s in skills if s["name"] == name]
        add("duplicates", "duplicate", f"skill '{name}' is in several dirs: {', '.join(paths)}", name=name,
            paths=paths)
    for d in reg.skill_dirs:
        mine, rest = load_skills([d]), load_skills([x for x in reg.skill_dirs if _resolved(x) != _resolved(d)])
        if mine and _all_copied(mine, rest):
            add("duplicates", "removable_dir", f"every skill in {d} has an identical copy elsewhere: "
                "unregister it", dir=d)

    # -- native leftovers -----------------------------------------------------
    native_root = _resolved(env.skills_dir)
    served = [s for s in skills if not _resolved(s["path"]).startswith(native_root + "/")]
    for s in env.discover_personal_skills():
        native = {"name": s["name"], "content": pathlib.Path(s["skill_md"]).read_text(encoding="utf-8")}
        if _all_copied([native], served):  # same name and same SKILL.md: a leftover, not a different skill
            add("native", "native_copy", f"personal skill '{s['name']}' is in ~/.claude/skills and in warden: "
                "move the native copy to the backups", name=s["name"])
    registered = {_resolved(d) for d in reg.skill_dirs}
    enabled = env.enabled_plugins()
    for p in env.discover_plugin_skills():
        key = p["plugin_key"]
        if (enabled.get(key) and key not in reg.skills_only_plugins and _resolved(p["skills_root"]) in registered
                and not any(i.get("plugin") == key and i["kind"] == "native_plugin" for i in issues)):
            add("native", "native_plugin", f"plugin {key} is enabled and warden serves its skills: "
                "offer a full migration (or record it as skills-only)", plugin=key)

    # -- old backups ----------------------------------------------------------
    referenced = _referenced_backups(reg.migrations)
    bdir = backup_dir(reg)
    if bdir.is_dir():
        for f in sorted(bdir.iterdir()):
            if f.is_file() and _resolved(f) not in referenced:
                add("backups", "orphan_backup", f"backup no manifest references: {f}", path=str(f))
    old = reg.migrations[:-keep] if keep > 0 else list(reg.migrations)
    for m in old:
        add("backups", "old_manifest", f"migration {m.get('id')} is older than the {keep} newest: deleting it "
            "and its backups means it can't be restored afterwards", id=m.get("id"))
    return issues


def render(issues) -> str:
    if not issues:
        return "warden cleanup: nothing to fix"
    lines = ["warden cleanup (dry run):"]
    for group in GROUPS:
        mine = [i for i in issues if i["group"] == group]
        if mine:
            lines.append(f"  {group}:")
            lines.extend(f"    - {i['message']}" for i in mine)
    return "\n".join(lines)


def _repoint(reg, env, issues, run_id) -> list[str]:
    done = []
    for i in issues:
        if i["kind"] == "repoint_dir":
            old, new = _resolved(i["dir"]), _resolved(i["new"])
            reg.skill_dirs = [new if _resolved(d) == old else d for d in reg.skill_dirs]
            for m in reg.migrations:  # so restore still unregisters the dir it registered
                sd = m.get("registered", {}).get("skill_dirs", [])
                m["registered"]["skill_dirs"] = [new if _resolved(d) == old else d for d in sd]
            done.append(i["message"])
    R.save_registry(reg)
    if not any(i["kind"] == "repoint_hooks" for i in issues):
        return done
    store = R.load_hooks(reg, strict=True)
    changed = False
    for i in issues:
        if i["kind"] == "repoint_hooks":
            for h in store["hooks"]:
                if h.get("plugin") == i["plugin"] and h.get("plugin_root") == i["old"]:
                    h["plugin_root"] = i["new"]
                    changed = True
            done.append(i["message"])
    if changed:
        R.save_hooks(reg, H.sync_hooks(env, store, None, run_id))  # touches only warden's own copies
    return done


def apply_interactive(reg, env, issues, run_id, ask, yes=False) -> None:
    """Ask once per group with findings (``yes`` skips the asking), then fix it."""
    for group in GROUPS:
        if not any(i["group"] == group for i in issues):
            continue
        if not yes:
            extra = " This deletes files permanently." if group == "backups" else ""
            if (ask(f"Apply the {group} fixes?{extra} [y/N]: ", "n") or "n").lower() not in ("y", "yes"):
                print(f"skipped {group}")
                continue
        for line in apply_group(group, reg, env, issues, f"{run_id}{group[0]}"):
            print(f"  {line}")


def apply_group(group, reg, env, issues, run_id) -> list[str]:
    """Fix one group's findings. Returns a line per change."""
    mine = [i for i in issues if i["group"] == group]
    done: list[str] = []
    if group == "stale":
        gone = {_resolved(i["dir"]) for i in mine if i["kind"] == "missing_dir"}
        reg.skill_dirs = [d for d in reg.skill_dirs if _resolved(d) not in gone]
        done += [f"unregistered {d}" for d in gone]
        wf_missing = {i["name"] for i in mine if i["kind"] == "missing_workflow_name"}
        if wf_missing and isinstance(reg.workflows, dict):
            reg.workflows = {k: [c for c in v if c not in wf_missing] for k, v in reg.workflows.items()
                             if k not in wf_missing}
            done += [f"dropped workflow name {n}" for n in sorted(wf_missing)]
        as_missing = {i["name"] for i in mine if i["kind"] == "missing_auto_start"}
        reg.auto_start = [n for n in reg.auto_start if n not in as_missing]
        done += [f"dropped auto_start {n}" for n in sorted(as_missing)]
        done += _repoint(reg, env, mine, run_id)
    elif group == "duplicates":
        for i in mine:
            if i["kind"] != "removable_dir":
                continue
            rest = load_skills([d for d in reg.skill_dirs if _resolved(d) != _resolved(i["dir"])])
            if _all_copied(load_skills([i["dir"]]), rest):  # still covered once it is gone
                R.remove(reg, "skill", i["dir"])
                done.append(f"unregistered {i['dir']}")
        R.save_registry(reg)
    elif group == "native":
        moves = [i for i in mine if i["kind"] == "native_copy"]
        if moves:
            dest = backup_dir(reg) / f"native-skills-{run_id}"
            actions = []
            try:
                for i in moves:
                    actions.append(env.move_native_skill_copy(i["name"], dest))
            except Exception:
                M._rollback(env, actions, best_effort=True)
                raise
            reg.migrations.append({"id": run_id, "created": "", "registered": {"mcp_servers": [], "skill_dirs": [],
                                   "skills_only_plugins": []}, "claude_actions": actions, "backups": {}})
            R.save_registry(reg)
            done += [f"moved native copy of {a['name']} to {a['to']} (restore with: warden restore --id {run_id})"
                     for a in actions]
        keys = [i["plugin"] for i in mine if i["kind"] == "native_plugin"]
        if keys:  # only through plan_migration, so the full-migration guard applies
            plan = M.plan_migration(env, reg, {"mcp": [], "plugins": keys, "personal_skills": []})
            done += [f"not fully migrated: {r}" for r in plan.refused]
            if plan.disable_plugins:
                pid = f"{run_id}p"
                M.apply_migration(env, reg, plan, pid, "")
                done.append(f"fully migrated {', '.join(plan.disable_plugins)} (restore with: warden restore --id {pid})")
            kept = [k for k in keys if k not in plan.disable_plugins]
            if kept:  # refused: record them as skills-only, in a restorable run
                sid = f"{run_id}k"
                keep = M.plan_migration(env, reg, {"mcp": [], "plugins": [], "personal_skills": [],
                                                   "plugins_skills_only": kept})
                M.apply_migration(env, reg, keep, sid, "")
                done.append(f"recorded as skills-only (plugin stays enabled): {', '.join(kept)} "
                            f"(undo with: warden restore --id {sid})")
    elif group == "backups":
        drop = {i["id"] for i in mine if i["kind"] == "old_manifest"}
        keep = [m for m in reg.migrations if m.get("id") not in drop]
        still = _referenced_backups(keep)
        files = [i["path"] for i in mine if i["kind"] == "orphan_backup"]
        files += [f for m in reg.migrations if m.get("id") in drop for f in _manifest_files(m)]
        reg.migrations = keep
        R.save_registry(reg)
        for f in files:
            p = pathlib.Path(f)
            if _resolved(p) in still:
                continue
            if p.is_dir():
                shutil.rmtree(p)
                done.append(f"deleted {p}")
            elif p.exists():
                p.unlink()
                done.append(f"deleted {p}")
        done += [f"dropped migration {d}" for d in sorted(drop)]
    return done
