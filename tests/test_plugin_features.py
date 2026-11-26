"""ClaudeEnv.plugin_features / plugin_hooks and the full vs skills-only migration modes."""
import json
import pathlib
import tempfile
import unittest

from tests.fixtures.plugin_home import add_plugin, command_hook, make_home
from warden.claude_env import ClaudeEnv
from warden.migrate import apply_migration, plan_migration, render_plan, restore
from warden.registry import Registry, add_skill_dir


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = make_home(pathlib.Path(tmp.name) / "h")
        self.env = ClaudeEnv(self.home)
        self.reg = Registry(path=pathlib.Path(tmp.name) / "cfg" / "config.json")

    def plan(self, plugins=(), skills_only=()):
        return plan_migration(self.env, self.reg, {"mcp": [], "plugins": list(plugins), "personal_skills": [],
                                                   "plugins_skills_only": list(skills_only)})


class FeatureTests(_Base):
    def test_skills_and_hooks_only(self):
        add_plugin(self.home, "ok@m", manifest={"version": "1", "description": "d"},
                   hooks=command_hook("${CLAUDE_PLUGIN_ROOT}/scripts/check.sh", "Bash"),
                   files={"scripts/check.sh": "#!/bin/sh\n", "README.md": "x"})
        self.assertEqual(self.env.plugin_features("ok@m"), {"skills", "hooks"})

    def test_blocking_features_are_named(self):
        add_plugin(self.home, "cmd@m", files={"commands/go.md": "go", ".mcp.json": "{}", "bin/tool": "x"})
        self.assertEqual(self.env.plugin_features("cmd@m"), {"skills", "commands", "mcp", "bin"})
        add_plugin(self.home, "odd@m", manifest={"network": {}}, files={"stuff/x": "1"})
        self.assertEqual(self.env.plugin_features("odd@m"), {"skills", "unknown:network", "unknown:stuff/"})
        add_plugin(self.home, "uc@m", manifest={"userConfig": {"k": {"type": "string", "title": "t",
                                                                     "description": "d"}}})
        self.assertIn("user_config", self.env.plugin_features("uc@m"))
        add_plugin(self.home, "ref@m", hooks=command_hook("run ${user_config.token}"))
        self.assertIn("user_config", self.env.plugin_features("ref@m"))

    def test_inert_dirs_pass_and_malformed_hooks_block(self):
        add_plugin(self.home, "rep@m", files={"tests/t.py": "", "docs/x.md": "", "node_modules/a": ""})
        self.assertEqual(self.env.plugin_features("rep@m"), {"skills"})
        root = add_plugin(self.home, "bad@m", files={"hooks/hooks.json": "{nope"})
        self.assertEqual(self.env.plugin_hooks("bad@m"), [])
        self.assertIn("unknown:malformed hooks", self.env.plugin_features("bad@m"))
        (root / "hooks" / "hooks.json").write_text("[]")
        self.assertIn("unknown:malformed hooks", self.env.plugin_features("bad@m"))

    def test_marketplace_entry_can_add_components(self):
        add_plugin(self.home, "mp@mk")
        mk = self.home / ".claude" / "plugins" / "marketplaces" / "mk" / ".claude-plugin"
        mk.mkdir(parents=True)
        (mk / "marketplace.json").write_text(json.dumps({"plugins": [{"name": "mp", "agents": ["./a.md"]}]}))
        self.assertIn("agents", self.env.plugin_features("mp@mk"))

    def test_dependents(self):
        add_plugin(self.home, "base@m")
        add_plugin(self.home, "top@m", manifest={"dependencies": ["base"]})
        self.assertIn("dependents", self.env.plugin_features("base@m"))

    def test_plugin_hooks_carry_the_root(self):
        root = add_plugin(self.home, "ok@m", hooks={**command_hook("a", "Bash"),
                                                    **command_hook("b", event="SessionStart")})
        hooks = self.env.plugin_hooks("ok@m")
        self.assertEqual([(h["event"], h["matcher"], h["hook"]["command"]) for h in hooks],
                         [("PreToolUse", "Bash", "a"), ("SessionStart", None, "b")])
        self.assertTrue(all(h["plugin_root"] == str(root) for h in hooks))


