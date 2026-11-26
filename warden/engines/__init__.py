"""Decision engines: the swappable thing that ranks catalog entries for route().

An engine is any object with:

- ``name: str`` and ``summary: str`` (one line: why you would select it),
- ``validate(options) -> options`` for its own config keys (unknown keys raise ValueError),
- ``available(options) -> (ok, why)``, offline and never raising,
- ``rank(task, entries, options) -> Decision``,
- optionally ``download(options) -> path`` when it has weights to fetch,
- optionally ``installed(options) -> (ok, why)``: a cheap check (no model load) that
  ``warden engine list`` and ``warden engine use`` call in place of ``available``,
- optionally ``shared_keys``: the routing keys it uses, default ``("tie_window", "top_k")``.
  Routing fills their defaults; any shared key the engine does not list reaches its
  ``validate`` like any other option (so it can reject it).

``options`` is the ``routing.engine`` block without ``name`` and the engine's shared keys
(``engine_options``). Engines only rank: exclude, descriptions, priority_order, rule
prefer, the tie window, top_k and fallback stay in routing. ``fuzzy`` is the built-in
lexical path in routing, so ``rank`` is only ever called on the other engines.

``get_engine(name)`` takes a built-in name or a ``module:attr`` import path whose
attr is called with no arguments to make the engine. Imports are lazy, and
engine modules import their optional dependencies only inside functions. Run any
engine code through ``safe``: it is code from config, and stdout is the MCP transport.
"""
import contextlib
import importlib
import sys
from typing import Any, Callable, Optional, Protocol

BUILTINS = {
    "fuzzy": "warden.engines.fuzzy:Fuzzy",
    "model2vec": "warden.engines.model2vec:Model2Vec",
    "laya": "warden.engines.laya:Laya",
    "delegate": "warden.engines.delegate:Delegate",
}
SHARED_KEYS = ("tie_window", "top_k")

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


class Engine(Protocol):
    name: str
    summary: str

    def validate(self, options: dict[str, Any]) -> dict[str, Any]: ...

    def available(self, options: dict[str, Any]) -> tuple[bool, str]: ...

    def rank(self, task: str, entries: list[dict[str, Any]], options: dict[str, Any]) -> Decision: ...


def is_known(name: str) -> bool:
    """A built-in name or an import path: anything else is a config error."""
    return name in BUILTINS or ":" in name


def get_engine(name: str) -> Engine:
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
    """
    try:
        with contextlib.redirect_stdout(sys.stderr):
            return fn(*args), None
    except (Exception, SystemExit) as exc:
        return None, exc


def importable(module: str) -> bool:
    """Whether `module` can be imported, without importing it (an optional extra's check)."""
    if module in sys.modules:
        return sys.modules[module] is not None
    import importlib.util
    return importlib.util.find_spec(module) is not None


def describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def shared_keys(engine: Any) -> tuple[str, ...]:
    return tuple(getattr(engine, "shared_keys", SHARED_KEYS))


def engine_options(block: dict[str, Any], engine: Any = None) -> dict[str, Any]:
    """The engine's own options: the block without ``name`` and the shared keys it uses."""
    shared = shared_keys(engine)
    return {k: v for k, v in block.items() if k != "name" and k not in shared}


def prepare(block: dict[str, Any]) -> tuple[Any, Optional[dict[str, Any]], Optional[BaseException]]:
    """Load the block's engine and validate its options, safely: ``(engine, options, error)``.

    ``engine`` is None when it will not load; ``options`` is None when validate() fails
    (a ValueError is a config error, anything else a broken engine) or returns a non-dict.
    """
    engine, exc = safe(get_engine, block.get("name"))
    if exc is not None:
        return None, None, exc
    options, exc = safe(lambda: engine.validate(engine_options(block, engine)))
    if exc is None and not isinstance(options, dict):
        exc = TypeError("validate() did not return a dict")
    return engine, (None if exc else options), exc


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
