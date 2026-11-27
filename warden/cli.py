import argparse, json, sys
from . import registry as R
from .claude_env import ClaudeEnv
from .config import writable_config_path
from . import migrate as M

def build_parser():
    p = argparse.ArgumentParser(prog="warden")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("serve")
    m = sub.add_parser("migrate")
    m.add_argument("--all", action="store_true")
    m.add_argument("--mcp", nargs="*", default=[]); m.add_argument("--plugins", nargs="*", default=[])
    m.add_argument("--skills", nargs="*", default=[]); m.add_argument("--apply", action="store_true")
    m.add_argument("--skills-only", action="store_true",
                   help="With --plugins: register the plugins' skills in warden and keep the plugins enabled. "
                        "This does not cut Claude Code's own context (the skills still load natively); it gives "
                        "warden's search and workflow hiding over them, and the plugin's commands, agents and "
                        "other entry points keep working.")
    m.add_argument("--home", default=None,
                   help="Operate on this Claude home instead of the real ~/.claude (safe testing).")
    a = sub.add_parser("add-mcp"); a.add_argument("name"); a.add_argument("--command", required=True)
    a.add_argument("--args", action="append", default=None); a.add_argument("--env", action="append", default=None)
    s = sub.add_parser("add-skill"); s.add_argument("path")
    sub.add_parser("list")
    mn = sub.add_parser("menu", help="whether skills show in Claude Code's / menu (the warden mod applies it)")
    mn.add_argument("action", choices=["show", "hide", "reset", "apply"])
    mn.add_argument("names", nargs="*", help="plugin:name or a bare name (none for apply)")
    upp = sub.add_parser("up", help="make each agent match the repo's .warden/ (installs, settings, hooks, menu)")
    upp.add_argument("--check", action="store_true", help="print what would change; exit 1 if anything would")
    ad = sub.add_parser("add", help="declare a plugin in the repo's .warden/warden.toml (then run `warden up`)")
    ad.add_argument("--plugin", required=True, help="name@source")
    ad.add_argument("--state", choices=["native", "warden", "off"], default="native")
    ad.add_argument("--group", choices=["required", "suggested"])
    al = sub.add_parser("allow", help="approve this repo's .warden/ as it is now, so `warden up` may install and run it")
    al.add_argument("--codex", action="store_true", help="also trust this project in Codex, which it needs to read .codex/")
    cx = sub.add_parser("codex", help="hand a Codex plugin to warden (off in Codex, on in each repo that declares it), or take it back")
    cx.add_argument("action", choices=["manage", "unmanage"])
    cx.add_argument("plugins", nargs="+", help="name@source")
    sub.add_parser("lock", help="record what each of the repo's plugins resolved to in .warden/warden.lock")
    sub.add_parser("down", help="take out everything `warden up` wrote for this repo")
    sub.add_parser("status", help="JSON: every plugin, skill and MCP server, and where it is exposed")
    for verb, about in (("hide", "keep skills out of search and route (use_skill still loads them)"),
                        ("unhide", "show hidden skills in search and route again")):
        hp = sub.add_parser(verb, help=about); hp.add_argument("names", nargs="+", help="bare name or plugin:name")
    r = sub.add_parser("restore"); r.add_argument("--id", required=True)
    r.add_argument("--home", default=None,
                   help="Operate on this Claude home instead of the real ~/.claude (safe testing).")

    from .agent_files import SCOPES, AGENT_FILES
    it = sub.add_parser("init")
    it.add_argument("--scope", choices=list(SCOPES), default=None,
                    help="user (~/.claude/CLAUDE.md), project (./CLAUDE.md), or local (./CLAUDE.local.md).")
    it.add_argument("--file", dest="agent_file", choices=list(AGENT_FILES), default=None,
                    help="Which agent-instruction file to write. Default CLAUDE.md.")
    it.add_argument("--remove", action="store_true", help="Remove the warden block instead of adding it.")
    it.add_argument("--print", dest="print_only", action="store_true", help="Print the block and exit.")
    it.add_argument("--yes", action="store_true", help="Do not prompt; use --scope/--file (non-interactive).")

    im = sub.add_parser("import", help="interactive: move Claude Code's plugins and skills in, suggest workflows, clean up")
    im.add_argument("--home", default=None,
                    help="Operate on this Claude home instead of the real ~/.claude (safe testing).")

    cl = sub.add_parser("cleanup", help="find stale entries, duplicates, native leftovers and old backups")
    cl.add_argument("--apply", action="store_true", help="fix the findings, asking once per group")
    cl.add_argument("--yes", action="store_true", help="with --apply: do not ask (for scripts)")
    cl.add_argument("--keep", type=int, default=5, help="migrations to keep restorable (default 5)")
    cl.add_argument("--home", default=None,
                    help="Operate on this Claude home instead of the real ~/.claude (safe testing).")

    wf = sub.add_parser("workflow", help="hide a workflow's steps from search and route")
    wfsub = wf.add_subparsers(dest="workflow_cmd")
    ws = wfsub.add_parser("set", help="set a workflow's child skills (replaces its list)")
    ws.add_argument("name"); ws.add_argument("children", nargs="+")
    wfsub.add_parser("suggest", help="JSON: workflows the skills imply (a skill that names others), native skills too")
    wk = wfsub.add_parser("kind", help="router: runs one of its steps; sequence: runs them in order (default)")
    wk.add_argument("name"); wk.add_argument("kind", choices=["router", "sequence"])
    wr = wfsub.add_parser("remove", help="remove a workflow; its children show again")
    wr.add_argument("name")

    asc = sub.add_parser("auto-start")
    ascsub = asc.add_subparsers(dest="auto_start_cmd")
    ascsub.add_parser("list")
    aa = ascsub.add_parser("add"); aa.add_argument("names", nargs="+")
    arm = ascsub.add_parser("remove"); arm.add_argument("names", nargs="+")

    rt = sub.add_parser("routing")
    rtsub = rt.add_subparsers(dest="routing_cmd")
    rtsub.add_parser("show")
    sm = rtsub.add_parser("set-mode"); sm.add_argument("mode", choices=["auto", "ask"])
    asst = rtsub.add_parser("assist", help="beta: let route() pick through a decision engine (default off)")
    asst.add_argument("state", choices=["on", "off"])
    pf = rtsub.add_parser("prefer")
    pf.add_argument("names", nargs="+", help="append to priority_order (order-preserving, deduped)")
    ex = rtsub.add_parser("exclude")
    ex.add_argument("names", nargs="+", help="append to exclude (order-preserving, deduped)")
    ds = rtsub.add_parser("describe", help="override a tool's description for routing only")
    ds.add_argument("name", help="bare name or server/name")
    dsg = ds.add_mutually_exclusive_group(required=True)
    dsg.add_argument("text", nargs="?", default=None)
    dsg.add_argument("--clear", action="store_true")
    ar = rtsub.add_parser("add-rule")
    ar.add_argument("--ext", nargs="*", default=None)
    ar.add_argument("--glob", default=None)
    ar.add_argument("--prefer", nargs="*", default=None)
    ar.add_argument("--exclude", nargs="*", default=None)

    en = sub.add_parser("engine", help="choose and inspect the decision engine route() uses")
    ensub = en.add_subparsers(dest="engine_cmd")
    ensub.add_parser("list", help="each engine's availability and summary")
    eu = ensub.add_parser("use", help="write routing.engine")
    eu.add_argument("name", help="a built-in engine or module:attr")
    eu.add_argument("--tie-window", type=float, default=None)
    eu.add_argument("--top-k", type=int, default=None)
    eu.add_argument("--option", action="append", default=[], metavar="KEY=VALUE",
                    help="an engine option (a string value); repeat for more")
    ed = ensub.add_parser("download", help="fetch an engine's weights (path printed to stderr)")
    ed.add_argument("name", nargs="?", default="model2vec")
    ev = ensub.add_parser("eval", help="run the route eval set (needs a source checkout)")
    ev.add_argument("--engine", default=None)
    return p

