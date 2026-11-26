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
            routing = _validate_routing({"assist": True, "engine": {"name": name}})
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
        engine = mock.Mock(validate=dict, available=mock.Mock(side_effect=KeyboardInterrupt))
        with mock.patch.dict(engines._loaded, {"x:Y": engine}), self.assertRaises(KeyboardInterrupt):
            plan_route(_catalog(), "issue", None, {"assist": True, "engine": {"name": "x:Y"}}, None)


class EngineLifecycleTests(unittest.TestCase):
    def setUp(self):
        for patch in (mock.patch.dict(engines._loaded, clear=True), mock.patch.dict(sys.modules),
                      mock.patch.object(engines, "_active", [None]), mock.patch.dict(engines._sources, clear=True)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_switching_engines_closes_the_previous_one_once(self):
        a, b = mock.Mock(validate=dict, available=lambda o: (True, "ok"), rank=lambda t, e, o: []), mock.Mock()
        b.configure_mock(validate=dict, available=lambda o: (True, "ok"), rank=lambda t, e, o: [])
        engines._loaded.update({"x:A": a, "x:B": b})
        route = lambda name: plan_route(_catalog(), "issue", None, {"assist": True, "engine": {"name": name}}, None)
        route("x:A"); route("x:A")
        a.close.assert_not_called()
        route("x:B"); route("x:B")
        a.close.assert_called_once_with()
        self.assertNotIn("x:A", engines._loaded)
        plan_route(_catalog(), "issue", None, {}, None)  # back to fuzzy frees B as well
        b.close.assert_called_once_with()

    def test_a_custom_engine_reloads_when_its_source_changes(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            src = pathlib.Path(tmp, "live_engine.py")
            body = ("from warden.engines import Decision\n"
                    "class E:\n"
                    "    summary = 'x'\n"
                    "    def validate(self, o): return o\n"
                    "    def available(self, o): return True, 'ok'\n"
                    "    def rank(self, t, e, o): return Decision([(SCORE, x) for x in e])\n")
            src.write_text("SCORE = 0.25\n" + body)
            with mock.patch.object(sys, "path", [tmp] + sys.path), mock.patch.object(sys, "dont_write_bytecode", True):
                route = lambda: plan_route(_catalog(), "issue", None, {"assist": True, "engine": {"name": "live_engine:E"}}, None)
                self.assertEqual(route()["chosen"]["score"], 0.25)
                first = engines._loaded["live_engine:E"]
                self.assertEqual(route()["chosen"]["score"], 0.25)
                self.assertIs(engines._loaded["live_engine:E"], first)  # unchanged source: same instance
                src.write_text("SCORE = 0.75\n" + body)
                st = src.stat()
                os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
                self.assertEqual(route()["chosen"]["score"], 0.75)
                self.assertIsNot(engines._loaded["live_engine:E"], first)

    def test_builtins_never_reload(self):
        engines.get_engine("fuzzy")
        self.assertNotIn("fuzzy", engines._sources)


@unittest.skipUnless(importlib.util.find_spec("mcp"), "requires the `mcp` package")
class AdminRestrictionTests(unittest.TestCase):
    def test_set_routing_rejects_import_paths_but_takes_builtins(self):
        from warden import server
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp, "config.json")
            cfg.write_text(json.dumps({"mcp_servers": {}, "skill_dirs": []}))
            with mock.patch.dict("os.environ", {"WARDEN_CONFIG": str(cfg), "WARDEN_HOME": tmp}):
                with self.assertRaisesRegex(ValueError, "only built-in engine names"):
                    asyncio.run(server.admin("set_routing", {"assist": True, "engine": {"name": "tests.fixtures.odd_engines:Noisy"}}))
                self.assertNotIn("engine", json.loads(cfg.read_text()).get("routing", {}))
                got = asyncio.run(server.admin("set_routing", {"assist": True, "engine": {"name": "delegate"}}))
                self.assertEqual(got["engine"]["name"], "delegate")

    def test_set_routing_replaces_a_broken_stored_engine_and_takes_null_routing(self):
        from warden import server
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp, "config.json")
            with mock.patch.dict("os.environ", {"WARDEN_CONFIG": str(cfg), "WARDEN_HOME": tmp}):
                cfg.write_text(json.dumps({"routing": {"mode": "ask", "assist": True, "engine": {"name": "model2vec", "top_k": 999}}}))
                with self.assertRaisesRegex(ValueError, "top_k.*warden engine use fuzzy"):
                    asyncio.run(server.admin("get_routing"))  # hand-edited structure still fails loudly
                got = asyncio.run(server.admin("set_routing", {"assist": True, "engine": {"name": "laya"}}))
                self.assertEqual((got["mode"], got["engine"], got["dropped"]), ("ask", {"name": "laya"}, ["top_k"]))
                with self.assertRaisesRegex(ValueError, "unknown key.*warden engine use fuzzy"):
                    asyncio.run(server.admin("set_routing", {"assist": True, "engine": {"name": "laya", "floor": 1}}))
                cfg.write_text(json.dumps({"routing": None}))
                got = asyncio.run(server.admin("set_routing", {"assist": True, "engine": {"name": "delegate"}}))
                self.assertEqual(got["engine"], {"name": "delegate"})


if __name__ == "__main__":
    unittest.main()
