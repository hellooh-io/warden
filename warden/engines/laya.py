"""The laya engine: laya's vega engine asks one choice question over a short candidate list.

It abstains (laya's calibrated `route` is `review`), so routing returns `chosen: None`,
and its order is final (`decided`). laya/torch are imported only inside functions, and
nothing is written to stdout: it is the stdio MCP transport.
"""
import contextlib
import os
import re
import sys
import threading
from typing import Any

from . import Decision, check_pin, importable, union
from . import label as _label
from . import _hub

# laya's vega engine (laya.Agent() since 0.5.0): the vega-U engine files vegaml.hub fetches,
# read through the frozen Qwen3.5-0.8B reader. Both pinned; laya ships no pin for either.
LAYA_MODEL = "nandakishorm/vega-U"
LAYA_REVISION = "22303fad539fbaea5584e70619ab1680c1ae61b6"
_LAYA_FILES = ["config.json", "vega_config.json", "engine.safetensors", "port.safetensors", "stats.npz"]
READER_MODEL = "Qwen/Qwen3.5-0.8B"
READER_REVISION = "2fc06364715b967f1860aea9cf38778875588b17"
READER_NAME = "Qwen3.5-0.8B"  # vegaml requires the reader dir to carry the engine's backbone_name
_READER_FILES = ["config.json", "model.safetensors.index.json", "model.safetensors-00001-of-00001.safetensors",
                 "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "chat_template.jinja"]
LAYA_POOL = 5  # candidates taken from each of lexical and model2vec
LAYA_CAP = 8

_laya_slot: dict[str, Any] = {"key": None, "agent": None}
_load_lock = threading.Lock()  # MCP runs sync tools in a thread pool: load vega (~1.84 GB) once


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", (text or "").strip(), maxsplit=1)[0]


def laya_prompt(task: str, candidates: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """The state and the one choice question vega is asked: label -> first sentence.

    vega cuts each "label - description" option at its own 32 tokens (label first, so the
    label survives), so nothing is trimmed here.
    """
    criteria = {_label(e): _first_sentence(e.get("description", "")) for e in candidates}
    return f"Task: {task}", {"tool": {"type": "choice", "instructions": "Which tool is best for this task?",
                                      "criteria": criteria}}


def _reader_link_path(reader: str) -> str:
    """`<hub cache>/warden-vega/<rev>/Qwen3.5-0.8B`, next to the pinned reader snapshot."""
    hub = os.path.dirname(os.path.dirname(os.path.dirname(reader)))  # .../models--x/snapshots/<rev>
    return os.path.join(hub, "warden-vega", READER_REVISION, READER_NAME)


def _reader_link(reader: str) -> str:
    """Point the reader link at the pinned snapshot. Only download writes it, and atomically."""
    link = _reader_link_path(reader)
    if os.path.realpath(link) != os.path.realpath(reader):
        os.makedirs(os.path.dirname(link), exist_ok=True)
        tmp = f"{link}.tmp-{os.getpid()}-{threading.get_ident()}"
        try:
            os.symlink(reader, tmp)
        except OSError:
            if os.name != "nt":
                raise
            # Windows without symlink rights (no developer mode): a directory junction needs none.
            import _winapi
            _winapi.CreateJunction(reader, tmp)
        try:
            os.replace(tmp, link)
        except OSError:
            if os.name != "nt" or not os.path.lexists(link):
                raise
            # Windows will not replace an existing directory link: remove it, then move ours in.
            os.rmdir(link) if os.path.isdir(link) else os.unlink(link)
            os.replace(tmp, link)
    return link


def _laya_paths(model: str, revision: str) -> tuple[str, str]:
    """The engine and reader dirs, read-only: a missing or stale reader link is an error."""
    engine = _hub.local_snapshot(model, revision, _LAYA_FILES)
    reader = _hub.local_snapshot(READER_MODEL, READER_REVISION, _READER_FILES)
    link = _reader_link_path(reader)
    if os.path.realpath(link) != os.path.realpath(reader):
        raise FileNotFoundError(f"reader link {link} is missing or stale")
    return engine, link


def _laya_agent(model: str, revision: str) -> Any:
    key = (model, revision)
    with _load_lock:
        if _laya_slot["key"] != key:
            engine, reader = _laya_paths(model, revision)  # local dirs only: vega fetches nothing
            with contextlib.redirect_stdout(sys.stderr):  # vegaml print()s load notes
                import laya  # torch is imported here, never at warden import

                _laya_slot["agent"] = laya.Agent(vegaml=engine, backbone=reader)
            _laya_slot["key"] = key
        return _laya_slot["agent"]


def _what(model: str, revision: str) -> str:
    return f"{model}@{revision[:8]} + {READER_MODEL}@{READER_REVISION[:8]}"


class Laya:
    summary = "experimental: laya's vega engine (Qwen3.5-0.8B reader), a calibrated pick that abstains when unsure; heavy."

    def validate(self, options: dict[str, Any]) -> dict[str, Any]:
        return check_pin(options)

    def available(self, options: dict[str, Any]) -> tuple[bool, str]:
        """The package, both snapshots and the reader link are present: a file check, no model load."""
        model, revision = options.get("model", LAYA_MODEL), options.get("revision", LAYA_REVISION)
        if not importable("laya"):
            return False, "laya not installed (pip install 'warden[laya]')"
        try:
            _laya_paths(model, revision)
        except Exception as exc:
            return False, _hub.weights_missing(_what(model, revision), "laya", exc)
        return True, "ok"

    def rank(self, task: str, entries: list[dict[str, Any]], options: dict[str, Any]) -> Decision:
        """vega's probability per candidate, its choice first; abstains when vega routes to review.

        The decision is vega's `route`/`choice` (calibrated), so the Decision is marked `decided`
        and routing applies no tie window to these scores.
        """
        candidates = union(task, entries, LAYA_POOL, LAYA_CAP)[0]
        out = Decision(decided=True)
        if not candidates:
            return out
        model, revision = options.get("model", LAYA_MODEL), options.get("revision", LAYA_REVISION)
        try:
            agent = _laya_agent(model, revision)
        except Exception as exc:  # available() is a file check; a failed load surfaces here, with the fix
            raise RuntimeError(_hub.weights_missing(_what(model, revision), "laya", exc)) from exc
        state, questions = laya_prompt(task, candidates)
        with contextlib.redirect_stdout(sys.stderr):
            answer = agent.predict(state, questions)["answers"]["tool"]
        probs = answer["probabilities"]
        pset = answer.get("prediction_set") or []
        review = answer.get("route") == "review" or bool(answer.get("abstain"))
        first = pset if review else [answer["choice"]]
        out.extend((float(probs[_label(e)]), e) for e in candidates)
        out.sort(key=lambda p: (_label(p[1]) not in first, -p[0]))  # stable: ties keep candidate order
        if review:
            why = []
            if answer.get("abstain"):
                why.append(f"abstain (p {answer.get('answer_confidence')})")
            if len(pset) > 1:
                why.append(f"ambiguous prediction_set of {len(pset)}")
            if not why:
                why.append(answer.get("route_reason") or "route review")
            if answer.get("unbound"):
                why.append("unbound (reported, not routed on)")
            out.abstain = "laya review: " + ", ".join(why)
        return out

    def close(self) -> None:
        """Drop the loaded vega agent (about 5 GB in memory) and the accelerator's cached blocks."""
        with _load_lock:
            _laya_slot.update(key=None, agent=None)
        import gc
        gc.collect()
        torch = sys.modules.get("torch")  # only if laya loaded it; never imported here
        for backend in ("cuda", "mps"):
            try:
                mod = getattr(torch, backend, None)
                if mod is not None and mod.is_available():
                    mod.empty_cache()
            except Exception:
                pass  # freeing the cache is best effort

    def download(self, options: dict[str, Any]) -> str:
        """The engine (the configured model/revision, else the pin) and the pinned reader, then the reader link."""
        engine = _hub.download(options.get("model", LAYA_MODEL), options.get("revision", LAYA_REVISION), _LAYA_FILES)
        _reader_link(_hub.download(READER_MODEL, READER_REVISION, _READER_FILES))
        return engine
