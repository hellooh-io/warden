"""Decision engines: the swappable thing that ranks catalog entries for route().

An engine is any object with:

- ``summary: str``: one line, why you would select it,
- ``validate(options) -> options`` for its own config keys (unknown keys raise ValueError),
- ``available(options) -> (ok, why)``: offline, cheap (no model load), never raising,
- ``rank(task, entries, options) -> Decision``,
- optionally ``download(options) -> path`` when it has weights to fetch.

``options`` is the ``routing.engine`` block without ``name``, ``tie_window`` and ``top_k``,
which routing reads itself. Engines only rank: exclude, descriptions, priority_order,
rule prefer, the tie window, top_k and fallback stay in routing. ``fuzzy`` is the built-in
lexical path in routing, so it has no ``rank``.

``get_engine(name)`` takes a built-in name or a ``module:attr`` import path whose
attr is called with no arguments to make the engine. Imports are lazy, and
engine modules import their optional dependencies only inside functions. Run any
engine code through ``safe``: it is code from config, and stdout is the MCP transport.
"""
import contextlib
import importlib
import sys
from typing import Any, Callable, Optional

BUILTINS = {
    "fuzzy": "warden.engines.fuzzy:Fuzzy",
    "model2vec": "warden.engines.model2vec:Model2Vec",
    "laya": "warden.engines.laya:Laya",
    "delegate": "warden.engines.delegate:Delegate",
}
ROUTING_KEYS = ("name", "tie_window", "top_k")  # read by routing, never passed to an engine

_loaded: dict[str, Any] = {}  # name -> engine instance, made once per process


class Decision(list):
    """An engine's ranking: ``[(score, entry)]``, best first.

    ``abstain``: a reason to return ``chosen: None`` (laya's review).
    ``decided``: the engine's order is final, so routing skips its tie window.
    ``delegate``: an instruction for the calling agent (the delegate engine). Routing then
    adds each entry's routing description to its candidate.
    ``reasons``: one human-readable reason per pair, in the same order; routing shows it as
    that candidate's first reason in place of ``"<engine> <score>"``.
    """

    def __init__(self, ranked=(), abstain: Optional[str] = None, decided: bool = False,
                 delegate: Optional[str] = None, reasons: Optional[list[str]] = None) -> None:
        super().__init__(ranked)
        self.abstain = abstain
        self.decided = decided
        self.delegate = delegate
        self.reasons = reasons


def is_known(name: str) -> bool:
    """A built-in name or an import path: anything else is a config error."""
    return name in BUILTINS or ":" in name


def get_engine(name: str) -> Any:
    """The engine for a built-in name or a ``module:attr`` path. Raises on an unknown name or a failed import."""
    if name not in _loaded:
        if not is_known(name):
            raise ValueError(f"unknown engine {name!r}: use {', '.join(BUILTINS)} or module:attr")
        module, _, attr = BUILTINS.get(name, name).partition(":")
        _loaded[name] = getattr(importlib.import_module(module), attr)()
    return _loaded[name]


def safe(fn: Callable[..., Any], *args: Any) -> tuple[Any, Optional[BaseException]]:
    """``(fn(*args), None)``, or ``(None, exc)`` when engine code fails (SystemExit included).

    Its stdout goes to stderr. KeyboardInterrupt still stops the process.
    redirect_stdout swaps the process-wide sys.stdout, so it is not thread-safe: two
    threads can restore each other's stream. The stdio MCP server does not depend on it:
    mcp>=2 moves its wire off fd 1 while it serves, so a stray print cannot corrupt the
    transport. This redirect only keeps such output readable on stderr; no lock is taken.
    """
    try:
        with contextlib.redirect_stdout(sys.stderr):
            return fn(*args), None
    except (Exception, SystemExit) as exc:
        return None, exc


def describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def importable(module: str) -> bool:
    """Whether `module` can be imported, without importing it (an optional extra's check)."""
    if module in sys.modules:
        return sys.modules[module] is not None
    import importlib.util
    return importlib.util.find_spec(module) is not None


def engine_options(block: dict[str, Any]) -> dict[str, Any]:
    """The engine's own options: the block without the keys routing reads."""
    return {k: v for k, v in block.items() if k not in ROUTING_KEYS}


def prepare(block: dict[str, Any]) -> tuple[Any, Optional[dict[str, Any]], Optional[BaseException]]:
    """Load the block's engine and validate its options, safely: ``(engine, options, error)``.

    ``engine`` is None when it will not load; ``options`` is None when validate() fails
    or returns a non-dict.
    """
    engine, exc = safe(get_engine, block.get("name"))
    if exc is not None:
        return None, None, exc
    options, exc = safe(lambda: engine.validate(engine_options(block)))
    if exc is None and not isinstance(options, dict):
        exc = TypeError("validate() did not return a dict")
    return engine, (None if exc else options), exc


def merge_engine(stored: Any, new: Optional[dict[str, Any]]) -> tuple[Optional[dict[str, Any]], list[str]]:
    """The engine block to write, and the stored keys it dropped.

    It merges onto `stored` only when `new` names the same engine (or none) and `stored`
    still validates; otherwise it starts fresh. A None value deletes a key; `new` None
    deletes the block.
    """
    if new is None:
        return None, []
    stored = stored if isinstance(stored, dict) else {}
    name = new.get("name", stored.get("name"))
    keep = name == stored.get("name") and prepare(stored)[2] is None
    merged = {**(stored if keep else {}), **new, "name": name}
    dropped = [] if keep else sorted(k for k in stored if k != "name" and k not in new)
    return {k: v for k, v in merged.items() if v is not None}, dropped


def label(entry: dict[str, Any]) -> str:
    """``server/name`` for a tool, the bare name for a Skill: one key per catalog entry."""
    server = entry.get("server")
    return f"{server}/{entry['name']}" if server is not None else entry["name"]


def union(task: str, entries: list[dict[str, Any]], pool: int, cap: int) -> tuple[list[dict[str, Any]], str]:
    """Fuzzy top `pool` interleaved with model2vec top `pool` (when available), deduped, capped
    at `cap`, and what ranked them: ``"fuzzy+model2vec"`` or ``"fuzzy"``."""
    from ..search import search_catalog
    from . import model2vec

    lexical = search_catalog(entries, task, limit=pool)
    dense: list[dict[str, Any]] = []
    try:
        if model2vec.available()[0]:  # model2vec's own pinned defaults, never the caller's model/revision
            dense = [e for _, e in model2vec.rank(task, entries)[:pool]]
    except Exception:
        dense = []  # fuzzy alone still gives a list
    out: dict[str, dict[str, Any]] = {}
    for pair in zip(lexical + [None] * pool, dense + [None] * pool):
        for e in pair:
            if e is not None:
                out.setdefault(label(e), e)
    return list(out.values())[:cap], ("fuzzy+model2vec" if dense else "fuzzy")


def check_pin(options: dict[str, Any]) -> dict[str, Any]:
    """``model`` and ``revision``: optional, strings, set together (model2vec and laya)."""
    unknown = sorted(set(options) - {"model", "revision"})
    if unknown:
        raise ValueError(f"unknown key(s): {', '.join(unknown)}")
    if ("model" in options) != ("revision" in options):
        raise ValueError("model and revision must be set together")
    for key in ("model", "revision"):
        if key in options and not isinstance(options[key], str):
            raise ValueError(f"{key} must be a string")
    return dict(options)
