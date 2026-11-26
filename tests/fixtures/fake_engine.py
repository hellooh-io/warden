"""A configurable engine object for tests, and a patch that registers fakes by name."""
import contextlib
from unittest import mock

from warden import engines


class FakeEngine:
    """``rank(task, entries, options)`` and ``available(options)`` as given; validate passes anything."""

    summary = "a test engine"

    def __init__(self, rank=None, available=lambda options: (True, "ok"), name="fake"):
        self.name, self._rank, self._available = name, rank, available

    def validate(self, options):
        return dict(options)

    def available(self, options):
        return self._available(options)

    def rank(self, task, entries, options):
        return self._rank(task, entries, options)


def fuzzy_default():
    """A patch making fuzzy the engine for an absent routing.engine, for tests of the lexical path
    that must not change when model2vec happens to be installed."""
    return mock.patch("warden.routing.DEFAULT_ENGINE", "fuzzy")


@contextlib.contextmanager
def patch_engines(fakes, clear=False):
    """``fakes``: name -> FakeEngine. ``clear``: these (and fuzzy) are the only engines."""
    for name, fake in fakes.items():
        fake.name = name
    builtins = {"fuzzy": engines.BUILTINS["fuzzy"], **{n: f"fake:{n}" for n in fakes}}
    with mock.patch.dict(engines._loaded, fakes, clear=clear), mock.patch.object(engines, "_active", [None]), \
            mock.patch.dict(engines.BUILTINS, builtins if clear else {}, clear=clear):
        yield
