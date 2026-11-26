"""Hugging Face cache helpers shared by the model2vec and laya engines.

huggingface_hub is imported only inside functions, progress bars are silenced per call,
and nothing reaches stdout (the stdio MCP transport).
"""
import contextlib
import os
import sys
from typing import Any


def _snapshot(model: str, revision: str, local_files_only: bool, files: list[str]) -> str:
    with contextlib.redirect_stdout(sys.stderr):
        from huggingface_hub import snapshot_download
        from tqdm import tqdm

        class _Silent(tqdm):  # per call, as model2vec does: no process-wide env or hub state
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                kwargs["disable"] = True
                super().__init__(*args, **kwargs)

        # allow_patterns: without it, local_files_only rejects a snapshot that lacks unused repo files.
        return snapshot_download(
            model, revision=revision, local_files_only=local_files_only, allow_patterns=files,
            tqdm_class=_Silent,
        )


def local_snapshot(model: str, revision: str, files: list[str], required: list[str] = None) -> str:
    """The local snapshot path; raises when any `required` file (default: all `files`) is missing."""
    path = _snapshot(model, revision, local_files_only=True, files=files)
    missing = [f for f in (files if required is None else required) if not os.path.isfile(os.path.join(path, f))]
    if missing:  # local_files_only returns a partial snapshot as is
        raise FileNotFoundError(f"incomplete {model} snapshot, missing: {', '.join(missing)}")
    return path


def download(model: str, revision: str, files: list[str]) -> str:
    """Fetch `files` of `model@revision` into the Hugging Face cache; only `warden engine download` calls it."""
    return _snapshot(model, revision, local_files_only=False, files=files)


def weights_missing(what: str, engine: str, exc: BaseException) -> str:
    return f"weights for {what} not downloaded or incomplete (run: warden engine download {engine}): {type(exc).__name__}: {exc}"
