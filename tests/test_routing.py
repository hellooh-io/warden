"""Dependency-free tests for the routing layer (config load/save + plan_route).

Run: python3 -m unittest tests.test_routing
"""
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from warden.registry import Registry, load_registry
from warden.routing import _validate_routing, load_routing, plan_route, render_route, save_routing


def _reg(tmp):
    return Registry({}, [], [], pathlib.Path(tmp) / "config.json")


def _catalog():
    return [
        {
            "type": "tool", "server": "gh", "name": "create_issue",
            "description": "Create a GitHub issue",
            "input_schema": {"properties": {"title": {}, "body": {}}},
        },
        {
            "type": "tool", "server": "weather", "name": "get_weather",
            "description": "Get the current weather for a city",
            "input_schema": {},
        },
    ]


def _routing(**overrides):
    block = {"mode": "auto", "priority_order": [], "exclude": [], "rules": []}
    block.update(overrides)
    return block


class RoutingConfigTests(unittest.TestCase):
    def test_defaults_fill_when_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            routing = load_routing(reg)
            self.assertEqual(
                routing,
                {"mode": "auto", "priority_order": [], "exclude": [], "rules": []},
            )

    def test_loaded_block_does_not_alias_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            reg.routing = {"priority_order": ["a"]}
            routing = load_routing(reg)
            routing["priority_order"].append("b")
            self.assertEqual(reg.routing["priority_order"], ["a"])

    def test_save_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            block = {
                "mode": "ask",
                "priority_order": ["gh.create_issue"],
                "exclude": ["weather.get_weather"],
                "rules": [
                    {
                        "when": {"extension": ["tsx"], "path_glob": "src/*.tsx"},
                        "prefer": ["gh.create_issue"],
                        "exclude": ["weather.get_weather"],
                    }
                ],
            }
            save_routing(reg, block)
            reg2 = load_registry(reg.path)
            self.assertEqual(load_routing(reg2), block)

    def test_save_persists_into_registry_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            save_routing(reg, {"mode": "ask"})
            self.assertEqual(reg.routing["mode"], "ask")

    def test_malformed_mode_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            with self.assertRaises(ValueError):
                save_routing(reg, {"mode": "sometimes"})

    def test_malformed_priority_order_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            with self.assertRaises(ValueError):
                save_routing(reg, {"priority_order": [1, 2]})

    def test_malformed_exclude_not_a_list_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            with self.assertRaises(ValueError):
                save_routing(reg, {"exclude": "not-a-list"})

    def test_malformed_rule_when_type_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            with self.assertRaises(ValueError):
                save_routing(reg, {"rules": [{"when": {"extension": "tsx"}}]})

    def test_malformed_rule_not_dict_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            with self.assertRaises(ValueError):
                save_routing(reg, {"rules": ["nope"]})

    def test_malformed_block_not_dict_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            with self.assertRaises(ValueError):
                save_routing(reg, ["not", "a", "dict"])

    def test_load_validates_stored_block(self):
        # A hand-edited registry with an invalid mode must fail loudly on read.
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            reg.routing = {"mode": "weird"}
            with self.assertRaises(ValueError):
                load_routing(reg)

    def test_load_normalizes_stored_extension(self):
        # Stored extensions are normalized on the read path just like on save.
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            reg.routing = {"rules": [{"when": {"extension": [".TSX"]}}]}
            loaded = load_routing(reg)
            self.assertEqual(loaded["rules"][0]["when"]["extension"], ["tsx"])

    def test_rejected_save_leaves_persisted_block_unchanged(self):
        # Fix 2: a save_routing that fails validation (e.g. mode:"weird") must not
        # mutate the previously-persisted routing block on disk.
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            good = {"mode": "ask", "priority_order": ["gh.create_issue"]}
            save_routing(reg, good)
            before = load_routing(load_registry(reg.path))

            with self.assertRaises(ValueError):
                save_routing(reg, {"mode": "weird"})

            after = load_routing(load_registry(reg.path))
            self.assertEqual(after, before)
            self.assertEqual(after["mode"], "ask")
            self.assertEqual(after["priority_order"], ["gh.create_issue"])