def _now():
    # entry-point supplies time; kept here so core stays deterministic in tests
    import datetime, uuid
    return (uuid.uuid4().hex[:8], datetime.datetime.now(datetime.timezone.utc).isoformat())

def _expand_greedy(argv):
    """argparse's per-value options reject values beginning with '-' (e.g.
    `--args -y srv`), classifying `-y` as an unknown optional. Rewrite each value
    following --args/--env into the `--opt=value` form, which bypasses that
    optional detection; combined with action="append" the values accumulate.
    Stops collecting at the next registered flag."""
    greedy = {"--args", "--env"}
    stops = {"--command", "--args", "--env", "--all", "--apply", "--id", "--home", "-h", "--help"}
    out, i = [], 0
    while i < len(argv):
        tok = argv[i]
        if tok in greedy:
            i += 1
            while i < len(argv) and argv[i] not in stops:
                out.append(f"{tok}={argv[i]}"); i += 1
        else:
            out.append(tok); i += 1
    return out

def run(argv, env=None, home=None, now=None, cwd=None, runner=None) -> int:
    import os, pathlib
    env = os.environ if env is None else env
    now = now or _now
    args = build_parser().parse_args(_expand_greedy(list(argv)))
    cmd = args.cmd or "serve"
    if cmd == "serve":
        from .server import mcp, apply_startup_instructions
        apply_startup_instructions()  # fold auto_start Skills in before the client reads instructions
        mcp.run(); return 0
    if cmd == "init":
        init_home = pathlib.Path(env.get("HOME") or pathlib.Path.home())
        init_cwd = pathlib.Path(cwd) if cwd is not None else pathlib.Path.cwd()
        return _run_init(args, init_home, init_cwd)
    reg = R.load_registry(writable_config_path(env=env))  # writes persist to config_home, never CWD
    # A CLI --home flag (migrate/restore) overrides the function-param home; both
    # default to None -> the real ~/.claude. Lets users test migration against a
    # throwaway Claude home without touching their live config.
    cenv = ClaudeEnv(getattr(args, "home", None) or home)
    _CTX["repo"] = _load_repo(env, cwd)
    if cmd == "add-mcp":
        env_pairs = {}
        for kv in (args.env or []):
            if "=" not in kv:
                print(f"invalid --env '{kv}' (expected KEY=VALUE)", file=sys.stderr); return 2
            k, v = kv.split("=", 1); env_pairs[k] = v
        R.add_mcp_server(reg, args.name, args.command, args.args or [], env_pairs)
        R.save_registry(reg); print(f"registered mcp server: {args.name}"); return 0
    if cmd == "add-skill":
        R.add_skill_dir(reg, args.path); R.save_registry(reg); print(f"registered skill dir: {args.path}"); return 0
    if cmd == "list":
        print(json.dumps(_listing(reg), indent=2)); return 0
    if cmd == "workflow":
        return _run_workflow(args, reg, cenv)
    if cmd == "menu":
        if args.action == "apply":
            return _apply_menu(reg, cenv, quiet=False)
        for n in args.names:
            if args.action == "reset":
                reg.menu.pop(n, None)
            else:
                reg.menu[n] = args.action == "show"
        R.save_registry(reg)
        print(f"menu: {', '.join(f'{k}={v}' for k, v in reg.menu.items()) or '(defaults)'}")
        return _apply_menu(reg, cenv)
    if cmd == "add":
        from . import repo_config
        root = repo_config.find(cwd, env) or pathlib.Path(cwd or os.getcwd()).resolve()
        try:
            repo_config.set_plugin(root, args.plugin, args.state, args.group)
        except ValueError as exc:
            print(f"warden: {exc}", file=sys.stderr); return 2
        print(f"{args.plugin}: {args.state} in {root / repo_config.DIR / 'warden.toml'}"); return 0
    if cmd == "codex":
        from .adapters import codex as CX
        for key in args.plugins:
            CX.manage(cenv.home, reg, key, args.action == "manage")
            if args.action == "manage" and cenv.plugin_root(key) is None:
                print(f"warden: {key} is not in Claude Code's plugin cache, so warden links its skills from Codex's "
                      "cache but cannot carry its hooks or MCP servers", file=sys.stderr)
        R.save_registry(reg)
        print(f"codex plugins warden manages: {', '.join(reg.codex_managed) or '(none)'}; run `warden up` in each repo")
        return 0
    if cmd in ("up", "allow", "lock", "down"):
        return _run_repo(cmd, args, reg, cenv, env, cwd, runner)
    if cmd == "status":
        from .status import status
        print(json.dumps(status(R.effective(reg, _CTX["repo"], cenv), cenv), indent=2)); return 0
    if cmd in ("hide", "unhide"):
        return _run_hide(args, reg, cmd == "hide")
    if cmd in ("migrate", "restore", "cleanup", "import"):
        try:
            return _run_claude_side(cmd, args, reg, cenv, now)
        except ValueError as exc:  # e.g. a malformed hooks.json: one line, nothing changed
            print(f"warden: {exc}", file=sys.stderr); return 2
    if cmd in ("routing", "engine"):
        try:
            return _run_routing(args, reg) if cmd == "routing" else _run_engine(args, reg)
        except ValueError as exc:  # a hand-edited routing block that does not validate
            print(f"warden: {exc}", file=sys.stderr); return 2
    if cmd == "auto-start":
        return _run_auto_start(args, reg)
    return 2

