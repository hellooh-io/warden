"""Routing layer: config schema (load/save) + deterministic route ranking.

Pure stdlib module (no ``mcp`` import) mirroring ``registry``/``migrate``: the
server and CLI are thin wrappers over this. The ``routing`` block lives in the
JSON registry next to ``mcp_servers`` / ``skill_dirs`` / ``migrations``.
"""
import math
import pathlib
import sys
from fnmatch import fnmatch

from . import engines
from .registry import save_registry
from .search import score

# Fixed, bounded boosts so a strong ``text_score`` still dominates; ties and
# near-ties are where the config decides (see plan "Decisions").
PRIORITY_BOOST_BASE = 3
CONTEXT_BOOST = 2

DEFAULT_ROUTING = {"mode": "auto", "priority_order": [], "exclude": [], "rules": []}

# routing.engine keys routing reads, with their defaults applied at use time (never stored);
# every other key (beside name) is the engine's own option.
ENGINE_DEFAULTS = {"tie_window": 0.05, "top_k": 5}
DEFAULT_ENGINE = "model2vec"  # what route() uses with no routing.engine, when it can run
DELEGATE_TOP_K = 20  # top_k's default for any engine that returns a delegate instruction: a subagent reads more
RECOVER = "to go back to the default, run `warden engine use fuzzy`"

_warned = set()  # fallback reasons already reported on stderr this process


# --------------------------------------------------------------------------- #
# Config schema: load / save
# --------------------------------------------------------------------------- #
def load_routing(reg) -> dict:
    """Return the registry's routing block, validated and with defaults filled.

    A stored block is validated the same way ``save_routing`` validates on the
    write path: a corrupt hand-edited ``routing`` fails loudly with ``ValueError``
    (consistent with ``config.load_config`` rejecting a non-object config). The
    engine itself is never imported here: an engine that will not import or build,
    or rejects its options, is found by ``route()``, which falls back to fuzzy and says why.
    """
    raw = getattr(reg, "routing", None) or {}
    return _validate_routing(raw)


def save_routing(reg, routing, check_engine=False) -> None:
    """Validate ``routing``, store the normalized block on ``reg``, persist it.

    ``check_engine``: the engine block changed (``warden engine use``, admin ``set_routing``
    with ``engine``), so also load the engine and run its ``validate`` before writing.
    """
    block = _validate_routing(routing)
    if check_engine and "engine" in block:
        _, _, exc = engines.prepare(block["engine"])
        if exc is not None:
            raise ValueError(f"routing.engine ({block['engine']['name']}): {engines.describe(exc)}; {RECOVER}")
    reg.routing = block
    save_registry(reg)


def _copy_rule(rule) -> dict:
    out = {}
    if isinstance(rule, dict):
        for key in ("when", "prefer", "exclude"):
            if key in rule:
                out[key] = _deepish(rule[key])
    return out


def _deepish(value):
    if isinstance(value, dict):
        return {k: _deepish(v) for k, v in value.items()}
    if isinstance(value, list):
        return list(value)
    return value


def _is_str_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(x, str) for x in value)


def _normalize_ext(value):
    """Normalize an extension to 'lowercase, no leading dot' (e.g. '.TSX' -> 'tsx').

    Non-string input is returned unchanged so callers can degrade gracefully.
    """
    if not isinstance(value, str):
        return value
    return value.lstrip(".").lower()


def _validate_routing(routing) -> dict:
    if not isinstance(routing, dict):
        raise ValueError("routing block must be a JSON object")

    mode = routing.get("mode", "auto")
    if mode not in ("auto", "ask"):
        raise ValueError(f"routing.mode must be 'auto' or 'ask', got {mode!r}")

    for key in ("priority_order", "exclude"):
        val = routing.get(key, [])
        if not _is_str_list(val):
            raise ValueError(f"routing.{key} must be a list of strings")

    rules = routing.get("rules", [])
    if not isinstance(rules, list):
        raise ValueError("routing.rules must be a list")
    norm_rules = [_validate_rule(r, i) for i, r in enumerate(rules)]

    out = {
        "mode": mode,
        "priority_order": list(routing.get("priority_order", [])),
        "exclude": list(routing.get("exclude", [])),
        "rules": norm_rules,
    }
    if "assist" in routing:  # absent stays absent: assisted picking is off by default
        if not isinstance(routing["assist"], bool):
            raise ValueError("routing.assist must be true or false")
        out["assist"] = routing["assist"]
    if "engine" in routing:  # absent stays absent (fuzzy), so the block is unchanged from before
        out["engine"] = _validate_engine(routing["engine"])
    if "descriptions" in routing:  # absent stays absent, like engine
        descs = routing["descriptions"]
        if not isinstance(descs, dict) or not all(isinstance(v, str) and v.strip() for v in descs.values()):
            raise ValueError("routing.descriptions must be an object of non-empty strings")
        if descs:  # an empty object is dropped, so clearing every override leaves no block
            out["descriptions"] = dict(descs)
    return out


