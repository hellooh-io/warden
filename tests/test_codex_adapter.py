"""The Codex adapter: skills linked into .agents/skills (on-demand ones with Codex's own policy file), MCP
servers in a marked block of .codex/config.toml, and down taking it all back out."""
import io, json, pathlib, sys, tempfile, tomllib, unittest
from contextlib import redirect_stdout, redirect_stderr
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from tests.fixtures.fake_claude_home import build_fake_claude_home
from warden.cli import run

TOML = """
[plugins."alpha@example-market"]
state = "native"

[plugins."beta@other-market"]
state = "warden"

[mcp.search]
command = "srv"
args = ["--x"]
env = { TOKEN_FILE = "~/t" }

[agents]
targets = ["codex"]
"""


class CodexAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self.tmp.name).resolve()
        self.home = build_fake_claude_home(base / "home")
        (self.home / ".codex").mkdir()
        self.repo = base / "repo"
        (self.repo / ".warden" / "workflows").mkdir(parents=True)
        (self.repo / ".git" / "info").mkdir(parents=True)
        (self.repo / ".codex").mkdir()
        (self.repo / ".codex" / "config.toml").write_text('model = "m"\n')
        (self.repo / ".warden" / "warden.toml").write_text(TOML)
        (self.repo / ".warden" / "workflows" / "lead.toml").write_text('skill = "alpha:lead"\nsteps = ["alpha:alpha"]\n')
        lead = self.home / ".claude" / "plugins" / "cache" / "example-market" / "alpha" / "abc123" / "skills" / "lead"
        lead.mkdir()
        (lead / "SKILL.md").write_text("---\nname: lead\ndescription: leads\n---\nRun alpha.")
        self.env = {"WARDEN_CONFIG": str(base / "cfg" / "config.json")}

    def tearDown(self):
        self.tmp.cleanup()

    def w(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            rc = run(list(argv), env=self.env, home=self.home, cwd=self.repo, runner=lambda a, cwd=None: (0, ""))
        return rc, out.getvalue()

    def test_up_links_skills_writes_mcp_and_down_undoes(self):
        self.assertEqual(self.w("up")[0], 3)  # links and MCP commands are gated
        self.w("allow")
        rc, out = self.w("up")
        self.assertEqual(rc, 0, out)
        entry = self.repo / ".agents" / "skills" / "alpha-alpha"
        self.assertTrue(entry.is_dir() and not entry.is_symlink())  # a workflow step: on demand
        self.assertIn("Body", (entry / "SKILL.md").read_text())
        self.assertFalse((entry / "SKILL.md").is_symlink())  # Codex does not load a linked one on demand
        lead = self.repo / ".agents" / "skills" / "alpha-lead" / "SKILL.md"
        self.assertIn("- alpha:alpha: .agents/skills/alpha-alpha/SKILL.md", lead.read_text())
        self.assertFalse((lead.parent / "agents").exists())  # the workflow itself stays listed
        self.assertIn("allow_implicit_invocation: false", (entry / "agents" / "openai.yaml").read_text())
        cfg = tomllib.loads((self.repo / ".codex" / "config.toml").read_text())
        self.assertEqual(cfg["model"], "m")
        self.assertEqual(cfg["mcp_servers"]["search"], {"command": "srv", "args": ["--x"], "env": {"TOKEN_FILE": "~/t"}})
        self.assertEqual(cfg["mcp_servers"]["warden"]["env"]["WARDEN_REPO"], str(self.repo))
        self.assertIn(".agents/skills/alpha-alpha", (self.repo / ".git" / "info" / "exclude").read_text())
        self.assertIn("trust this project in Codex", out)

        rc, out = self.w("up", "--check")
        self.assertEqual(rc, 0, out)

        self.assertEqual(self.w("down")[0], 0)
        self.assertFalse(entry.exists())
        self.assertEqual((self.repo / ".codex" / "config.toml").read_text(), 'model = "m"\n')

    def test_a_listed_skill_is_a_plain_link_and_a_hidden_one_is_left_out(self):
        toml = TOML + '\n[skills."alpha:alpha"]\nvisibility = "listed"\n'
        (self.repo / ".warden" / "warden.toml").write_text(toml)
        self.w("allow"); self.w("up")
        self.assertTrue((self.repo / ".agents" / "skills" / "alpha-alpha").is_symlink())
        (self.repo / ".warden" / "warden.toml").write_text(toml.replace('"listed"', '"hidden"'))
        self.assertEqual(self.w("up")[0], 0)
        self.assertFalse((self.repo / ".agents" / "skills" / "alpha-alpha").exists())

    def test_a_plugin_codex_enables_itself_is_reported(self):
        (self.home / ".codex" / "config.toml").write_text('[plugins."beta@other-market"]\nenabled = true\n')
        rc, out = self.w("up", "--check")
        self.assertIn("beta@other-market is enabled in Codex itself", out)


if __name__ == "__main__":
    unittest.main()
