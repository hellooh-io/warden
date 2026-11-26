"""The laya engine: laya's vega engine asks one choice question over a short candidate list.

It abstains (laya's calibrated `route` is `review`), so routing returns `chosen: None`,
and its order is final (`decided`). laya/torch are imported only inside functions, and
nothing is written to stdout: it is the stdio MCP transport.
"""
import contextlib
import os
import re
import sys
from typing import Any

from . import Decision, check_pin, union
from . import label as _label
from .model2vec import _snapshot, download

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


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", (text or "").strip(), maxsplit=1)[0]


def laya_candidates(task: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lexical top 5 interleaved with model2vec top 5 (when available), deduped, capped at 8."""
    return union(task, entries, LAYA_POOL, LAYA_CAP)


def laya_prompt(task: str, candidates: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    """The state and the one choice question vega is asked: label -> first sentence.

    vega cuts each "label - description" option at its own 32 tokens (label first, so the
    label survives), so nothing is trimmed here.
    """
    criteria = {_label(e): _first_sentence(e.get("description", "")) for e in candidates}
    return f"Task: {task}", {"tool": {"type": "choice", "instructions": "Which tool is best for this task?",
                                      "criteria": criteria}}


def _local_snapshot(model: str, revision: str, files: list[str]) -> str:
    path = _snapshot(model, revision, local_files_only=True, files=files)
    missing = [f for f in files if not os.path.isfile(os.path.join(path, f))]
    if missing:  # local_files_only returns a partial snapshot as is
        raise FileNotFoundError(f"incomplete {model} snapshot, missing: {', '.join(missing)}")
    return path


def _reader_link(reader: str) -> str:
    """`<hub cache>/warden-vega/<rev>/Qwen3.5-0.8B` -> the pinned reader snapshot."""
    hub = os.path.dirname(os.path.dirname(os.path.dirname(reader)))  # .../models--x/snapshots/<rev>
    link = os.path.join(hub, "warden-vega", READER_REVISION, READER_NAME)
    if os.path.realpath(link) != os.path.realpath(reader):
        # shortcut: needs symlink support (on Windows, developer mode); upgrade to a copy if that bites
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(reader, link)
    return link


def _laya_paths(model: str, revision: str) -> tuple[str, str]:
    return (_local_snapshot(model, revision, _LAYA_FILES),
            _reader_link(_local_snapshot(READER_MODEL, READER_REVISION, _READER_FILES)))


def _laya_agent(model: str, revision: str) -> Any:
    key = (model, revision)
    if _laya_slot["key"] != key:
        engine, reader = _laya_paths(model, revision)  # local dirs only: vega fetches nothing
        with contextlib.redirect_stdout(sys.stderr):  # vegaml print()s load notes
            import laya  # torch is imported here, never at warden import

            _laya_slot["agent"] = laya.Agent(vegaml=engine, backbone=reader)
        _laya_slot["key"] = key
    return _laya_slot["agent"]


def laya_rank(task: str, entries: list[dict[str, Any]], model: str = LAYA_MODEL,
              revision: str = LAYA_REVISION, agent: Any = None) -> Decision:
    """vega's probability per candidate, its choice first; abstains when vega routes to review.

    The decision is vega's `route`/`choice` (calibrated), so the Decision is marked `decided`
    and routing applies no tie window to these scores.
    """
    candidates = laya_candidates(task, entries)
    out = Decision()
    out.decided = True
    if not candidates:
        return out
    if agent is None:
        agent = _laya_agent(model, revision)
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


def laya_available(model: str = LAYA_MODEL, revision: str = LAYA_REVISION) -> tuple[bool, str]:
    try:
        import laya  # noqa: F401  (cheap: laya defers torch to its model classes)
    except ImportError:
        return False, "laya not installed (pip install 'warden[laya]')"
    try:
        _laya_agent(model, revision)  # a real load, so True means laya_rank() can run
    except Exception as exc:
        return False, (f"weights for {model}@{revision[:8]} + {READER_MODEL}@{READER_REVISION[:8]} "
                       f"not downloaded or incomplete (run: warden engine download laya): "
                       f"{type(exc).__name__}")
    return True, "ok"


def laya_installed(model: str = LAYA_MODEL, revision: str = LAYA_REVISION) -> tuple[bool, str]:
    """Like laya_available(), but only checks the package and the snapshot files: no model load."""
    import importlib.util
    if importlib.util.find_spec("laya") is None:
        return False, "laya not installed (pip install 'warden[laya]')"
    try:
        _laya_paths(model, revision)
    except Exception as exc:
        return False, (f"weights for {model}@{revision[:8]} + {READER_MODEL}@{READER_REVISION[:8]} "
                       f"not downloaded or incomplete (run: warden engine download laya): "
                       f"{type(exc).__name__}")
    return True, "installed, weights present"


def laya_download() -> str:
    """Fetch the pinned engine and reader, then link the reader where vega looks for it."""
    engine = download(LAYA_MODEL, LAYA_REVISION, _LAYA_FILES)
    reader = download(READER_MODEL, READER_REVISION, _READER_FILES)
    _reader_link(reader)
    return engine


class Laya:
    name = "laya"
    summary = "laya's vega engine (Qwen3.5-0.8B reader): a calibrated pick that abstains when unsure; heavy."

    def validate(self, options: dict[str, Any]) -> dict[str, Any]:
        return check_pin(options)

    def available(self, options: dict[str, Any]) -> tuple[bool, str]:
        return laya_available(**options)

    def installed(self, options: dict[str, Any]) -> tuple[bool, str]:
        return laya_installed(**options)

    def rank(self, task: str, entries: list[dict[str, Any]], options: dict[str, Any]) -> Decision:
        return laya_rank(task, entries, **options)

    def download(self, options: dict[str, Any]) -> str:
        return laya_download()
