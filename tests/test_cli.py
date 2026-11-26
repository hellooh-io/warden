# tests/test_cli.py
import io, json, pathlib, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from tests.fixtures.fake_claude_home import build_fake_claude_home
from warden.cli import run
from unittest import mock
from tests.fixtures.route_eval import CATALOGS, qualified
from warden import semantic

class CliTests(unittest.TestCase):
    def _env(self, tmp):
        cfg = pathlib.Path(tmp) / "cfg" / "config.json"
        return {"WARDEN_CONFIG": str(cfg), "WARDEN_HOME": str(pathlib.Path(tmp) / "cfg")}

    def test_add_mcp_then_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self.assertEqual(run(["add-mcp", "gh", "--command", "npx", "--args", "-y", "srv"], env=env), 0)
            out = io.StringIO()
            with redirect_stdout(out):
                run(["list"], env=env)
            self.assertIn("gh", out.getvalue())

    def test_add_mcp_env_without_equals_is_friendly_error(self):
        # Fix 5: `--env KEY` (no '=') should exit nonzero with a clear message, not a traceback.
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = run(["add-mcp", "gh", "--command", "npx", "--env", "KEY"], env=env)
            self.assertNotEqual(rc, 0)
            self.assertIn("invalid --env 'KEY'", err.getvalue())
            self.assertIn("KEY=VALUE", err.getvalue())

    def _show(self, env):
        out = io.StringIO()
        with redirect_stdout(out):
            run(["routing", "show"], env=env)
        return json.loads(out.getvalue())

    def test_routing_set_mode_then_show(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self.assertEqual(run(["routing", "set-mode", "ask"], env=env), 0)
            self.assertEqual(self._show(env)["mode"], "ask")

    def test_routing_prefer_exclude_add_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self.assertEqual(run(["routing", "prefer", "gh.create_issue", "weather.get"], env=env), 0)
            self.assertEqual(run(["routing", "exclude", "weather.get"], env=env), 0)
            self.assertEqual(
                run(["routing", "add-rule", "--ext", "tsx", "jsx", "--prefer", "gh.create_issue"], env=env), 0)
            block = self._show(env)
            self.assertEqual(block["priority_order"], ["gh.create_issue", "weather.get"])
            self.assertEqual(block["exclude"], ["weather.get"])
            self.assertEqual(len(block["rules"]), 1)
            self.assertEqual(block["rules"][0]["when"]["extension"], ["tsx", "jsx"])
            self.assertEqual(block["rules"][0]["prefer"], ["gh.create_issue"])

    def test_routing_describe_set_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self.assertEqual(run(["routing", "describe", "keenable/search_web_pages", "look up facts"], env=env), 0)
            self.assertEqual(run(["routing", "describe", "fetch", "read a page"], env=env), 0)
            self.assertEqual(self._show(env)["descriptions"],
                             {"keenable/search_web_pages": "look up facts", "fetch": "read a page"})
            self.assertEqual(run(["routing", "describe", "fetch", "--clear"], env=env), 0)
            self.assertEqual(self._show(env)["descriptions"], {"keenable/search_web_pages": "look up facts"})
            self.assertEqual(run(["routing", "describe", "keenable/search_web_pages", "--clear"], env=env), 0)
            self.assertNotIn("descriptions", self._show(env))
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(run(["routing", "describe", "x", ""], env=env), 2)
            self.assertIn("non-empty strings", err.getvalue())

    def test_routing_prefer_dedupes(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            run(["routing", "prefer", "a", "b"], env=env)
            run(["routing", "prefer", "a", "c"], env=env)
            self.assertEqual(self._show(env)["priority_order"], ["a", "b", "c"])

    def test_routing_add_rule_glob(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self.assertEqual(
                run(["routing", "add-rule", "--glob", "src/*.tsx", "--exclude", "weather.get"], env=env), 0)
            rule = self._show(env)["rules"][0]
            self.assertEqual(rule["when"]["path_glob"], "src/*.tsx")
            self.assertEqual(rule["exclude"], ["weather.get"])

    def test_routing_add_rule_requires_selector(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = run(["routing", "add-rule", "--prefer", "x"], env=env)
            self.assertNotEqual(rc, 0)
            self.assertIn("--ext", err.getvalue())

    def test_routing_add_rule_empty_ext_flag_errors(self):
        # Fix 1: `--ext` present with no values must NOT be silently dropped, even
        # when another selector (--glob) is set. It is a hard error (exit 2).
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = run(["routing", "add-rule", "--ext", "--glob", "src/*.tsx", "--prefer", "x"], env=env)
            self.assertEqual(rc, 2)
            self.assertIn("--ext", err.getvalue())
            # Nothing should have been stored.
            self.assertEqual(self._show(env)["rules"], [])

    def test_routing_add_rule_no_selector_errors(self):
        # Fix 1: neither --ext nor --glob provided -> exit 2.
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = run(["routing", "add-rule"], env=env)
            self.assertEqual(rc, 2)
            self.assertEqual(self._show(env)["rules"], [])

    def test_routing_add_rule_ext_prefer_still_works(self):
        # Fix 1 regression guard: a normal add-rule with a real --ext still works.
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self.assertEqual(
                run(["routing", "add-rule", "--ext", "tsx", "--prefer", "a"], env=env), 0)
            rule = self._show(env)["rules"][0]
            self.assertEqual(rule["when"]["extension"], ["tsx"])
            self.assertEqual(rule["prefer"], ["a"])

    def test_routing_add_rule_ext_normalized_on_store(self):
        # Fix 2: `.TSX JSX` round-trips to normalized ["tsx", "jsx"] in storage.
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self.assertEqual(
                run(["routing", "add-rule", "--ext", ".TSX", "JSX", "--prefer", "a"], env=env), 0)
            rule = self._show(env)["rules"][0]
            self.assertEqual(rule["when"]["extension"], ["tsx", "jsx"])

    def test_routing_no_subcommand_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = run(["routing"], env=env)
            self.assertNotEqual(rc, 0)

    def test_init_print_only_emits_block(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = run(["init", "--print"], env={})
        self.assertEqual(rc, 0)
        self.assertIn("<!-- warden:begin -->", out.getvalue())
        self.assertIn("`route`", out.getvalue())

    def test_init_yes_user_scope_writes_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp}
            out = io.StringIO()
            with redirect_stdout(out):
                rc = run(["init", "--yes", "--scope", "user", "--file", "CLAUDE.md"], env=env)
            self.assertEqual(rc, 0)
            target = pathlib.Path(tmp) / ".claude" / "CLAUDE.md"
            self.assertIn("<!-- warden:begin -->", target.read_text(encoding="utf-8"))

    def test_init_yes_is_idempotent_then_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp}
            run(["init", "--yes"], env=env)  # defaults: user scope, CLAUDE.md
            target = pathlib.Path(tmp) / ".claude" / "CLAUDE.md"
            first = target.read_text(encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                run(["init", "--yes"], env=env)
            self.assertEqual(target.read_text(encoding="utf-8"), first)
            self.assertIn("already has", out.getvalue())
            run(["init", "--yes", "--remove"], env=env)
            self.assertNotIn("warden:begin", target.read_text(encoding="utf-8"))

    def test_init_yes_project_scope_uses_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = pathlib.Path(tmp) / "proj"
            proj.mkdir()
            rc = run(["init", "--yes", "--scope", "project", "--file", "AGENTS.md"],
                     env={"HOME": tmp}, cwd=proj)
            self.assertEqual(rc, 0)
            self.assertIn("warden:begin", (proj / "AGENTS.md").read_text(encoding="utf-8"))

    def _init_interactive(self, tmp, answers, argv=("init",)):
        from unittest import mock
        proj = pathlib.Path(tmp) / "proj"; proj.mkdir(exist_ok=True)
        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=answers), redirect_stdout(out):
            rc = run(list(argv), env={"HOME": tmp}, cwd=proj)
        return rc, out.getvalue(), proj

    def test_init_interactive_prompts_and_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, out, proj = self._init_interactive(tmp, ["project", "CLAUDE.md", "y"])
            self.assertEqual(rc, 0)
            self.assertIn("warden:begin", (proj / "CLAUDE.md").read_text(encoding="utf-8"))

    def test_init_interactive_decline_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, out, proj = self._init_interactive(tmp, ["project", "CLAUDE.md", "n"])
            self.assertEqual(rc, 0)
            self.assertIn("no change", out)
            self.assertFalse((proj / "CLAUDE.md").exists())

    def test_init_interactive_unknown_scope_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            from unittest import mock
            with mock.patch("builtins.input", side_effect=["nope"]), redirect_stderr(err):
                rc = run(["init"], env={"HOME": tmp}, cwd=pathlib.Path(tmp))
            self.assertEqual(rc, 2)
            self.assertIn("unknown scope", err.getvalue())

    def test_init_interactive_unknown_file_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            from unittest import mock
            with mock.patch("builtins.input", side_effect=["user", "NOPE.md"]), redirect_stderr(err):
                rc = run(["init"], env={"HOME": tmp}, cwd=pathlib.Path(tmp))
            self.assertEqual(rc, 2)
            self.assertIn("unknown file", err.getvalue())

    def test_init_interactive_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = pathlib.Path(tmp) / "proj"; proj.mkdir()
            run(["init", "--yes", "--scope", "project", "--file", "CLAUDE.md"],
                env={"HOME": tmp}, cwd=proj)
            rc, out, proj = self._init_interactive(tmp, ["project", "CLAUDE.md", "y"], argv=("init", "--remove"))
            self.assertEqual(rc, 0)
            self.assertIn("removed", out)
            self.assertNotIn("warden:begin", (proj / "CLAUDE.md").read_text(encoding="utf-8"))

    def test_auto_start_add_list_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self.assertEqual(run(["auto-start", "add", "ponytail", "coder"], env=env), 0)
            out = io.StringIO()
            with redirect_stdout(out):
                run(["auto-start", "list"], env=env)
            self.assertEqual(json.loads(out.getvalue()), ["ponytail", "coder"])
            self.assertEqual(run(["auto-start", "remove", "coder"], env=env), 0)
            out = io.StringIO()
            with redirect_stdout(out):
                run(["auto-start", "list"], env=env)
            self.assertEqual(json.loads(out.getvalue()), ["ponytail"])

    def test_auto_start_add_warns_on_unregistered_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = run(["auto-start", "add", "ghost"], env=env)
            self.assertEqual(rc, 0)  # still added; warning is advisory
            self.assertIn("not a registered skill", err.getvalue())

    def test_auto_start_add_known_skill_no_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            fixtures = pathlib.Path(__file__).resolve().parent / "fixtures" / "skills"
            run(["add-skill", str(fixtures)], env=env)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = run(["auto-start", "add", "greeter"], env=env)
            self.assertEqual(rc, 0)
            self.assertNotIn("not a registered skill", err.getvalue())

    def test_auto_start_no_subcommand_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            err = io.StringIO()
            with redirect_stderr(err):
                rc = run(["auto-start"], env=env)
            self.assertNotEqual(rc, 0)

    def test_migrate_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = build_fake_claude_home(pathlib.Path(tmp) / "h")
            env = self._env(tmp)
            out = io.StringIO()
            with redirect_stdout(out):
                run(["migrate", "--all"], env=env, home=home)
            self.assertIn("dry run", out.getvalue())
            # dry run must not disable anything on the Claude side
            settings = json.loads((home / ".claude" / "settings.json").read_text())
            self.assertIs(settings["enabledPlugins"]["alpha@example-market"], True)

    def test_home_flag_targets_fake_home_and_restore_reverts(self):
        # The --home flag (not the function-param home) must scope migrate/restore to
        # the given Claude home, so users can test against a throwaway tree.
        with tempfile.TemporaryDirectory() as tmp:
            home = build_fake_claude_home(pathlib.Path(tmp) / "h")
            env = self._env(tmp)
            before = json.loads((home / ".claude" / "settings.json").read_text())
            out = io.StringIO()
            with redirect_stdout(out):
                rc = run(["migrate", "--all", "--apply", "--home", str(home)], env=env)
            self.assertEqual(rc, 0)
            # applied against the fake home
            after = json.loads((home / ".claude" / "settings.json").read_text())
            self.assertFalse(after["enabledPlugins"]["alpha@example-market"])
            # recover the migration id from the CLI output and restore via --home
            mig_id = out.getvalue().split("id=", 1)[1].split(")", 1)[0].split(".", 1)[0].strip()
            rc = run(["restore", "--id", mig_id, "--home", str(home)], env=env)
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads((home / ".claude" / "settings.json").read_text()), before)


_EXPECTED = {c["task"]: c["expected"] for cat in CATALOGS.values() for c in cat["cases"]}


def _oracle_rank(task, entries, **kw):
    """Fake backend that always ranks the expected pick first."""
    return sorted(((1.0 if qualified(e) == _EXPECTED[task] else 0.0, e) for e in entries),
                  key=lambda p: p[0], reverse=True)


def _first_rank(task, entries, **kw):
    """Fake backend that always ranks the first entry top: misses most shovel cases."""
    return [(1.0 - i * 0.5, e) for i, e in enumerate(entries)]


def _fake_backends(rank, ok=True, why="ok"):
    return mock.patch.dict(semantic.BACKENDS, {"model2vec": (rank, lambda **kw: (ok, why))}, clear=True)


class SemanticCliTests(unittest.TestCase):
    def _env(self, tmp):
        cfg = pathlib.Path(tmp) / "cfg" / "config.json"
        return {"WARDEN_CONFIG": str(cfg), "WARDEN_HOME": str(pathlib.Path(tmp) / "cfg")}

    def _run(self, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = run(argv, env=env or {})
        return rc, out.getvalue(), err.getvalue()

    def _sem(self, env):
        rc, out, _ = self._run(["routing", "show"], env)
        return json.loads(out).get("semantic")

    def test_routing_semantic_on_writes_block_with_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            rc, _, _ = self._run(["routing", "semantic", "on", "--tie-window", "0.1", "--top-k", "3"], env)
            self.assertEqual(rc, 0)
            self.assertEqual(self._sem(env), {"enabled": True, "backend": "model2vec",
                                              "tie_window": 0.1, "top_k": 3})

    def test_routing_semantic_off_keeps_settings_and_on_merges(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self._run(["routing", "prefer", "a"], env)
            self._run(["routing", "semantic", "on", "--top-k", "3"], env)
            self.assertEqual(self._run(["routing", "semantic", "off"], env)[0], 0)
            sem = self._sem(env)
            self.assertEqual((sem["enabled"], sem["top_k"]), (False, 3))
            with _fake_backends(_oracle_rank):
                _, _, err = self._run(["routing", "semantic", "on", "--backend", "laya"], env)
            self.assertIn("not available in this build", err)
            sem = self._sem(env)
            self.assertEqual((sem["enabled"], sem["top_k"], sem["backend"]), (True, 3, "laya"))
            rc, out, _ = self._run(["routing", "show"], env)
            self.assertEqual(json.loads(out)["priority_order"], ["a"])

    def test_routing_semantic_invalid_value_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            rc, _, err = self._run(["routing", "semantic", "on", "--tie-window", "2"], env)
            self.assertEqual(rc, 2)
            self.assertIn("tie_window", err)
            self.assertIsNone(self._sem(env))

    def test_routing_semantic_rejects_unknown_state(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            run(["routing", "semantic", "maybe"], env={})

    def test_download_prints_path_to_stderr_only(self):
        with mock.patch.object(semantic, "download", return_value="/fake/snapshot") as dl:
            rc, out, err = self._run(["semantic", "download"])
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("/fake/snapshot", err)
        dl.assert_called_once_with()

    def test_download_laya_fetches_both_pins_and_links_the_reader(self):
        with mock.patch.object(semantic, "download", return_value="/fake/laya") as dl, \
                mock.patch.object(semantic, "_reader_link") as link:
            rc, out, err = self._run(["semantic", "download", "--backend", "laya"])
        self.assertEqual((rc, out), (0, ""))
        self.assertIn("/fake/laya", err)
        self.assertEqual([c.args[:2] for c in dl.call_args_list],
                         [(semantic.LAYA_MODEL, semantic.LAYA_REVISION),
                          (semantic.READER_MODEL, semantic.READER_REVISION)])
        link.assert_called_once_with("/fake/laya")

    def test_eval_passes_with_oracle_backend(self):
        with _fake_backends(_oracle_rank):
            rc, out, _ = self._run(["semantic", "eval"])
        self.assertEqual(rc, 0)
        self.assertIn("== shovels ==", out)
        self.assertIn("== web_search ==", out)
        self.assertIn("accuracy model2vec: 8/8", out)
        self.assertIn("accuracy lexical: 3/8", out)

    def test_eval_laya_shovel_miss_does_not_fail_gate(self):
        backends = {"model2vec": (_oracle_rank, lambda **kw: (True, "ok")),
                    "laya": (_first_rank, lambda **kw: (True, "ok"))}
        with mock.patch.dict(semantic.BACKENDS, backends, clear=True):
            rc, out, err = self._run(["semantic", "eval"])
        self.assertEqual(rc, 0)
        self.assertIn("accuracy model2vec: 8/8", out)
        self.assertIn("FAIL", out.split("== web_search ==")[0])
        self.assertIn("accuracy laya: ", out)
        self.assertNotIn("accuracy laya: 8/8", out)
        self.assertNotIn("shovel gate", err)

    def test_eval_shovel_miss_exits_1(self):
        with _fake_backends(_first_rank):
            rc, out, err = self._run(["semantic", "eval"])
        self.assertEqual(rc, 1)
        self.assertIn("FAIL", out)
        self.assertIn("shovel gate", err)

    def test_eval_fallback_is_shown_and_fails_gate(self):
        def broken(task, entries, **kw):
            raise RuntimeError("boom")
        with _fake_backends(broken):
            rc, out, _ = self._run(["semantic", "eval"])
        self.assertEqual(rc, 1)
        self.assertIn("fallback", out)
        self.assertIn("accuracy model2vec: 0/8", out)
        self.assertIn("RuntimeError: boom; lexical fallback", out)

    def test_eval_zero_candidate_fallback_is_shown(self):
        def broken(task, entries, **kw):
            raise RuntimeError("boom")
        with _fake_backends(broken), mock.patch("warden.routing.score", return_value=0):
            rc, out, _ = self._run(["semantic", "eval"])
        shovels = out.split("== web_search ==")[0]
        self.assertEqual(rc, 1)
        self.assertIn("fallback", shovels)
        self.assertIn("RuntimeError: boom; lexical fallback", shovels)
        self.assertEqual(shovels.count("miss [model2vec]"), 8)

    def test_eval_missing_weights_exits_2(self):
        why = "weights for x not downloaded or incomplete (run: warden semantic download)"
        for argv in (["semantic", "eval"], ["semantic", "eval", "--backend", "model2vec"]):
            with _fake_backends(_oracle_rank, ok=False, why=why):
                rc, out, err = self._run(argv)
            self.assertEqual(rc, 2)
            self.assertIn("warden semantic download", err)

    def test_eval_laya_not_available(self):
        with _fake_backends(_oracle_rank):
            rc, _, err = self._run(["semantic", "eval", "--backend", "laya"])
        self.assertEqual(rc, 2)
        self.assertIn("not available", err)

    def test_eval_fixture_missing_exits_2(self):
        with mock.patch("warden.cli._eval_fixture_path", return_value=pathlib.Path("/nonexistent/route_eval.py")):
            rc, _, err = self._run(["semantic", "eval"])
        self.assertEqual(rc, 2)
        self.assertIn("source checkout", err)