def _run_repo(cmd, args, reg, cenv, env, cwd, runner) -> int:
    """up, allow, lock and down: the repo's .warden/ against each agent's own files."""
    from . import repo_config, up as U
    root = repo_config.find(cwd, env)
    if root is None:
        print("warden: no .warden/warden.toml here or above", file=sys.stderr); return 2
    try:
        cfg = repo_config.load(root)
        ctx = U.Ctx(cfg=cfg, reg=R.effective(reg, cfg, cenv), base=reg, cenv=cenv, home=cenv.home,
                    config_dir=writable_config_path(env=env).parent, runner=runner or U.default_runner,
                    ledger=U.load_ledger(writable_config_path(env=env).parent, root))
        if cmd == "allow":
            U.allow(ctx.config_dir, cfg)
            if args.codex:
                from .adapters import codex as CX
                CX.trust_project(cenv.home, root)
                print(f"trusted {root} in Codex")
            print(f"allowed {root / repo_config.DIR} as it is now"); return 0
        if cmd == "lock":
            found = U.write_lock(ctx); print(f"locked {len(found)} plugin{'' if len(found) == 1 else 's'}"); return 0
        if cmd == "down":
            return U.down(ctx)
        return U.up(ctx, check=args.check)
    except ValueError as exc:
        print(f"warden: {exc}", file=sys.stderr); return 2


