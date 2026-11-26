"""warden cleanup: one finding per type in report mode, and the applies."""
import io
import json
import pathlib
import tempfile
import unittest
from contextlib import redirect_stdout

from tests.fixtures.plugin_home import add_plugin, command_hook, make_home
from warden import cleanup as C
from warden import registry as R
from warden.catalog import load_skills
from warden.claude_env import ClaudeEnv
from warden.migrate import apply_migration, plan_migration, restore


def _skill(root, name):
    d = pathlib.Path(root) / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name}\n---\nbody")
    return d


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.home = make_home(self.tmp / "h")
        self.env = ClaudeEnv(self.home)
        self.reg = R.Registry(path=self.tmp / "cfg" / "config.json")

    def issues(self, keep=5):
        return C.find_issues(self.reg, self.env, load_skills(self.reg.skill_dirs), R.load_hooks(self.reg), keep)

    def kinds(self, keep=5):
        return [i["kind"] for i in self.issues(keep)]

    def migrate(self, *keys, run_id="r1"):
        plan = plan_migration(self.env, self.reg, {"mcp": [], "plugins": list(keys), "personal_skills": []})
        return apply_migration(self.env, self.reg, plan, run_id, "t")


class ReportTests(_Base):
    def test_stale_entries(self):
        own = self.tmp / "own"
        _skill(own, "deploy")
        self.reg.skill_dirs = [str(own), str(self.tmp / "gone")]
        self.reg.workflows = {"deploy": ["nope"]}
        self.reg.auto_start = ["missing"]
        self.assertEqual(self.kinds(), ["missing_dir", "missing_workflow_name", "missing_auto_start"])

    def test_repoint_after_a_plugin_update(self):
        add_plugin(self.home, "a@m", hooks=command_hook("x", "Bash"))
        self.migrate("a@m")
        add_plugin(self.home, "a@m", version="2.0.0", hooks=command_hook("x", "Bash"))  # the update
        self.assertEqual(sorted(self.kinds()), ["repoint_dir", "repoint_hooks"])

    def test_missing_hook_root(self):
        R.save_hooks(self.reg, {"hooks": [{"plugin": "gone@m", "plugin_root": str(self.tmp / "nope"),
                                           "event": "Stop", "matcher": None, "hook": {"command": "x"}}],
                                "written": []})
        self.assertEqual(self.kinds(), ["missing_hook_root"])

    def test_duplicates(self):
        a, b = self.tmp / "a", self.tmp / "b"
        _skill(a, "build"); _skill(a, "ship"); _skill(b, "build")
        self.reg.skill_dirs = [str(a), str(b)]
        got = self.issues()
        self.assertEqual([i["kind"] for i in got], ["duplicate", "removable_dir"])
        self.assertEqual(got[1]["dir"], str(b))
        (b / "build" / "SKILL.md").write_text("---\nname: build\ndescription: other\n---\nanother build")
        self.assertEqual(self.kinds(), ["duplicate"])  # same name, different skill: report only

    def test_native_leftovers_and_skills_only_never_flagged(self):
        _skill(self.env.skills_dir, "deploy")
        own = self.tmp / "own"
        _skill(own, "deploy")
        self.reg.skill_dirs = [str(own)]
        self.assertEqual(self.kinds(), ["native_copy"])
        (self.env.skills_dir / "deploy" / "SKILL.md").write_text("---\nname: deploy\n---\nmine, different")
        self.assertEqual(self.kinds(), [])  # a different skill with the same name is never moved
        root = add_plugin(self.home, "p@m")
        self.reg.skill_dirs.append(str(root / "skills"))
        self.assertIn("native_plugin", self.kinds())
        self.reg.skills_only_plugins = ["p@m"]
        self.assertNotIn("native_plugin", self.kinds())

    def test_old_backups(self):
        bdir = C.backup_dir(self.reg)
        bdir.mkdir(parents=True)
        (bdir / "settings.json.bak-zzz").write_text("{}")
        self.reg.migrations = [{"id": f"m{i}", "backups": {}, "claude_actions": []} for i in range(3)]
        got = self.issues(keep=2)
        self.assertEqual([i["kind"] for i in got], ["orphan_backup", "old_manifest"])
        self.assertEqual(got[1]["id"], "m0")


