"""The README's "Build your own" engine, extracted from the README and run as written."""
import pathlib
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.fixtures.route_eval import CATALOGS
from warden import engines
from warden.registry import Registry
from warden.routing import _validate_routing, plan_route, save_routing


def readme_example() -> str:
    """The fenced Python block that starts with ``# my_engine.py``."""
    found = re.findall(r"```python\n(# my_engine\.py\n.*?)```", (ROOT / "README.md").read_text(), re.DOTALL)
    assert len(found) == 1, f"expected one my_engine.py block in README.md, found {len(found)}"
    return found[0]


class ReadmeEngineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        pathlib.Path(tmp.name, "my_engine.py").write_text(readme_example())
        for patch in (mock.patch.object(sys, "path", [tmp.name] + sys.path),
                      mock.patch.dict(sys.modules), mock.patch.dict(engines._loaded)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_example_routes_by_import_path(self):
        self.assertIn('"engine": {"name": "my_engine:WordMatch"}', (ROOT / "README.md").read_text())
        cat = CATALOGS["shovels"]
        routing = _validate_routing({**cat["routing"], "assist": True, "engine": {"name": "my_engine:WordMatch"}})
        got = plan_route(cat["entries"], "dig a hole in the garden", None, routing, None)
        self.assertNotIn("reason", got)  # it ran, no fuzzy fallback
        self.assertTrue(got["chosen"])
        self.assertTrue(all(c["reasons"][0].startswith("my_engine:WordMatch ") for c in got["candidates"]))
        self.assertTrue(all("description" not in c for c in got["candidates"]))  # delegate only
        scores = [c["score"] for c in got["candidates"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_example_honors_the_contract(self):
        engine = engines.get_engine("my_engine:WordMatch")
        self.assertEqual(engine.available({}), (True, "ok"))
        self.assertTrue(engine.summary)
        with self.assertRaises(ValueError):
            save_routing(Registry(path=pathlib.Path(self.tmp, "c.json")),
                         {"assist": True, "engine": {"name": "my_engine:WordMatch", "colour": "red"}}, check_engine=True)


if __name__ == "__main__":
    unittest.main()
