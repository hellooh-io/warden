"""Routing's guards around custom (module:attr) engines: stdout, broken engines, admin."""
import asyncio
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from tests.test_routing import _catalog
from warden import engines
from warden.routing import _validate_routing, plan_route


def _fresh():
    """Forget loaded engines and the odd_engines module, so its import runs (and prints) again."""
    return mock.patch.dict(engines._loaded, clear=True), mock.patch.dict(sys.modules)


class CustomEngineGuardTests(unittest.TestCase):
    def setUp(self):
        for patch in _fresh():
            patch.start()
            self.addCleanup(patch.stop)
        sys.modules.pop("tests.fixtures.odd_engines", None)

    def _route(self, name):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            routing = _validate_routing({"engine": {"name": name}})
            got = plan_route(_catalog(), "create a github issue", None, routing, None)
        return got, out.getvalue(), err.getvalue()

    def test_engine_prints_go_to_stderr_and_duplicates_are_dropped(self):
        got, out, err = self._route("tests.fixtures.odd_engines:Noisy")
        self.assertEqual(out, "")
        for line in ("odd_engines: imported", "noisy: validate", "noisy: available", "noisy: rank"):
            self.assertIn(line, err)
        self.assertNotIn("reason", got)
        names = [(c.get("server"), c["name"]) for c in got["candidates"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), len(_catalog()))

    def test_broken_engines_fall_back_to_fuzzy_with_a_reason(self):
        for attr, why in (("ValidateRaisesType", "TypeError: broken validate"),
                          ("ValidateReturnsList", "TypeError: validate() did not return a dict"),
                          ("NoValidate", "AttributeError"),
                          ("ExitsInRank", "SystemExit: 3")):
            with self.subTest(attr=attr):
                name = f"tests.fixtures.odd_engines:{attr}"
                got, out, _ = self._route(name)
                self.assertEqual(out, "")
                self.assertTrue(got["reason"].startswith(f"engine {name} unavailable: "), got["reason"])
                self.assertIn(why, got["reason"])
                self.assertEqual(got["chosen"]["name"], "create_issue")

    def test_system_exit_at_import_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            pathlib.Path(tmp, "exits_on_import.py").write_text("raise SystemExit(4)\n")
            with mock.patch.object(sys, "path", [tmp] + sys.path):
                got, out, _ = self._route("exits_on_import:Engine")
        self.assertIn("SystemExit: 4", got["reason"])
        self.assertEqual(out, "")

    def test_keyboard_interrupt_still_stops(self):
        engine = mock.Mock(shared_keys=(), validate=dict, available=mock.Mock(side_effect=KeyboardInterrupt))
        with mock.patch.dict(engines._loaded, {"x:Y": engine}), self.assertRaises(KeyboardInterrupt):
            plan_route(_catalog(), "issue", None, {"engine": {"name": "x:Y"}}, None)


@unittest.skipUnless(importlib.util.find_spec("mcp"), "requires the `mcp` package")
class AdminRestrictionTests(unittest.TestCase):
    def test_set_routing_rejects_import_paths_but_takes_builtins(self):
        from warden import server
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp, "config.json")
            cfg.write_text(json.dumps({"mcp_servers": {}, "skill_dirs": []}))
            with mock.patch.dict("os.environ", {"WARDEN_CONFIG": str(cfg), "WARDEN_HOME": tmp}):
                with self.assertRaisesRegex(ValueError, "only built-in engine names"):
                    asyncio.run(server.admin("set_routing", {"engine": {"name": "tests.fixtures.odd_engines:Noisy"}}))
                self.assertNotIn("engine", json.loads(cfg.read_text()).get("routing", {}))
                got = asyncio.run(server.admin("set_routing", {"engine": {"name": "delegate"}}))
                self.assertEqual(got["engine"]["name"], "delegate")

    def test_set_routing_replaces_a_broken_stored_engine_and_takes_null_routing(self):
        from warden import server
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp, "config.json")
            with mock.patch.dict("os.environ", {"WARDEN_CONFIG": str(cfg), "WARDEN_HOME": tmp}):
                cfg.write_text(json.dumps({"routing": {"mode": "ask", "engine": {"name": "model2vec", "top_k": 999}}}))
                with self.assertRaisesRegex(ValueError, "top_k.*warden engine use fuzzy"):
                    asyncio.run(server.admin("get_routing"))  # hand-edited structure still fails loudly
                got = asyncio.run(server.admin("set_routing", {"engine": {"name": "laya"}}))
                self.assertEqual((got["mode"], got["engine"], got["dropped"]), ("ask", {"name": "laya"}, ["top_k"]))
                with self.assertRaisesRegex(ValueError, "unknown key.*warden engine use fuzzy"):
                    asyncio.run(server.admin("set_routing", {"engine": {"name": "laya", "floor": 1}}))
                cfg.write_text(json.dumps({"routing": None}))
                got = asyncio.run(server.admin("set_routing", {"engine": {"name": "delegate"}}))
                self.assertEqual(got["engine"], {"name": "delegate"})


if __name__ == "__main__":
    unittest.main()
