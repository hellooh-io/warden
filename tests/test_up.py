"""`warden up` / allow / lock / down for Claude Code, against a fake home and a fake `claude` runner."""
import io, json, pathlib, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from tests.fixtures.fake_claude_home import build_fake_claude_home
from warden.cli import run

TOML = """
[marketplaces]
example-market = "owner/example-market"

[plugins."alpha@example-market"]
group = "required"
state = "warden"

[plugins."gamma@example-market"]
state = "native"

[mcp.search]
command = "srv"
args = ["--x"]

[skills."myskill"]
menu = false

[agents]
targets = ["claude-code"]

[agents."claude-code"]
hide_plugin_steps = true
"""


class FakeClaude:
    """Answers `claude plugin ...` the way the real one changes its files."""
    def __init__(self, home):
        self.home, self.calls = home, []

    def __call__(self, argv, cwd=None):
        self.calls.append(argv)
        ip = self.home / ".claude" / "plugins" / "installed_plugins.json"
        if argv[:3] == ["claude", "plugin", "install"]:
            key = argv[3]
            d = json.loads(ip.read_text())
            d["plugins"].setdefault(key, []).append({"scope": "local", "projectPath": cwd, "version": "1.0.0",
                                                     "gitCommitSha": "c0ffee" * 6,
                                                     "installPath": str(self.home / "cache" / key / "1.0.0")})
            ip.write_text(json.dumps(d))
            local = pathlib.Path(cwd) / ".claude" / "settings.local.json"
            local.parent.mkdir(exist_ok=True)
            s = json.loads(local.read_text()) if local.exists() else {}
            s.setdefault("enabledPlugins", {})[key] = True
            local.write_text(json.dumps(s))
        if argv[:4] == ["claude", "plugin", "marketplace", "add"]:
            km = self.home / ".claude" / "plugins" / "known_marketplaces.json"
            km.write_text(json.dumps({"example-market": {"source": {"repo": argv[4]}}}))
        return 0, "ok"


class UpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self.tmp.name).resolve()
        self.home = build_fake_claude_home(base / "home")
        hooks = self.home / ".claude" / "plugins" / "cache" / "example-market" / "alpha" / "abc123" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/x.sh"}]}]}}))
        self.repo = base / "repo"
        (self.repo / ".warden").mkdir(parents=True)
        (self.repo / ".git" / "info").mkdir(parents=True)
        (self.repo / ".warden" / "warden.toml").write_text(TOML)
        self.env = {"WARDEN_CONFIG": str(base / "cfg" / "config.json")}
        self.claude = FakeClaude(self.home)
        lead = self.home / ".claude" / "plugins" / "cache" / "other-market" / "beta" / "2.0.0" / "skills" / "lead"
        lead.mkdir(parents=True)
        (lead / "SKILL.md").write_text("---\nname: lead\ndescription: leads\n---\nRun beta.")
        (self.repo / ".warden" / "workflows").mkdir()
        (self.repo / ".warden" / "workflows" / "lead.toml").write_text('skill = "beta:lead"\nsteps = ["beta:beta"]\n')

    def tearDown(self):
        self.tmp.cleanup()

    def w(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            rc = run(list(argv), env=self.env, home=self.home, cwd=self.repo, runner=self.claude)
        return rc, out.getvalue()

    def local(self):
        return json.loads((self.repo / ".claude" / "settings.local.json").read_text())

    def project_mcp(self):
        d = json.loads((self.home / ".claude.json").read_text())
        return d.get("projects", {}).get(str(self.repo), {}).get("mcpServers", {})

    def test_untrusted_up_writes_nothing(self):
        rc, out = self.w("up")
        self.assertEqual(rc, 3)
        self.assertIn("install gamma@example-market", out)
        self.assertFalse((self.repo / ".claude").exists())
        self.assertEqual(self.claude.calls, [])

    def test_up_then_up_again_then_down(self):
        self.assertEqual(self.w("allow")[0], 0)
        rc, out = self.w("up")
        self.assertEqual(rc, 0, out)
        self.assertIn(["claude", "plugin", "marketplace", "add", "owner/example-market", "--scope", "local"], self.claude.calls)
        self.assertIn(["claude", "plugin", "install", "gamma@example-market", "--scope", "local"], self.claude.calls)
        local = self.local()
        self.assertEqual(local["enabledPlugins"], {"gamma@example-market": True, "alpha@example-market": False})
        self.assertIn("x.sh", json.dumps(local["hooks"]["PreToolUse"]))
        self.assertIn("menu apply", json.dumps(local["hooks"]["SessionStart"]))
        self.assertEqual(self.project_mcp()["search"], {"command": "srv", "args": ["--x"], "env": {}})
        self.assertEqual(self.project_mcp()["warden"]["env"]["WARDEN_REPO"], str(self.repo))
        md = self.home / ".claude" / "skills" / "myskill" / "SKILL.md"
        self.assertIn("user-invocable: false", md.read_text())
        self.assertIn(".claude/settings.local.json", (self.repo / ".git" / "info" / "exclude").read_text())
        # A native plugin's workflow step: out of Claude Code's skill list, served by warden, named by its workflow.
        beta = self.home / ".claude" / "plugins" / "cache" / "other-market" / "beta" / "2.0.0" / "skills"
        self.assertIn("disable-model-invocation: true  # warden", (beta / "beta" / "SKILL.md").read_text())
        self.assertIn("- beta:beta: does beta things", (beta / "lead" / "SKILL.md").read_text())
        self.assertIn("use_skill", (beta / "lead" / "SKILL.md").read_text())

        rc, out = self.w("up", "--check")
        self.assertEqual(rc, 0, out)
        self.assertIn("nothing to change", out)

        self.assertEqual(self.w("down")[0], 0)
        self.assertNotIn("hooks", self.local())
        self.assertNotIn("alpha@example-market", self.local().get("enabledPlugins", {}))
        self.assertEqual(self.project_mcp(), {})
        self.assertIn(["claude", "plugin", "uninstall", "gamma@example-market", "--scope", "local"], self.claude.calls)
        self.assertNotIn("user-invocable", md.read_text())
        self.assertEqual((beta / "lead" / "SKILL.md").read_text(), "---\nname: lead\ndescription: leads\n---\nRun beta.")
        self.assertNotIn("disable-model-invocation", (beta / "beta" / "SKILL.md").read_text())

    def test_steps_stay_listed_without_the_opt_in_or_a_server(self):
        from unittest import mock
        toml = (self.repo / ".warden" / "warden.toml").read_text()
        beta = self.home / ".claude" / "plugins" / "cache" / "other-market" / "beta" / "2.0.0" / "skills" / "beta" / "SKILL.md"
        (self.repo / ".warden" / "warden.toml").write_text(toml.replace("hide_plugin_steps = true", "hide_plugin_steps = false"))
        self.w("allow")
        rc, out = self.w("up")
        self.assertIn("beta:beta stays in Claude Code's skill list", out)
        self.assertNotIn("disable-model-invocation", beta.read_text())
        self.w("down")
        (self.repo / ".warden" / "warden.toml").write_text(toml.replace(
            'state = "warden"', 'state = "native"').replace('[mcp.search]\ncommand = "srv"\nargs = ["--x"]\n', ""))
        self.w("allow")
        with mock.patch("importlib.util.find_spec", return_value=None):
            rc, out = self.w("up")
        self.assertIn("cannot run here", out)
        self.assertNotIn("disable-model-invocation", beta.read_text())

    def test_a_menu_change_needs_no_new_allow_but_a_new_command_does(self):
        self.w("allow"); self.w("up")
        toml = (self.repo / ".warden" / "warden.toml").read_text()
        (self.repo / ".warden" / "warden.toml").write_text(toml.replace("menu = false", "menu = true"))
        rc, out = self.w("up")
        self.assertEqual(rc, 0, out)
        (self.repo / ".warden" / "warden.toml").write_text(toml.replace('command = "srv"', 'command = "other"'))
        self.assertEqual(self.w("up")[0], 3)

    def test_lock_records_and_reports_drift(self):
        self.w("allow"); self.w("up")
        self.assertEqual(self.w("lock")[0], 0)
        lock = (self.repo / ".warden" / "warden.lock").read_text()
        self.assertIn('[plugins."gamma@example-market"]', lock)
        self.assertEqual(self.w("up", "--check")[0], 0)  # lock keeps the repo allowed
        ip = self.home / ".claude" / "plugins" / "installed_plugins.json"
        ip.write_text(ip.read_text().replace("c0ffee", "beef00"))
        rc, out = self.w("up", "--check")
        self.assertEqual(rc, 1)
        self.assertIn("warden.lock has c0ffeec0ffee", out)


if __name__ == "__main__":
    unittest.main()
