"""Plan / apply / restore migrations of Claude MCPs + Skills into warden."""
import pathlib
from dataclasses import dataclass, field
from .claude_env import CARRIED, ClaudeEnv
from . import registry as R
from . import hooks as H

@dataclass
class MigrationPlan:
    register_mcp: dict[str, dict] = field(default_factory=dict)
    register_skill_dirs: list[str] = field(default_factory=list)
    move_personal_skills: list[dict] = field(default_factory=list)
    disable_plugins: list[str] = field(default_factory=list)
    remove_mcp: list[str] = field(default_factory=list)
    # Hooks of the plugins in disable_plugins, captured at plan time so nothing is read
    # after the Claude-side changes begin (warden/hooks.py copies them into settings).
    route_hooks: list[dict] = field(default_factory=list)
    # Skills-only plugins: their skills are registered and the plugin stays enabled.
    keep_plugins: list[str] = field(default_factory=list)
    # Full migrations refused, one line each: a plugin warden would break by disabling.
    refused: list[str] = field(default_factory=list)

def _selected(target, available):
    if target == "all":
        return list(available)
    return [x for x in (target or []) if x in available]

def plan_migration(env: ClaudeEnv, reg: R.Registry, targets) -> MigrationPlan:
    plan = MigrationPlan()
    servers = env.discover_mcp_servers()
    for name in _selected(targets.get("mcp", []), servers):
        if name not in reg.mcp_servers:
            plan.register_mcp[name] = servers[name]
            plan.remove_mcp.append(name)
    plugin_skills = {p["plugin_key"]: p for p in env.discover_plugin_skills()}
    enabled = env.enabled_plugins()
    for key in _selected(targets.get("plugins", []), plugin_skills):
        if not enabled.get(key, False):
            continue
        blocking = sorted(env.plugin_features(key) - CARRIED)
        if blocking:
            plan.refused.append(f"{key}: has {', '.join(blocking)}: use --skills-only or keep it native")
            continue
        overrides = env.project_enables(key)
        if overrides:
            plan.refused.append(f"{key}: enabled in {', '.join(overrides)}, which warden does not change, "
                                "so its hooks would run twice: disable it there first or use --skills-only")
            continue
        plan.register_skill_dirs.append(plugin_skills[key]["skills_root"])
        plan.disable_plugins.append(key)
        plan.route_hooks.extend(env.plugin_hooks(key))
    for key in _selected(targets.get("plugins_skills_only", []), plugin_skills):
        if key in plan.disable_plugins or key in reg.skills_only_plugins or key in plan.keep_plugins:
            continue
        plan.register_skill_dirs.append(plugin_skills[key]["skills_root"])
        plan.keep_plugins.append(key)
    personal = {s["name"]: s for s in env.discover_personal_skills()}
    managed = reg.path.parent / "skills"  # config dir, keeps tests hermetic
    for name in _selected(targets.get("personal_skills", []), personal):
        plan.move_personal_skills.append({"name": name, "from": personal[name]["path"],
                                          "to": str(managed / name)})
    if plan.move_personal_skills:
        plan.register_skill_dirs.append(str(managed))
    return plan

def render_plan(plan: MigrationPlan) -> str:
    lines = ["warden migration (dry run):"]
    for n in plan.register_mcp: lines.append(f"  + register mcp server: {n} (removed from Claude)")
    for k in plan.disable_plugins: lines.append(f"  + register plugin skills + DISABLE plugin: {k} (disables ALL its features)")
    by_plugin: dict = {}
    for h in plan.route_hooks:
        label = h["event"] + (f"({h['matcher']})" if h.get("matcher") else "")
        labels = by_plugin.setdefault(h["plugin"], [])
        if label not in labels:
            labels.append(label)
    for k, labels in by_plugin.items():
        n = sum(1 for h in plan.route_hooks if h["plugin"] == k)
        lines.append(f"  + route {n} hooks for {k}: {', '.join(labels)}")
    for k in plan.keep_plugins:
        lines.append(f"  + register plugin skills (plugin stays enabled; its skills still load in Claude Code too): {k}")
    for m in plan.move_personal_skills: lines.append(f"  + move personal skill: {m['name']} -> {m['to']}")
    for r in plan.refused: lines.append(f"  - not fully migrated: {r}")
    if not (plan.register_mcp or plan.disable_plugins or plan.move_personal_skills or plan.keep_plugins):
        lines.append("  (nothing to migrate)")
    return "\n".join(lines)

def _rollback(env: ClaudeEnv, actions: list, best_effort: bool = False) -> None:
    """Reverse already-applied Claude-side actions in reverse order.

    best_effort=True (apply's failure path): keep reversing the remaining actions even
    if one reversal raises, so a single failure can't leave the rest un-reversed or mask
    the original exception the caller is about to re-raise. best_effort=False (restore):
    a reversal failure propagates so the user learns the restore did not fully complete."""
    for a in reversed(actions):
        try:
            if a["type"] == "disable_plugin":
                env.enable_plugin(a["key"], a.get("prev", True))
            elif a["type"] == "remove_mcp_server":
                env.add_mcp_server_raw(a["name"], a["value"], a["scope"])
            elif a["type"] in ("move_personal_skill", "move_native_skill_copy"):
                env.move_back(a["to"], a["from"])
        except Exception:
            if not best_effort:
                raise

