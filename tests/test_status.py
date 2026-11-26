"""`warden status`, `hide` and `unhide`: the listing the editor mods read, and the per-skill hide list."""
import io, json, pathlib, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from tests.fixtures.fake_claude_home import build_fake_claude_home
from warden.cli import run
from warden import visibility as V


def _run(args, env, home):
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        rc = run(args, env=env, home=home)
    return rc, out.getvalue()


def _by(items, kind, name):
    return next(i for i in items if i["kind"] == kind and i["name"] == name)


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        self.home = build_fake_claude_home(root / "home")
        self.env = {"WARDEN_CONFIG": str(root / "cfg" / "config.json")}

    def tearDown(self):
        self.tmp.cleanup()

    def status(self):
        rc, out = _run(["status"], self.env, self.home)
        self.assertEqual(rc, 0)
        return json.loads(out)["items"]

    def test_native_then_warden_then_hidden_then_back(self):
        items = self.status()
        self.assertEqual(_by(items, "plugin", "alpha@example-market")["state"], "native")
        self.assertEqual(_by(items, "skill", "alpha")["state"], "native")
        self.assertEqual(_by(items, "skill", "myskill")["state"], "native")
        self.assertEqual(_by(items, "mcp", "github")["state"], "native")

        rc, _ = _run(["migrate", "--plugins", "alpha@example-market", "--apply"], self.env, self.home)
        self.assertEqual(rc, 0)
        plugin = _by(self.status(), "plugin", "alpha@example-market")
        self.assertEqual(plugin["state"], "warden")
        self.assertIsNotNone(plugin["migration"])
        skill = _by(self.status(), "skill", "alpha")
        self.assertEqual((skill["state"], skill["ref"]), ("warden", "alpha:alpha"))

        self.assertEqual(_run(["hide", "alpha:alpha"], self.env, self.home)[0], 0)
        self.assertEqual(_by(self.status(), "skill", "alpha")["state"], "hidden")
        self.assertEqual(_run(["unhide", "alpha:alpha"], self.env, self.home)[0], 0)
        self.assertEqual(_by(self.status(), "skill", "alpha")["state"], "warden")

        self.assertEqual(_run(["restore", "--id", plugin["migration"]], self.env, self.home)[0], 0)
        self.assertEqual(_by(self.status(), "plugin", "alpha@example-market")["state"], "native")

    def test_workflow_marks_native_skills(self):
        self.assertEqual(_run(["workflow", "set", "myskill", "alpha:alpha"], self.env, self.home)[0], 0)
        items = self.status()
        self.assertEqual(_by(items, "skill", "alpha")["workflows"], ["myskill"])
        self.assertFalse(_by(items, "skill", "alpha")["in_menu"])
        self.assertTrue(_by(items, "skill", "myskill")["in_menu"])
        self.assertEqual(_run(["menu", "show", "alpha:alpha"], self.env, self.home)[0], 0)
        self.assertTrue(_by(self.status(), "skill", "alpha")["in_menu"])
        self.assertEqual(_run(["menu", "reset", "alpha:alpha"], self.env, self.home)[0], 0)
        self.assertFalse(_by(self.status(), "skill", "alpha")["in_menu"])
        self.assertEqual(_by(items, "skill", "myskill")["children"], ["alpha:alpha"])
        self.assertEqual(_by(items, "skill", "myskill")["runs"], "all")
        self.assertEqual(_run(["workflow", "kind", "myskill", "router"], self.env, self.home)[0], 0)
        self.assertEqual(_by(self.status(), "skill", "myskill")["runs"], "one")
        self.assertEqual(_by(items, "skill", "alpha")["state"], "native")

    def test_suggest_finds_a_skill_that_names_others(self):
        sk = self.home / ".claude" / "skills" / "router"
        sk.mkdir(parents=True)
        (sk / "SKILL.md").write_text("---\nname: router\ndescription: routes\n---\nRun `alpha:alpha` or /myskill.")
        out = io.StringIO()
        with redirect_stdout(out):
            run(["workflow", "suggest"], env={**self.env, "HOME": str(self.home)}, home=self.home)
        found = {f["workflow"]: f["steps"] for f in json.loads(out.getvalue())["suggestions"]}
        self.assertEqual(found.get("router"), ["alpha:alpha", "myskill"])

    def test_folded_description_is_read_whole(self):
        from warden.catalog import _parse_frontmatter
        meta = _parse_frontmatter("---\nname: a\ndescription: >\n  Whole-repo audit.\n  Ranked.\n---\nBody")
        self.assertEqual(meta["description"], "Whole-repo audit. Ranked.")

    def test_menu_writes_and_removes_its_own_line(self):
        md = next((self.home / ".claude" / "plugins" / "cache" / "example-market" / "alpha" / "abc123").glob("skills/alpha/SKILL.md"))
        self.assertEqual(_run(["workflow", "set", "myskill", "alpha:alpha"], self.env, self.home)[0], 0)
        self.assertIn("user-invocable: false  # warden", md.read_text())
        self.assertTrue(md.read_text().endswith("---\nBody"))
        self.assertEqual(_run(["menu", "show", "alpha:alpha"], self.env, self.home)[0], 0)
        self.assertNotIn("user-invocable", md.read_text())
        self.assertEqual(md.read_text(), "---\nname: alpha\ndescription: does alpha things\n---\nBody")

    def test_hide_refuses_an_unknown_skill(self):
        self.assertEqual(_run(["hide", "nope"], self.env, self.home)[0], 2)

    def test_visible_drops_hidden_names(self):
        cat = [{"type": "skill", "name": "a", "path": "/x/a/SKILL.md"},
               {"type": "skill", "name": "b", "path": "/x/b/SKILL.md"}, {"type": "tool", "name": "t"}]
        self.assertEqual([e["name"] for e in V.visible(cat, {}, ["a"])], ["b", "t"])


if __name__ == "__main__":
    unittest.main()
