"""The laya engine (vega) with a fake agent shaped like laya 0.5.4's VegaAgent.predict,
plus real runs.

The real tests run only when laya is installed and the pinned vega-U and Qwen3.5-0.8B
snapshots are already in the Hugging Face cache (no network).
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from tests.fixtures.route_eval import CATALOGS, qualified
from tests.fixtures.fake_engine import FakeEngine, patch_engines
from warden.engines import _hub, laya, model2vec, union
from warden.routing import _validate_routing, plan_route

HAVE_LAYA = laya.Laya().available({})[0]  # files present (cheap)
ROOT = pathlib.Path(__file__).resolve().parent.parent


class FakeAgent:
    """Returns what VegaAgent.predict returns for one choice question, zero-shot: the
    checkpoint's calibration (set member at p >= 1 - 0.744, abstain below 0.5965) and laya's
    route rule (review on abstain or a set of more than one; unbound reported only)."""

    SET_P, ABSTAIN_P = 1 - 0.7439671218155042, 0.5965102289215198

    def __init__(self, probs=None, unbound=False):
        self.probs, self.unbound, self.calls = probs or {}, unbound, []

    def predict(self, state, questions):
        self.calls.append((state, questions))
        labels = list(questions["tool"]["criteria"])  # label -> description dict
        raw = [self.probs.get(l, 0.01) for l in labels]
        p = {l: round(v / sum(raw), 6) for l, v in zip(labels, raw)}
        best = max(p, key=p.get)
        pset = [l for l in labels if p[l] >= self.SET_P or l == best]
        abstain = p[best] < self.ABSTAIN_P
        reasons = (["the engine abstains at risk 0.1"] if abstain else []) + (
            ["conformal set at alpha 0.1 holds %d options" % len(pset)] if len(pset) > 1 else [])
        answer = {"type": "choice", "probabilities": p, "answer_confidence": p[best],
                  "confidence": 0.5, "prediction_set": pset, "abstain": abstain,
                  "unbound": self.unbound, "readout": "engine", "choice": best,
                  "settle_steps": 12, "energy": -2.0, "route": "review" if reasons else "auto",
                  "route_reason": "; ".join(reasons) or "conformal singleton, not abstaining"}
        return {"answers": {"tool": answer}, "usage": {"input_tokens": 100, "output_tokens": 0},
                "latency_ms": 1.0, "modality": "text", "mode": "auto", "views": 1, "calibrated": False}


def _entries(n, desc="tool for digging holes in garden soil. More detail here."):
    return [{"type": "tool", "server": f"s{i}", "name": f"t{i}", "description": f"t{i} {desc}"}
            for i in range(n)]


def _agent(agent):
    return mock.patch.object(laya, "_laya_agent", return_value=agent)


def _rank(agent, task, entries):
    with _agent(agent):
        return laya.Laya().rank(task, entries, {})


def _no_m2v():
    return mock.patch.object(model2vec, "available", return_value=(False, "no"))


def _route(agent, entries, routing=None, context=None):
    routing = _validate_routing({**(routing or {}), "assist": True, "engine": {"name": "laya"}})
    rank = lambda task, entries, options: laya.Laya().rank(task, entries, {})
    with _no_m2v(), _agent(agent), patch_engines({"laya": FakeEngine(rank, lambda options: (True, "ok"))}):
        return plan_route(entries, "digging holes", context, routing, None)


class LayaEngineTests(unittest.TestCase):
    def test_auto_route_picks_choice_in_probability_order(self):
        agent = FakeAgent({"s0/t0": 0.1, "s1/t1": 0.8, "s2/t2": 0.1})
        with _no_m2v():
            got = _rank(agent, "digging holes", _entries(3))
        self.assertEqual([qualified(e) for _, e in got], ["s1/t1", "s0/t0", "s2/t2"])
        self.assertIsNone(got.abstain)
        self.assertTrue(got.decided)
        state, q = agent.calls[0][0], agent.calls[0][1]["tool"]
        self.assertEqual((q["type"], list(q["criteria"])), ("choice", ["s0/t0", "s1/t1", "s2/t2"]))
        self.assertEqual(q["criteria"]["s1/t1"], "t1 tool for digging holes in garden soil.")
        self.assertEqual(state, "Task: digging holes")
        self.assertEqual(qualified(_route(agent, _entries(3))["chosen"]), "s1/t1")

    def test_abstain_gives_chosen_none_with_prediction_set_first(self):
        # top 0.45 is under 0.5965 (abstain); 0.30 is in the set, 0.25 is not.
        agent = FakeAgent({"s0/t0": 0.30, "s1/t1": 0.25, "s2/t2": 0.45})
        got = _route(agent, _entries(3))
        self.assertIsNone(got["chosen"])
        self.assertEqual([qualified(c) for c in got["candidates"]], ["s2/t2", "s0/t0", "s1/t1"])
        self.assertEqual(got["candidates"][0]["reasons"][-1],
                         "laya review: abstain (p 0.45), ambiguous prediction_set of 2")

    def test_review_on_ambiguous_set_lists_set_members_first(self):
        # top 0.62 clears abstain, but 0.27 is in the set: review, set members ahead of the rest.
        agent = FakeAgent({"s0/t0": 0.06, "s1/t1": 0.27, "s2/t2": 0.05, "s3/t3": 0.62})
        got = _route(agent, _entries(4))
        self.assertIsNone(got["chosen"])
        self.assertEqual([qualified(c) for c in got["candidates"]][:2], ["s3/t3", "s1/t1"])
        self.assertEqual(got["candidates"][0]["reasons"][-1], "laya review: ambiguous prediction_set of 2")

    def test_prediction_set_order_beats_probability_order_on_review(self):
        answer = {"probabilities": {"s0/t0": 0.5, "s1/t1": 0.3, "s2/t2": 0.2}, "choice": "s0/t0",
                  "prediction_set": ["s0/t0", "s2/t2"], "abstain": False, "unbound": False,
                  "route": "review", "route_reason": "x"}
        agent = mock.Mock(predict=lambda st, q: {"answers": {"tool": answer}})
        got = _route(agent, _entries(3))
        self.assertIsNone(got["chosen"])
        self.assertEqual([qualified(c) for c in got["candidates"]], ["s0/t0", "s2/t2", "s1/t1"])

    def test_auto_route_ignores_tie_window_and_rule_prefer(self):
        # A probability gap far inside the 0.05 window and a rule preferring the runner-up: the
        # model2vec path would pick t1; laya's calibrated route already decided t0.
        answer = {"probabilities": {"s0/t0": 0.50, "s1/t1": 0.48, "s2/t2": 0.02}, "choice": "s0/t0",
                  "prediction_set": ["s0/t0"], "abstain": False, "unbound": False,
                  "route": "auto", "route_reason": "conformal singleton, not abstaining"}
        agent = mock.Mock(predict=lambda st, q: {"answers": {"tool": answer}})
        routing = {"priority_order": ["s1/t1"], "rules": [{"when": {"extension": ["py"]}, "prefer": ["s1/t1"]}]}
        got = _route(agent, _entries(3), routing, context={"extension": "py"})
        self.assertEqual(qualified(got["chosen"]), "s0/t0")
        self.assertFalse(any("tie window" in r for r in got["chosen"]["reasons"]))

    def test_unbound_is_reported_not_routed(self):
        agent = FakeAgent({"s0/t0": 0.9, "s1/t1": 0.05, "s2/t2": 0.05}, unbound=True)
        self.assertEqual(qualified(_route(agent, _entries(3))["chosen"]), "s0/t0")
        review = FakeAgent({"s0/t0": 0.4, "s1/t1": 0.3, "s2/t2": 0.3}, unbound=True)
        with _no_m2v():
            got = _rank(review, "digging holes", _entries(3))
        self.assertIn("unbound (reported, not routed on)", got.abstain)

    def test_candidates_come_only_from_the_union(self):
        lex = [{"type": "tool", "server": "lex", "name": f"l{i}", "description": f"shovel l{i}" + " shovel" * (6 - i)}
               for i in range(6)]
        emb = [{"type": "tool", "server": "emb", "name": f"e{i}", "description": f"thing e{i}"} for i in range(6)]
        dense = [(1.0 - i / 10, e) for i, e in enumerate(emb)] + [(0.0, e) for e in lex]
        agent = FakeAgent()
        with mock.patch.object(model2vec, "available", return_value=(True, "ok")), \
                mock.patch.object(model2vec, "rank", return_value=dense):
            got = _rank(agent, "shovel", lex + emb)
        names = [qualified(e) for _, e in got]
        self.assertEqual(len(names), laya.LAYA_CAP)
        self.assertEqual(len(set(names)), len(names))
        self.assertTrue(set(names) <= {f"lex/l{i}" for i in range(5)} | {f"emb/e{i}" for i in range(5)})
        self.assertEqual(set(agent.calls[0][1]["tool"]["criteria"]), set(names))

    def test_partial_snapshot_refused_before_laya_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            for f in ("vega_config.json", "engine.safetensors"):  # port, stats, config missing
                pathlib.Path(tmp, f).write_text("{}")
            fake_laya = mock.Mock()
            with mock.patch.object(_hub, "_snapshot", return_value=tmp), \
                    mock.patch.dict(sys.modules, {"laya": fake_laya}), \
                    mock.patch.dict(laya._laya_slot, {"key": None, "agent": None}):
                ok, why = laya.Laya().available({"model": "m", "revision": "r" * 8})
                self.assertFalse(ok)
                self.assertIn("FileNotFoundError", why)
                with self.assertRaisesRegex(FileNotFoundError, "port.safetensors"):
                    laya._laya_agent("m", "r")
            fake_laya.Agent.assert_not_called()

    def test_partial_reader_snapshot_refused(self):
        with tempfile.TemporaryDirectory() as eng, tempfile.TemporaryDirectory() as rdr:
            for f in laya._LAYA_FILES:
                pathlib.Path(eng, f).write_text("{}")
            pathlib.Path(rdr, "config.json").write_text("{}")  # weights and tokenizer missing
            snap = lambda model, *a, **kw: rdr if model == laya.READER_MODEL else eng
            with mock.patch.object(_hub, "_snapshot", side_effect=snap), \
                    self.assertRaisesRegex(FileNotFoundError, "Qwen3.5-0.8B snapshot, missing: model.safetensors"):
                laya._laya_paths("m", "r")

    def test_reader_link_names_the_reader_and_points_at_the_pin(self):
        with tempfile.TemporaryDirectory() as hub:
            reader = pathlib.Path(hub, "models--Qwen--Qwen3.5-0.8B", "snapshots", laya.READER_REVISION)
            reader.mkdir(parents=True)
            other = pathlib.Path(hub, "elsewhere")
            other.mkdir()
            link = laya._reader_link(str(reader))
            self.assertEqual(os.path.basename(link), laya.READER_NAME)  # vegaml's reader_dir check
            self.assertEqual(os.path.realpath(link), os.path.realpath(reader))
            os.remove(link)
            os.symlink(other, link)  # a stale link is replaced
            self.assertEqual(os.path.realpath(laya._reader_link(str(reader))), os.path.realpath(reader))

    def test_reader_link_is_only_checked_on_read(self):
        with tempfile.TemporaryDirectory() as hub:
            eng = pathlib.Path(hub, "engine")
            reader = pathlib.Path(hub, "models--Qwen--Qwen3.5-0.8B", "snapshots", laya.READER_REVISION)
            for d, files in ((eng, laya._LAYA_FILES), (reader, laya._READER_FILES)):
                d.mkdir(parents=True)
                for f in files:
                    (d / f).write_text("{}")
            snap = lambda model, *a, **kw: str(reader) if model == laya.READER_MODEL else str(eng)
            with mock.patch.object(_hub, "_snapshot", side_effect=snap), \
                    mock.patch.object(laya, "importable", return_value=True):
                with self.assertRaisesRegex(FileNotFoundError, "missing or stale"):
                    laya._laya_paths("m", "r")
                ok, why = laya.Laya().available({"model": "m", "revision": "r" * 8})
                self.assertFalse(ok)
                self.assertIn("warden engine download laya", why)
                self.assertFalse(os.path.lexists(laya._reader_link_path(str(reader))))  # nothing written
                laya._reader_link(str(reader))  # what download does
                self.assertEqual(laya._laya_paths("m", "r"), (str(eng), laya._reader_link_path(str(reader))))

    def test_concurrent_cold_loads_build_one_agent(self):
        import threading
        import time
        built = []

        def agent(**kw):
            time.sleep(0.05)
            built.append(kw)
            return object()
        fake_laya = mock.Mock(Agent=agent)
        with mock.patch.object(laya, "_laya_paths", return_value=("e", "r")), \
                mock.patch.dict(sys.modules, {"laya": fake_laya}), \
                mock.patch.dict(laya._laya_slot, {"key": None, "agent": None}):
            threads = [threading.Thread(target=laya._laya_agent, args=("m", "r")) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(built), 1)

    def test_reader_link_falls_back_to_a_junction_on_windows(self):
        with tempfile.TemporaryDirectory() as hub:
            reader = pathlib.Path(hub, "models--Qwen--Qwen3.5-0.8B", "snapshots", laya.READER_REVISION)
            reader.mkdir(parents=True)
            real_symlink = os.symlink
            junctions = []

            def junction(src, dst):  # stands in for _winapi.CreateJunction on this POSIX test host
                junctions.append((src, dst))
                real_symlink(src, dst)
            fake_winapi = mock.Mock(CreateJunction=junction)
            with mock.patch.object(laya.os, "symlink", side_effect=OSError("privilege not held")), \
                    mock.patch.object(laya.os, "name", "nt"), mock.patch.dict(sys.modules, {"_winapi": fake_winapi}):
                link = laya._reader_link(str(reader))
            self.assertEqual(len(junctions), 1)
            self.assertEqual(os.path.realpath(link), os.path.realpath(reader))
            os.remove(link)
            with mock.patch.object(laya.os, "symlink", side_effect=OSError("no")), \
                    self.assertRaisesRegex(OSError, "no"):
                laya._reader_link(str(reader))  # elsewhere a failed symlink still raises

    def test_close_drops_the_agent(self):
        with mock.patch.dict(laya._laya_slot, {"key": ("m", "r"), "agent": object()}):
            laya.Laya().close()
            self.assertEqual(laya._laya_slot, {"key": None, "agent": None})

    def test_no_candidates_skips_the_model(self):
        agent = FakeAgent()
        with _no_m2v():
            got = _rank(agent, "zzzz", _entries(3))
        self.assertEqual((list(got), agent.calls), ([], []))

    def test_first_sentence(self):
        self.assertEqual(laya._first_sentence("Dig holes. Then more."), "Dig holes.")
        self.assertEqual(laya._first_sentence(None), "")

    def test_available_checks_files_and_a_failed_load_names_the_fix(self):
        engine = laya.Laya()
        with mock.patch.object(laya, "importable", return_value=True), \
                mock.patch.object(laya, "_laya_paths", return_value=("e", "r")) as paths, \
                mock.patch.object(laya, "_laya_agent", side_effect=OSError("corrupt weights")):
            self.assertEqual(engine.available({}), (True, "ok"))  # a file check: no load
            with _no_m2v(), self.assertRaisesRegex(RuntimeError, "run: warden engine download laya"):
                engine.rank("digging holes", _entries(3), {})
            paths.side_effect = FileNotFoundError("missing")
            ok, why = engine.available({})
        self.assertFalse(ok)
        self.assertIn("warden engine download laya", why)

    def test_unavailable_when_laya_missing(self):
        with mock.patch.dict(sys.modules, {"laya": None}):
            ok, why = laya.Laya().available({})
        self.assertFalse(ok)
        self.assertIn("warden[laya]", why)


@unittest.skipUnless(HAVE_LAYA, "requires laya and the pinned vega-U + Qwen3.5-0.8B weights in the local cache")
class RealLayaTests(unittest.TestCase):
    def test_route_uses_vega_and_returns_its_fields(self):
        cat = CATALOGS["web_search"]
        routing = _validate_routing({**cat["routing"], "assist": True, "engine": {"name": "laya"}})
        task = cat["cases"][0]["task"]
        got = plan_route(cat["entries"], task, None, routing, None)
        self.assertTrue(got["candidates"])
        self.assertTrue(all(c["reasons"][0].startswith("laya ") for c in got["candidates"]))
        agent = laya._laya_agent(laya.LAYA_MODEL, laya.LAYA_REVISION)
        answer = agent.predict(*laya.laya_prompt(task, union(task, cat["entries"], laya.LAYA_POOL, laya.LAYA_CAP)[0]))
        answer = answer["answers"]["tool"]
        self.assertIn(answer["route"], ("auto", "review"))
        self.assertTrue({"choice", "probabilities", "prediction_set", "abstain", "unbound"} <= set(answer))

    def test_load_and_rank_write_nothing_to_fd1_even_on_cpu(self):
        # On CPU vegaml print()s a torch-threads note at load; it must not reach the stdio transport.
        code = ("import torch, vegaml._api\n"
                "vegaml._api.resolve_device = lambda device=None: torch.device('cpu')\n"
                "from warden.engines import laya\n"
                "from tests.fixtures.route_eval import CATALOGS\n"
                "cat = CATALOGS['shovels']\n"
                "got = laya.Laya().rank(cat['cases'][0]['task'], cat['entries'], {})\n"
                "import sys; sys.stderr.write('device=%s n=%d' % (laya._laya_slot['agent'].device, len(got)))\n")
        proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                              env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=600)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertIn("device=cpu", proc.stderr)
        self.assertEqual(proc.stdout, "")


if __name__ == "__main__":
    unittest.main()
