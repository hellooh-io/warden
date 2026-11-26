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

# laya's own reviewed pin (laya.revisions.PINNED_REVISIONS) and the files laya.Agent itself fetches.
LAYA_MODEL = "convaiinnovations/laya-typed-decisions"
LAYA_REVISION = "1a793eb568e6718f15941d08f85432581df534e3"
_LAYA_FILES = ["rl_agent_config.json", "model.safetensors", "tokenizer/*", "encoder/*"]
# laya.Agent silently loads a missing tokenizer/ or encoder/ from the unpinned hub id in
# rl_agent_config.json, so a partial snapshot must fail before laya sees it.
_LAYA_REQUIRED = ["rl_agent_config.json", "model.safetensors", "tokenizer/tokenizer.json",
                  "tokenizer/tokenizer_config.json", "encoder/config.json"]
LAYA_POOL = 5  # candidates taken from each of lexical and model2vec
LAYA_CAP = 8
# Characters of all "label: first sentence" options together, each at most LAYA_OPTION. laya
# cuts every option to (256 - 16) // n tokens once they overrun its 256-token head; with the real
# tokenizer, 90 characters (720 / 8) measured at most 26 of the 29 a cut-free option may have.
# That holds for English only: _fit_head then trims by laya's own tokenizer for denser text.
LAYA_HEAD_CHARS = 720
LAYA_OPTION = 160  # laya caps an option at 48 tokens; 160 characters measured at most 48

Embedder = Callable[[list[str]], list[list[float]]]

_model_slot: dict[str, Any] = {"key": None, "embed": None}
_laya_slot: dict[str, Any] = {"key": None, "agent": None}
_cache_slot: dict[str, Any] = {"key": None, "embed": None, "vectors": None, "norms": None}  # one catalog at a time; a rebuild replaces it


class Ranked(list):
    """A rank() result that may carry the backend's abstain reason."""

    abstain: Optional[str] = None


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
    """The state and the one choice question laya is asked.

    Each option is `label: first sentence` (laya's label -> description criteria), with the
    task alone as the state, in laya_candidates' order: measured best of the variants tried
    (descriptions in the state, sorted or reversed option order), on the eval set itself.
    """
    room = min(LAYA_OPTION, LAYA_HEAD_CHARS // max(1, len(candidates)))
    criteria = {_label(e): _first_sentence(e.get("description", ""))[:max(0, room - len(_label(e)) - 2)]
                for e in candidates}
    return f"Task: {task}", {"tool": {"type": "choice", "instructions": "Which tool is best for this task?",
                                      "criteria": criteria}}


def _fit_head(agent: Any, questions: dict[str, Any]) -> dict[str, Any]:
    """Shorten descriptions until laya's own build_head reports no cut; labels stay whole.

    The char budget in laya_prompt is measured on English; code or CJK packs more tokens per
    character. A stand-in agent without laya's tokenizer and config is passed through as is.
    """
    tok, cfg = getattr(agent, "tok", None), getattr(agent, "cfg", None)
    if tok is None or not isinstance(cfg, dict):
        return questions
    from laya.common import build_head, encode_text

    head = cfg.get("head_max_len", 192)
    budget = head - 16  # build_head cuts once fewer than 16 head tokens are left
    q = questions["tool"]
    crit = dict(q["criteria"])
    for _ in range(4):
        shaped = {**q, "criteria": crit}
        if build_head(tok, agent._to_internal(shaped), head)[2]["tokens_per_option"] is None:
            return {**questions, "tool": shaped}
        enc = {k: encode_text(tok, f" {k}: {v}" if v else f" {k}", add_special_tokens=False,
                              return_offsets_mapping=True)["offset_mapping"] for k, v in crit.items()}
        cost = {k: 1 + min(48, len(o)) for k, o in enc.items()}  # [MASK] + laya's 48-token cap
        cap = max(cost.values())
        while cap > 1 and sum(min(c, cap) for c in cost.values()) > budget:
            cap -= 1  # water level: the longest options give up tokens first
        trimmed = dict(crit)
        for k, v in crit.items():
            if v and cost[k] > cap:
                keep = cap - 1  # tokens of " label: desc" this option may keep
                head_chars = len(f" {k}: ")
                # Start of the first dropped token: byte-fallback pieces of one character share
                # its whole span, so the end of the last kept one could keep the character.
                end = enc[k][keep][0] - head_chars
                trimmed[k] = v[:max(0, end)].rstrip()
        if trimmed == crit:
            break  # labels alone overrun the head: laya will cut, nothing left to trim
        crit = trimmed
    return {**questions, "tool": {**q, "criteria": crit}}


def _laya_agent(model: str, revision: str) -> Any:
    key = (model, revision)
    if _laya_slot["key"] != key:
        path = _snapshot(model, revision, local_files_only=True, files=_LAYA_FILES)
        missing = [f for f in _LAYA_REQUIRED if not os.path.isfile(os.path.join(path, f))]
        if missing:
            raise FileNotFoundError(f"incomplete laya snapshot, missing: {', '.join(missing)}")
        with contextlib.redirect_stdout(sys.stderr):
            import laya  # torch is imported here, never at warden import

            # vegaml=False: since laya 0.5.0 an unnamed engine is vega, a different model.
            _laya_slot["agent"] = laya.Agent(path, vegaml=False)
        _laya_slot["key"] = key
    return _laya_slot["agent"]


def laya_rank(task: str, entries: list[dict[str, Any]], model: str = LAYA_MODEL,
              revision: str = LAYA_REVISION, agent: Any = None) -> Ranked:
    """laya's probability for each candidate, best first; abstains on laya's own flag."""
    candidates = laya_candidates(task, entries)
    out = Ranked()
    if not candidates:
        return out
    if agent is None:
        agent = _laya_agent(model, revision)
    labels = [_label(e) for e in candidates]
    state, questions = laya_prompt(task, candidates)
    questions = _fit_head(agent, questions)
    with contextlib.redirect_stdout(sys.stderr):
        answer = agent.system_one(state, questions)["answers"]["tool"]
    probs = answer["probabilities"]
    out.extend((float(probs[label]), e) for label, e in zip(labels, candidates))
    out.sort(key=lambda p: p[0], reverse=True)
    # laya's documented abstain marker. laya writes it only under a min_confidence gate, and
    # the checkpoint ships no threshold (and warns its confidence is uncalibrated), so none is
    # passed and laya never abstains here: calibrated abstain is not delivered.
    if answer.get("abstention") == "abstained":
        out.abstain = f"laya abstained (confidence {answer.get('answer_confidence')})"
    return out


def laya_available(model: str = LAYA_MODEL, revision: str = LAYA_REVISION) -> tuple[bool, str]:
    try:
        import laya  # noqa: F401  (cheap: laya defers torch to its model classes)
    except ImportError:
        return False, "laya not installed (pip install 'warden[laya]')"
    try:
        _laya_agent(model, revision)
    except Exception as exc:
        return False, (f"weights for {model}@{revision[:8]} not downloaded or incomplete "
                       f"(run: warden semantic download --backend laya): {type(exc).__name__}")
    return True, "ok"


BACKENDS: dict[str, tuple[Callable[..., Any], Callable[..., tuple[bool, str]]]] = {
    "model2vec": (rank, available),
    "laya": (laya_rank, laya_available),
}
# What `warden semantic download --backend <name>` fetches.
DOWNLOADS = {
    "model2vec": (DEFAULT_MODEL, DEFAULT_REVISION, _MODEL_FILES),
    "laya": (LAYA_MODEL, LAYA_REVISION, _LAYA_FILES),
}
