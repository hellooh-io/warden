"""The warden import wizard, driven with a monkeypatched input against a fake home."""
import io
import json
import pathlib
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from tests.fixtures.plugin_home import add_plugin, command_hook, make_home
from warden import registry as R
from warden.cli import run
from warden.importer import suggest_workflows


def _skill(root, name, body):
    d = pathlib.Path(root) / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name} it\n---\n{body}\n")


class ImportWizardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.home = make_home(self.tmp / "h")
        add_plugin(self.home, "lint@m", skills=("lint",), hooks=command_hook("${CLAUDE_PLUGIN_ROOT}/l.sh", "Bash"))
        add_plugin(self.home, "tasks@m", skills=("tasks",), files={"commands/t.md": "t"})
        add_plugin(self.home, "web@m", skills=("web",),
                   hooks={"PostToolUse": [{"hooks": [{"type": "http", "url": "http://localhost:1"}]}]})
        sk = self.home / ".claude" / "skills"
        _skill(sk, "deploy", "Run `build`, then `ship`.")
        _skill(sk, "build", "Compile the release.")
        _skill(sk, "ship", "Push it once you build it.")  # a bare-word mention
        self.cfg = self.tmp / "cfg" / "config.json"
        self.env = {"WARDEN_CONFIG": str(self.cfg), "WARDEN_HOME": str(self.cfg.parent)}
        self.ids = iter(f"run{i}" for i in range(10))

    def _wizard(self, answers):
        replies = iter(answers)
        prompts = []

        def fake_input(text):
            prompts.append(text)
            try:
                return next(replies)
            except StopIteration:
                raise EOFError
        out = io.StringIO()
        with mock.patch("builtins.input", fake_input), redirect_stdout(out):
            rc = run(["import", "--home", str(self.home)], env=self.env, now=lambda: (next(self.ids), "t"))
        return rc, out.getvalue(), prompts

    def test_defaults_gate_full_migration_and_one_run(self):
        # lint, tasks, web, then build, deploy, ship: all defaults; apply; accept deploy; no cleanup.
        rc, out, prompts = self._wizard(["", "", "", "", "", "", "y", "y"])
        self.assertEqual(rc, 0)
        self.assertIn("lint@m: [f]ull / [s]kills-only / [k]eep native? [f]: ", prompts)
        self.assertIn("tasks@m: [s]kills-only / [k]eep native? [s]: ", prompts)  # full not offered
        self.assertIn("web@m: [f]ull / [s]kills-only / [k]eep native? [f]: ", prompts)  # any hook type is carried
        self.assertIn("tasks@m has commands", out)
        reg = R.load_registry(self.cfg)
        self.assertEqual(len(reg.migrations), 1)  # one restore id per wizard run
        self.assertEqual(reg.skills_only_plugins, ["tasks@m"])
        settings = json.loads((self.home / ".claude" / "settings.json").read_text())
        self.assertEqual(settings["enabledPlugins"], {"lint@m": False, "tasks@m": True, "web@m": False})
        self.assertIn("l.sh", json.dumps(settings["hooks"]["PreToolUse"]))
        self.assertIn("PostToolUse", settings["hooks"])
        self.assertEqual(reg.workflows, {"deploy": ["build", "ship"]})
        self.assertNotIn("ship wraps", out)  # bare words never count

    def test_suggestions_save_only_on_yes(self):
        rc, out, _ = self._wizard(["k", "k", "k", "m", "m", "m", "y", "n"])
        self.assertIn("deploy wraps: build, ship", out)
        self.assertEqual(R.load_registry(self.cfg).workflows, {})

    def test_declining_the_migration_writes_nothing(self):
        before = (self.home / ".claude" / "settings.json").read_text()
        self._wizard(["", "", "", "", "", "", "n"])
        self.assertEqual((self.home / ".claude" / "settings.json").read_text(), before)
        self.assertEqual(R.load_registry(self.cfg).migrations, [])

    def test_a_different_same_name_skill_is_still_offered(self):
        other = self.tmp / "other"
        _skill(other, "build", "A different build.")
        self.cfg.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.write_text(json.dumps({"skill_dirs": [str(other)]}))
        _, out, prompts = self._wizard(["k", "k", "k"])
        self.assertIn("build: [m]ove / [k]eep? [m]: ", prompts)

    def test_a_cycle_is_skipped(self):
        skills = [{"type": "skill", "name": "a", "path": "/a", "content": "use `b`"},
                  {"type": "skill", "name": "b", "path": "/b", "content": "use `a`"}]
        self.assertEqual(suggest_workflows(skills), {"a": ["b"], "b": ["a"]})
        sk = self.home / ".claude" / "skills"
        (sk / "build" / "SKILL.md").write_text("---\nname: build\ndescription: b\n---\nthen `deploy`\n")
        rc, out, _ = self._wizard(["k", "k", "k", "m", "m", "m", "y", "y", "y"])
        self.assertIn("skipped: workflows has a cycle", out)
        self.assertEqual(len(R.load_registry(self.cfg).workflows), 1)

    def test_marked_mentions(self):
        skills = [{"type": "skill", "name": n, "path": f"/c/mkt/p/1/skills/{n}/SKILL.md", "content": c}
                  for n, c in (("deploy", "run p:build then /ship, see `notes`"), ("build", ""), ("ship", ""))]
        self.assertEqual(suggest_workflows(skills), {"deploy": ["p:build", "ship"]})


if __name__ == "__main__":
    unittest.main()