class EngineConfigTests(unittest.TestCase):
    def test_absent_block_stays_absent(self):
        self.assertNotIn("engine", _validate_routing({}))

    def test_defaults_fill(self):
        got = _validate_routing({"engine": {"name": "model2vec"}})["engine"]
        self.assertEqual(got, {"name": "model2vec", "tie_window": 0.05, "top_k": 5})

    def test_full_block_roundtrips(self):
        block = {"name": "laya", "model": "m", "revision": "r", "tie_window": 0, "top_k": 20}
        self.assertEqual(_validate_routing({"engine": block})["engine"], block)

    def test_invalid_blocks_raise(self):
        m2v = {"name": "model2vec"}
        for bad in ("on", {}, {"name": "bert"}, {"name": 3},
                    {**m2v, "model": 3, "revision": "r"}, {**m2v, "model": "m", "revision": None},
                    {**m2v, "model": "m"}, {**m2v, "revision": "r"},
                    {**m2v, "tie_window": 1.5}, {**m2v, "tie_window": -0.1}, {**m2v, "tie_window": True},
                    {**m2v, "top_k": 0}, {**m2v, "top_k": 21}, {**m2v, "top_k": 2.0}, {**m2v, "top_k": True},
                    {**m2v, "floor": 0.1}, {"name": "fuzzy", "model": "m"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _validate_routing({"engine": bad})

    def test_delegate_gets_no_shared_defaults_and_rejects_them(self):
        self.assertEqual(_validate_routing({"engine": {"name": "delegate"}})["engine"], {"name": "delegate"})
        for key, value in (("top_k", 3), ("tie_window", 0.1)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "max_candidates"):
                _validate_routing({"engine": {"name": "delegate", key: value}})

    def test_load_does_not_run_engine_validate(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            reg.routing = {"engine": {"name": "model2vec", "floor": 0.1}}  # save would refuse this
            self.assertEqual(load_routing(reg)["engine"]["floor"], 0.1)  # route() falls back and says why

    def test_unimportable_custom_engine_is_kept_for_route_to_report(self):
        block = {"name": "no_such_module_xyz:Engine", "anything": 1}
        self.assertEqual(_validate_routing({"engine": block})["engine"], {**block, "tie_window": 0.05, "top_k": 5})

    def test_save_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = _reg(tmp)
            save_routing(reg, {"engine": {"name": "model2vec", "top_k": 3}})
            self.assertEqual(load_routing(load_registry(reg.path))["engine"]["top_k"], 3)


class PlanRouteTests(unittest.TestCase):
    def test_single_option_no_op(self):
        res = plan_route(_catalog(), "weather", None, _routing(), None)
        self.assertTrue(res["single_option"])
        self.assertIsNotNone(res["chosen"])
        self.assertEqual(res["chosen"]["name"], "get_weather")
        self.assertEqual(len(res["candidates"]), 1)

    def test_auto_returns_top_pick(self):
        # priority_order keeps create_issue viable so both candidates survive.
        res = plan_route(
            _catalog(), "weather", None,
            _routing(priority_order=["create_issue"]), "auto",
        )
        self.assertEqual(res["mode"], "auto")
        self.assertFalse(res["single_option"])
        self.assertEqual(res["chosen"]["name"], "get_weather")
        self.assertEqual(len(res["candidates"]), 2)

    def test_ask_returns_ranked_list_with_chosen_none(self):
        res = plan_route(
            _catalog(), "weather", None,
            _routing(priority_order=["create_issue"]), "ask",
        )
        self.assertEqual(res["mode"], "ask")
        self.assertFalse(res["single_option"])
        self.assertIsNone(res["chosen"])
        self.assertEqual([c["name"] for c in res["candidates"]][0], "get_weather")
        self.assertEqual(len(res["candidates"]), 2)

    def test_mode_defaults_to_routing_mode(self):
        res = plan_route(
            _catalog(), "weather", None,
            _routing(mode="ask", priority_order=["create_issue"]), None,
        )
        self.assertEqual(res["mode"], "ask")
        self.assertIsNone(res["chosen"])

    def test_global_exclude_drops_candidate(self):
        res = plan_route(
            _catalog(), "weather", None,
            _routing(exclude=["get_weather"]), "auto",
        )
        names = [c["name"] for c in res["candidates"]]
        self.assertNotIn("get_weather", names)

    def test_priority_order_breaks_score_tie(self):
        # Two zero-text candidates at priority indices 2 and 3: equal boost (1),
        # so total scores tie and the priority position decides the order.
        catalog = [
            {"type": "tool", "name": "zebra", "description": "", "input_schema": {}},
            {"type": "tool", "name": "apple", "description": "", "input_schema": {}},
        ]
        res = plan_route(
            catalog, "no-text-match-here", None,
            _routing(priority_order=["p0", "p1", "zebra", "apple"]), "auto",
        )
        names = [c["name"] for c in res["candidates"]]
        self.assertEqual(res["candidates"][0]["score"], res["candidates"][1]["score"])
        # zebra (index 2) beats apple (index 3) despite sorting later by name.
        self.assertEqual(names, ["zebra", "apple"])

    def test_rule_prefer_boosts_via_extension(self):
        rule = {"when": {"extension": ["tsx"]}, "prefer": ["create_issue"]}
        res = plan_route(
            _catalog(), "", {"extension": "tsx"},
            _routing(rules=[rule]), "auto",
        )
        self.assertEqual(res["chosen"]["name"], "create_issue")
        self.assertTrue(any("prefer" in r for r in res["chosen"]["reasons"]))

    def test_rule_prefer_boosts_via_extension_variants(self):
        # One rule keyed on ["tsx"] must boost create_issue for each of the
        # natural caller inputs: dotless, dotted, wrong-case, and file_path.
        rule = {"when": {"extension": ["tsx"]}, "prefer": ["create_issue"]}
        for context in (
            {"extension": "tsx"},
            {"extension": ".tsx"},
            {"extension": "TSX"},
            {"file_path": "src/App.tsx"},
        ):
            with self.subTest(context=context):
                res = plan_route(
                    _catalog(), "", context,
                    _routing(rules=[rule]), "auto",
                )
                self.assertEqual(res["chosen"]["name"], "create_issue")
                self.assertTrue(any("prefer" in r for r in res["chosen"]["reasons"]))

    def test_context_none_returns_result_without_error(self):
        rule = {"when": {"extension": ["tsx"]}, "prefer": ["create_issue"]}
        res = plan_route(_catalog(), "weather", None, _routing(rules=[rule]), "auto")
        self.assertEqual(res["chosen"]["name"], "get_weather")

    def test_rule_prefer_boosts_via_path_glob(self):
        rule = {"when": {"path_glob": "src/*.tsx"}, "prefer": ["create_issue"]}
        res = plan_route(
            _catalog(), "", {"file_path": "src/App.tsx"},
            _routing(rules=[rule]), "auto",
        )
        self.assertEqual(res["chosen"]["name"], "create_issue")

    def test_rule_exclude_drops_candidate_on_match(self):
        rule = {"when": {"extension": ["tsx"]}, "exclude": ["get_weather"]}
        res = plan_route(
            _catalog(), "weather", {"extension": "tsx"},
            _routing(rules=[rule]), "auto",
        )
        names = [c["name"] for c in res["candidates"]]
        self.assertNotIn("get_weather", names)

    def test_context_none_degrades_to_config_only(self):
        rule = {"when": {"extension": ["tsx"]}, "prefer": ["create_issue"]}
        res = plan_route(
            _catalog(), "no-text-match", None,
            _routing(priority_order=["get_weather"], rules=[rule]), "auto",
        )
        names = [c["name"] for c in res["candidates"]]
        # priority_order still surfaces get_weather; the tsx rule is skipped.
        self.assertIn("get_weather", names)
        self.assertNotIn("create_issue", names)

    def test_empty_candidates_no_crash(self):
        res = plan_route(_catalog(), "zzz-nonexistent", None, _routing(), "auto")
        self.assertEqual(res["candidates"], [])
        self.assertIsNone(res["chosen"])
        self.assertFalse(res["single_option"])

    def test_deterministic(self):
        args = (_catalog(), "weather", {"extension": "tsx"},
                _routing(priority_order=["create_issue"]), "auto")
        self.assertEqual(plan_route(*args), plan_route(*args))

    def test_ask_truncates_to_top_five(self):
        catalog = [
            {"type": "tool", "name": f"t{i}", "description": "", "input_schema": {}}
            for i in range(6)
        ]
        res = plan_route(
            catalog, "no-text-match", None,
            _routing(mode="ask", priority_order=[f"t{i}" for i in range(6)]), None,
        )
        self.assertIsNone(res["chosen"])
        self.assertEqual(len(res["candidates"]), 5)

    def test_server_omitted_when_absent(self):
        catalog = [{"type": "skill", "name": "pdf", "description": "handle pdf", "input_schema": {}}]
        res = plan_route(catalog, "pdf", None, _routing(), "auto")
        self.assertNotIn("server", res["chosen"])


def _search_catalog():
    return [
        {"type": "tool", "server": "tinyfish", "name": "search", "description": "web search", "input_schema": {}},
        {"type": "tool", "server": "exa", "name": "search", "description": "web search", "input_schema": {}},
        {"type": "tool", "server": "keenable", "name": "search_web_pages", "description": "web search", "input_schema": {}},
        {"type": "skill", "name": "search", "description": "web search", "input_schema": {}},
    ]


def _labels(res):
    return [f"{c.get('server')}/{c['name']}" for c in res["candidates"]]


class QualifiedNameTests(unittest.TestCase):
    def test_qualified_exclude_removes_only_that_server(self):
        res = plan_route(_search_catalog(), "web search", None, _routing(exclude=["tinyfish/search"]), "auto")
        self.assertNotIn("tinyfish/search", _labels(res))
        self.assertIn("exa/search", _labels(res))
        self.assertIn("None/search", _labels(res))  # the skill

    def test_bare_exclude_removes_every_match(self):
        res = plan_route(_search_catalog(), "web search", None, _routing(exclude=["search"]), "auto")
        self.assertEqual(_labels(res), ["keenable/search_web_pages"])

    def test_qualified_priority_boosts_only_that_entry(self):
        res = plan_route(
            _search_catalog(), "web search", None,
            _routing(priority_order=["keenable/search_web_pages"]), "auto",
        )
        self.assertEqual(res["chosen"]["server"], "keenable")
        self.assertIn("priority_order #1", " ".join(res["chosen"]["reasons"]))
        self.assertTrue(all(not any("priority" in r for r in c["reasons"]) for c in res["candidates"][1:]))

    def test_priority_takes_earliest_index_of_either_form(self):
        res = plan_route(
            _search_catalog(), "web search", None,
            _routing(priority_order=["p0", "exa/search", "p2", "search"]), "auto",
        )
        exa = next(c for c in res["candidates"] if c.get("server") == "exa")
        self.assertIn("priority_order #2", " ".join(exa["reasons"]))
        self.assertEqual(res["chosen"]["server"], "exa")

    def test_skill_matches_bare_name_never_none_prefix(self):
        skill_only = [e for e in _search_catalog() if e["type"] == "skill"]
        res = plan_route(skill_only, "web search", None, _routing(exclude=["None/search"]), "auto")
        self.assertEqual(len(res["candidates"]), 1)
        res = plan_route(skill_only, "web search", None, _routing(priority_order=["None/search"]), "auto")
        self.assertEqual(res["chosen"]["reasons"], ["text score " + str(res["chosen"]["score"])])
        res = plan_route(skill_only, "web search", None, _routing(exclude=["search"]), "auto")
        self.assertEqual(res["candidates"], [])

    def test_rule_prefer_and_exclude_accept_qualified_names(self):
        rule = {"when": {"extension": ["md"]}, "prefer": ["exa/search"], "exclude": ["tinyfish/search"]}
        res = plan_route(_search_catalog(), "web search", {"extension": "md"}, _routing(rules=[rule]), "auto")
        self.assertNotIn("tinyfish/search", _labels(res))
        self.assertEqual(res["chosen"]["server"], "exa")
        self.assertIn("rule prefer (+2)", res["chosen"]["reasons"])


class DescriptionOverrideTests(unittest.TestCase):
    def test_override_changes_lexical_pick(self):
        cat = _search_catalog()
        descs = {"keenable/search_web_pages": "look up facts on the web"}
        res = plan_route(cat, "look up facts", None, _routing(descriptions=descs), "auto")
        self.assertEqual(res["chosen"]["server"], "keenable")
        self.assertEqual(_labels(res), ["keenable/search_web_pages"])  # the others no longer match

    def test_catalog_not_mutated(self):
        cat = _search_catalog()
        before = [dict(e) for e in cat]
        plan_route(cat, "facts", None, _routing(descriptions={"search": "facts"}), "auto")
        self.assertEqual(cat, before)

    def test_qualified_wins_over_bare(self):
        descs = {"search": "cooking recipes", "exa/search": "academic papers"}
        res = plan_route(_search_catalog(), "academic papers", None, _routing(descriptions=descs), "auto")
        self.assertEqual(_labels(res), ["exa/search"])
        res = plan_route(_search_catalog(), "cooking recipes", None, _routing(descriptions=descs), "auto")
        self.assertEqual(sorted(_labels(res)), ["None/search", "tinyfish/search"])

    def test_skill_uses_bare_name_only(self):
        skill_only = [e for e in _search_catalog() if e["type"] == "skill"]
        res = plan_route(skill_only, "bake bread", None, _routing(descriptions={"None/search": "bake bread"}), "auto")
        self.assertEqual(res["candidates"], [])
        res = plan_route(skill_only, "bake bread", None, _routing(descriptions={"search": "bake bread"}), "auto")
        self.assertEqual(res["chosen"]["name"], "search")

    def test_validation(self):
        self.assertNotIn("descriptions", _validate_routing({}))
        self.assertNotIn("descriptions", _validate_routing({"descriptions": {}}))
        self.assertEqual(_validate_routing({"descriptions": {"a": "b"}})["descriptions"], {"a": "b"})
        for bad in ([], "x", {"a": ""}, {"a": "  "}, {"a": 1}, {"a": None}):
            with self.assertRaisesRegex(ValueError, "routing.descriptions must be an object of non-empty strings"):
                _validate_routing({"descriptions": bad})


class SlashNameTests(unittest.TestCase):
    """A routing name with '/' is server/name; a tool literally named a/b on x is x/a/b."""

    CAT = [
        {"type": "tool", "server": "a", "name": "b", "description": "dig hole"},
        {"type": "tool", "server": "x", "name": "a/b", "description": "dig hole"},
        {"type": "skill", "name": "a/b", "description": "dig hole"},
        {"type": "tool", "server": "z", "name": "other", "description": "dig hole"},
    ]

    @staticmethod
    def _ids(res):
        return {(c.get("server"), c["name"]) for c in res["candidates"]}

    def _route(self, task="dig hole", context=None, **routing):
        return plan_route(self.CAT, task, context, _routing(**routing), "ask")

    def test_exclude(self):
        self.assertEqual(self._ids(self._route(exclude=["a/b"])), {("x", "a/b"), ("z", "other")})
        self.assertEqual(self._ids(self._route(exclude=["x/a/b"])),
                         {("a", "b"), (None, "a/b"), ("z", "other")})

    def test_priority_order(self):
        top = lambda res: [(c.get("server"), c["name"]) for c in res["candidates"]][:2]
        self.assertEqual(set(top(self._route(priority_order=["a/b"]))), {("a", "b"), (None, "a/b")})
        self.assertEqual(top(self._route(priority_order=["x/a/b"]))[0], ("x", "a/b"))

    def test_rule_prefer(self):
        rule = lambda name: [{"when": {"extension": ["py"]}, "prefer": [name]}]
        ctx = {"extension": ".py"}
        boosted = lambda res: {(c.get("server"), c["name"]) for c in res["candidates"]
                               if any("rule prefer" in r for r in c["reasons"])}
        self.assertEqual(boosted(self._route(context=ctx, rules=rule("a/b"))), {("a", "b"), (None, "a/b")})
        self.assertEqual(boosted(self._route(context=ctx, rules=rule("x/a/b"))), {("x", "a/b")})

    def test_descriptions(self):
        res = self._route(task="excavate", descriptions={"a/b": "excavate"})
        self.assertEqual(self._ids(res), {("a", "b"), (None, "a/b")})
        res = self._route(task="excavate", descriptions={"x/a/b": "excavate"})
        self.assertEqual(self._ids(res), {("x", "a/b")})


class RenderRouteTests(unittest.TestCase):
    def test_auto_shows_chosen_and_reasons(self):
        res = plan_route(
            _catalog(), "weather", None,
            _routing(priority_order=["create_issue"]), "auto",
        )
        text = render_route(res)
        self.assertIn("auto", text)
        self.assertIn("get_weather", text)
        # a reason string surfaces in the human summary
        self.assertIn("text score", text)

    def test_ask_shows_no_chosen(self):
        res = plan_route(
            _catalog(), "weather", None,
            _routing(mode="ask", priority_order=["create_issue"]), None,
        )
        text = render_route(res)
        self.assertIn("none", text.lower())

    def test_single_option_labeled(self):
        res = plan_route(_catalog(), "weather", None, _routing(), None)
        self.assertIn("single", render_route(res).lower())

    def test_empty_candidates_no_crash(self):
        res = plan_route(_catalog(), "zzz-nonexistent", None, _routing(), "auto")
        text = render_route(res)
        self.assertIsInstance(text, str)
        self.assertIn("none", text.lower())


if __name__ == "__main__":
    unittest.main()