# The repo `run` found (its .warden/), for the readers deep in the command handlers.
_CTX = {"repo": None}


def _load_repo(env, cwd):
    """The repo's .warden/ around ``cwd`` (or WARDEN_REPO), or None. A file that does not parse is
    reported and ignored here; `warden up` refuses it."""
    from . import repo_config
    root = repo_config.find(cwd, env)
    if root is None:
        return None
    try:
        return repo_config.load(root)
    except ValueError as exc:
        print(f"warden: ignoring {root / repo_config.DIR}: {exc}", file=sys.stderr)
        return None


def _dedupe(seq):
    """Order-preserving de-duplication (for priority_order / exclude appends)."""
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x); out.append(x)
    return out

def _run_claude_side(cmd, args, reg, cenv, now) -> int:
    """The commands that change Claude Code's side: migrate, restore, cleanup, import."""
    if cmd == "import":
        from .importer import run_import
        return run_import(cenv, reg, now, _prompt)
    if cmd == "cleanup":
        return _run_cleanup(args, reg, cenv, now)
    if cmd == "restore":
        ok = M.restore(cenv, reg, args.id)
        print("restored" if ok else f"no migration with id {args.id}"); return 0
    targets = {"mcp": "all" if args.all else args.mcp,
               "plugins": "all" if args.all else args.plugins,
               "personal_skills": "all" if args.all else args.skills}
    if args.skills_only:
        if args.all or not args.plugins:
            print("warden: --skills-only applies to --plugins only", file=sys.stderr); return 2
        targets["plugins_skills_only"], targets["plugins"] = args.plugins, []
    plan = M.plan_migration(cenv, reg, targets)
    if not args.apply:
        print(M.render_plan(plan)); return 0
    for line in plan.refused:
        print(f"warden: not migrated: {line}", file=sys.stderr)
    if plan.refused and not (plan.register_mcp or plan.register_skill_dirs or plan.keep_plugins):
        return 1
    run_id, ts = now()
    man = M.apply_migration(cenv, reg, plan, run_id, ts)
    print(f"migrated (id={man['id']}). Restart Claude Code to apply. Restore with: warden restore --id {man['id']}")
    return 0


def _apply_menu(reg, cenv, quiet=True) -> int:
    """Writes or removes warden's `user-invocable: false` line in each skill's SKILL.md to match its menu state,
    and the on-demand marks and workflow notes of warden/steps.py."""
    from .menu import apply
    from .status import status
    from . import steps
    eff = R.effective(reg, _CTX["repo"], cenv)
    items = status(eff, cenv)["items"]
    changed = sorted(set(apply(items)) | set(steps.apply(items, eff, served=_serves(cenv, _CTX["repo"]))))
    if changed or not quiet:
        print(f"/ menu: updated {len(changed)} skill file{'' if len(changed) == 1 else 's'}; run /reload-plugins to apply")
    return 0


def _serves(cenv, cfg) -> bool:
    """Whether warden's MCP server is registered where a session in this repo runs (user scope, or the repo's)."""
    if cfg is None:
        return False
    d = cenv._read_json(cenv.claude_json)
    return "warden" in (d.get("mcpServers") or {}) or "warden" in (((d.get("projects") or {}).get(str(cfg.root)) or {}).get("mcpServers") or {})