class ApplyTests(_Base):
    def test_repoint_keeps_restore_working(self):
        add_plugin(self.home, "a@m", hooks=command_hook("${CLAUDE_PLUGIN_ROOT}/x.sh", "Bash"))
        before = json.loads(self.env.settings.read_text())
        self.migrate("a@m")
        new = add_plugin(self.home, "a@m", version="2.0.0", hooks=command_hook("x", "Bash"))
        C.apply_group("stale", self.reg, self.env, self.issues(), "c1")
        self.assertEqual(self.reg.skill_dirs, [str((new / "skills").resolve())])
        self.assertEqual(self.reg.migrations[0]["registered"]["skill_dirs"], [str((new / "skills").resolve())])
        self.assertIn(str(new), json.dumps(json.loads(self.env.settings.read_text())["hooks"]))
        self.assertTrue(restore(self.env, self.reg, "r1"))
        self.assertEqual(self.reg.skill_dirs, [])
        before["enabledPlugins"]["a@m"] = True
        self.assertEqual(json.loads(self.env.settings.read_text())["enabledPlugins"], before["enabledPlugins"])
        self.assertNotIn("hooks", json.loads(self.env.settings.read_text()))

    def test_stale_fixes_survive_a_malformed_hooks_json(self):
        self.reg.skill_dirs = [str(self.tmp / "gone")]
        R.save_registry(self.reg)
        R.hooks_path(self.reg).write_text("{oops")
        C.apply_group("stale", self.reg, self.env, self.issues(), "c1")
        self.assertEqual(R.load_registry(self.reg.path).skill_dirs, [])

    def test_native_copy_move_restores(self):
        _skill(self.env.skills_dir, "deploy")
        own = self.tmp / "own"
        _skill(own, "deploy")
        self.reg.skill_dirs = [str(own)]
        C.apply_group("native", self.reg, self.env, self.issues(), "c1")
        self.assertFalse((self.env.skills_dir / "deploy").exists())
        self.assertEqual(self.kinds(), [])  # the moved copy is a referenced backup, not an orphan
        self.assertTrue(restore(self.env, self.reg, "c1"))
        self.assertTrue((self.env.skills_dir / "deploy" / "SKILL.md").exists())

    def test_full_migration_offer_refuses_a_plugin_with_commands(self):
        root = add_plugin(self.home, "cmd@m", files={"commands/go.md": "go"})
        self.reg.skill_dirs = [str(root / "skills")]
        done = C.apply_group("native", self.reg, self.env, self.issues(), "c1")
        self.assertEqual(done, ["not fully migrated: cmd@m: has commands: use --skills-only or keep it native",
                                "recorded as skills-only (plugin stays enabled): cmd@m "
                                "(undo with: warden restore --id c1k)"])
        self.assertTrue(self.env.enabled_plugins()["cmd@m"])
        self.assertNotIn("native_plugin", self.kinds())  # not flagged again
        self.assertTrue(restore(self.env, self.reg, "c1k"))  # and restorable
        self.assertEqual(self.reg.skills_only_plugins, [])
        self.assertEqual(self.reg.skill_dirs, [str(root / "skills")])  # registered before; kept

    def _cli(self, argv, answers):
        from warden.cli import build_parser, _run_cleanup
        args = build_parser().parse_args(["cleanup"] + argv)
        replies = iter(answers)
        out = io.StringIO()
        with redirect_stdout(out):
            _run_cleanup(args, self.reg, self.env, lambda: ("x1", "t"), ask=lambda *a: next(replies))
        return out.getvalue()

    def test_keep_deletes_only_beyond_n_and_only_after_yes(self):
        bdir = C.backup_dir(self.reg)
        bdir.mkdir(parents=True)
        for i in range(3):
            (bdir / f"settings.json.bak-m{i}").write_text("{}")
        self.reg.migrations = [{"id": f"m{i}", "backups": {"s": str(bdir / f"settings.json.bak-m{i}")},
                                "claude_actions": []} for i in range(3)]
        R.save_registry(self.reg)
        self.assertIn("skipped backups", self._cli(["--apply", "--keep", "2"], ["n"]))
        self.assertEqual(len(self.reg.migrations), 3)
        self.assertEqual(len(list(bdir.iterdir())), 3)
        out = self._cli(["--apply", "--keep", "2"], ["y"])
        self.assertIn("dropped migration m0", out)
        self.assertEqual([m["id"] for m in self.reg.migrations], ["m1", "m2"])
        self.assertEqual(sorted(p.name for p in bdir.iterdir()), ["settings.json.bak-m1", "settings.json.bak-m2"])

    def test_report_mode_changes_nothing(self):
        self.reg.skill_dirs = [str(self.tmp / "gone")]
        out = self._cli([], [])
        self.assertIn("stale:", out)
        self.assertEqual(self.reg.skill_dirs, [str(self.tmp / "gone")])


if __name__ == "__main__":
    unittest.main()
