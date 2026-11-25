"""Route eval set: catalogs, their routing config and expected picks.

LOCKED (plans/semantic-routing.md, unit 2): the cases, expected picks and
routing configs below. Never edit them to make an eval pass; report misses.

An expected pick is ``server/name`` for a tool with a server and the bare
name otherwise. ``lexical`` cases are right under lexical scoring with
DEFAULT_ROUTING; ``lexical_hard`` cases are wrong or score 0 there.
"""
import json
import pathlib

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

WEB_SEARCH = json.loads(
    (pathlib.Path(__file__).resolve().parent / "web_search_catalog.json").read_text(encoding="utf-8")
)["entries"]

CATALOGS = {
    "shovels": {
        "entries": SHOVELS,
        "routing": {"mode": "auto", "priority_order": [], "exclude": [], "rules": []},
        "cases": [
            {"task": "I am gardening and need to dig a hole", "expected": "garden/hand_trowel", "label": "lexical"},
            {"task": "I need to dig a deep hole for a fence post", "expected": "hardware/spade", "label": "lexical"},
            {"task": "dig a foundation on a construction site", "expected": "site/backhoe", "label": "lexical"},
            {"task": "putting in some tulip bulbs", "expected": "garden/hand_trowel", "label": "lexical_hard"},
            {"task": "pouring a slab for a new garage", "expected": "site/backhoe", "label": "lexical_hard"},
            {"task": "burying the family dog in the backyard", "expected": "hardware/spade", "label": "lexical_hard"},
            {"task": "repotting my basil", "expected": "garden/hand_trowel", "label": "lexical_hard"},
            {"task": "excavating a basement for a new house", "expected": "site/backhoe", "label": "lexical_hard"},
        ],
    },
    "web_search": {
        "entries": WEB_SEARCH,
        "routing": {
            "mode": "auto",
            "priority_order": ["keenable/search_web_pages", "tinyfish/search"],
            "exclude": ["use-tinyfish"],
            "rules": [],
        },
        "cases": [
            {"task": "what is the current price of a Vercel Pro plan", "expected": "keenable/search_web_pages", "label": "lexical_hard"},
            {"task": "who won the election yesterday", "expected": "keenable/search_web_pages", "label": "lexical_hard"},
            {"task": "summarize the article at this link", "expected": "keenable/fetch_page_content", "label": "lexical_hard"},
            {"task": "log into the vendor portal and download last month invoice", "expected": "tinyfish/run_web_automation", "label": "lexical_hard"},
            {"task": "sign in to the supplier dashboard and submit the order form", "expected": "tinyfish/run_web_automation", "label": "lexical_hard"},
            {"task": "read this React single-page app that renders client-side", "expected": "tinyfish/fetch_content", "label": "lexical"},
            {"task": "write me a cited multi-source report comparing vector databases", "expected": "tinyfish/run_deep_research", "label": "lexical"},
            {"task": "an in-depth investigation with sources on EV battery supply chains", "expected": "tinyfish/run_deep_research", "label": "lexical"},
        ],
    },
}


def qualified(entry):
    """``server/name`` for an entry or route candidate with a server, else the bare name."""
    server = entry.get("server")
    return f"{server}/{entry['name']}" if server is not None else entry["name"]
