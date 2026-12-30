"""ONNX → torch 순서와 대체 동작 시험 (가짜 모델 사용, torch·onnxruntime·변환본 불필요).

실행: python3 -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import onnx_embed  # noqa: E402
import rag  # noqa: E402

try:
    import numpy as np
except ImportError:
    np = None


class FakeOnnx(onnx_embed.OnnxModel):
    def __init__(self, fail=False):
        self.fail = fail

    def encode(self, texts, batch_size=16, show_progress=False):
        if self.fail:
            raise RuntimeError("실행 오류")
        return np.full((len(texts), 2), 1, dtype=np.float32)


class FakeTorch:
    def encode(self, texts, **_):
        return np.full((len(texts), 2), 2, dtype=np.float32)


@unittest.skipUnless(np, "numpy 없음")
class Order(unittest.TestCase):
    def setUp(self):
        self.err = mock.Mock()
        self.torch = mock.Mock(return_value=FakeTorch())
        env = {k: v for k, v in os.environ.items() if k != "RAG_EMBED_BACKEND"}
        for p in (mock.patch.dict(rag._MODELS, clear=True), mock.patch.dict(os.environ, env, clear=True),
                  mock.patch.object(rag, "load_torch", self.torch), mock.patch.object(rag, "_torch_available", return_value=True),
                  mock.patch.object(sys, "stderr", self.err)):
            p.start()
            self.addCleanup(p.stop)

    def run_with(self, available=True, **load):
        with mock.patch.object(onnx_embed, "available", return_value=available), mock.patch.object(onnx_embed, "load", **load):
            out = [rag.dense_encode(["가"], "m")[0][0] for _ in range(2)]
        return out, rag.backend_name("m"), self.torch.call_count

    def test_onnx_first(self):
        self.assertEqual(self.run_with(return_value=FakeOnnx()), ([1, 1], "ONNX", 0))

    def test_torch_when_not_converted(self):
        self.assertEqual(self.run_with(available=False), ([2, 2], "torch", 1))
        self.err.write.assert_not_called()  # 변환하지 않은 것은 오류가 아니다

    def test_torch_when_load_fails(self):
        self.assertEqual(self.run_with(side_effect=RuntimeError("파일 손상")), ([2, 2], "torch", 1))
        self.assertIn("파일 손상", "".join(c.args[0] for c in self.err.write.call_args_list))

    def test_torch_when_run_fails(self):
        self.assertEqual(self.run_with(return_value=FakeOnnx(fail=True)), ([2, 2], "torch", 1))

    def test_fixed_backend(self):
        with mock.patch.dict(os.environ, {"RAG_EMBED_BACKEND": "torch"}):
            self.assertEqual(self.run_with(return_value=FakeOnnx())[1:], ("torch", 1))
        rag._MODELS.clear()
        with mock.patch.dict(os.environ, {"RAG_EMBED_BACKEND": "onnx"}), self.assertRaises(SystemExit):
            self.run_with(side_effect=RuntimeError("x"))

    def test_no_torch_installed(self):
        with mock.patch.object(rag, "_torch_available", return_value=False):
            self.assertEqual(self.run_with(return_value=FakeOnnx())[1], "ONNX")
            rag._MODELS.clear()
            with self.assertRaises(SystemExit):
                self.run_with(side_effect=RuntimeError("x"))


class Available(unittest.TestCase):
    def test_checks_model_and_format(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(onnx_embed, "DIR", Path(d)), \
                mock.patch("importlib.util.find_spec", return_value=object()):
            self.assertFalse(onnx_embed.available("a/b"))
            p = onnx_embed.model_dir("a/b")
            p.mkdir()
            for meta, want in (({"model": "a/b", "format": onnx_embed.FORMAT}, True), ({"model": "a/c", "format": onnx_embed.FORMAT}, False),
                               ({"model": "a/b", "format": 0}, False)):
                (p / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
                self.assertEqual(onnx_embed.available("a/b"), want)


if __name__ == "__main__":
    unittest.main()
