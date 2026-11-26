"""The model2vec engine: embeds the task and catalog entries, ranks by cosine.

Static embeddings (minishlab/potion-base-32M, pinned). It never abstains. Optional
dependencies (model2vec, huggingface_hub, numpy) are imported only inside functions,
and nothing is written to stdout: it is the stdio MCP transport.
"""
import contextlib
import hashlib
import json
import math
import os
import sys
from typing import Any, Callable, Optional

from . import Decision, check_pin
from ..search import _blob

DEFAULT_MODEL = "minishlab/potion-base-32M"
DEFAULT_REVISION = "1e5a03f8eeb2c98b928fbbd846f22f816360919f"

# The files model2vec itself fetches (its get_all_model2vec_paths() + README.md). Without
# allow_patterns, local_files_only rejects a snapshot that lacks the repo's unused ONNX files.
_MODEL_FILES = [
    "0_StaticEmbedding/model.safetensors", "0_StaticEmbedding/tokenizer.json", "config.json",
    "config_sentence_transformers.json", "model.safetensors", "tokenizer.json", "README.md",
]
_REQUIRED_FILES = ["config.json", "model.safetensors", "tokenizer.json"]  # what StaticModel loads

Embedder = Callable[[list[str]], list[list[float]]]

_model_slot: dict[str, Any] = {"key": None, "embed": None}
_cache_slot: dict[str, Any] = {"key": None, "embed": None, "vectors": None, "norms": None}  # one catalog at a time; a rebuild replaces it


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
                       f"(run: warden engine download model2vec): {type(exc).__name__}")
    return True, "ok"


def download(model: str = DEFAULT_MODEL, revision: str = DEFAULT_REVISION, files: list[str] = _MODEL_FILES) -> str:
    """Fetch the pinned weights into the Hugging Face cache; the CLI is the only caller."""
    return _snapshot(model, revision, local_files_only=False, files=files)


def installed(model: str = DEFAULT_MODEL, revision: str = DEFAULT_REVISION) -> tuple[bool, str]:
    """Like available(), but only checks the package and the snapshot files: no model load."""
    import importlib.util
    if importlib.util.find_spec("model2vec") is None:
        return False, "model2vec not installed (pip install 'warden[semantic]')"
    try:
        path = _snapshot(model, revision, local_files_only=True)
        missing = [f for f in _REQUIRED_FILES if not os.path.isfile(os.path.join(path, f))]
        if missing:
            raise FileNotFoundError(f"missing: {', '.join(missing)}")
    except Exception as exc:
        return False, (f"weights for {model}@{revision[:8]} not downloaded or incomplete "
                       f"(run: warden engine download model2vec): {type(exc).__name__}")
    return True, "installed, weights present"


class Model2Vec:
    name = "model2vec"
    summary = "Static embeddings (potion-base-32M): matches meaning, not just shared words; fast on CPU."

    def validate(self, options: dict[str, Any]) -> dict[str, Any]:
        return check_pin(options)

    def available(self, options: dict[str, Any]) -> tuple[bool, str]:
        return available(**options)

    def installed(self, options: dict[str, Any]) -> tuple[bool, str]:
        return installed(**options)

    def rank(self, task: str, entries: list[dict[str, Any]], options: dict[str, Any]) -> Decision:
        return Decision(rank(task, entries, **options))

    def download(self, options: dict[str, Any]) -> str:
        return download()  # the default pin only