def _run_hide(args, reg, hide: bool) -> int:
    from .catalog import load_skills
    from .visibility import resolve_names
    if hide:
        _found, missing, _amb = resolve_names(load_skills(reg.skill_dirs), args.names)
        if missing:
            print(f"warden: no skill named {', '.join(missing)}", file=sys.stderr); return 2
        reg.hidden = _dedupe(reg.hidden + args.names)
    else:
        reg.hidden = [n for n in reg.hidden if n not in args.names]
    R.save_registry(reg)
    print(f"hidden: {', '.join(reg.hidden) or '(none)'}"); return 0


def _listing(reg) -> dict:
    """`warden list`: the registry summary, the hidden-skill count and managed hooks per plugin."""
    from .catalog import load_skills
    from .visibility import hidden_paths, validate_workflows
    out = R.summary(reg)
    skills = load_skills(reg.skill_dirs)
    try:
        wf = validate_workflows(reg.workflows, skills)
    except ValueError as exc:
        wf = {}
        out["workflows_error"] = str(exc)
    out["hidden"] = len(hidden_paths(skills, wf, warn=False)) if wf else 0
    counts = {}
    for h in R.load_hooks(reg)["hooks"]:
        counts[h.get("plugin")] = counts.get(h.get("plugin"), 0) + 1
    out["managed_hooks"] = counts
    return out


def _run_cleanup(args, reg, cenv, now, ask=None) -> int:
    from . import cleanup as C
    from .catalog import load_skills
    ask = ask or _prompt
    issues = C.find_issues(reg, cenv, load_skills(reg.skill_dirs), R.load_hooks(reg), keep=args.keep)
    print(C.render(issues))
    if not (args.apply and issues):
        return 0
    C.apply_interactive(reg, cenv, issues, now()[0], ask, yes=args.yes)
    return 0


def _run_workflow(args, reg, cenv=None) -> int:
    from .catalog import load_skills
    from .visibility import validate_workflows
    sub = args.workflow_cmd
    if sub is None:
        print("usage: warden workflow {set,kind,suggest,remove}", file=sys.stderr); return 2
    current = reg.workflows if isinstance(reg.workflows, dict) else {}
    if sub == "kind":
        reg.routers = [r for r in reg.routers if r != args.name] + ([args.name] if args.kind == "router" else [])
        R.save_registry(reg)
        print(f"workflow {args.name}: {args.kind}"); return 0
    if sub == "suggest":
        from .status import suggest
        print(json.dumps({"suggestions": suggest(reg, cenv or ClaudeEnv(None))}, indent=2)); return 0
    if sub == "set":
        try:
            reg.workflows = validate_workflows({**current, args.name: args.children}, load_skills(reg.skill_dirs))
        except ValueError as exc:
            print(f"warden: {exc}", file=sys.stderr); return 2
        R.save_registry(reg)
        print(f"workflow {args.name}: {', '.join(reg.workflows[args.name])}")
        return _apply_menu(reg, cenv or ClaudeEnv(None))
    if sub == "remove":
        # Never validates the old block first, so it can fix a hand-edited bad one.
        if args.name not in current:
            print(f"warden: no workflow named {args.name}", file=sys.stderr); return 2
        reg.workflows = {k: v for k, v in current.items() if k != args.name}
        R.save_registry(reg)
        print(f"removed workflow {args.name}")
        _apply_menu(reg, cenv or ClaudeEnv(None))
        try:
            validate_workflows(reg.workflows, load_skills(reg.skill_dirs))
        except ValueError as exc:
            print(f"warning: the rest of the block still does not validate: {exc}", file=sys.stderr)
        return 0
    return 2


def _run_auto_start(args, reg) -> int:
    sub = args.auto_start_cmd
    if sub is None:
        print("usage: warden auto-start {list,add,remove}", file=sys.stderr)
        return 2
    if sub == "list":
        print(json.dumps(list(reg.auto_start), indent=2)); return 0
    if sub == "add":
        from .catalog import load_skills
        known = {s["name"] for s in load_skills(reg.skill_dirs)}
        for name in args.names:
            R.set_auto_start(reg, name, True)
            if name not in known:
                print(f"warning: '{name}' is not a registered skill; register its "
                      "directory first with `warden add-skill <path>`.", file=sys.stderr)
        R.save_registry(reg)
        print(f"auto_start: {reg.auto_start}")
        print("Restart the MCP client so it reloads warden's instructions.")
        return 0
    if sub == "remove":
        for name in args.names:
            R.set_auto_start(reg, name, False)
        R.save_registry(reg)
        print(f"auto_start: {reg.auto_start}")
        print("Restart the MCP client so it reloads warden's instructions.")
        return 0
    return 2


