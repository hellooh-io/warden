"""A repo's .warden/: parsing, discovery, the overlay on the personal registry, and status's repo fields."""
import io, json, pathlib, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from tests.fixtures.fake_claude_home import build_fake_claude_home
from warden import registry as R, repo_config as RC
from warden.cli import run

TOML = """
[marketplaces]
example-market = "owner/example-market"

[sources.local]
type = "path"
path = "skills"

[plugins."alpha@example-market"]
group = "required"
state = "native"

[skills."myskill"]
menu = false

[skills."local-one"]
visibility = "hidden"

[mcp.search]
command = "srv"
args = ["--x"]
visibility = "warden"
group = "suggested"

[agents]
targets = ["claude-code", "codex"]
"""


def write_repo(root: pathlib.Path, toml=TOML, workflows=None):
    (root / ".warden" / "workflows").mkdir(parents=True, exist_ok=True)
    (root / ".warden" / "warden.toml").write_text(toml)
    for name, body in (workflows or {}).items():
        (root / ".warden" / "workflows" / f"{name}.toml").write_text(body)
    sk = root / "skills" / "local-one"
    sk.mkdir(parents=True, exist_ok=True)
    (sk / "SKILL.md").write_text("---\nname: local-one\ndescription: a repo skill\n---\nBody")
    return root


class RepoConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self.tmp.name).resolve()
        self.home = build_fake_claude_home(base / "home")
        self.repo = write_repo(base / "repo", workflows={"myskill": 'runs = "one"\nsteps = ["alpha:alpha"]\n'})
        self.env = {"WARDEN_CONFIG": str(base / "cfg" / "config.json")}

    def tearDown(self):
        self.tmp.cleanup()

    def status(self, cwd):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(run(["status"], env=self.env, home=self.home, cwd=cwd), 0)
        return json.loads(out.getvalue())

    def test_parse_and_find(self):
        cfg = RC.load(self.repo)
        self.assertEqual(cfg.sources["example-market"], {"type": "marketplace", "repo": "owner/example-market"})
        self.assertEqual(cfg.plugins["alpha@example-market"], {"state": "native", "group": "required"})
        self.assertEqual(cfg.workflows, {"myskill": ["alpha:alpha"]})
        self.assertEqual(cfg.routers, ["myskill"])
        (self.repo / "deep" / "er").mkdir(parents=True)
        self.assertEqual(RC.find(self.repo / "deep" / "er", env={}), self.repo)
        self.assertIsNone(RC.find(pathlib.Path(self.tmp.name), env={}))

    def test_set_plugin_adds_or_rewrites_its_table(self):
        RC.set_plugin(self.repo, "delta@example-market", "warden", "suggested")
        RC.set_plugin(self.repo, "alpha@example-market", "off")
        text = (self.repo / ".warden" / "warden.toml").read_text()
        self.assertIn('[sources.local]', text)  # the rest left alone
        cfg = RC.load(self.repo)
        self.assertEqual(cfg.plugins["delta@example-market"], {"state": "warden", "group": "suggested"})
        self.assertEqual(cfg.plugins["alpha@example-market"], {"state": "off", "group": "required"})
        self.assertEqual(cfg.skills["myskill"], {"menu": False})

    def test_bad_values_name_the_file(self):
        (self.repo / ".warden" / "warden.toml").write_text('[plugins."alpha@m"]\nstate = "on"\n')
        with self.assertRaisesRegex(ValueError, r"warden.toml.*state is 'on'"):
            RC.load(self.repo)

    def test_overlay_never_saves(self):
        reg = R.load_registry(self.env["WARDEN_CONFIG"])
        eff = R.effective(reg, RC.load(self.repo))
        self.assertIn("local-one", eff.hidden)
        self.assertEqual(eff.menu["myskill"], False)
        self.assertIn("search", eff.mcp_servers)
        self.assertEqual(reg.hidden, [])
        with self.assertRaises(ValueError):
            R.save_registry(eff)

    def test_trust_hash_ignores_visibility(self):
        cfg = RC.load(self.repo)
        before = RC.trust_hash(cfg)
        cfg.skills["myskill"] = {"menu": True}
        cfg.workflows = {}
        self.assertEqual(RC.trust_hash(cfg), before)
        cfg.mcp["search"]["command"] = "other"
        self.assertNotEqual(RC.trust_hash(cfg), before)

    def test_status_in_the_repo_carries_source_group_agents(self):
        d = self.status(self.repo)
        self.assertEqual(d["repo"], str(self.repo))
        by = {(i["kind"], i["name"]): i for i in d["items"]}
        alpha = by[("plugin", "alpha@example-market")]
        self.assertEqual((alpha["source"], alpha["group"], alpha["agents"]), ("repo", "required", ["claude-code", "codex"]))
        beta = by[("plugin", "beta@other-market")]
        self.assertEqual((beta["source"], beta["group"]), ("personal", "other"))
        self.assertEqual(by[("mcp", "search")]["state"], "warden")
        self.assertEqual(by[("mcp", "search")]["group"], "suggested")
        self.assertEqual(by[("skill", "local-one")]["visibility"], "hidden")
        self.assertEqual(by[("skill", "alpha")]["visibility"], "on-demand")  # a repo workflow's step
        self.assertEqual(by[("skill", "alpha")]["workflows"], ["myskill"])
        self.assertEqual(by[("skill", "myskill")]["runs"], "one")
        self.assertEqual(by[("skill", "alpha")]["group"], "required")  # its plugin's
        # Outside the repo, none of it.
        d = self.status(pathlib.Path(self.tmp.name))
        self.assertIsNone(d["repo"])
        self.assertNotIn(("mcp", "search"), {(i["kind"], i["name"]) for i in d["items"]})

    def test_repo_local_settings_disable_a_plugin(self):
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.local.json").write_text(json.dumps({"enabledPlugins": {"beta@other-market": False}}))
        by = {(i["kind"], i["name"]): i for i in self.status(self.repo)["items"]}
        self.assertEqual(by[("plugin", "beta@other-market")]["state"], "off")


if __name__ == "__main__":
    unittest.main()
