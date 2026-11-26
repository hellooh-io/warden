"""warden.visibility: the name resolver, workflow validation and hiding."""
import io
import unittest
from unittest import mock

from warden import visibility as V
from warden.autostart import collect_auto_start


def _skill(name, path, description=""):
    return {"type": "skill", "name": name, "description": description, "path": path, "content": name}


SKILLS = [
    _skill("deploy", "/s/deploy/SKILL.md", "Deploy the app. Runs build then ship."),
    _skill("build", "/s/build/SKILL.md", "Build it"),
    _skill("ship", "/s/ship/SKILL.md"),
    _skill("notify", "/s/notify/SKILL.md"),
    _skill("build", "/c/mkt/pa/1.0/skills/build/SKILL.md"),
    _skill("build", "/c/mkt/pb/2.0/skills/build/SKILL.md"),
]


class ResolveNamesTests(unittest.TestCase):
    def test_missing_ambiguous_and_plugin_names(self):
        found, missing, ambiguous = V.resolve_names(SKILLS, ["build", "nope", "pb:build", "ship"])
        self.assertEqual(list(found), ["build", "pb:build", "ship"])
        self.assertEqual(found["build"]["path"], "/s/build/SKILL.md")  # first wins, as use_skill does
        self.assertEqual(found["pb:build"]["path"], "/c/mkt/pb/2.0/skills/build/SKILL.md")
        self.assertEqual((missing, ambiguous), (["nope"], ["build"]))

    def test_auto_start_keeps_its_contract(self):
        chosen, missing = collect_auto_start(SKILLS, ["ship", "gone", "pa:build"])
        self.assertEqual([s["path"] for s in chosen], ["/s/ship/SKILL.md", "/c/mkt/pa/1.0/skills/build/SKILL.md"])
        self.assertEqual(missing, ["gone"])


class WorkflowTests(unittest.TestCase):
    def test_nested_hiding(self):
        wf = V.validate_workflows({"deploy": ["ship"], "ship": ["notify"]})
        names = [e["name"] for e in V.visible(SKILLS, wf)]
        self.assertIn("deploy", names)
        self.assertNotIn("ship", names)
        self.assertNotIn("notify", names)

    def test_cycle_raises_and_names_it(self):
        with self.assertRaisesRegex(ValueError, "cycle: deploy -> ship -> deploy"):
            V.validate_workflows({"deploy": ["ship"], "ship": ["deploy"]})
        with self.assertRaisesRegex(ValueError, "cycle"):
            V.validate_workflows({"deploy": ["deploy"]})

    def test_cycle_through_a_plugin_name_raises_with_skills(self):
        block = {"deploy": ["pa:build"], "build": ["deploy"]}
        V.validate_workflows(block)  # by name alone, no cycle
        skills = [s for s in SKILLS if s["path"] != "/s/build/SKILL.md"]  # so build is pa's build
        with self.assertRaisesRegex(ValueError, "cycle"):
            V.validate_workflows(block, skills)

    def test_bad_shapes_raise(self):
        for bad in ([], {"deploy": "build"}, {"deploy": [1]}, {"": ["x"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                V.validate_workflows(bad)

    def test_tool_with_a_hidden_skills_name_stays_visible(self):
        tool = {"type": "tool", "server": "s", "name": "build", "description": ""}
        got = V.visible(SKILLS + [tool], {"deploy": ["build"]})
        self.assertIn(tool, got)

    def test_plugin_child_hides_only_that_plugins_skill(self):
        got = {e["path"] for e in V.visible(SKILLS, {"deploy": ["pa:build"]})}
        self.assertNotIn("/c/mkt/pa/1.0/skills/build/SKILL.md", got)
        self.assertIn("/s/build/SKILL.md", got)
        self.assertIn("/c/mkt/pb/2.0/skills/build/SKILL.md", got)

    def test_ambiguous_bare_child_hides_first_and_warns(self):
        V._noted.clear()
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            got = {e["path"] for e in V.visible(SKILLS, {"deploy": ["build"]})}
        self.assertNotIn("/s/build/SKILL.md", got)
        self.assertIn("/c/mkt/pa/1.0/skills/build/SKILL.md", got)
        self.assertIn("matches several skills", err.getvalue())

    def test_children_of_in_config_order(self):
        wf = {"deploy": ["ship", "build", "gone"]}
        self.assertEqual([c["name"] for c in V.children_of("deploy", wf, SKILLS)], ["ship", "build"])
        self.assertEqual(V.children_of("ship", wf, SKILLS), [])

    def test_first_sentence(self):
        self.assertEqual(V.first_sentence("Deploy the app. Runs build."), "Deploy the app.")
        self.assertEqual(V.first_sentence("one\ntwo"), "one")
        self.assertEqual(len(V.first_sentence("x" * 500)), 160)


if __name__ == "__main__":
    unittest.main()
