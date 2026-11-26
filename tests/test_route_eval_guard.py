"""Guard the eval labels: ``lexical`` cases pass under today's lexical routing
with DEFAULT_ROUTING, ``lexical_hard`` cases fail or score 0 there.

If this fails, lexical scoring changed: report it, do not edit the locked cases.
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from tests.fixtures.route_eval import CATALOGS, qualified
from warden.routing import DEFAULT_ROUTING, plan_route


from tests.fixtures.fake_engine import fuzzy_default

_lexical = fuzzy_default()
setUpModule, tearDownModule = _lexical.start, _lexical.stop  # these test the lexical path


class RouteEvalGuardTests(unittest.TestCase):
    def test_labels_match_lexical_routing(self):
        for catalog_name, catalog in CATALOGS.items():
            for case in catalog["cases"]:
                with self.subTest(catalog=catalog_name, task=case["task"]):
                    chosen = plan_route(catalog["entries"], case["task"], None, DEFAULT_ROUTING, None)["chosen"]
                    right = chosen is not None and qualified(chosen) == case["expected"]
                    if case["label"] == "lexical":
                        self.assertTrue(right, f"lexical case picked {chosen and qualified(chosen)}")
                    else:
                        self.assertEqual(case["label"], "lexical_hard")
                        self.assertFalse(right, "lexical_hard case is right under lexical routing")

    def test_eight_cases_per_catalog(self):
        self.assertEqual({k: len(c["cases"]) for k, c in CATALOGS.items()}, {"shovels": 8, "web_search": 8})


if __name__ == "__main__":
    unittest.main()
