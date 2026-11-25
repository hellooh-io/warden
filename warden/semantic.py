"""Opt-in semantic ranking for route(): embeds the task and catalog entries, ranks by cosine.

A backend is a pair `rank(task, entries, ...) -> [(score, entry)]` and
`available(...) -> (ok, why)`, registered in BACKENDS. Optional dependencies
(model2vec, huggingface_hub, numpy) are imported only inside functions, and
nothing is written to stdout: it is the stdio MCP transport.
"""
import contextlib
import hashlib
import json
import math
import os
import sys
from typing import Any, Callable, Optional

from .search import _blob

DEFAULT_MODEL = "minishlab/potion-base-32M"
DEFAULT_REVISION = "1e5a03f8eeb2c98b928fbbd846f22f816360919f"

# The files model2vec itself fetches (its get_all_model2vec_paths() + README.md). Without
# allow_patterns, local_files_only rejects a snapshot that lacks the repo's unused ONNX files.
_MODEL_FILES = [
    "0_StaticEmbedding/model.safetensors", "0_StaticEmbedding/tokenizer.json", "config.json",
    "config_sentence_transformers.json", "model.safetensors", "tokenizer.json", "README.md",
]

Embedder = Callable[[list[str]], list[list[float]]]

_model_slot: dict[str, Any] = {"key": None, "model": None}
_cache_slot: dict[str, Any] = {"key": None, "vectors": None}  # one catalog at a time; a rebuild replaces it


def cosine(a: list[float], b: list[float]) -> float:
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if not na or not nb:
        return 0.0  # model2vec gives all-zero vectors for text with only unknown tokens
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def _snapshot(model: str, revision: str, local_files_only: bool) -> str:
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")  # read at import time
    with contextlib.redirect_stdout(sys.stderr):
        from huggingface_hub import snapshot_download

        return snapshot_download(
            model, revision=revision, local_files_only=local_files_only, allow_patterns=_MODEL_FILES
        )


def _model2vec_embedder(model: str, revision: str) -> Embedder:
    key = (model, revision)
    if _model_slot["key"] != key:
        path = _snapshot(model, revision, local_files_only=True)  # never a hub id at route time
        with contextlib.redirect_stdout(sys.stderr):
            from model2vec import StaticModel

            _model_slot["model"] = StaticModel.from_pretrained(path)
        _model_slot["key"] = key
    m = _model_slot["model"]
    return lambda texts: m.encode(texts).tolist()


def rank(
    task: str,
    entries: list[dict[str, Any]],
    model: str = DEFAULT_MODEL,
    revision: str = DEFAULT_REVISION,
    embed: Optional[Embedder] = None,
) -> list[tuple[float, dict[str, Any]]]:
    """Every entry with its cosine to the task, best first (ties keep catalog order)."""
    embed_id = id(embed) if embed is not None else None
    if embed is None:
        embed = _model2vec_embedder(model, revision)
    texts = [_blob(e) for e in entries]
    # The blob also covers input_schema property names, so a schema-only change invalidates too.
    raw = json.dumps(
        [model, revision, embed_id, [[e.get("server"), e.get("name"), e.get("description"), t]
                                     for e, t in zip(entries, texts)]]
    )
    key = hashlib.sha256(raw.encode()).hexdigest()
    if _cache_slot["key"] != key:
        _cache_slot["vectors"] = embed(texts) if texts else []
        _cache_slot["key"] = key
    q = embed([task])[0]
    scored = [(float(cosine(q, v)), e) for v, e in zip(_cache_slot["vectors"], entries)]
    scored.sort(key=lambda p: p[0], reverse=True)
    return scored


def available(model: str = DEFAULT_MODEL, revision: str = DEFAULT_REVISION) -> tuple[bool, str]:
    try:
        import model2vec  # noqa: F401
    except ImportError:
        return False, "model2vec not installed (pip install 'warden[semantic]')"
    try:
        _snapshot(model, revision, local_files_only=True)
    except Exception:
        return False, f"weights for {model}@{revision[:8]} not downloaded (run: warden semantic download)"
    return True, "ok"


def download(model: str = DEFAULT_MODEL, revision: str = DEFAULT_REVISION) -> str:
    """Fetch the pinned weights into the Hugging Face cache; the CLI is the only caller."""
    return _snapshot(model, revision, local_files_only=False)


BACKENDS: dict[str, tuple[Callable[..., Any], Callable[..., tuple[bool, str]]]] = {
    "model2vec": (rank, available),
}
