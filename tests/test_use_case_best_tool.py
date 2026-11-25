"""Use case: several tools do "the same thing" (dig), and the agent states the job.

The agent says what it is doing ("I am gardening and need to dig a hole") and
warden must return the tool built for that job, not the one with the longest
description. Matching is lexical: it works because the trowel's description
says "gardening", not because warden understands intent.

Run: python3 -m unittest tests.test_use_case_best_tool
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from warden.routing import DEFAULT_ROUTING, plan_route
from warden.search import score, search_catalog

SHOVELS = [
    {
        "type": "tool", "server": "garden", "name": "hand_trowel",
        "description": "Small hand shovel for gardening: dig planting holes, "
                       "transplant seedlings, weed flower beds.",
        "input_schema": {"properties": {"depth_cm": {}, "plant": {}}},
    },
    {
        "type": "tool", "server": "hardware", "name": "spade",
        "description": "Full-size digging spade for deep holes by hand: graves, "
                       "fence posts, tree root balls, drainage trenches.",
        "input_schema": {"properties": {"depth_cm": {}, "width_cm": {}}},
    },
    {
        "type": "tool", "server": "site", "name": "backhoe",
        "description": "Hydraulic excavator for construction sites: foundations, "
                       "utility trenches, large-scale earthmoving and demolition "
                       "across an area.",
        "input_schema": {"properties": {"site_id": {}, "volume_m3": {}, "operator": {}}},
    },
]

CASES = [
    ("I am gardening and need to dig a hole", "hand_trowel"),
    ("I need to dig a deep hole for a fence post", "spade"),
    ("dig a foundation on a construction site", "backhoe"),
    # Paraphrase not used while writing the descriptions.
    ("transplanting tomato seedlings into the vegetable bed", "hand_trowel"),
]


class BestToolForTheJobTests(unittest.TestCase):
    def test_route_picks_the_tool_for_the_stated_job(self):
        for task, expected in CASES:
            with self.subTest(task=task):
                res = plan_route(SHOVELS, task, None, DEFAULT_ROUTING, None)
                self.assertEqual(res["chosen"]["name"], expected)

    def test_search_ranks_the_tool_for_the_stated_job_first(self):
        for task, expected in CASES:
            with self.subTest(task=task):
                self.assertEqual(search_catalog(SHOVELS, task)[0]["name"], expected)

    def test_filler_words_score_nothing(self):
        # "a", "I", "am", "and" used to count every matching letter, so the
        # longest description (the backhoe) won every prompt.
        for entry in SHOVELS:
            self.assertEqual(score(entry, "I am a and the"), 0)

    def test_query_word_does_not_prefix_match_filler_in_description(self):
        entry = {"name": "x", "description": "Use this for the theme and for the list"}
        for query in ("format the output", "forecast", "android", "user"):
            with self.subTest(query=query):
                self.assertEqual(score(entry, query), 0)

    def test_description_length_alone_does_not_win(self):
        res = plan_route(SHOVELS, "I am gardening", None, DEFAULT_ROUTING, None)
        self.assertEqual(res["chosen"]["name"], "hand_trowel")
        self.assertTrue(res["single_option"])


if __name__ == "__main__":
    unittest.main()
