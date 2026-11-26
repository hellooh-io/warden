"""warden-managed hook copies: copy_entry, sync_hooks, and apply/restore around them."""
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from tests.fixtures.plugin_home import add_plugin, command_hook, make_home
from warden import hooks as H
from warden import registry as R
from warden.claude_env import ClaudeEnv
from warden.migrate import apply_migration, plan_migration, restore


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.home = make_home(self.tmp / "h")
        self.env = ClaudeEnv(self.home)
        self.reg = R.Registry(path=self.tmp / "cfg" / "config.json")

    def settings(self):
        return json.loads(self.env.settings.read_text())

    def migrate(self, *keys, run_id="r1"):
        plan = plan_migration(self.env, self.reg, {"mcp": [], "plugins": list(keys), "personal_skills": []})
        self.assertEqual(plan.refused, [])
        return apply_migration(self.env, self.reg, plan, run_id, "t")


class CopyTests(_Base):
    def test_copy_expands_and_prefixes_command_hooks_only(self):
        rec = {"plugin": "p@m", "plugin_root": "/r oot", "event": "PreToolUse", "matcher": "Bash",
               "hook": {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/x.sh ${CLAUDE_PLUGIN_DATA}/f",
                        "timeout": 5}}
        got = H.copy_entry(rec, self.home)
        data = str(self.home / ".claude" / "plugins" / "data" / "p-m")
        self.assertEqual(got["hook"], {"type": "command", "timeout": 5, "command":
                                       f"export CLAUDE_PLUGIN_ROOT='/r oot' CLAUDE_PLUGIN_DATA={data}; /r oot/x.sh {data}/f"})
        self.assertEqual(rec["hook"]["command"], "${CLAUDE_PLUGIN_ROOT}/x.sh ${CLAUDE_PLUGIN_DATA}/f")  # not mutated
        for hook in ({"type": "http", "url": "http://h/${CLAUDE_PLUGIN_ROOT}", "headers": {"a": "b"}},
                     {"type": "prompt", "prompt": "check it"}):
            with self.subTest(hook=hook["type"]):
                got = H.copy_entry({**rec, "hook": hook}, self.home)["hook"]
                self.assertEqual(got, json.loads(json.dumps(hook).replace("${CLAUDE_PLUGIN_ROOT}", "/r oot")))

    def test_shell_runs_the_copy_with_the_plugin_root(self):
        root = self.tmp / "plug root"
        root.mkdir()
        (root / "show.sh").write_text('#!/bin/sh\necho "root=$CLAUDE_PLUGIN_ROOT"\n')
        (root / "show.sh").chmod(0o755)
        rec = {"plugin": "p@m", "plugin_root": str(root), "event": "SessionStart", "matcher": None,
               "hook": {"type": "command", "command": '"${CLAUDE_PLUGIN_ROOT}/show.sh"; echo "own=$CLAUDE_PLUGIN_ROOT"'}}
        cmd = H.copy_entry(rec, self.home)["hook"]["command"]
        out = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, f"root={root}\nown={root}\n")


