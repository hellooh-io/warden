"""plan_route with routing.engine: a fake engine (no extras), plus the real-model gate.

The gate runs only when model2vec is installed and the pinned snapshot is already
in the local Hugging Face cache (read-only, no network).
"""
import io
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from tests.fixtures.route_eval import CATALOGS, qualified
from tests.test_routing import _catalog
from tests.fixtures.fake_engine import FakeEngine, fuzzy_default, patch_engines
from warden.engines import Decision, model2vec
from warden.routing import _validate_routing, plan_route, render_route

HAVE_M2V = model2vec.available()[0]


def _entries(n):
    return [{"type": "tool", "server": f"s{i}", "name": f"t{i}", "description": f"tool {i}"}
            for i in range(n)]


def _backend(scores, abstain=None, seen=None):
    """An engine scoring entries by name from ``scores`` (default 0.0)."""
    def rank(task, entries, options):
        if seen is not None:
            seen.extend(qualified(e) for e in entries)
        out = Decision((scores.get(e["name"], 0.0), e) for e in entries)
        out.sort(key=lambda p: p[0], reverse=True)
        out.abstain = abstain
        return out
    return {"model2vec": FakeEngine(rank, lambda options: (True, "ok"))}


def _routing(engine_block=None, **overrides):
    block = {"mode": "auto", "priority_order": [], "exclude": [], "rules": [],
             "assist": True, "engine": {"name": "model2vec", **(engine_block or {})}}
    block.update(overrides)
    return _validate_routing(block)


def _route(catalog, routing, scores, task="anything", context=None, mode=None, **kw):
    with patch_engines(_backend(scores, **kw)):
        return plan_route(catalog, task, context, routing, mode)


