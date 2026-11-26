"""The laya backend with a fake agent shaped like laya 0.5.4's Agent.system_one, plus a real run.

The real test runs only when laya is installed and the pinned laya-typed-decisions snapshot
is already in the Hugging Face cache (no network).
"""
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from tests.fixtures.route_eval import CATALOGS, qualified
from warden import semantic
from warden.routing import _validate_routing, plan_route

HAVE_LAYA = semantic.laya_available()[0]


class FakeAgent:
    """Returns what laya.Agent.system_one returns for one choice question."""

    def __init__(self, probs=None):
        self.probs, self.calls = probs or {}, []

    def system_one(self, state, questions, min_confidence=None):
        self.calls.append((state, questions))
        labels = list(questions["tool"]["criteria"])  # laya's label -> description dict
        raw = [self.probs.get(l, 0.01) for l in labels]
        p = {l: round(v / sum(raw), 4) for l, v in zip(labels, raw)}
        answer = {"type": "choice", "choice": max(p, key=p.get), "probabilities": p,
                  "confidence": 0.5, "answer_confidence": max(p.values()),
                  "action": {"act_probability": 0.9}}
        if min_confidence is not None:  # laya's apply_confidence_gate; absent when no gate is passed
            low = answer["answer_confidence"] < min_confidence
            answer.update(abstention="abstained" if low else "passed", abstention_threshold=min_confidence)
            if low:
                answer["low_confidence"] = True
        return {"model": "laya-rl-agent", "answers": {"tool": answer},
                "usage": {"input_tokens": 100, "output_tokens": 0, "state_tokens": 80,
                          "state_tokens_dropped": 0, "truncated": False, "truncated_questions": []}}


def _entries(n, desc="tool for digging holes in garden soil. More detail here."):
    return [{"type": "tool", "server": f"s{i}", "name": f"t{i}", "description": f"t{i} {desc}"}
            for i in range(n)]


def _long_entries(n):
    # Long English first sentences behind long labels: the worst case for the head budget.
    desc = ("Fetches web pages and renders client-side JavaScript applications, returning clean "
            "markdown with links, tables, headings and metadata for every page that was requested")
    return [{"type": "tool", "server": "a-long-server-name", "name": f"tool_number_{i}",
             "description": desc + ". More."} for i in range(n)]


def _dense_entries(n, kind):
    # Text that packs far more tokens per character than the English the char budget was measured on.
    desc = {"cjk": "网页抓取工具会渲染客户端脚本应用并返回包含链接表格标题和元数据的干净文本内容供后续处理使用。",
            "emoji": "🔧🌐📄🧭🔍🚀📦🧪🔒🧩🛠️📊🗂️🧱🔗🧵🪛🧲📡🧬",
            "code": "fn(x:Dict[str,List[int]])->{k:v**2 for k,v in x.items() if v%3==0}&&!y||z[::-1]#;"}[kind]
    return [{"type": "tool", "server": "srv", "name": f"t{i}", "description": desc * 3} for i in range(n)]


def _no_m2v():
    return mock.patch.object(semantic, "available", return_value=(False, "no"))