class ModeTests(_Base):
    def test_commands_are_refused_for_full_migration(self):
        add_plugin(self.home, "cmd@m", files={"commands/go.md": "go"})
        plan = self.plan(["cmd@m"])
        self.assertEqual(plan.disable_plugins, [])
        self.assertEqual(plan.refused, ["cmd@m: has commands: use --skills-only or keep it native"])
        self.assertIn("not fully migrated: cmd@m: has commands", render_plan(plan))

    def test_any_hook_type_is_carried(self):
        add_plugin(self.home, "web@m", hooks={"PostToolUse": [{"hooks": [{"type": "http", "url": "http://x"}]}]})
        plan = self.plan(["web@m"])
        self.assertEqual((plan.disable_plugins, plan.refused), (["web@m"], []))
        self.assertEqual(len(plan.route_hooks), 1)
        self.assertIn("+ route 1 hooks for web@m: PostToolUse", render_plan(plan))

    def test_user_config_and_dependents_are_refused(self):
        add_plugin(self.home, "uc@m", manifest={"userConfig": {}})
        add_plugin(self.home, "base@m")
        add_plugin(self.home, "top@m", manifest={"dependencies": [{"name": "base", "marketplace": "m"}]})
        plan = self.plan(["uc@m", "base@m"])
        self.assertEqual(plan.disable_plugins, [])
        self.assertEqual(len(plan.refused), 2)

    def test_project_enable_refuses(self):
        add_plugin(self.home, "ok@m")
        proj = self.home / "proj"
        (proj / ".claude").mkdir(parents=True)
        (proj / ".claude" / "settings.local.json").write_text(json.dumps({"enabledPlugins": {"ok@m": True}}))
        (self.home / ".claude.json").write_text(json.dumps({"projects": {str(proj): {}}}))
        plan = self.plan(["ok@m"])
        self.assertEqual(plan.disable_plugins, [])
        self.assertIn("settings.local.json", plan.refused[0])

    def test_home_listed_as_a_project_is_not_an_override(self):
        add_plugin(self.home, "ok@m")
        (self.home / ".claude.json").write_text(json.dumps({"projects": {str(self.home): {}}}))
        self.assertEqual(self.plan(["ok@m"]).disable_plugins, ["ok@m"])

    def test_skills_only_registers_and_keeps_the_plugin(self):
        add_plugin(self.home, "cmd@m", files={"commands/go.md": "go"})
        before = self.env.enabled_plugins()
        plan = self.plan(skills_only=["cmd@m"])
        self.assertIn("+ register plugin skills (plugin stays enabled; its skills still load in Claude Code too): "
                      "cmd@m", render_plan(plan))
        man = apply_migration(self.env, self.reg, plan, "r1", "t")
        self.assertEqual(self.env.enabled_plugins(), before)
        self.assertEqual(self.reg.skills_only_plugins, ["cmd@m"])
        self.assertEqual(man["registered"]["skills_only_plugins"], ["cmd@m"])
        self.assertTrue(any(d.endswith("skills") for d in self.reg.skill_dirs))
        self.assertTrue(restore(self.env, self.reg, "r1"))
        self.assertEqual((self.reg.skills_only_plugins, self.reg.skill_dirs), ([], []))

    def test_restore_removes_only_the_dirs_this_run_added(self):
        root = add_plugin(self.home, "a@m")
        add_plugin(self.home, "b@m")
        add_skill_dir(self.reg, str(root / "skills"))  # registered before the run
        man = apply_migration(self.env, self.reg, self.plan(skills_only=["a@m", "b@m"]), "r1", "t")
        self.assertEqual(len(man["registered"]["skill_dirs"]), 1)
        restore(self.env, self.reg, "r1")
        self.assertEqual(self.reg.skill_dirs, [str((root / "skills").resolve())])


class CliModeTests(_Base):
    def _cli(self, argv):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from warden.cli import run
        env = {"WARDEN_CONFIG": str(self.reg.path), "WARDEN_HOME": str(self.reg.path.parent)}
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = run(argv, env=env)
        return rc, out.getvalue(), err.getvalue()

    def test_skills_only_flag(self):
        add_plugin(self.home, "cmd@m", files={"commands/go.md": "go"})
        rc, out, _ = self._cli(["migrate", "--plugins", "cmd@m", "--skills-only", "--home", str(self.home)])
        self.assertEqual(rc, 0)
        self.assertIn("plugin stays enabled", out)
        rc, _, err = self._cli(["migrate", "--all", "--skills-only", "--home", str(self.home)])
        self.assertEqual(rc, 2)
        self.assertIn("--skills-only applies to --plugins only", err)


if __name__ == "__main__":
    unittest.main()
