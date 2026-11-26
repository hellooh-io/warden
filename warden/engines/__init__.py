"""Decision engines: the swappable thing that ranks catalog entries for route().

An engine is any object with:

- ``name: str`` and ``summary: str`` (one line: why you would select it),
- ``validate(options) -> options`` for its own config keys (unknown keys raise ValueError),
- ``available(options) -> (ok, why)``, offline and never raising,
- ``rank(task, entries, options) -> Decision``,
- optionally ``download(options) -> path`` when it has weights to fetch,
- optionally ``installed(options) -> (ok, why)``: a cheap check (no model load) that
  ``warden engine list`` uses in place of ``available``.

``options`` is the ``routing.engine`` block without ``name``, ``tie_window`` and
``top_k``, which routing owns. Engines only rank: exclude, descriptions,
priority_order, rule prefer, the tie window, top_k and fallback stay in routing.

``get_engine(name)`` takes a built-in name or a ``module:attr`` import path whose
attr is called with no arguments to make the engine. Imports are lazy, and
engine modules import their optional dependencies only inside functions.
"""
import importlib
from typing import Any, Optional, Protocol

BUILTINS = {
    "fuzzy": "warden.engines.fuzzy:Fuzzy",
    "model2vec": "warden.engines.model2vec:Model2Vec",
    "laya": "warden.engines.laya:Laya",
    "delegate": "warden.engines.delegate:Delegate",
}

_loaded: dict[str, Any] = {}  # name -> engine instance, made once per process


class Decision(list):
    """An engine's ranking: ``[(score, entry)]``, best first.

    ``abstain``: a reason to return ``chosen: None`` (laya's review).
    ``decided``: the engine's order is final, so routing skips its tie window.
    ``delegate``: an instruction for the calling agent (the delegate engine). Routing then
    keeps every pair (no top_k cut) and adds each entry's routing description.
    ``reasons``: one reason per pair, in place of the default ``"<engine> <score>"``.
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


def label(entry: dict[str, Any]) -> str:
    """``server/name`` for a tool, the bare name for a Skill: one key per catalog entry."""
    server = entry.get("server")
    return f"{server}/{entry['name']}" if server is not None else entry["name"]


def union(task: str, entries: list[dict[str, Any]], pool: int, cap: int) -> list[dict[str, Any]]:
    """Fuzzy top `pool` interleaved with model2vec top `pool` (when available), deduped, capped at `cap`."""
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
    return list(out.values())[:cap]


def check_no_options(options: dict[str, Any]) -> dict[str, Any]:
    if options:
        raise ValueError(f"unknown key(s): {', '.join(sorted(options))}")
    return {}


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