def _validate_engine(block) -> dict:
    """The block's shape only: the engine is never imported here (see load_routing)."""
    if not isinstance(block, dict):
        raise ValueError(f"routing.engine must be an object; {RECOVER}")
    name = block.get("name")
    if not isinstance(name, str) or not engines.is_known(name):
        raise ValueError(f"routing.engine.name must be {', '.join(engines.BUILTINS)} or module:attr, "
                         f"got {name!r}; {RECOVER}")
    for problem in engines.bad_routing_keys(block).values():
        raise ValueError(f"routing.engine.{problem}; {RECOVER}")
    return dict(block)


def _validate_rule(rule, idx) -> dict:
    if not isinstance(rule, dict):
        raise ValueError(f"routing.rules[{idx}] must be an object")

    when = rule.get("when", {})
    if not isinstance(when, dict):
        raise ValueError(f"routing.rules[{idx}].when must be an object")
    if "extension" in when and not _is_str_list(when["extension"]):
        raise ValueError(f"routing.rules[{idx}].when.extension must be a list of strings")
    if "path_glob" in when and not isinstance(when["path_glob"], str):
        raise ValueError(f"routing.rules[{idx}].when.path_glob must be a string")

    for key in ("prefer", "exclude"):
        if key in rule and not _is_str_list(rule[key]):
            raise ValueError(f"routing.rules[{idx}].{key} must be a list of strings")

    out = _copy_rule(rule)
    if "extension" in out.get("when", {}):
        out["when"]["extension"] = [_normalize_ext(e) for e in out["when"]["extension"]]
    return out


# --------------------------------------------------------------------------- #
# Deterministic ranking
# --------------------------------------------------------------------------- #
def _context_extension(context):
    """Derive a normalized extension from ``context``.

    Prefers an explicit ``extension`` (any case, with or without a leading dot);
    falls back to the suffix of ``file_path``. Returns ``None`` when neither is
    present so extension rules simply do not match (graceful degrade).
    """
    ext = context.get("extension")
    if ext is None:
        file_path = context.get("file_path")
        if isinstance(file_path, str) and file_path:
            ext = pathlib.Path(file_path).suffix
    if ext is None:
        return None
    return _normalize_ext(ext)


def _rule_matches(rule, context) -> bool:
    """A rule matches when context has a listed extension or a glob-matching path."""
    if context is None:
        return False
    when = rule.get("when", {})
    exts = when.get("extension")
    if exts and _context_extension(context) in exts:
        return True
    glob = when.get("path_glob")
    file_path = context.get("file_path")
    if glob and file_path and fnmatch(file_path, glob):
        return True
    return False


def _routing_names(entry):
    """Names a routing list may use for ``entry``: ``server/name`` when the entry has a
    server, plus the bare name unless it holds a ``/`` (so ``a/b`` never means tool
    ``a/b`` on another server; that one is ``x/a/b``). A skill has its bare name only."""
    name = entry.get("name", "")
    server = entry.get("server")
    if server is None:
        return (name,)
    qualified = f"{server}/{name}"
    return (qualified,) if "/" in name else (name, qualified)


def _matches(names, entry) -> bool:
    return any(n in names for n in _routing_names(entry))


def _with_description(entry, descriptions):
    """A copy of ``entry`` with its routing description override, if any (the catalog is never mutated)."""
    for n in reversed(_routing_names(entry)):  # qualified wins over bare
        if n in descriptions:
            return {**entry, "description": descriptions[n]}
    return entry


def _priority_index(entry, priority_order):
    """Earliest ``priority_order`` index under either name form, else ``None``."""
    found = [priority_order.index(n) for n in _routing_names(entry) if n in priority_order]
    return min(found) if found else None


def _priority_boost(index) -> int:
    return 0 if index is None else max(1, PRIORITY_BOOST_BASE - index)


