"""Opt-in semantic ranking for route(): embeds the task and catalog entries, ranks by cosine.

A backend is a pair `rank(task, entries, ...) -> [(score, entry)]` and
`available(...) -> (ok, why)`, registered in BACKENDS. A backend that can abstain
(laya) returns a `Ranked` with `.abstain` set to its reason; routing then returns
`chosen: None`. A plain list (model2vec) never abstains. Optional dependencies
(model2vec, huggingface_hub, numpy, laya/torch) are imported only inside functions, and
nothing is written to stdout: it is the stdio MCP transport.
"""
import contextlib
import hashlib
import json
import math
import os
import re
import sys
from typing import Any, Callable, Optional

from .search import _blob, search_catalog

BACKEND_NAMES = ("model2vec", "laya")  # every backend config may name; BACKENDS holds the ones in this build
DEFAULT_MODEL = "minishlab/potion-base-32M"
DEFAULT_REVISION = "1e5a03f8eeb2c98b928fbbd846f22f816360919f"

# The files model2vec itself fetches (its get_all_model2vec_paths() + README.md). Without
# allow_patterns, local_files_only rejects a snapshot that lacks the repo's unused ONNX files.
_MODEL_FILES = [
    "0_StaticEmbedding/model.safetensors", "0_StaticEmbedding/tokenizer.json", "config.json",
    "config_sentence_transformers.json", "model.safetensors", "tokenizer.json", "README.md",
]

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

Embedder = Callable[[list[str]], list[list[float]]]

_model_slot: dict[str, Any] = {"key": None, "embed": None}
_laya_slot: dict[str, Any] = {"key": None, "agent": None}
_cache_slot: dict[str, Any] = {"key": None, "embed": None, "vectors": None, "norms": None}  # one catalog at a time; a rebuild replaces it


class Ranked(list):
    """A rank() result that may carry the backend's abstain reason.

    `decided`: the backend's own order is the decision (laya), so routing skips its tie window.
    """

    abstain: Optional[str] = None
    decided: bool = False


def _norm(v: list[float]) -> float:
    return math.sqrt(sum(x * x for x in v))


def cosine(a: list[float], b: list[float], na: Optional[float] = None, nb: Optional[float] = None) -> float:
    na = _norm(a) if na is None else na
    nb = _norm(b) if nb is None else nb
    if not na or not nb:
        return 0.0  # model2vec gives all-zero vectors for text with only unknown tokens
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def _snapshot(model: str, revision: str, local_files_only: bool, files: list[str] = _MODEL_FILES) -> str:
    with contextlib.redirect_stdout(sys.stderr):
        from huggingface_hub import snapshot_download
        from tqdm import tqdm

        class _Silent(tqdm):  # per call, as model2vec does: no process-wide env or hub state
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                kwargs["disable"] = True
                super().__init__(*args, **kwargs)

        return snapshot_download(
            model, revision=revision, local_files_only=local_files_only, allow_patterns=files,
            tqdm_class=_Silent,
        )


def _model2vec_embedder(model: str, revision: str) -> Embedder:
    key = (model, revision)
    if _model_slot["key"] != key:
        path = _snapshot(model, revision, local_files_only=True)  # never a hub id at route time
        with contextlib.redirect_stdout(sys.stderr):
            from model2vec import StaticModel

            m = StaticModel.from_pretrained(path)
        _model_slot["embed"] = lambda texts: m.encode(texts).tolist()
        _model_slot["key"] = key
    return _model_slot["embed"]  # same object per model, so the embedding cache can match it with `is`