class SyncTests(_Base):
    def _store(self, *commands):
        return {"hooks": [{"plugin": "p@m", "plugin_root": "/r", "event": "PreToolUse", "matcher": "Bash",
                           "hook": {"type": "command", "command": c}} for c in commands], "written": []}

    def test_sync_is_idempotent(self):
        s1 = H.sync_hooks(self.env, self._store("a", "b"), None, "r")
        first = self.settings()
        s2 = H.sync_hooks(self.env, s1, None, "r")
        self.assertEqual(self.settings(), first)
        self.assertEqual(s1["written"], s2["written"])
        self.assertEqual(len(first["hooks"]["PreToolUse"]), 2)  # one group per copy

    def test_sync_never_removes_a_user_entry(self):
        synced = H.sync_hooks(self.env, self._store("a"), None, "r")
        copy = synced["written"][0]["hook"]
        near = dict(copy, command=copy["command"] + " ")  # one character different
        d = self.settings()
        d["hooks"]["PreToolUse"].append({"matcher": "Bash", "hooks": [near]})
        d["hooks"]["Stop"] = [{"hooks": [{"type": "command", "command": "mine"}]}]
        self.env.settings.write_text(json.dumps(d))
        H.sync_hooks(self.env, {"hooks": [], "written": synced["written"]}, None, "r")
        self.assertEqual(self.settings()["hooks"], {"PreToolUse": [{"matcher": "Bash", "hooks": [near]}],
                                                    "Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]})


class StrictStoreTests(_Base):
    def test_a_malformed_hooks_json_stops_a_migration(self):
        add_plugin(self.home, "a@m", hooks=command_hook("a", "Bash"))
        R.hooks_path(self.reg).parent.mkdir(parents=True)
        R.hooks_path(self.reg).write_text("{oops")
        before = self.settings()
        with self.assertRaisesRegex(ValueError, "malformed"):
            self.migrate("a@m")
        self.assertEqual(self.settings(), before)


class StrictRestoreTests(_Base):
    def test_restore_with_a_malformed_hooks_json_changes_nothing(self):
        add_plugin(self.home, "a@m", hooks=command_hook("a", "Bash"))
        self.migrate("a@m")
        after = self.settings()
        R.hooks_path(self.reg).write_text("{oops")
        with self.assertRaisesRegex(ValueError, "malformed"):
            restore(self.env, self.reg, "r1")
        self.assertEqual(self.settings(), after)  # plugin still disabled, copies still there
        self.assertEqual([m["id"] for m in self.reg.migrations], ["r1"])

    def test_cli_reports_it_in_one_line(self):
        import io
        from contextlib import redirect_stderr
        from warden.cli import run
        add_plugin(self.home, "a@m", hooks=command_hook("a", "Bash"))
        R.save_registry(self.reg)
        R.hooks_path(self.reg).write_text("{oops")
        err = io.StringIO()
        with redirect_stderr(err):
            rc = run(["migrate", "--plugins", "a@m", "--apply", "--home", str(self.home)],
                     env={"WARDEN_CONFIG": str(self.reg.path), "WARDEN_HOME": str(self.reg.path.parent)})
        self.assertEqual(rc, 2)
        self.assertNotIn("Traceback", err.getvalue())
        self.assertIn("malformed", err.getvalue())


class ApplyRestoreTests(_Base):
    def test_round_trip_and_out_of_order_restores(self):
        add_plugin(self.home, "a@m", skills=("sa",), hooks=command_hook("${CLAUDE_PLUGIN_ROOT}/a.sh", "Bash"))
        add_plugin(self.home, "b@m", skills=("sb",), hooks=command_hook("b", event="SessionStart"))
        before = self.settings()
        self.migrate("a@m", run_id="r1")
        self.migrate("b@m", run_id="r2")
        d = self.settings()
        self.assertEqual((d["enabledPlugins"]["a@m"], d["enabledPlugins"]["b@m"]), (False, False))
        self.assertIn("a.sh", d["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
        self.assertIn("SessionStart", d["hooks"])
        self.assertTrue(restore(self.env, self.reg, "r1"))  # A while B stays migrated
        d = self.settings()
        self.assertNotIn("PreToolUse", d["hooks"])
        self.assertIn("SessionStart", d["hooks"])
        self.assertEqual([h["plugin"] for h in R.load_hooks(self.reg)["hooks"]], ["b@m"])
        self.assertTrue(restore(self.env, self.reg, "r2"))
        self.assertEqual(self.settings(), before)
        self.assertEqual(R.load_hooks(self.reg), {"hooks": [], "written": []})

    def test_failure_partway_restores_every_file(self):
        add_plugin(self.home, "a@m", hooks=command_hook("a", "Bash"))
        R.save_registry(self.reg)
        before = (self.reg.path.read_text(), self.settings(), R.hooks_path(self.reg).exists())
        with mock.patch("warden.registry.save_registry", side_effect=OSError("disk full")), \
                self.assertRaises(OSError):
            self.migrate("a@m")
        self.assertEqual((self.reg.path.read_text(), self.settings(), R.hooks_path(self.reg).exists()), before)
        self.assertEqual(self.reg.migrations, [])

    def test_list_shows_managed_hooks(self):
        import io
        from contextlib import redirect_stdout
        from warden.cli import run
        add_plugin(self.home, "a@m", hooks={**command_hook("a", "Bash"), **command_hook("b", event="Stop")})
        self.migrate("a@m")
        out = io.StringIO()
        with redirect_stdout(out):
            run(["list"], env={"WARDEN_CONFIG": str(self.reg.path), "WARDEN_HOME": str(self.reg.path.parent)})
        self.assertEqual(json.loads(out.getvalue())["managed_hooks"], {"a@m": 2})


if __name__ == "__main__":
    unittest.main()