def _run_routing(args, reg) -> int:
    from .routing import load_routing, save_routing
    sub = args.routing_cmd
    if sub is None:
        print("usage: warden routing {show,set-mode,assist,prefer,exclude,describe,add-rule}", file=sys.stderr)
        return 2
    block = load_routing(reg)  # validated, defaults filled
    if sub == "show":
        print(json.dumps(block, indent=2)); return 0
    if sub == "set-mode":
        block["mode"] = args.mode
        save_routing(reg, block); print(f"routing mode: {args.mode}"); return 0
    if sub == "assist":
        block["assist"] = args.state == "on"
        save_routing(reg, block)
        print(f"routing assist: {args.state}" + (" (beta: route() picks through the engine; see warden engine list)"
                                                 if block["assist"] else " (route() uses the lexical scorer)"))
        return 0
    if sub == "prefer":
        block["priority_order"] = _dedupe(block["priority_order"] + args.names)
        save_routing(reg, block); print(f"priority_order: {block['priority_order']}"); return 0
    if sub == "exclude":
        block["exclude"] = _dedupe(block["exclude"] + args.names)
        save_routing(reg, block); print(f"exclude: {block['exclude']}"); return 0
    if sub == "describe":
        descs = dict(block.get("descriptions") or {})
        if args.clear:
            descs.pop(args.name, None)
        else:
            descs[args.name] = args.text
        block["descriptions"] = descs
        try:
            save_routing(reg, block)
        except ValueError as exc:
            print(f"routing describe: {exc}", file=sys.stderr); return 2
        print(f"descriptions: {json.dumps(descs)}"); return 0
    if sub == "add-rule":
        # `--ext` with no values (args.ext == []) means the flag was typed but
        # empty; treat it as an error rather than silently dropping the selector.
        if args.ext is not None and len(args.ext) == 0:
            print("routing add-rule: --ext requires at least one extension", file=sys.stderr)
            return 2
        if args.ext is None and args.glob is None:
            print("routing add-rule requires --ext <e...> or --glob <g>", file=sys.stderr)
            return 2
        when = {}
        if args.ext:
            when["extension"] = args.ext
        if args.glob is not None:
            when["path_glob"] = args.glob
        rule = {"when": when}
        if args.prefer:
            rule["prefer"] = args.prefer
        if args.exclude:
            rule["exclude"] = args.exclude
        block["rules"].append(rule)
        save_routing(reg, block); print("added routing rule"); return 0
    return 2


def _eval_fixture_path():
    import pathlib
    # tests/ is not packaged, so the eval set exists only in a source checkout.
    return pathlib.Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "route_eval.py"


def _engine_names(block):
    """The built-ins, plus the configured engine when it is a module:attr path."""
    from .engines import BUILTINS
    names = list(BUILTINS)
    if block and block["name"] not in names:
        names.append(block["name"])
    return names


def _block_for(configured, name):
    """The configured engine block when it is ``name``, else ``name`` on its defaults."""
    return configured if configured and configured["name"] == name else {"name": name}


def _probe(name, configured):
    """``(engine, ok, why)`` for ``name`` with its configured options, through engines.prepare,
    so bad options show the engine's own validate message. engine is None when it will not load."""
    from .engines import describe, prepare, safe
    engine, options, exc = prepare(_block_for(configured, name))
    if exc is None:
        res, exc = safe(engine.available, options)
    if exc is not None:
        return engine, False, describe(exc)
    if not (isinstance(res, tuple) and len(res) == 2):
        return engine, False, "available() did not return (ok, why)"
    return (engine, *res)


