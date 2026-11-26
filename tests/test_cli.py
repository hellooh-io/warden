# tests/test_cli.py
import io, json, pathlib, sys, tempfile, unittest
from contextlib import redirect_stdout, redirect_stderr
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from tests.fixtures.fake_claude_home import build_fake_claude_home
from warden.cli import run
from unittest import mock
from tests.fixtures.route_eval import CATALOGS, qualified
from tests.fixtures.fake_engine import FakeEngine, patch_engines
from warden import engines
from warden.engines import _hub, laya, model2vec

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


def _oracle_rank(task, entries, options):
    """Fake engine that always ranks the expected pick first."""
    return sorted(((1.0 if qualified(e) == _EXPECTED[task] else 0.0, e) for e in entries),
                  key=lambda p: p[0], reverse=True)


def _first_rank(task, entries, options):
    """Fake engine that always ranks the first entry top: misses most shovel cases."""
    return [(1.0 - i * 0.5, e) for i, e in enumerate(entries)]


def _fake_engine(rank, ok=True, why="ok"):
    return patch_engines({"model2vec": FakeEngine(rank, lambda options: (ok, why))}, clear=True)


class EngineCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_env = self._env(tmp.name)  # never the real config

    def _env(self, tmp):
        cfg = pathlib.Path(tmp) / "cfg" / "config.json"
        return {"WARDEN_CONFIG": str(cfg), "WARDEN_HOME": str(pathlib.Path(tmp) / "cfg")}

    def _run(self, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = run(argv, env=env or self.tmp_env)
        return rc, out.getvalue(), err.getvalue()

    def _eng(self, env):
        rc, out, _ = self._run(["routing", "show"], env)
        return json.loads(out).get("engine")

    def test_engine_use_writes_block_with_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self._run(["routing", "assist", "on"], env)
            with _fake_engine(_oracle_rank):
                rc, out, err = self._run(["engine", "use", "model2vec", "--tie-window", "0.1", "--top-k", "3",
                                          "--option", "model=m", "--option", "revision=r"], env)
            self.assertEqual((rc, err), (0, ""))
            want = {"name": "model2vec", "tie_window": 0.1, "top_k": 3, "model": "m", "revision": "r"}
            self.assertEqual(self._eng(env), want)
            self.assertEqual(json.loads(out.split("engine: ", 1)[1]), want)

    def test_engine_use_merges_same_engine_and_replaces_another(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            self._run(["routing", "prefer", "a"], env)
            self._run(["engine", "use", "model2vec", "--top-k", "3"], env)
            self._run(["engine", "use", "model2vec", "--tie-window", "0.2"], env)
            eng = self._eng(env)
            self.assertEqual((eng["top_k"], eng["tie_window"]), (3, 0.2))
            with _fake_engine(_oracle_rank, ok=False, why="no weights here"):
                _, _, err = self._run(["engine", "use", "model2vec"], env)
            self.assertIn("note: engine model2vec unavailable: no weights here; route() will fall back to fuzzy", err)
            self._run(["engine", "use", "laya"], env)
            self.assertEqual(self._eng(env), {"name": "laya"})
            rc, out, _ = self._run(["routing", "show"], env)
            self.assertEqual(json.loads(out)["priority_order"], ["a"])

    def test_engine_use_invalid_value_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(tmp)
            for argv, part in ((["engine", "use", "model2vec", "--tie-window", "2"], "tie_window"),
                               (["engine", "use", "model2vec", "--option", "floor=1"], "floor"),
                               (["engine", "use", "model2vec", "--option", "model"], "KEY=VALUE"),
                               (["engine", "use", "bert"], "routing.engine.name must be"),
                               (["engine", "use", "no_such_module_xyz:E"], "No module named")):
                with self.subTest(argv=argv):
                    rc, _, err = self._run(argv, env)
                    self.assertEqual(rc, 2)
                    self.assertIn(part, err)
                    self.assertNotIn("Traceback", err)
            self.assertIsNone(self._eng(env))

    def test_engine_use_drops_stored_keys_that_no_longer_validate(self):
        self._write_config({"routing": {"engine": {"name": "model2vec", "floor": 1, "top_k": 4}}})
        rc, out, err = self._run(["engine", "use", "model2vec", "--tie-window", "0.1"])
        self.assertEqual(rc, 0)
        self.assertIn("note: dropped stored engine key(s): floor\n", err)  # top_k is still valid, so it stays
        self.assertEqual(self._eng(self.tmp_env), {"name": "model2vec", "top_k": 4, "tie_window": 0.1})

    def test_engine_list_shows_each_engine(self):
        with _fake_engine(_oracle_rank, ok=False, why="no weights here"):
            rc, out, _ = self._run(["engine", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("fuzzy (active): available\n    Word overlap", out)
        self.assertIn("model2vec (default): unavailable: no weights here\n    a test engine", out)
        with _fake_engine(_oracle_rank):
            _, out, _ = self._run(["engine", "list"])
        self.assertIn("model2vec (default): available", out)  # assisted picking is off by default
        self.assertIn("fuzzy (active): available", out)
        self.assertEqual(self._run(["routing", "assist", "on"])[0], 0)
        with _fake_engine(_oracle_rank):
            _, out, _ = self._run(["engine", "list"])
        self.assertIn("model2vec (default, active): available", out)
        self.assertIn("fuzzy: available", out)

    def test_routing_assist_toggles_and_engine_use_notes_when_off(self):
        cfg = self._write_config({})
        _, _, err = self._run(["engine", "use", "delegate"])
        self.assertIn("warden routing assist on", err)
        rc, out, _ = self._run(["routing", "assist", "on"])
        self.assertEqual((rc, json.loads(cfg.read_text())["routing"]["assist"]), (0, True))
        self.assertIn("beta", out)
        _, _, err = self._run(["engine", "use", "delegate"])
        self.assertNotIn("warden routing assist on", err)
        self.assertEqual(self._run(["routing", "assist", "off"])[0], 0)
        self.assertIs(json.loads(cfg.read_text())["routing"]["assist"], False)

    def _write_config(self, data):
        cfg = pathlib.Path(self.tmp_env["WARDEN_CONFIG"])
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(data))
        return cfg

    def test_broken_custom_engine_never_locks_the_config(self):
        with tempfile.TemporaryDirectory() as mods:
            pathlib.Path(mods, "raises_value_error.py").write_text("raise ValueError('bad at import')\n")
            cfg = self._write_config({"routing": {"mode": "ask", "assist": True, "engine": {"name": "raises_value_error:E"}}})
            with mock.patch.object(sys, "path", [mods] + sys.path), mock.patch.dict(sys.modules), \
                    mock.patch.dict(engines._loaded):
                self.assertEqual(self._run(["routing", "show"])[0], 0)
                from warden.registry import load_registry
                from warden.routing import load_routing, plan_route
                with mock.patch("sys.stderr", new_callable=io.StringIO):
                    got = plan_route([], "x", None, load_routing(load_registry(cfg)), None)
                self.assertIn("ValueError: bad at import; fuzzy fallback", got["reason"])
                rc, _, err = self._run(["engine", "use", "model2vec"])
            self.assertEqual((rc, err.count("Traceback")), (0, 0))
            stored = json.loads(cfg.read_text())["routing"]
            self.assertEqual((stored["mode"], stored["engine"]["name"]), ("ask", "model2vec"))

    def test_bad_stored_options_fall_back_and_engine_use_replaces_them(self):
        cfg = self._write_config({"routing": {"engine": {"name": "model2vec", "floor": 1}}})
        self.assertEqual(self._run(["routing", "show"])[0], 0)
        rc, _, _ = self._run(["engine", "use", "laya"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(cfg.read_text())["routing"]["engine"], {"name": "laya"})

    def test_null_routing_block_reads_as_none(self):
        self._write_config({"routing": None})
        self.assertEqual(self._run(["engine", "use", "delegate"])[0], 0)
        self.assertEqual(self._eng(self.tmp_env), {"name": "delegate"})

    def test_engine_use_and_list_never_load_a_model(self):
        loads = mock.Mock(side_effect=AssertionError("loaded a model"))
        with mock.patch.object(model2vec, "_model2vec_embedder", loads), mock.patch.object(laya, "_laya_agent", loads):
            rc, out, _ = self._run(["engine", "list"])
            self.assertEqual(rc, 0)
            self.assertIn("delegate: available\n", out)
            for name in ("model2vec", "laya"):
                self.assertEqual(self._run(["engine", "use", name])[0], 0)
        loads.assert_not_called()

    def test_engine_list_shows_the_validate_message_for_bad_options(self):
        self._write_config({"routing": {"assist": True, "engine": {"name": "model2vec", "floor": 1}}})
        rc, out, _ = self._run(["engine", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("model2vec (default, active): unavailable: ValueError: unknown key(s): floor", out)

    def test_engine_use_laya_notes_it_is_experimental(self):
        _, _, err = self._run(["engine", "use", "laya"])
        self.assertIn("note: laya is experimental and not recommended", err)
        _, _, err = self._run(["engine", "use", "model2vec"])
        self.assertNotIn("experimental", err)

    def test_engine_use_delegate_takes_top_k_only(self):
        rc, out, _ = self._run(["engine", "use", "delegate", "--top-k", "30"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.split("engine: ", 1)[1]), {"name": "delegate", "top_k": 30})
        rc, _, err = self._run(["engine", "use", "delegate", "--option", "max_candidates=8"])
        self.assertEqual(rc, 2)
        self.assertIn("delegate takes only top_k", err)
        self.assertIn("warden engine use fuzzy", err)

    def test_eval_delegate_says_it_needs_an_agent(self):
        rc, _, err = self._run(["engine", "eval", "--engine", "delegate"])
        self.assertEqual(rc, 2)
        self.assertIn("subagent", err)
        self.assertNotIn("install", err)

    def test_engine_use_keeps_valid_stored_keys_and_drops_an_out_of_range_one(self):
        self._write_config({"routing": {"engine": {"name": "model2vec", "top_k": 0, "tie_window": 0.1,
                                                   "model": "m", "revision": "r"}}})
        rc, _, err = self._run(["engine", "use", "model2vec"])
        self.assertEqual(rc, 0)
        self.assertIn("note: dropped stored engine key(s): top_k", err)
        self.assertEqual(self._eng(self.tmp_env), {"name": "model2vec", "tie_window": 0.1, "model": "m", "revision": "r"})

    def test_removed_semantic_commands_are_gone(self):
        for argv in (["semantic", "eval"], ["routing", "semantic", "on"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                run(argv, env=self.tmp_env)

    def test_download_prints_path_to_stderr_only(self):
        with mock.patch.object(_hub, "download", return_value="/fake/snapshot") as dl:
            rc, out, err = self._run(["engine", "download"])
        self.assertEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertIn("/fake/snapshot", err)
        dl.assert_called_once_with(model2vec.DEFAULT_MODEL, model2vec.DEFAULT_REVISION, model2vec._MODEL_FILES)

    def test_download_laya_fetches_both_pins_and_links_the_reader(self):
        with mock.patch.object(_hub, "download", return_value="/fake/laya") as dl, \
                mock.patch.object(laya, "_reader_link") as link:
            rc, out, err = self._run(["engine", "download", "laya"])
        self.assertEqual((rc, out), (0, ""))
        self.assertIn("/fake/laya", err)
        self.assertEqual([c.args[:2] for c in dl.call_args_list],
                         [(laya.LAYA_MODEL, laya.LAYA_REVISION),
                          (laya.READER_MODEL, laya.READER_REVISION)])
        link.assert_called_once_with("/fake/laya")

    def test_eval_passes_with_oracle_backend(self):
        with _fake_engine(_oracle_rank):
            rc, out, _ = self._run(["engine", "eval"])
        self.assertEqual(rc, 0)
        self.assertIn("== shovels ==", out)
        self.assertIn("== web_search ==", out)
        self.assertIn("accuracy model2vec: 8/8", out)
        self.assertIn("accuracy fuzzy: 3/8", out)

    def test_eval_skips_an_engine_that_delegates(self):
        with _fake_engine(_oracle_rank), \
                mock.patch.dict(engines.BUILTINS, {"delegate": "warden.engines.delegate:Delegate"}):
            rc, out, err = self._run(["engine", "eval"])
        self.assertEqual(rc, 0)
        self.assertIn("skipped delegate: its pick is made by your agent's subagent", err)
        self.assertNotIn("delegate", out)

    def test_eval_fuzzy_alone_is_the_baseline(self):
        rc, out, err = self._run(["engine", "eval", "--engine", "fuzzy"])
        self.assertEqual(rc, 0)
        self.assertIn("fuzzy is always the baseline column", err)
        self.assertIn("accuracy fuzzy: 3/8", out)

    def test_download_uses_the_configured_pin(self):
        self._run(["engine", "use", "model2vec", "--option", "model=m", "--option", "revision=r"])
        with mock.patch.object(_hub, "download", return_value="/fake") as dl:
            self.assertEqual(self._run(["engine", "download", "model2vec"])[0], 0)
        dl.assert_called_once_with("m", "r", model2vec._MODEL_FILES)

    def test_eval_laya_shovel_miss_does_not_fail_gate(self):
        backends = {"model2vec": FakeEngine(_oracle_rank, lambda options: (True, "ok")),
                    "laya": FakeEngine(_first_rank, lambda options: (True, "ok"))}
        with patch_engines(backends, clear=True):
            rc, out, err = self._run(["engine", "eval"])
        self.assertEqual(rc, 0)
        self.assertIn("accuracy model2vec: 8/8", out)
        self.assertIn("FAIL", out.split("== web_search ==")[0])
        self.assertIn("accuracy laya: ", out)
        self.assertNotIn("accuracy laya: 8/8", out)
        self.assertNotIn("shovel gate", err)

    def test_eval_shovel_miss_exits_1(self):
        with _fake_engine(_first_rank):
            rc, out, err = self._run(["engine", "eval"])
        self.assertEqual(rc, 1)
        self.assertIn("FAIL", out)
        self.assertIn("shovel gate", err)

    def test_eval_fallback_is_shown_and_fails_gate(self):
        def broken(task, entries, options):
            raise RuntimeError("boom")
        with _fake_engine(broken):
            rc, out, _ = self._run(["engine", "eval"])
        self.assertEqual(rc, 1)
        self.assertIn("fallback", out)
        self.assertIn("accuracy model2vec: 0/8", out)
        self.assertIn("RuntimeError: boom; fuzzy fallback", out)

    def test_eval_zero_candidate_fallback_is_shown(self):
        def broken(task, entries, options):
            raise RuntimeError("boom")
        with _fake_engine(broken), mock.patch("warden.routing.score", return_value=0):
            rc, out, _ = self._run(["engine", "eval"])
        shovels = out.split("== web_search ==")[0]
        self.assertEqual(rc, 1)
        self.assertIn("fallback", shovels)
        self.assertIn("RuntimeError: boom; fuzzy fallback", shovels)
        self.assertEqual(shovels.count("miss [model2vec]"), 8)

    def test_eval_missing_weights_exits_2(self):
        why = "weights for x not downloaded or incomplete (run: warden engine download model2vec)"
        for argv in (["engine", "eval"], ["engine", "eval", "--engine", "model2vec"]):
            with _fake_engine(_oracle_rank, ok=False, why=why):
                rc, out, err = self._run(argv)
            self.assertEqual(rc, 2)
            self.assertIn("warden engine download", err)

    def test_eval_laya_not_available(self):
        with _fake_engine(_oracle_rank):
            rc, _, err = self._run(["engine", "eval", "--engine", "laya"])
        self.assertEqual(rc, 2)
        self.assertIn("unavailable", err)

    def test_eval_fixture_missing_exits_2(self):
        with mock.patch("warden.cli._eval_fixture_path", return_value=pathlib.Path("/nonexistent/route_eval.py")):
            rc, _, err = self._run(["engine", "eval"])
        self.assertEqual(rc, 2)
        self.assertIn("source checkout", err)