def rank(
    task: str,
    entries: list[dict[str, Any]],
    model: str = DEFAULT_MODEL,
    revision: str = DEFAULT_REVISION,
    embed: Optional[Embedder] = None,
) -> list[tuple[float, dict[str, Any]]]:
    """Every entry with its cosine to the task, best first (ties keep catalog order)."""
    if embed is None:
        embed = _model2vec_embedder(model, revision)
    texts = [_blob(e) for e in entries]
    # The blob also covers input_schema property names, so a schema-only change invalidates too.
    raw = json.dumps(
        [model, revision, [[e.get("server"), e.get("name"), e.get("description"), t]
                                     for e, t in zip(entries, texts)]]
    )
    key = hashlib.sha256(raw.encode()).hexdigest()
    # Identity, not id(): a GC'd embedder's id can be reused by a new one.
    if _cache_slot["key"] != key or _cache_slot["embed"] is not embed:
        vectors = embed(texts) if texts else []
        _cache_slot.update(key=key, embed=embed, vectors=vectors, norms=[_norm(v) for v in vectors])
    q = embed([task])[0]
    qn = _norm(q)
    scored = [(float(cosine(q, v, qn, n)), e)
              for v, n, e in zip(_cache_slot["vectors"], _cache_slot["norms"], entries)]
    scored.sort(key=lambda p: p[0], reverse=True)
    return scored


def available(model: str = DEFAULT_MODEL, revision: str = DEFAULT_REVISION) -> tuple[bool, str]:
    try:
        import model2vec  # noqa: F401
    except ImportError:
        return False, "model2vec not installed (pip install 'warden[semantic]')"
    try:
        _model2vec_embedder(model, revision)  # a real load, so True means rank() can run
    except Exception as exc:
        return False, (f"weights for {model}@{revision[:8]} not downloaded or incomplete "
                       f"(run: warden semantic download): {type(exc).__name__}")
    return True, "ok"


def download(model: str = DEFAULT_MODEL, revision: str = DEFAULT_REVISION, files: list[str] = _MODEL_FILES) -> str:
    """Fetch the pinned weights into the Hugging Face cache; the CLI is the only caller."""
    return _snapshot(model, revision, local_files_only=False, files=files)


# --- laya: one choice question over a short candidate list -------------------------------

def _label(entry: dict[str, Any]) -> str:
    server = entry.get("server")
    return f"{server}/{entry['name']}" if server is not None else entry["name"]


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", (text or "").strip(), maxsplit=1)[0]


def laya_candidates(task: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lexical top 5 interleaved with model2vec top 5 (when available), deduped, capped at 8."""
    lexical = search_catalog(entries, task, limit=LAYA_POOL)
    dense: list[dict[str, Any]] = []
    try:
        if available()[0]:  # model2vec's own pinned defaults, never laya's model/revision
            dense = [e for _, e in rank(task, entries)[:LAYA_POOL]]
    except Exception:
        dense = []  # lexical alone still gives laya a list
    out: dict[str, dict[str, Any]] = {}
    for pair in zip(lexical + [None] * LAYA_POOL, dense + [None] * LAYA_POOL):
        for e in pair:
            if e is not None:
                out.setdefault(_label(e), e)
    return list(out.values())[:LAYA_CAP]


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
              revision: str = LAYA_REVISION, agent: Any = None) -> Ranked:
    """vega's probability per candidate, its choice first; abstains when vega routes to review.

    The decision is vega's `route`/`choice` (calibrated), so the Ranked is marked `decided`
    and routing applies no tie window to these scores.
    """
    candidates = laya_candidates(task, entries)
    out = Ranked()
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
                       f"not downloaded or incomplete (run: warden semantic download --backend laya): "
                       f"{type(exc).__name__}")
    return True, "ok"


def laya_download() -> str:
    """Fetch the pinned engine and reader, then link the reader where vega looks for it."""
    engine = download(LAYA_MODEL, LAYA_REVISION, _LAYA_FILES)
    reader = download(READER_MODEL, READER_REVISION, _READER_FILES)
    _reader_link(reader)
    return engine


BACKENDS: dict[str, tuple[Callable[..., Any], Callable[..., tuple[bool, str]]]] = {
    "model2vec": (rank, available),
    "laya": (laya_rank, laya_available),
}
# What `warden semantic download --backend <name>` fetches.
DOWNLOADS: dict[str, Callable[[], str]] = {
    "model2vec": lambda: download(),  # looked up at call time
    "laya": laya_download,
}