class LayaBackendTests(unittest.TestCase):
    def test_probability_order_respected(self):
        agent = FakeAgent({"s0/t0": 0.1, "s1/t1": 0.7, "s2/t2": 0.2})
        with _no_m2v():
            got = semantic.laya_rank("digging holes", _entries(3), agent=agent)
        self.assertEqual([qualified(e) for _, e in got], ["s1/t1", "s2/t2", "s0/t0"])
        self.assertEqual([round(s, 1) for s, _ in got], [0.7, 0.2, 0.1])
        self.assertIsNone(got.abstain)
        state, q = agent.calls[0][0], agent.calls[0][1]["tool"]
        self.assertEqual((q["type"], sorted(q["criteria"])), ("choice", ["s0/t0", "s1/t1", "s2/t2"]))
        self.assertEqual(q["criteria"]["s1/t1"], "t1 tool for digging holes in garden soil.")
        self.assertEqual(state, "Task: digging holes")  # descriptions live in the options, not the state

    def test_abstain_flag_gives_chosen_none_with_candidates(self):
        # warden passes no gate (none ships), so a gated caller stands in to exercise the mapping.
        agent = FakeAgent({"s0/t0": 0.4, "s1/t1": 0.3, "s2/t2": 0.3})
        gated = mock.Mock(system_one=lambda st, q: agent.system_one(st, q, min_confidence=0.9))
        routing = _validate_routing({"semantic": {"enabled": True, "backend": "laya"}})
        rank = lambda task, entries, **kw: semantic.laya_rank(task, entries, agent=gated)
        with _no_m2v(), mock.patch.dict(semantic.BACKENDS, {"laya": (rank, lambda **kw: (True, "ok"))}):
            got = plan_route(_entries(3), "digging holes", None, routing, None)
        self.assertIsNone(got["chosen"])
        self.assertEqual(len(got["candidates"]), 3)
        self.assertIn("laya abstained", got["candidates"][0]["reasons"][-1])

    def test_candidates_come_only_from_the_union(self):
        lex = [{"type": "tool", "server": "lex", "name": f"l{i}", "description": f"shovel l{i}" + " shovel" * (6 - i)}
               for i in range(6)]
        emb = [{"type": "tool", "server": "emb", "name": f"e{i}", "description": f"thing e{i}"} for i in range(6)]
        dense = [(1.0 - i / 10, e) for i, e in enumerate(emb)] + [(0.0, e) for e in lex]
        agent = FakeAgent()
        with mock.patch.object(semantic, "available", return_value=(True, "ok")), \
                mock.patch.object(semantic, "rank", return_value=dense):
            got = semantic.laya_rank("shovel", lex + emb, agent=agent)
        names = [qualified(e) for _, e in got]
        self.assertEqual(len(names), semantic.LAYA_CAP)
        self.assertEqual(len(set(names)), len(names))
        self.assertTrue(set(names) <= {f"lex/l{i}" for i in range(5)} | {f"emb/e{i}" for i in range(5)})
        self.assertEqual(set(agent.calls[0][1]["tool"]["criteria"]), set(names))

    def test_no_gate_is_passed_so_real_laya_never_abstains(self):
        agent = FakeAgent({"s0/t0": 0.34, "s1/t1": 0.33, "s2/t2": 0.33})
        with _no_m2v():
            got = semantic.laya_rank("digging holes", _entries(3), agent=agent)
        self.assertIsNone(got.abstain)

    def test_partial_snapshot_raises_before_laya_loads(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            for f in ("rl_agent_config.json", "model.safetensors"):  # tokenizer/ and encoder/ missing
                pathlib.Path(tmp, f).write_text("{}")
            fake_laya = mock.Mock()
            with mock.patch.object(semantic, "_snapshot", return_value=tmp), \
                    mock.patch.dict(sys.modules, {"laya": fake_laya}), \
                    mock.patch.dict(semantic._laya_slot, {"key": None, "agent": None}):
                ok, why = semantic.laya_available("m", "r" * 8)
            self.assertFalse(ok)
            self.assertIn("FileNotFoundError", why)
            fake_laya.Agent.assert_not_called()
            with mock.patch.object(semantic, "_snapshot", return_value=tmp), \
                    mock.patch.dict(semantic._laya_slot, {"key": None, "agent": None}), \
                    self.assertRaisesRegex(FileNotFoundError, "tokenizer/tokenizer.json"):
                semantic._laya_agent("m", "r")

    def test_no_candidates_skips_the_model(self):
        agent = FakeAgent()
        with _no_m2v():
            got = semantic.laya_rank("zzzz", _entries(3), agent=agent)
        self.assertEqual((list(got), agent.calls), ([], []))

    def test_options_fit_the_head_budget(self):
        # Stdlib stand-in for RealLayaTests.test_8_long_options_are_not_cut: 8 options share
        # LAYA_HEAD_CHARS; 3 options keep up to LAYA_OPTION each.
        for n, room in ((8, semantic.LAYA_HEAD_CHARS // 8), (3, semantic.LAYA_OPTION)):
            state, q = semantic.laya_prompt("a realistic task " * 3, _long_entries(n))
            opts = [f"{k}: {v}" for k, v in q["tool"]["criteria"].items()]
            self.assertEqual(len(opts), n)
            self.assertTrue(all(len(o) == room for o in opts), (n, [len(o) for o in opts]))
            self.assertLessEqual(sum(map(len, opts + [state])) / 4 * 1.2, 1024)  # 4 chars/token, 20% margin

    def test_fit_head_passes_stand_in_agents_through(self):
        _, q = semantic.laya_prompt("a task", _long_entries(8))
        for agent in (FakeAgent(), mock.Mock()):
            self.assertIs(semantic._fit_head(agent, q), q)

    def test_first_sentence(self):
        self.assertEqual(semantic._first_sentence("Dig holes. Then more."), "Dig holes.")
        self.assertEqual(semantic._first_sentence(None), "")

    def test_unavailable_when_laya_missing(self):
        with mock.patch.dict(sys.modules, {"laya": None}):
            ok, why = semantic.laya_available()
        self.assertFalse(ok)
        self.assertIn("warden[laya]", why)


@unittest.skipUnless(HAVE_LAYA, "requires laya and the pinned laya-typed-decisions weights in the local cache")
class RealLayaTests(unittest.TestCase):
    def test_route_uses_laya_and_state_is_not_truncated(self):
        cat = CATALOGS["web_search"]
        routing = _validate_routing({**cat["routing"], "semantic": {"enabled": True, "backend": "laya"}})
        task = cat["cases"][0]["task"]
        got = plan_route(cat["entries"], task, None, routing, None)
        self.assertTrue(got["candidates"])
        self.assertTrue(all("(laya)" in c["reasons"][0] for c in got["candidates"]))
        cands = semantic.laya_candidates(task, cat["entries"])
        agent = semantic._laya_agent(semantic.LAYA_MODEL, semantic.LAYA_REVISION)
        out = agent.system_one(*semantic.laya_prompt(task, cands))
        self.assertIs(out["usage"]["truncated"], False)

    def test_8_long_options_are_not_cut(self):
        from laya.common import build_head
        agent = semantic._laya_agent(semantic.LAYA_MODEL, semantic.LAYA_REVISION)
        _, q = semantic.laya_prompt("a task", _long_entries(8))
        _, _, stats = build_head(agent.tok, agent._to_internal(q["tool"]), agent.cfg["head_max_len"])
        # tokens_per_option is set only when laya cuts every option to fit its head.
        self.assertEqual(stats, {"options": 8, "options_distinct": 8, "tokens_per_option": None})

    def _stats(self, agent, q):
        from laya.common import build_head
        return build_head(agent.tok, agent._to_internal(q["tool"]), agent.cfg["head_max_len"])[2]

    def test_dense_options_are_shaped_to_fit(self):
        agent = semantic._laya_agent(semantic.LAYA_MODEL, semantic.LAYA_REVISION)
        cut = 0
        for kind in ("cjk", "emoji", "code"):
            for n in range(2, 9):
                _, q = semantic.laya_prompt("a task", _dense_entries(n, kind))
                cut += self._stats(agent, q)["tokens_per_option"] is not None  # the char budget alone cuts
                fitted = semantic._fit_head(agent, q)
                self.assertEqual(self._stats(agent, fitted),
                                 {"options": n, "options_distinct": n, "tokens_per_option": None}, (kind, n))
                self.assertEqual(list(fitted["tool"]["criteria"]), list(q["tool"]["criteria"]))
                self.assertTrue(all(fitted["tool"]["criteria"].values()), (kind, n))  # trimmed, not emptied
        self.assertGreater(cut, 3)  # the cases really exercise the trimming

    def test_labels_that_overrun_alone_still_return(self):
        agent = semantic._laya_agent(semantic.LAYA_MODEL, semantic.LAYA_REVISION)
        entries = [{"type": "tool", "server": "s" * 120, "name": f"n{i}", "description": "Digs holes."}
                   for i in range(8)]
        _, q = semantic.laya_prompt("a task", entries)
        fitted = semantic._fit_head(agent, q)
        self.assertEqual(list(fitted["tool"]["criteria"]), list(q["tool"]["criteria"]))
        self.assertIsNotNone(self._stats(agent, fitted)["tokens_per_option"])  # laya still cuts; we gave up


if __name__ == "__main__":
    unittest.main()