class EngineRouteTests(unittest.TestCase):
    def test_description_override_reaches_backend_entries(self):
        seen_desc = []

        def rank(task, entries, options):
            seen_desc.extend(e["description"] for e in entries)
            return Decision((0.5, e) for e in entries)
        catalog = _entries(2)
        routing = _routing(descriptions={"s0/t0": "short one", "t1": "short two"})
        with patch_engines({"model2vec": FakeEngine(rank, lambda options: (True, "ok"))}):
            plan_route(catalog, "x", None, routing, None)
        self.assertEqual(seen_desc, ["short one", "short two"])
        self.assertEqual([e["description"] for e in catalog], ["tool 0", "tool 1"])

    def test_top_k_caps_candidates_and_keeps_raw_order(self):
        scores = {f"t{i}": i / 10 for i in range(9)}
        got = _route(_entries(9), _routing(), scores)
        self.assertEqual([c["name"] for c in got["candidates"]], ["t8", "t7", "t6", "t5", "t4"])
        self.assertEqual(got["chosen"]["name"], "t8")
        got = _route(_entries(9), _routing({"top_k": 2}), scores)
        self.assertEqual(len(got["candidates"]), 2)

    def test_no_floor_and_reason_and_raw_score(self):
        got = _route(_entries(2), _routing(), {"t0": 0.014, "t1": 0.00012345})
        self.assertEqual(got["chosen"]["name"], "t0")
        self.assertEqual(got["chosen"]["reasons"], ["model2vec 0.01"])
        self.assertEqual(got["candidates"][1]["score"], 0.0001)
        self.assertEqual(got["chosen"]["server"], "s0")

    def test_priority_does_not_override_unlisted_raw_top(self):
        got = _route(_entries(3), _routing(priority_order=["s1/t1"]), {"t0": 0.71, "t1": 0.68})
        self.assertEqual(got["chosen"]["name"], "t0")
        self.assertFalse(any("tie window" in r for c in got["candidates"] for r in c["reasons"]))

    def test_priority_swaps_between_listed_entries_inside_window(self):
        got = _route(_entries(3), _routing(priority_order=["s1/t1", "t0"]), {"t0": 0.71, "t1": 0.68})
        self.assertEqual(got["chosen"]["name"], "t1")
        self.assertIn("preferred within tie window 0.05 (priority_order #1)", got["chosen"]["reasons"])
        self.assertEqual(got["chosen"]["score"], 0.68)  # boosts never add to the score
        self.assertEqual(got["candidates"][0]["name"], "t0")

    def test_priority_loses_outside_tie_window(self):
        got = _route(_entries(3), _routing(priority_order=["t1", "t0"]), {"t0": 0.71, "t1": 0.63})
        self.assertEqual(got["chosen"]["name"], "t0")
        self.assertFalse(any("tie window" in r for c in got["candidates"] for r in c["reasons"]))

    def test_earliest_priority_wins_among_tied(self):
        got = _route(_entries(3), _routing(priority_order=["t2", "t1", "t0"]),
                     {"t0": 0.70, "t1": 0.69, "t2": 0.68})
        self.assertEqual(got["chosen"]["name"], "t2")

    def test_window_edge_is_inclusive_despite_float_error(self):
        got = _route(_entries(2), _routing(priority_order=["t1", "t0"]), {"t0": 0.75, "t1": 0.70})
        self.assertGreater(0.75 - 0.70, 0.05)  # the raw diff is just over the window
        self.assertEqual(got["chosen"]["name"], "t1")

    def test_rule_prefer_wins_over_unlisted_raw_top_inside_window(self):
        routing = _routing(rules=[{"when": {"extension": ["py"]}, "prefer": ["t1"]}])
        scores = {"t0": 0.50, "t1": 0.48}
        got = _route(_entries(2), routing, scores, context={"extension": "py"})
        self.assertEqual(got["chosen"]["name"], "t1")
        self.assertIn("preferred within tie window 0.05 (rule prefer)", got["chosen"]["reasons"])
        self.assertEqual(_route(_entries(2), routing, scores, context={"extension": "md"})["chosen"]["name"], "t0")

    def test_rule_prefer_beats_priority_order(self):
        routing = _routing(priority_order=["t0"], rules=[{"when": {"extension": ["py"]}, "prefer": ["t1"]}])
        got = _route(_entries(2), routing, {"t0": 0.50, "t1": 0.48}, context={"extension": "py"})
        self.assertEqual(got["chosen"]["name"], "t1")

    def test_rule_prefer_loses_outside_window(self):
        routing = _routing(rules=[{"when": {"extension": ["py"]}, "prefer": ["t1"]}])
        got = _route(_entries(2), routing, {"t0": 0.50, "t1": 0.40}, context={"extension": "py"})
        self.assertEqual(got["chosen"]["name"], "t0")

    def test_backend_abstain_returns_chosen_none(self):
        got = _route(_entries(7), _routing(), {"t0": 0.9}, abstain="laya abstained: out of distribution")
        self.assertIsNone(got["chosen"])
        self.assertEqual(len(got["candidates"]), 5)
        self.assertIn("laya abstained: out of distribution", got["candidates"][0]["reasons"])

    def test_ask_mode_returns_no_chosen(self):
        got = _route(_entries(3), _routing(), {"t0": 0.9}, mode="ask")
        self.assertIsNone(got["chosen"])
        self.assertEqual(got["mode"], "ask")
        self.assertEqual(len(got["candidates"]), 3)

    def test_single_option(self):
        got = _route(_entries(1), _routing(), {}, mode="ask")
        self.assertTrue(got["single_option"])
        self.assertEqual(got["chosen"]["name"], "t0")

    def test_exclude_bare_and_qualified(self):
        catalog = _entries(3) + [{"type": "tool", "server": "other", "name": "t1", "description": ""}]
        seen = []
        got = _route(catalog, _routing(exclude=["t0", "other/t1"]), {}, seen=seen)
        self.assertEqual(seen, ["s1/t1", "s2/t2"])
        self.assertEqual({qualified(c) for c in got["candidates"]}, {"s1/t1", "s2/t2"})

    def test_rule_exclude_removes_entry(self):
        routing = _routing(rules=[{"when": {"extension": ["py"]}, "exclude": ["t0"]}])
        got = _route(_entries(2), routing, {"t0": 0.9}, context={"file_path": "a.py"})
        self.assertEqual([c["name"] for c in got["candidates"]], ["t1"])


