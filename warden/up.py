"""`warden up`, `warden allow`, `warden lock`, `warden down`: make each agent match the repo's .warden/.

The core is agent-neutral. Each adapter (``warden/adapters``) looks at its agent's own files and returns
the actions that would bring them in line; `up` gathers them, gates the ones that install or run code
behind `warden allow` (direnv's model: the approval is keyed to the repo path and ``trust_hash``, so
changing what runs asks again), and applies them. Every write is recorded in a per-repo ledger in the
config home, so `warden down` takes exactly those back out. Running `up` twice changes nothing.
"""
import hashlib, json, pathlib, subprocess, sys
from dataclasses import dataclass, field
from typing import Any, Callable

from . import repo_config as RC

EXIT_PENDING = 1    # --check: something would change
EXIT_UNTRUSTED = 3  # gated actions and no `warden allow` for this content


def default_runner(argv, cwd=None) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return r.returncode, (r.stdout + r.stderr).strip()


@dataclass
class Action:
    agent: str
    what: str                       # one line for the person
    do: Callable[[], Any]
    gated: bool = False             # installs something or runs code: needs `warden allow`


@dataclass
class Ctx:
    cfg: Any                        # RepoConfig
    reg: Any                        # the effective registry
    base: Any                       # the personal registry alone (what `down` puts the / menu back to)
    cenv: Any                       # ClaudeEnv
    home: pathlib.Path
    config_dir: pathlib.Path
    runner: Callable = default_runner
    ledger: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)

    def section(self, agent) -> dict:
        return self.ledger.setdefault(agent, {})


def _key(root) -> str:
    return hashlib.sha1(str(pathlib.Path(root).resolve()).encode()).hexdigest()[:16]


def ledger_path(config_dir, root) -> pathlib.Path:
    return pathlib.Path(config_dir) / "repos" / f"{_key(root)}.json"


def load_ledger(config_dir, root) -> dict:
    p = ledger_path(config_dir, root)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_ledger(config_dir, root, ledger) -> None:
    p = ledger_path(config_dir, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({**ledger, "root": str(root)}, indent=2), encoding="utf-8")


def _trust_file(config_dir) -> pathlib.Path:
    return pathlib.Path(config_dir) / "trust.json"


def trusted(config_dir, cfg) -> bool:
    p = _trust_file(config_dir)
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return d.get(str(cfg.root)) == RC.trust_hash(cfg)


def allow(config_dir, cfg) -> None:
    p = _trust_file(config_dir)
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    d[str(cfg.root)] = RC.trust_hash(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=2), encoding="utf-8")


def targets(ctx) -> list:
    """The adapters to run: the repo's agents.targets, else every adapter whose agent is here."""
    from .adapters import ADAPTERS
    names = ctx.cfg.agents or [n for n, a in ADAPTERS.items() if a.detect(ctx)]
    return [(n, ADAPTERS[n]) for n in names]


def plan(ctx) -> list[Action]:
    actions = []
    for _name, adapter in targets(ctx):
        actions += adapter.plan(ctx)
    return actions


def render(actions, warnings) -> str:
    lines = [f"  {'!' if a.gated else '-'} [{a.agent}] {a.what}" for a in actions]
    lines += [f"  warning: {w}" for w in warnings]
    return "\n".join(lines) if lines else "  (nothing to change)"


def up(ctx, check=False, out=print) -> int:
    actions = plan(ctx)
    drift = lock_drift(ctx)
    ctx.warnings += drift
    if check:
        out(render(actions, ctx.warnings))
        return EXIT_PENDING if (actions or drift) else 0
    if any(a.gated for a in actions) and not trusted(ctx.config_dir, ctx.cfg):
        out(f"{ctx.cfg.root / RC.DIR} would install or run code (marked !):")
        out(render(actions, ctx.warnings))
        out("Read it, then run `warden allow` and `warden up` again.")
        return EXIT_UNTRUSTED
    failed = 0
    for a in actions:
        try:
            a.do()
            out(f"  done: [{a.agent}] {a.what}")
        except Exception as exc:  # one failing step must not leave the ledger unwritten
            failed += 1
            out(f"  failed: [{a.agent}] {a.what}: {exc}")
        save_ledger(ctx.config_dir, ctx.cfg.root, ctx.ledger)
    for w in ctx.warnings:
        out(f"  warning: {w}")
    if not actions:
        out("up to date")
    return 1 if failed else 0


def down(ctx, out=print) -> int:
    from .adapters import ADAPTERS
    for name, adapter in ADAPTERS.items():
        if ctx.ledger.get(name):
            adapter.down(ctx)
            out(f"  removed what warden wrote for {name}")
    save_ledger(ctx.config_dir, ctx.cfg.root, ctx.ledger)
    return 0


# --------------------------------------------------------------------------- #
# warden.lock: what each plugin resolved to. Claude Code installs whatever its marketplace serves, so the
# lock records and reports drift; it does not pin.
# --------------------------------------------------------------------------- #
def lock_path(cfg) -> pathlib.Path:
    return cfg.root / RC.DIR / "warden.lock"


def installed_entry(cenv, key, root):
    """The install of ``key`` that applies in ``root``: its local or project install there, else the user one."""
    entries = (cenv._read_json(cenv.installed_plugins).get("plugins") or {}).get(key) or []
    here = [e for e in entries if e.get("projectPath") and pathlib.Path(e["projectPath"]).resolve() == pathlib.Path(root).resolve()]
    rank = {"local": 0, "project": 1}
    here.sort(key=lambda e: rank.get(e.get("scope"), 2))
    return (here or [e for e in entries if e.get("scope") == "user"] or [None])[0]


def read_lock(cfg) -> dict:
    import tomllib
    p = lock_path(cfg)
    try:
        return tomllib.loads(p.read_text(encoding="utf-8")).get("plugins", {}) if p.exists() else {}
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{p}: {exc}") from exc


def write_lock(ctx) -> dict:
    found = {}
    for key in sorted(ctx.cfg.plugins):
        e = installed_entry(ctx.cenv, key, ctx.cfg.root)
        if e:
            found[key] = {k: e[k] for k in ("version", "gitCommitSha") if e.get(k)}
    lines = ["# Written by `warden lock`: what each plugin resolved to. `warden up` reports drift from it."]
    for key, v in found.items():
        lines += ["", f'[plugins."{key}"]'] + [f'{"commit" if k == "gitCommitSha" else k} = "{val}"' for k, val in v.items()]
    was_trusted = trusted(ctx.config_dir, ctx.cfg)
    lock_path(ctx.cfg).write_text("\n".join(lines) + "\n", encoding="utf-8")
    if was_trusted:  # the person wrote this lock themselves: keep the repo allowed
        allow(ctx.config_dir, ctx.cfg)
    return found


def lock_drift(ctx) -> list[str]:
    out = []
    for key, want in read_lock(ctx.cfg).items():
        e = installed_entry(ctx.cenv, key, ctx.cfg.root)
        have = (e or {}).get("gitCommitSha")
        if e and want.get("commit") and have and have != want["commit"]:
            out.append(f"{key}: installed {have[:12]}, warden.lock has {want['commit'][:12]} "
                       "(update the plugin, or run `warden lock` to record this one)")
    return out


def warden_command(*args) -> list[str]:
    """How this warden runs again from a hook or an MCP config: this interpreter, with this checkout on
    PYTHONPATH (warden may not be on PATH)."""
    return [sys.executable, "-m", "warden", *args]


def warden_pythonpath() -> str:
    return str(pathlib.Path(__file__).resolve().parent.parent)
