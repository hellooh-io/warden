"""warden.engines.model2vec: the model2vec engine, tested with a fake embedder (no extras needed).

The real-model test runs only when model2vec is installed and the pinned
snapshot is already in the local Hugging Face cache (read-only, no network).
"""
import importlib.util
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.test_use_case_best_tool import CASES, SHOVELS
from warden import engines
from warden.engines import _hub, model2vec

try:
    import huggingface_hub.constants

    HAVE_HF = True
except ImportError:
    HAVE_HF = False

HAVE_M2V = model2vec.available()[0]

VOCAB = ["garden", "dig", "trench", "excavator", "seedlings"]


class FakeEmbedder:
    """Bag-of-words over VOCAB; counts calls so cache hits are visible."""

    def __init__(self):
        self.batches = []

    def __call__(self, texts):
        self.batches.append(list(texts))
        return [[float(t.lower().count(w)) for w in VOCAB] for t in texts]


def _rank(embed, task, entries):
    with mock.patch.object(model2vec, "_model2vec_embedder", return_value=embed):
        return model2vec.rank(task, entries)


def _entries():
    return [dict(e) for e in SHOVELS]


class SemanticTests(unittest.TestCase):
    def setUp(self):
        model2vec._cache = None
        model2vec._model_slot.update(key=None, embed=None)

    def test_import_pulls_in_no_optional_deps(self):
        code = ("import sys, warden.routing, warden.cli\n"
                "for name in warden.engines.BUILTINS: warden.engines.get_engine(name)\n"
                "print([m for m in ('numpy', 'model2vec', 'torch', 'laya') if m in sys.modules])")
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.strip()
        self.assertEqual(out, "[]")

    def test_rank_returns_cosine_order(self):
        res = _rank(FakeEmbedder(), "dig garden seedlings", _entries())
        self.assertEqual([e["name"] for _, e in res], ["hand_trowel", "spade", "backhoe"])
        scores = [s for s, _ in res]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertTrue(all(isinstance(s, float) for s in scores))

    def test_zero_vector_scores_zero(self):
        res = _rank(FakeEmbedder(), "nothing in the vocabulary", _entries())
        self.assertEqual([s for s, _ in res], [0.0, 0.0, 0.0])
        self.assertEqual([e["name"] for _, e in res], [e["name"] for e in SHOVELS])  # ties keep catalog order

    def test_cache_reused_then_invalidated_on_description_change(self):
        fake = FakeEmbedder()
        entries = _entries()
        _rank(fake, "dig", entries)
        _rank(fake, "garden", entries)
        self.assertEqual(len([b for b in fake.batches if len(b) > 1]), 1)
        entries[2]["description"] = "Excavator for trench work."
        res = _rank(fake, "excavator trench", entries)
        self.assertEqual(len([b for b in fake.batches if len(b) > 1]), 2)
        self.assertEqual(res[0][1]["name"], "backhoe")

    def test_cached_norms_follow_a_catalog_switch(self):
        fake = FakeEmbedder()
        _rank(fake, "dig", _entries())
        other = [{"type": "tool", "name": "x", "description": "garden garden dig"},
                 {"type": "tool", "name": "y", "description": "trench"}]
        res = _rank(fake, "garden dig", other)
        q = fake(["garden dig"])[0]
        want = sorted((model2vec.cosine(q, v) for v in fake([model2vec._blob(e) for e in other])), reverse=True)
        self.assertEqual([s for s, _ in res], want)
        self.assertEqual(len(model2vec._cache[3]), 2)

    def test_new_embedder_never_reuses_cached_vectors(self):
        entries = _entries()
        first = FakeEmbedder()
        _rank(first, "dig", entries)
        del first  # its id() may now be handed to the next embedder
        second = FakeEmbedder()
        _rank(second, "dig", entries)
        self.assertEqual(len([b for b in second.batches if len(b) > 1]), 1)

    def test_concurrent_cold_loads_build_one_model(self):
        import threading
        import time
        built = []

        def from_pretrained(path):
            time.sleep(0.05)
            built.append(path)
            return mock.Mock()
        fake = mock.Mock()
        fake.StaticModel.from_pretrained = from_pretrained
        with mock.patch.object(_hub, "local_snapshot", return_value="/snap"), \
                mock.patch.dict(sys.modules, {"model2vec": fake}):
            threads = [threading.Thread(target=model2vec._model2vec_embedder, args=("m", "r")) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(built, ["/snap"])

    def test_cache_never_mixes_catalogs_across_threads(self):
        import threading
        import time

        class SlowEmbedder(FakeEmbedder):
            def __call__(self, texts):
                time.sleep(0.001)
                return super().__call__(texts)
        fake = SlowEmbedder()
        a = _entries()
        b = [{"type": "tool", "name": "x", "description": "trench excavator"},
             {"type": "tool", "name": "y", "description": "garden seedlings"}]
        wrong = []

        def work(entries, task, want):
            for _ in range(30):
                got = model2vec.rank(task, entries)[0][1]["name"]
                if got != want:
                    wrong.append(got)
        threads = [threading.Thread(target=work, args=args) for args in
                   [(a, "garden seedlings", "hand_trowel"), (b, "trench excavator", "x")] * 4]
        with mock.patch.object(model2vec, "_model2vec_embedder", return_value=fake):  # patched once, not per thread
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(wrong, [])

    def test_close_drops_the_model_and_the_cache(self):
        _rank(FakeEmbedder(), "dig", _entries())
        model2vec._model_slot.update(key=("m", "r"), embed=object())
        model2vec.Model2Vec().close()
        self.assertEqual((model2vec._model_slot["key"], model2vec._cache), (None, None))

    def test_available_reports_missing_model2vec(self):
        with mock.patch.dict(sys.modules, {"model2vec": None}):
            ok, why = model2vec.available()
        self.assertFalse(ok)
        self.assertIn("model2vec not installed", why)

    @unittest.skipUnless(HAVE_HF and importlib.util.find_spec("model2vec"), "requires model2vec")
    def test_available_reports_missing_weights(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(huggingface_hub.constants, "HF_HUB_CACHE", tmp):
            ok, why = model2vec.available()
        self.assertFalse(ok)
        self.assertIn("not downloaded", why)
        self.assertIn("warden engine download model2vec", why)

    @unittest.skipUnless(HAVE_HF and importlib.util.find_spec("model2vec"), "requires model2vec")
    def test_available_checks_files_and_a_failed_load_names_the_fix(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(huggingface_hub.constants, "HF_HUB_CACHE", tmp), \
                mock.patch.dict(model2vec._model_slot, {"key": None, "embed": None}):
            ok, why = model2vec.available()
            self.assertFalse(ok)
            self.assertIn("not downloaded", why)
            snap = pathlib.Path(tmp, "models--minishlab--potion-base-32M", "snapshots", model2vec.DEFAULT_REVISION)
            snap.mkdir(parents=True)
            pathlib.Path(tmp, "models--minishlab--potion-base-32M", "refs").mkdir()
            pathlib.Path(tmp, "models--minishlab--potion-base-32M", "refs", "main").write_text(model2vec.DEFAULT_REVISION)
            for f in model2vec._REQUIRED_FILES:
                (snap / f).write_text("{}")  # present, but not a model
            self.assertEqual(model2vec.available(), (True, "ok"))  # a file check: no load
            with self.assertRaisesRegex(RuntimeError, "run: warden engine download model2vec"):
                model2vec.rank("dig", _entries())

    @unittest.skipUnless(HAVE_HF and importlib.util.find_spec("model2vec"), "requires model2vec")
    def test_available_reports_incomplete_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(huggingface_hub.constants, "HF_HUB_CACHE", tmp):
            snap = pathlib.Path(tmp, "models--minishlab--potion-base-32M", "snapshots", model2vec.DEFAULT_REVISION)
            snap.mkdir(parents=True)
            (snap / "config.json").write_text("{}")
            (snap / "tokenizer.json").write_text("{}")  # model.safetensors missing, no trees/ cache
            ok, why = model2vec.available()
        self.assertFalse(ok)
        self.assertIn("incomplete", why)

    @unittest.skipUnless(HAVE_HF, "requires huggingface_hub")
    def test_hub_calls_leave_os_environ_alone(self):
        import os
        with mock.patch.dict(os.environ):
            os.environ.pop("HF_HUB_DISABLE_PROGRESS_BARS", None)  # else a setdefault would pass unseen
            before = dict(os.environ)
            with mock.patch("huggingface_hub.snapshot_download", return_value="/fake") as dl:
                _hub.download("m", "r", ["config.json"])
            bar = dl.call_args.kwargs["tqdm_class"](total=1)
            self.assertTrue(bar.disable)  # silenced per call instead
            bar.close()
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(huggingface_hub.constants, "HF_HUB_CACHE", tmp), \
                    mock.patch.dict(model2vec._model_slot, {"key": None, "embed": None}):
                model2vec.available()
            _rank(FakeEmbedder(), "dig", _entries())
            self.assertEqual(dict(os.environ), before)

    def test_engine_registered(self):
        engine = engines.get_engine("model2vec")
        self.assertIsInstance(engine, model2vec.Model2Vec)
        with mock.patch.object(model2vec, "rank", return_value=[(0.5, {})]):  # looked up per call
            self.assertEqual(engine.rank("dig", [], {}), [(0.5, {})])


@unittest.skipUnless(HAVE_M2V, "requires model2vec and the pinned potion-base-32M snapshot")
class RealModelTests(unittest.TestCase):
    def test_shovel_cases_and_quiet_stdout(self):
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for task, expected in CASES:
                with self.subTest(task=task):
                    self.assertEqual(model2vec.rank(task, SHOVELS)[0][1]["name"], expected)
        self.assertEqual(buf.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