class FallbackTests(unittest.TestCase):
    def setUp(self):
        # warn-once is per process, so each test starts fresh; absent config is the lexical baseline here.
        for patch in (mock.patch("warden.routing._warned", set()), fuzzy_default()):
            patch.start()
            self.addCleanup(patch.stop)

    def _lexical(self, routing):
        with mock.patch("sys.stderr", new_callable=io.StringIO):  # the once-per-process fallback warning
            return plan_route(_catalog(), "create a github issue", None, routing, None)

    def test_leftover_semantic_key_is_ignored(self):
        self.assertEqual(_validate_routing({"semantic": {"enabled": True}}), _validate_routing({}))

    def test_unavailable_warns_once_per_engine_whatever_the_why(self):
        whys = iter(f"varying why {i}" for i in range(10))
        fake = FakeEngine(None, lambda options: (False, next(whys)))
        with patch_engines({"model2vec": fake}), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            for _ in range(3):
                plan_route(_catalog(), "zzz", None, _routing(), None)
        self.assertEqual(err.getvalue().count("warden: engine model2vec unavailable"), 1)

    def test_engine_reasons_follow_its_pairs_through_the_sort(self):
        def rank(task, entries, options):  # not decided: routing sorts by score, reasons ride along
            return Decision([(0.1, entries[0]), (0.9, entries[1])], reasons=["low one", "high one"])
        with patch_engines({"model2vec": FakeEngine(rank)}):
            got = plan_route(_entries(2), "x", None, _routing(), None)
        self.assertEqual([(c["name"], c["reasons"]) for c in got["candidates"]],
                         [("t1", ["high one"]), ("t0", ["low one"])])

    def test_engine_absent_is_unchanged(self):
        base = _validate_routing({})
        self.assertNotIn("engine", base)
        got = self._lexical(base)
        self.assertEqual(got, self._lexical({"mode": "auto", "priority_order": [], "exclude": [], "rules": []}))
        self.assertFalse(any("semantic" in r for c in got["candidates"] for r in c["reasons"]))

    def _assert_fallback(self, routing, why_part):
        base = self._lexical(_validate_routing({}))
        got = self._lexical(routing)
        self.assertEqual([(c["name"], c["score"]) for c in got["candidates"]],
                         [(c["name"], c["score"]) for c in base["candidates"]])
        self.assertEqual(got["chosen"]["name"], base["chosen"]["name"])
        last = got["chosen"]["reasons"][-1]
        self.assertTrue(last.startswith("engine model2vec unavailable: ") and last.endswith("; fuzzy fallback"), last)
        self.assertIn(why_part, last)

    def test_explicit_fuzzy_is_identical_to_absent(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            got = plan_route(_catalog(), "create a github issue", None, _routing({"name": "fuzzy"}), None)
        self.assertEqual(got, self._lexical(_validate_routing({})))
        self.assertEqual(err.getvalue(), "")

    def test_non_finite_score_falls_back(self):
        with patch_engines(_backend({"create_issue": float("nan")})):
            self._assert_fallback(_routing(), "non-finite")

    def test_fallback_warns_once_on_stderr(self):
        with patch_engines({"model2vec": FakeEngine(None, lambda options: (False, "why-once-xyz"))}), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            plan_route(_catalog(), "zzz no match", None, _routing(), None)  # zero candidates
            plan_route(_catalog(), "zzz no match", None, _routing(), None)
        self.assertEqual(err.getvalue(), "warden: engine model2vec unavailable: why-once-xyz; fuzzy fallback\n")

    def test_exception_warning_keyed_on_type_not_message(self):
        n = iter(range(100))
        def boom(task, entries, options):
            raise LookupError(f"varying {next(n)}")
        with patch_engines({"model2vec": FakeEngine(boom, lambda options: (True, "ok"))}), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            for _ in range(3):
                plan_route(_catalog(), "zzz", None, _routing(), None)
        self.assertEqual(err.getvalue().count("LookupError"), 1)

    def test_warning_survives_broken_stderr(self):
        class Broken(io.StringIO):
            def write(self, s):
                raise OSError("closed")
        with patch_engines({"model2vec": FakeEngine(None, lambda options: (False, "why-broken-xyz"))}), \
                mock.patch("sys.stderr", new=Broken()):
            got = plan_route(_catalog(), "create a github issue", None, _routing(), None)
        self.assertIn("why-broken-xyz", got["chosen"]["reasons"][-1])

    def test_unavailable_falls_back_with_reason(self):
        with patch_engines({"model2vec": FakeEngine(None, lambda options: (False, "no weights"))}):
            self._assert_fallback(_routing(), "no weights")

    def test_exception_falls_back_with_reason(self):
        def boom(task, entries, options):
            raise RuntimeError("kaboom")
        with patch_engines({"model2vec": FakeEngine(boom, lambda options: (True, "ok"))}):
            self._assert_fallback(_routing(), "RuntimeError: kaboom")

    def test_unimportable_engine_falls_back_with_reason(self):
        routing = _routing({"name": "no_such_module_xyz:Engine"})
        self.assertEqual(routing["engine"]["name"], "no_such_module_xyz:Engine")  # kept, so route() can say why
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            got = plan_route(_catalog(), "create a github issue", None, routing, None)
        self.assertEqual(got["reason"], "engine no_such_module_xyz:Engine unavailable: ModuleNotFoundError: "
                                        "No module named 'no_such_module_xyz'; fuzzy fallback")

    def test_fallback_sets_top_level_reason_even_with_no_candidates(self):
        with patch_engines({"model2vec": FakeEngine(None, lambda options: (False, "why-top-xyz"))}):
            empty = self._lexical_task(_routing(), "zzz no match")
            hit = self._lexical(_routing())
        msg = "engine model2vec unavailable: why-top-xyz; fuzzy fallback"
        self.assertEqual(empty, {"mode": "auto", "single_option": False, "chosen": None,
                                 "candidates": [], "reason": msg})
        self.assertEqual(hit["reason"], msg)
        self.assertEqual(hit["chosen"]["reasons"][-1], msg)  # per-candidate reason kept
        self.assertIn(f"reason: {msg}", render_route(empty))

    def test_no_reason_when_absent_fuzzy_or_engine_ran(self):
        for routing in (_validate_routing({}), _routing({"name": "fuzzy"})):
            self.assertNotIn("reason", self._lexical_task(routing, "zzz no match"))
            self.assertNotIn("reason", self._lexical(routing))
        self.assertNotIn("reason", _route(_entries(2), _routing(), {"t0": 0.9}))
        self.assertNotIn("reason:", render_route(self._lexical(_validate_routing({}))))

    def _lexical_task(self, routing, task):
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            return plan_route(_catalog(), task, None, routing, None)

    def test_model_and_revision_are_passed_through(self):
        calls = []
        def avail(options):
            calls.append(options)
            return False, "x"
        with patch_engines({"model2vec": FakeEngine(None, avail)}):
            self._lexical(_routing({"model": "m", "revision": "r"}))
            self._lexical(_routing())
        self.assertEqual(calls, [{"model": "m", "revision": "r"}, {}])


class DefaultEngineTests(unittest.TestCase):
    """No routing.engine: model2vec when it can run, else fuzzy without a word."""

    def setUp(self):
        patch = mock.patch("warden.routing._warned", set())
        patch.start()
        self.addCleanup(patch.stop)

    def _route(self, routing, fake):
        with patch_engines({"model2vec": fake}), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            got = plan_route(_catalog(), "create a github issue", None, routing, None)
        return got, err.getvalue()

    def test_absent_block_uses_model2vec_when_available(self):
        got, err = self._route(_validate_routing({"assist": True}), _backend({"get_weather": 0.9, "create_issue": 0.1})["model2vec"])
        self.assertEqual(got["chosen"]["name"], "get_weather")
        self.assertEqual(got["chosen"]["reasons"], ["model2vec 0.90"])
        self.assertEqual(err, "")

    def test_absent_block_falls_back_to_fuzzy_silently(self):
        fake = FakeEngine(None, lambda options: (False, "model2vec not installed"))
        got, err = self._route(_validate_routing({"assist": True}), fake)
        want = plan_route(_catalog(), "create a github issue", None, {"assist": True, "engine": {"name": "fuzzy"}}, None)
        self.assertEqual((got, err), (want, ""))
        self.assertNotIn("reason", got)
        self.assertFalse(any("unavailable" in r for c in got["candidates"] for r in c["reasons"]))

    def test_assist_off_never_loads_an_engine_even_when_one_is_configured(self):
        for routing in ({}, {"engine": {"name": "model2vec"}}, {"assist": False, "engine": {"name": "laya"}}):
            with self.subTest(routing=routing), mock.patch("warden.engines.get_engine",
                                                           side_effect=AssertionError("loaded an engine")):
                got = plan_route(_catalog(), "create a github issue", None, _validate_routing(routing), None)
                want = plan_route(_catalog(), "create a github issue", None, {"engine": {"name": "fuzzy"}}, None)
                self.assertEqual(got, want)
                self.assertNotIn("reason", got)

    def test_assist_must_be_a_bool(self):
        with self.assertRaisesRegex(ValueError, "routing.assist must be true or false"):
            _validate_routing({"assist": "yes"})

    def test_explicit_model2vec_keeps_its_fallback_reason_and_warning(self):
        fake = FakeEngine(None, lambda options: (False, "no weights"))
        got, err = self._route(_routing(), fake)
        self.assertEqual(got["reason"], "engine model2vec unavailable: no weights; fuzzy fallback")
        self.assertEqual(err, "warden: engine model2vec unavailable: no weights; fuzzy fallback\n")


@unittest.skipUnless(HAVE_M2V, "requires model2vec and the pinned weights in the local cache")
class RealModelGateTests(unittest.TestCase):
    def test_shovels_all_cases_pick_expected(self):
        cat = CATALOGS["shovels"]
        routing = _validate_routing({**cat["routing"], "assist": True, "engine": {"name": "model2vec"}})
        for case in cat["cases"]:
            with self.subTest(task=case["task"]):
                got = plan_route(cat["entries"], case["task"], None, routing, None)
                self.assertTrue(any(r.startswith("model2vec ") for r in got["chosen"]["reasons"]))
                self.assertEqual(qualified(got["chosen"]), case["expected"])


if __name__ == "__main__":
    unittest.main()