def _run_engine(args, reg) -> int:
    from .engines import describe, merge_engine, prepare, safe
    from .routing import load_routing, save_routing
    sub = args.engine_cmd
    if sub is None:
        print("usage: warden engine {list,use,download,eval}", file=sys.stderr)
        return 2
    stored = reg.routing.pop("engine", None) if sub == "use" else None  # replaced, never validated as stored
    block = load_routing(reg)
    configured = block.get("engine")
    if sub == "list":
        from .routing import DEFAULT_ENGINE
        rows = [(name, *_probe(name, configured)) for name in _engine_names(configured)]
        if not block.get("assist"):  # assisted picking off: route() never loads an engine
            active = "fuzzy"
        elif configured:
            active = configured["name"]
        else:  # no routing.engine: the default when it can run, else fuzzy
            active = DEFAULT_ENGINE if any(n == DEFAULT_ENGINE and ok for n, _, ok, _ in rows) else "fuzzy"
        for name, engine, ok, why in rows:
            tags = [t for t, on in (("default", name == DEFAULT_ENGINE), ("active", name == active)) if on]
            mark = f" ({', '.join(tags)})" if tags else ""
            print(f"{name}{mark}: {'available' if ok else 'unavailable: ' + why}")
            if engine is not None:
                print(f"    {getattr(engine, 'summary', '')}")
        return 0
    if sub == "use":
        new = {"name": args.name}
        for key, value in (("tie_window", args.tie_window), ("top_k", args.top_k)):
            if value is not None:
                new[key] = value
        for kv in args.option:
            if "=" not in kv:
                print(f"invalid --option '{kv}' (expected KEY=VALUE)", file=sys.stderr); return 2
            k, v = kv.split("=", 1); new[k] = v
        block["engine"], dropped = merge_engine(stored, new)
        try:
            save_routing(reg, block, check_engine=True)
        except ValueError as exc:
            print(f"engine use: {exc}", file=sys.stderr); return 2
        if dropped:
            print(f"note: dropped stored engine key(s): {', '.join(dropped)}", file=sys.stderr)
        print(f"engine: {json.dumps(reg.routing['engine'])}")
        engine, ok, why = _probe(args.name, reg.routing["engine"])
        if str(getattr(engine, "summary", "")).startswith("experimental:"):
            print(f"note: {args.name} is experimental and not recommended; see warden engine list", file=sys.stderr)
        if not ok:
            print(f"note: engine {args.name} unavailable: {why}; route() will fall back to fuzzy",
                  file=sys.stderr)
        if not reg.routing.get("assist"):
            print("note: assisted picking is off, so route() stays lexical; turn the beta on with "
                  "`warden routing assist on`", file=sys.stderr)
        return 0
    if sub == "download":
        engine, options, exc = prepare(_block_for(configured, args.name))
        if exc is not None:
            print(f"engine {args.name!r}: {describe(exc)}", file=sys.stderr); return 2
        if not hasattr(engine, "download"):
            print(f"engine {args.name!r} has nothing to download", file=sys.stderr); return 2
        path, exc = safe(engine.download, options)
        if exc is not None:
            print(f"download failed: {describe(exc)}", file=sys.stderr); return 1
        print(path, file=sys.stderr); return 0
    if sub == "eval":
        return _run_eval(args, configured)
    return 2


