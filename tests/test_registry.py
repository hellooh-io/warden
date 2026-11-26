import pathlib, sys, tempfile, unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from warden.registry import (Registry, load_registry, save_registry,
    add_mcp_server, add_skill_dir, remove, summary, set_auto_start,
    hooks_path, load_hooks, save_hooks)
import io, json
from unittest import mock

class RegistryTests(unittest.TestCase):
    def _reg(self, tmp):
        return Registry({}, [], [], pathlib.Path(tmp) / "config.json")

    def test_add_mcp_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._reg(tmp)
            self.assertTrue(add_mcp_server(reg, "gh", "npx", ["-y", "x"]))
            self.assertFalse(add_mcp_server(reg, "gh", "npx", ["-y", "x"]))
            self.assertEqual(reg.mcp_servers["gh"]["command"], "npx")

    def test_add_skill_dir_idempotent_by_abspath(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._reg(tmp)
            self.assertTrue(add_skill_dir(reg, tmp))
            self.assertFalse(add_skill_dir(reg, tmp))

    def test_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._reg(tmp)
            add_mcp_server(reg, "gh", "npx")
            self.assertTrue(remove(reg, "mcp", "gh"))
            self.assertFalse(remove(reg, "mcp", "gh"))

    def test_save_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._reg(tmp)
            add_mcp_server(reg, "gh", "npx", ["-y"])
            save_registry(reg)
            reg2 = load_registry(reg.path)
            self.assertEqual(reg2.mcp_servers, reg.mcp_servers)

    def test_load_missing_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = load_registry(pathlib.Path(tmp) / "nope.json")
            self.assertEqual(reg.mcp_servers, {})
            self.assertEqual(reg.auto_start, [])

    def test_set_auto_start_toggles_without_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._reg(tmp)
            self.assertTrue(set_auto_start(reg, "ponytail", True))
            self.assertFalse(set_auto_start(reg, "ponytail", True))  # already on: no change
            self.assertEqual(reg.auto_start, ["ponytail"])
            self.assertTrue(set_auto_start(reg, "ponytail", False))
            self.assertFalse(set_auto_start(reg, "ponytail", False))  # already off
            self.assertEqual(reg.auto_start, [])

    def test_auto_start_roundtrip_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._reg(tmp)
            set_auto_start(reg, "ponytail", True)
            save_registry(reg)
            reg2 = load_registry(reg.path)
            self.assertEqual(reg2.auto_start, ["ponytail"])
            self.assertEqual(summary(reg2)["auto_start"], ["ponytail"])

    def test_workflows_and_skills_only_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._reg(tmp)
            reg.workflows = {"deploy": ["build", "ship"]}
            reg.skills_only_plugins = ["p@m"]
            save_registry(reg)
            reg2 = load_registry(reg.path)
            self.assertEqual((reg2.workflows, reg2.skills_only_plugins), ({"deploy": ["build", "ship"]}, ["p@m"]))
            self.assertEqual(summary(reg2)["workflows"], {"deploy": ["build", "ship"]})

    def test_bad_workflows_block_still_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "config.json"
            p.write_text(json.dumps({"workflows": {"a": ["b"], "b": ["a"]}, "skill_dirs": ["/x"]}))
            reg = load_registry(p)
            self.assertEqual((reg.workflows, reg.skill_dirs), ({"a": ["b"], "b": ["a"]}, ["/x"]))

    def test_hooks_roundtrip_and_malformed_reads_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._reg(tmp)
            self.assertEqual(load_hooks(reg), {"hooks": [], "written": []})
            store = {"hooks": [{"plugin": "p@m", "event": "SessionStart", "matcher": None,
                                "plugin_root": "/r", "hook": {"type": "command", "command": "x"}}], "written": []}
            save_hooks(reg, store)
            self.assertEqual(load_hooks(reg), store)
            hooks_path(reg).write_text("{not json")
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(load_hooks(reg), {"hooks": [], "written": []})
            self.assertIn("malformed", err.getvalue())