def _snapshot(path):
    p = pathlib.Path(path)
    return p.read_text(encoding="utf-8") if p.exists() else None

def _put_back(path, text) -> None:
    p = pathlib.Path(path)
    if text is None:
        p.unlink(missing_ok=True)
    else:
        p.write_text(text, encoding="utf-8")

def apply_migration(env: ClaudeEnv, reg: R.Registry, plan: MigrationPlan, run_id, timestamp) -> dict:
    backup_dir = reg.path.parent / "backups"  # config dir, hermetic in tests
    # Pre-check every planned skill destination BEFORE touching anything on disk, so a
    # would-be move collision fails fast with nothing (Claude- or registry-side) mutated.
    for m in plan.move_personal_skills:
        if pathlib.Path(m["to"]).exists():
            raise FileExistsError(f"destination already exists: {m['to']}")
    # Everything below runs in one try: on any failure config.json and hooks.json go back
    # to these snapshots, the hook copies are re-synced from them, and the Claude-side
    # actions roll back, so no failure leaves Claude-side changes without a manifest.
    cfg_snap, hooks_snap = _snapshot(reg.path), _snapshot(R.hooks_path(reg))
    store = R.load_hooks(reg, strict=True)
    new_hooks = store["hooks"] + [h for h in plan.route_hooks if h not in store["hooks"]]
    actions, backups = [], {}
    try:
        for key in plan.disable_plugins:
            a = env.disable_plugin(key, backup_dir, run_id); actions.append(a)
            if a.get("backup"): backups[str(env.settings)] = a["backup"]
        for name in plan.remove_mcp:
            a = env.remove_mcp_server(name, backup_dir, run_id); actions.append(a)
            if a.get("backup"): backups[str(env.claude_json)] = a["backup"]
        for m in plan.move_personal_skills:
            actions.append(env.move_personal_skill(m["name"], pathlib.Path(m["to"]).parent, backup_dir, run_id))
        synced = H.sync_hooks(env, {"hooks": new_hooks, "written": store["written"]}, backup_dir, run_id)
        if synced["backup"]: backups.setdefault(str(env.settings), synced["backup"])
        R.save_hooks(reg, synced)
        # Register in the durable registry, recording ONLY the entries this run actually
        # added (dedup returns False for pre-existing ones) so restore de-registers exactly
        # what it registered — never a shared/pre-existing dir.
        added_mcp = [name for name, conf in plan.register_mcp.items()
                     if R.add_mcp_server(reg, name, conf.get("command"), conf.get("args"), conf.get("env"))]
        added_dirs = [d for d in plan.register_skill_dirs if R.add_skill_dir(reg, d)]
        added_keep = [k for k in plan.keep_plugins if k not in reg.skills_only_plugins]
        reg.skills_only_plugins.extend(added_keep)
        manifest = {
            "id": run_id, "created": timestamp,
            "registered": {"mcp_servers": added_mcp, "skill_dirs": added_dirs, "skills_only_plugins": added_keep},
            "claude_actions": actions, "backups": backups,
        }
        reg.migrations.append(manifest)
        R.save_registry(reg)
    except Exception:
        _put_back(reg.path, cfg_snap)
        _put_back(R.hooks_path(reg), hooks_snap)
        reg.__dict__.update(R.load_registry(reg.path).__dict__)  # in memory matches the file again
        try:  # take out any copies this run wrote, back to the restored hooks.json
            H.sync_hooks(env, R.load_hooks(reg, strict=True), None, run_id,
                         extra_remove=[H.copy_entry(h, env.home) for h in new_hooks])
        except Exception as sync_exc:  # never mask the original failure, but say what was left
            import sys
            print(f"warden: could not take this run's hook copies back out of {env.settings} "
                  f"({sync_exc}); remove the {plan.disable_plugins} hook entries there by hand.",
                  file=sys.stderr)
        _rollback(env, actions, best_effort=True)  # undo partial work, then propagate original
        raise
    return manifest

def restore(env: ClaudeEnv, reg: R.Registry, run_id) -> bool:
    manifest = next((m for m in reg.migrations if m.get("id") == run_id), None)
    if manifest is None:
        return False
    store = R.load_hooks(reg, strict=True)  # before any change: a malformed file stops the restore untouched
    _rollback(env, manifest["claude_actions"])  # reverse the recorded Claude-side actions; raises to keep the manifest
    # Only after the rollback succeeded: drop the hooks of the plugins this run disabled
    # and re-sync. Copies come from what stays in hooks.json, so restoring runs out of
    # order never removes hooks another run still needs.
    disabled = {a["key"] for a in manifest["claude_actions"] if a.get("type") == "disable_plugin"}
    store["hooks"] = [h for h in store["hooks"] if h.get("plugin") not in disabled]
    R.save_hooks(reg, H.sync_hooks(env, store, None, run_id))
    for name in manifest["registered"]["mcp_servers"]:
        R.remove(reg, "mcp", name)
    for d in manifest["registered"]["skill_dirs"]:
        R.remove(reg, "skill", d)
    gone = set(manifest["registered"].get("skills_only_plugins", []))
    reg.skills_only_plugins = [k for k in reg.skills_only_plugins if k not in gone]
    reg.migrations = [m for m in reg.migrations if m.get("id") != run_id]
    R.save_registry(reg)
    return True
