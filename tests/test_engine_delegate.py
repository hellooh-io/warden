"""The delegate engine: candidates for the calling agent's subagent, no model in warden."""
import io
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from tests.fixtures.route_eval import CATALOGS, qualified
from warden.engines import delegate, get_engine, model2vec
from warden.routing import _validate_routing, plan_route

HAVE_M2V = model2vec.available()[0]
SHOVELS = CATALOGS["shovels"]["entries"]


def _route(task, routing=None, mode=None, dense=None):
    routing = _validate_routing({**(routing or {}), "engine": {"name": "delegate", **(routing or {}).get("engine", {})}})
    with mock.patch.object(model2vec, "available", return_value=(dense is not None, "x")), \
            mock.patch.object(model2vec, "rank", return_value=[(1.0, e) for e in dense or []]), \
            mock.patch("sys.stderr", new_callable=io.StringIO):
        return plan_route(SHOVELS, task, None, routing, mode)


class DelegateTests(unittest.TestCase):
    def test_hands_the_pick_to_the_agent(self):
        got = _route("dig a hole", dense=list(reversed(SHOVELS)))
        self.assertIsNone(got["chosen"])
        self.assertEqual(got["delegate"], delegate.INSTRUCTION)
        self.assertNotIn("reason", got)
        names = [qualified(c) for c in got["candidates"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), {qualified(e) for e in SHOVELS})

    def test_fuzzy_alone_when_model2vec_is_missing(self):
        got = _route("dig a hole")
        lexical = plan_route(SHOVELS, "dig a hole", None, _validate_routing({}), None)
        self.assertEqual({c["name"] for c in got["candidates"]}, {c["name"] for c in lexical["candidates"]})
        self.assertIsNone(got["chosen"])

    def test_top_k_caps_and_a_single_candidate_is_still_delegated(self):
        got = _route("dig a hole", {"engine": {"top_k": 1}}, mode="auto", dense=SHOVELS)
        self.assertEqual((len(got["candidates"]), got["single_option"], got["chosen"]), (1, True, None))
        self.assertIn("delegate", got)

    def test_exclude_applies_and_no_candidates_drops_the_instruction(self):
        got = _route("dig a hole", {"exclude": [e["name"] for e in SHOVELS]}, dense=[])
        self.assertEqual((got["chosen"], got["candidates"]), (None, []))
        self.assertNotIn("delegate", got)

    def test_engine_contract(self):
        engine = get_engine("delegate")
        self.assertEqual(engine.available({}), (True, "ok"))
        with self.assertRaises(ValueError):
            engine.validate({"model": "m"})


@unittest.skipUnless(HAVE_M2V, "requires model2vec and the pinned potion-base-32M snapshot")
class RealDelegateTests(unittest.TestCase):
    def test_semantic_candidates_reach_the_agent(self):
        routing = _validate_routing({"engine": {"name": "delegate"}})
        got = plan_route(SHOVELS, "putting in some tulip bulbs", None, routing, None)
        self.assertIsNone(got["chosen"])
        self.assertIn("delegate", got)
        self.assertIn("hand_trowel", [c["name"] for c in got["candidates"]])


if __name__ == "__main__":
    unittest.main()