def plan_route(catalog, task, context, routing, mode) -> dict:
    """Rank ``catalog`` entries for ``task`` under ``routing`` config.

    Pure. Returns the result shape documented in the plan (unit 2). Never
    executes anything.
    """
    descriptions = routing.get("descriptions")
    if descriptions:  # applies to every engine
        catalog = [_with_description(e, descriptions) for e in catalog]
    priority_order = list(routing.get("priority_order", []))
    global_exclude = set(routing.get("exclude", []))
    rules = routing.get("rules", [])

    # Rules that apply for this context (skipped entirely when context is None).
    active_rules = [r for r in rules if _rule_matches(r, context)]
    rule_excluded = set()
    prefer_names = set()
    for r in active_rules:
        rule_excluded.update(r.get("exclude", []))
        prefer_names.update(r.get("prefer", []))

    excluded = global_exclude | rule_excluded
    resolved_mode = mode if mode is not None else routing.get("mode", "auto")

    fallback = msg = None
    block = routing.get("engine")
    implicit = block is None  # no routing.engine: the default engine, else fuzzy without a word
    block = {"name": DEFAULT_ENGINE} if implicit else block
    if not routing.get("assist"):  # beta assisted picking is off: lexical only, no engine is loaded
        block = {"name": "fuzzy"}
    engines.activate(block.get("name"))  # a switch frees the previous engine
    if block.get("name") != "fuzzy":  # fuzzy is the lexical path below
        result, fallback, warn_key = _engine_route(
            catalog, task, block, excluded, prefer_names, priority_order, resolved_mode)
        if result is not None:
            return result
        if fallback and not implicit:  # a default that cannot run is silent: a bare install stays fuzzy
            msg = f"engine {block.get('name')} unavailable: {fallback}; fuzzy fallback"
            if warn_key not in _warned:
                _warned.add(warn_key)
                try:
                    print(f"warden: {msg}", file=sys.stderr)
                except OSError:
                    pass

    candidates = []
    for entry in catalog:
        name = entry.get("name", "")
        if _matches(excluded, entry):
            continue

        text = score(entry, task)
        pindex = _priority_index(entry, priority_order)
        pboost = _priority_boost(pindex)
        cboost = CONTEXT_BOOST if _matches(prefer_names, entry) else 0
        total = text + pboost + cboost

        reasons = []
        if text:
            reasons.append(f"text score {text}")
        if pboost:
            reasons.append(f"priority_order #{pindex + 1} (+{pboost})")
        if cboost:
            reasons.append(f"rule prefer (+{cboost})")

        if msg:
            reasons.append(msg)

        cand = {"type": entry.get("type"), "name": name, "score": total, "reasons": reasons}
        if entry.get("server") is not None:
            cand["server"] = entry.get("server")
        candidates.append(cand)

    # Keep only viable candidates (score > 0), like search_catalog.
    candidates = [c for c in candidates if c["score"] > 0]

    def _pindex(cand):
        index = _priority_index(cand, priority_order)
        return len(priority_order) if index is None else index

    candidates.sort(key=lambda c: (-c["score"], _pindex(c), c["name"]))

    single_option = len(candidates) == 1

    if single_option:
        chosen = candidates[0]
        result_candidates = candidates
    elif resolved_mode == "ask":
        chosen = None
        result_candidates = candidates[:5]
    else:  # auto (default for any non-"ask" resolved mode)
        chosen = candidates[0] if candidates else None
        result_candidates = candidates

    out = {
        "mode": resolved_mode,
        "single_option": single_option,
        "chosen": chosen,
        "candidates": result_candidates,
    }
    if msg:  # only when an engine was configured and fell back; also covers zero candidates
        out["reason"] = msg
    return out


