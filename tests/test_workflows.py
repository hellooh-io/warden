"""Workflows in the server (search, route, use_skill, admin) and the CLI."""
import asyncio
import io
import json
import os
import pathlib
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from warden.cli import run

try:
    import mcp  # noqa: F401
    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False


def _write_skill(root, rel, name, description):
    d = pathlib.Path(root, rel)
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\nBody of {name}.\n")
    return str(d / "SKILL.md")


class _Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.cfg = self.root / "cfg" / "config.json"
        self.env = {"WARDEN_CONFIG": str(self.cfg), "WARDEN_HOME": str(self.cfg.parent)}
        self.skills = self.root / "skills"
        _write_skill(self.skills, "deploy", "deploy", "Deploy the release. Wraps the steps.")
        _write_skill(self.skills, "build", "build", "Build the release artifacts")
        _write_skill(self.skills, "ship", "ship", "Ship the release to production")
        _write_skill(self.skills, "notify", "notify", "Notify the team about the release")
        self.pa = _write_skill(self.root / "cache" / "mkt" / "pa" / "1.0" / "skills", "build", "build",
                               "Build the release with pa")
        self._write({"skill_dirs": [str(self.skills), str(self.root / "cache")]})

    def _write(self, data):
        self.cfg.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.write_text(json.dumps(data))

    def _cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = run(argv, env=self.env)
        return rc, out.getvalue(), err.getvalue()


@unittest.skipUnless(HAVE_MCP, "requires the `mcp` package")
class ServerWorkflowTests(_Home):
    def setUp(self):
        super().setUp()
        import warden.server as server
        from warden.catalog import load_skills
        self.server = server
        patcher = mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        skills_snap, catalog_snap = list(server.SKILLS), list(server.CATALOG)

        def restore():
            server.SKILLS[:] = skills_snap
            server.CATALOG[:] = catalog_snap
        self.addCleanup(restore)
        skills = load_skills([str(self.skills), str(self.root / "cache")])
        tool = {"type": "tool", "server": "ci", "name": "build", "description": "Build the release on ci"}
        server.SKILLS[:] = skills
        server.CATALOG[:] = [tool] + skills

    def _set(self, workflows):
        return asyncio.run(self.server.admin("set_workflows", {"workflows": workflows}))

    def test_search_shows_the_workflow_and_no_child(self):
        self._set({"deploy": ["build", "ship"], "ship": ["notify"]})
        hits = self.server.search("release", limit=20)
        skills = {h["name"] for h in hits if h["type"] == "skill"}
        self.assertIn("deploy", skills)
        self.assertFalse(skills & {"ship", "notify"})
        self.assertIn("ci", {h.get("server") for h in hits})  # a tool named build stays visible

    def test_route_never_returns_a_hidden_skill(self):
        self._write({"skill_dirs": [str(self.skills)], "workflows": {"deploy": ["ship", "notify"]},
                     "routing": {"priority_order": ["ship"], "rules": [{"when": {"extension": ["py"]},
                                                                         "prefer": ["notify"]}]}})
        got = self.server.route("ship notify the release", {"extension": "py"}, "ask")
        names = {c["name"] for c in got["candidates"]}
        self.assertFalse(names & {"ship", "notify"})

    def test_use_skill_loads_children_and_lists_a_workflows_steps(self):
        self._set({"deploy": ["build", "ship"], "ship": ["notify"]})
        self.assertIn("Body of ship.", self.server.use_skill("ship"))
        text = self.server.use_skill("deploy")
        self.assertIn("This workflow uses (hidden from search; load with use_skill):", text)
        self.assertIn("- build: Build the release artifacts", text)
        self.assertIn("- ship: Ship the release to production", text)
        self.assertNotIn("notify", text)  # one level per load
        self.assertIn("- notify:", self.server.use_skill("ship"))

    def test_use_skill_resolves_plugin_names(self):
        self.assertIn("Build the release with pa", self.server.use_skill("pa:build"))

    def test_plugin_child_hides_only_that_plugins_skill(self):
        self._set({"deploy": ["pa:build"]})
        paths = {h.get("path") for h in self.server.search("build", limit=20)}
        self.assertNotIn(self.pa, paths)
        self.assertIn(str(self.skills / "build" / "SKILL.md"), paths)

    def test_set_workflows_rejects_a_cycle(self):
        with self.assertRaisesRegex(ValueError, "cycle"):
            self._set({"deploy": ["ship"], "ship": ["deploy"]})

    def test_a_workflow_saved_after_startup_changes_the_next_search(self):
        self.assertIn("ship", {h["name"] for h in self.server.search("ship")})
        self.assertEqual(self._cli(["workflow", "set", "deploy", "ship"])[0], 0)
        self.assertNotIn("ship", {h["name"] for h in self.server.search("ship")})

    def test_a_bad_block_warns_and_hides_nothing(self):
        self._write({"skill_dirs": [], "workflows": {"a": ["b"], "b": ["a"]}})
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertIn("ship", {h["name"] for h in self.server.search("ship")})

    def test_admin_list_shows_the_block(self):
        self._set({"deploy": ["build"]})
        self.assertEqual(asyncio.run(self.server.admin("list"))["workflows"], {"deploy": ["build"]})


class CliWorkflowTests(_Home):
    def test_set_remove_and_list(self):
        self.assertEqual(self._cli(["workflow", "set", "deploy", "build", "ship"])[0], 0)
        listing = json.loads(self._cli(["list"])[1])
        self.assertEqual(listing["workflows"], {"deploy": ["build", "ship"]})
        self.assertEqual(listing["hidden"], 2)
        self.assertEqual(self._cli(["workflow", "remove", "deploy"])[0], 0)
        self.assertEqual(json.loads(self.cfg.read_text())["workflows"], {})

    def test_cycle_is_rejected_with_one_line(self):
        self._cli(["workflow", "set", "deploy", "ship"])
        rc, _, err = self._cli(["workflow", "set", "ship", "deploy"])
        self.assertEqual(rc, 2)
        self.assertEqual(err.count("\n"), 1)
        self.assertIn("cycle", err)

    def test_list_flags_a_cycle_only_visible_through_a_plugin_name(self):
        self._write({"skill_dirs": [str(self.root / "cache")], "workflows": {"deploy": ["pa:build"],
                                                                            "build": ["deploy"]}})
        _write_skill(self.root / "cache", "deploy", "deploy", "d")
        listing = json.loads(self._cli(["list"])[1])
        self.assertIn("cycle", listing["workflows_error"])
        self.assertEqual(listing["hidden"], 0)

    def test_remove_works_on_a_hand_edited_bad_block(self):
        self._write({"workflows": {"a": ["b"], "b": ["a"]}})
        self.assertEqual(self._cli(["workflow", "remove", "a"])[0], 0)
        self.assertEqual(json.loads(self.cfg.read_text())["workflows"], {"b": ["a"]})
        rc, _, err = self._cli(["workflow", "set", "c", "d"])
        self.assertEqual(rc, 0, err)


if __name__ == "__main__":
    unittest.main()