def _run_eval(args, configured) -> int:
    import importlib.util
    from .routing import plan_route
    path = _eval_fixture_path()
    if not path.is_file():
        print(f"eval set not found at {path}: eval runs from a source checkout", file=sys.stderr)
        return 2
    spec = importlib.util.spec_from_file_location("warden_route_eval", path)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)

    if args.engine == "fuzzy":
        print("fuzzy is always the baseline column", file=sys.stderr)
    names = []  # engines that can run here, beside fuzzy
    for name in [args.engine] if args.engine else _engine_names(configured):
        if name == "fuzzy":
            continue
        _, ok, why = _probe(name, configured)
        if ok:
            names.append(name)
        elif args.engine:
            print(f"engine {name!r} unavailable: {why}", file=sys.stderr); return 2
        else:
            print(f"skipping engine {name!r}: {why}", file=sys.stderr)

    results = {}
    for name in ["fuzzy"] + names:
        got = {}
        for cat_name, cat in fixture.CATALOGS.items():
            # assist on: eval measures the engines whatever the stored switch says
            routing = dict(cat["routing"], assist=True, engine=_block_for(configured, name))  # fuzzy: forced
            for i, case in enumerate(cat["cases"]):
                got[cat_name, i] = plan_route(cat["entries"], case["task"], None, routing, None)
        if any("delegate" in r for r in got.values()):  # an engine that hands the pick to the agent
            print(f"skipped {name}: its pick is made by your agent's subagent", file=sys.stderr)
            continue
        results[name] = got
    if len(results) == 1 and args.engine != "fuzzy":
        if not args.engine:  # an explicit engine was skipped above, with its note
            print("no engine to evaluate beside fuzzy (install warden[semantic], then run: "
                  "warden engine download model2vec)", file=sys.stderr)
        return 2

    scorers = list(results)
    gate_missed = False
    for cat_name, cat in fixture.CATALOGS.items():
        rows, passed = [], dict.fromkeys(scorers, 0)
        for i, case in enumerate(cat["cases"]):
            cells = []
            for scorer in scorers:
                result = results[scorer][cat_name, i]
                chosen = result["chosen"]
                fell_back = result.get("reason")
                pick = fixture.qualified(chosen) if chosen else "-"
                if fell_back:  # a fuzzy pick under another engine's column is never a pass
                    status = "fallback"
                elif chosen is None:  # no candidates is a miss; abstain keeps candidates
                    status = "abstain" if result["candidates"] else "FAIL"
                else:
                    status = "pass" if pick == case["expected"] else "FAIL"
                passed[scorer] += status == "pass"
                if status != "pass" and scorer == "model2vec" and cat_name == "shovels":  # the others are report-only
                    gate_missed = True
                cells.append((pick, status, fell_back))
            rows.append((case, cells))
        tw = max(len(c["task"]) for c in cat["cases"])
        ew = max(len(c["expected"]) for c in cat["cases"])
        print(f"== {cat_name} ==")
        print(f"{'task':<{tw}}  {'expected':<{ew}}  " + "  ".join(f"{s:<36}" for s in scorers).rstrip())
        for case, cells in rows:
            print(f"{case['task']:<{tw}}  {case['expected']:<{ew}}  "
                  + "  ".join(f"{status if why else status + ' ' + pick:<36}" for pick, status, why in cells).rstrip())
        total = len(cat["cases"])
        for scorer in scorers:
            print(f"accuracy {scorer}: {passed[scorer]}/{total}")
        for case, cells in rows:  # shovel misses fail the gate; fallbacks are listed everywhere
            for scorer, (pick, status, why) in zip(scorers, cells):
                if why:
                    print(f"miss [{scorer}] {case['task']!r}: {why}")
                elif status != "pass" and cat_name != "shovels":
                    print(f"miss [{scorer}] {case['task']!r}: got {pick}, expected {case['expected']}")
        print()
    if gate_missed:
        print("shovel gate FAILED: model2vec missed a shovel case", file=sys.stderr)
        return 1
    return 0

def _prompt(text, default=None):
    """Reads one line. Returns the default when the input is empty or absent."""
    try:
        got = input(text).strip()
    except EOFError:
        return default
    return got or default


def _run_init(args, home, cwd) -> int:
    """Writes (or removes) the warden capability block in an agent file.

    Interactive by default: it shows what it found and asks for the scope, the
    file, and one confirmation before it writes. `--yes` skips the prompts and
    uses `--scope`/`--file`, so scripts and tests stay non-interactive.
    """
    from . import agent_files as A
    if args.print_only:
        print(A.capability_block()); return 0

    interactive = not args.yes
    scope = args.scope
    name = args.agent_file

    if interactive:
        found = [d for d in A.discover(home, cwd) if d["exists"]]
        if found:
            print("Found agent files:")
            for d in found:
                mark = " (has warden block)" if d["has_block"] else ""
                print(f"  [{d['scope']}] {d['path']}{mark}")
        else:
            print("No agent files found yet. warden can create one.")
        if scope is None:
            scope = _prompt(f"Scope {A.SCOPES}? [user]: ", "user")
            if scope not in A.SCOPES:
                print(f"unknown scope '{scope}'", file=sys.stderr); return 2
        # Never assume the file. If several already exist in this scope, ask.
        present = [d["name"] for d in found if d["scope"] == scope]
        if name is None:
            choices = present or list(A.AGENT_FILES)
            default = choices[0]
            name = _prompt(f"File {choices}? [{default}]: ", default)
            if name not in A.AGENT_FILES:
                print(f"unknown file '{name}'", file=sys.stderr); return 2
    else:
        scope = scope or "user"
        name = name or "CLAUDE.md"

    path = A.candidate_path(name, scope, home, cwd)
    verb = "Remove the warden block from" if args.remove else "Write the warden block to"
    if interactive:
        ok = _prompt(f"{verb} {path}? [y/N]: ", "n")
        if ok.lower() not in ("y", "yes"):
            print("no change"); return 0

    changed = A.apply_to_file(path, remove=args.remove)
    if args.remove:
        print(f"removed the warden block from {path}" if changed else f"no warden block in {path}")
    else:
        print(f"wrote the warden block to {path}" if changed else f"{path} already has the warden block")
        if scope == "local":
            print(f"note: add {path.name} to .gitignore so it stays personal.")
    return 0


def main() -> None:
    sys.exit(run(sys.argv[1:]))
