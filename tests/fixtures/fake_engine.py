"""Wraps a fake ``(rank, available)`` pair, both taking options as kwargs, into an engine."""
import contextlib
from unittest import mock

from warden import engines


class FakeEngine:
    summary = "a test engine"

    def __init__(self, name, rank, available):
        self.name, self._rank, self._available = name, rank, available

    def validate(self, options):
        return dict(options)

    def available(self, options):
        return self._available(**options)

    def rank(self, task, entries, options):
        return self._rank(task, entries, **options)


@contextlib.contextmanager
def patch_engines(fakes, clear=False):
    """``fakes``: name -> (rank, available). ``clear``: these (and fuzzy) are the only engines."""
    loaded = {n: FakeEngine(n, r, a) for n, (r, a) in fakes.items()}
    builtins = {"fuzzy": engines.BUILTINS["fuzzy"], **{n: f"fake:{n}" for n in fakes}}
    with mock.patch.dict(engines._loaded, loaded, clear=clear), \
            mock.patch.dict(engines.BUILTINS, builtins if clear else {}, clear=clear):
        yield
