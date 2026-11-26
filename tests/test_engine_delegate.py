"""The delegate engine: candidates for the calling agent's subagent, no model in warden."""
import io
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from tests.fixtures.route_eval import CATALOGS, qualified
from warden.engines import delegate, get_engine, model2vec
from warden.routing import DELEGATE_TOP_K, _validate_routing, plan_route

HAVE_M2V = model2vec.available()[0]
SHOVELS = CATALOGS["shovels"]["entries"]


def _dense(entries, order):
    """model2vec's ranking of the entries it is given (descriptions applied), in ``order``."""
    rank = {qualified(e): i for i, e in enumerate(order)}
    return [(1.0, e) for e in sorted((e for e in entries if qualified(e) in rank), key=lambda e: rank[qualified(e)])]


def _route(task, routing=None, mode=None, dense=None):
    routing = _validate_routing({**(routing or {}), "assist": True, "engine": {"name": "delegate", **(routing or {}).get("engine", {})}})
    with mock.patch.object(model2vec, "available", return_value=(dense is not None, "x")), \
            mock.patch.object(model2vec, "rank", side_effect=lambda t, ents: _dense(ents, dense or [])), \
            mock.patch("sys.stderr", new_callable=io.StringIO):
        return plan_route(SHOVELS, task, None, routing, mode)


class DelegateTests(unittest.TestCase):
    def test_hands_the_pick_to_the_agent_with_descriptions(self):
        dense = list(reversed(SHOVELS))
        got = _route("dig a hole", {"descriptions": {"site/backhoe": "big digger"}}, dense=dense)
        self.assertIsNone(got["chosen"])
        self.assertEqual(got["delegate"], delegate.INSTRUCTION)
        self.assertNotIn("reason", got)
        names = [qualified(c) for c in got["candidates"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), {qualified(e) for e in SHOVELS})
        by_name = {qualified(c): c for c in got["candidates"]}
        self.assertEqual(by_name["site/backhoe"]["description"], "big digger")  # the routing description
        self.assertTrue(all(c["reasons"] == ["ranked by fuzzy+model2vec"] for c in got["candidates"]))
        scores = [c["score"] for c in got["candidates"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_paraphrase_on_bare_install_pads_in_catalog_order(self):
        got = _route("putting in some tulip bulbs")  # fuzzy finds nothing, no model2vec
        self.assertEqual([qualified(c) for c in got["candidates"]], [qualified(e) for e in SHOVELS])
        self.assertTrue(all(c["reasons"] == ["unranked (catalog order)"] for c in got["candidates"]))
        self.assertEqual(got["delegate"], delegate.INSTRUCTION)

    def test_ranked_first_then_padding(self):
        got = _route("dig a hole")
        lexical = plan_route(SHOVELS, "dig a hole", None, {"assist": True, "engine": {"name": "fuzzy"}}, None)
        n = len(lexical["candidates"])
        self.assertEqual({c["name"] for c in got["candidates"][:n]}, {c["name"] for c in lexical["candidates"]})
        self.assertEqual([c["reasons"][0] for c in got["candidates"]],
                         ["ranked by fuzzy"] * n + ["unranked (catalog order)"] * (len(SHOVELS) - n))

    def test_top_k_caps_and_a_single_candidate_is_still_delegated(self):
        got = _route("dig a hole", {"engine": {"top_k": 1}}, mode="auto", dense=SHOVELS)
        self.assertEqual((len(got["candidates"]), got["single_option"], got["chosen"]), (1, True, None))
        self.assertIn("delegate", got)

    def test_default_cut_is_twenty(self):
        catalog = [{"type": "tool", "server": "s", "name": f"t{i}", "description": f"tool {i}"} for i in range(30)]
        routing = _validate_routing({"assist": True, "engine": {"name": "delegate"}})
        with mock.patch.object(model2vec, "available", return_value=(False, "x")):
            got = plan_route(catalog, "zzz", None, routing, None)
        self.assertEqual(len(got["candidates"]), DELEGATE_TOP_K)

    def test_tie_window_is_rejected_because_the_order_is_decided(self):
        with self.assertRaisesRegex(ValueError, "delegate does not use tie_window: its order is decided"):
            _validate_routing({"assist": True, "engine": {"name": "delegate", "tie_window": 0.1}})

    def test_exclude_applies_and_no_candidates_drops_the_instruction(self):
        got = _route("dig a hole", {"exclude": [e["name"] for e in SHOVELS]}, dense=[])
        self.assertEqual((got["chosen"], got["candidates"]), (None, []))
        self.assertNotIn("delegate", got)

    def test_engine_contract(self):
        engine = get_engine("delegate")
        self.assertEqual(engine.available({}), (True, "ok"))
        self.assertEqual(engine.validate({}), {})
        for bad in ({"model": "m"}, {"max_candidates": 3}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "delegate takes only top_k"):
                engine.validate(bad)


@unittest.skipUnless(HAVE_M2V, "requires model2vec and the pinned potion-base-32M snapshot")
class RealDelegateTests(unittest.TestCase):
    def test_semantic_candidates_reach_the_agent(self):
        routing = _validate_routing({"assist": True, "engine": {"name": "delegate"}})
        got = plan_route(SHOVELS, "putting in some tulip bulbs", None, routing, None)
        self.assertIsNone(got["chosen"])
        self.assertIn("delegate", got)
        self.assertIn("hand_trowel", [c["name"] for c in got["candidates"]])


if __name__ == "__main__":
    unittest.main()