def _engine_route(catalog, task, block, excluded, prefer_names, priority_order, mode):
    """``(result, None, None)`` from the configured engine, or ``(None, why, warn_key)``
    to fall back to fuzzy. Never raises: any failure in the engine is a ``why``.
    ``warn_key`` is ``(engine, "unavailable")`` or ``(engine, exception type)``, never
    free text, so the warn-once set stays bounded."""
    name = block.get("name")
    try:
        engine, options, exc = engines.prepare(block)  # the one validate() per route
        if exc is None:
            res, exc = engines.safe(engine.available, options)
        if exc is None:
            ok, why = res
            if not ok:
                return None, why, (name, "unavailable")
            ranked, exc = engines.safe(engine.rank, task, [e for e in catalog if not _matches(excluded, e)], options)
        if exc is not None:
            return None, engines.describe(exc), (name, type(exc).__name__)
        abstain = getattr(ranked, "abstain", None)
        decided = getattr(ranked, "decided", False)  # the engine's order is its decision (laya)
        delegate = getattr(ranked, "delegate", None)  # the calling agent picks (delegate)
        if not all(math.isfinite(raw) for raw, _ in ranked):
            raise ValueError("engine returned a non-finite score")
        # A delegated list is read by a subagent, so its default cut is longer (decided: no tie window).
        top_k = block.get("top_k", DELEGATE_TOP_K if delegate else ENGINE_DEFAULTS["top_k"])
        tw = block.get("tie_window", ENGINE_DEFAULTS["tie_window"])
        notes = list(getattr(ranked, "reasons", None) or [])
        rows, seen = [], set()
        for (raw, entry), note in zip(ranked, notes + [None] * (len(ranked) - len(notes))):
            if engines.label(entry) not in seen:  # an engine may list an entry twice; keep its first
                seen.add(engines.label(entry))
                rows.append((raw, entry, note))
        top = (rows if decided else sorted(rows, key=lambda r: r[0], reverse=True))[:top_k]

        candidates = []
        for raw, entry, note in top:
            cand = {"type": entry.get("type"), "name": entry.get("name", ""), "score": round(raw, 4),
                    "reasons": [note or f"{name} {raw:.2f}"]}
            if entry.get("server") is not None:
                cand["server"] = entry.get("server")
            if delegate:  # the subagent picks from these, so it needs what each one does
                cand["description"] = entry.get("description", "")
            if abstain:
                cand["reasons"].append(abstain)
            candidates.append(cand)

        # Tie-break on raw scores: config preference decides only near-ties and never
        # adds to a score, so a clear engine winner always stands. A context-matched
        # rule prefer wins anywhere in the window; priority_order applies only when the
        # raw top is itself listed, and then the earliest listed entry in the window wins.
        winner = 0
        window = [i for i, (raw, *_) in enumerate(top) if round(top[0][0] - raw, 9) <= tw]

        def _pindex(i):
            index = _priority_index(top[i][1], priority_order)
            return len(priority_order) if index is None else index

        preferred = [i for i in window if _matches(prefer_names, top[i][1])]
        listed = [i for i in window if _priority_index(top[i][1], priority_order) is not None]
        why = None
        if decided:
            pass  # the engine's own decision (laya route/choice) stands: no window
        elif preferred:
            winner, why = min(preferred, key=lambda i: (_pindex(i), i)), "rule prefer"
        elif listed and listed[0] == 0:
            winner = min(listed, key=lambda i: (_pindex(i), i))
            why = f"priority_order #{_pindex(winner) + 1}"
        if why and len(window) > 1:
            candidates[winner]["reasons"].append(f"preferred within tie window {tw:g} ({why})")

        single_option = len(candidates) == 1
        # Abstain with one candidate gives single_option true and chosen None.
        if delegate or abstain:  # an engine's own flag (delegate, laya); model2vec never abstains
            chosen = None
        elif single_option:
            chosen = candidates[0]
        elif mode == "ask":
            chosen = None
        else:
            chosen = candidates[winner] if candidates else None
        out = {"mode": mode, "single_option": single_option, "chosen": chosen, "candidates": candidates}
        if delegate and candidates:  # nothing to hand over otherwise
            out["delegate"] = delegate
        return out, None, None
    except Exception as exc:  # a malformed Decision must never break route()
        return None, engines.describe(exc), (name, type(exc).__name__)


# --------------------------------------------------------------------------- #
# Human-readable rendering (dry inspection / CLI)
# --------------------------------------------------------------------------- #
def _render_candidate(cand) -> str:
    name = cand.get("name", "")
    server = cand.get("server")
    label = f"{server}/{name}" if server else name
    reasons = cand.get("reasons") or []
    tail = f" — {'; '.join(reasons)}" if reasons else ""
    return f"{label} (score {cand.get('score')}){tail}"


def render_route(result) -> str:
    """Render a ``plan_route`` result as a short human-readable summary.

    Pure and side-effect free; mirrors ``migrate.render_plan`` for dry inspection.
    """
    header = f"mode: {result.get('mode', 'auto')}"
    if result.get("single_option"):
        header += " (single option)"
    lines = [header]
    if result.get("reason"):
        lines.append(f"reason: {result['reason']}")

    chosen = result.get("chosen")
    lines.append(f"chosen: {_render_candidate(chosen)}" if chosen else "chosen: none")

    candidates = result.get("candidates") or []
    if candidates:
        lines.append("candidates:")
        lines.extend(f"  {i}. {_render_candidate(c)}" for i, c in enumerate(candidates, 1))
    else:
        lines.append("candidates: none")

    return "\n".join(lines)
