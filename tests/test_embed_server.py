"""임베딩 상주 프로세스 시험 (가짜 인코더 사용, torch·모델 불필요).

실행: python3 -m unittest discover -s tests
"""
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import embed_server as es  # noqa: E402

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipUnless(np, "numpy 없음")
class Server(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.starts = []
        env = {k: v for k, v in os.environ.items() if not k.startswith("RAG_SERVER")}
        for p in (mock.patch.object(es, "STATE_DIR", Path(d.name)), mock.patch.dict(os.environ, env, clear=True),
                  mock.patch.object(es, "_start", self.start), mock.patch.object(sys, "stderr")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.shutdown)

    def start(self, model):
        def enc(texts):
            if texts == ["터짐"]:
                raise ValueError("x")
            return np.array([[len(t), 1] for t in texts], dtype=np.float32)
        t = threading.Thread(target=es.serve, args=(model, enc), daemon=True)
        self.starts.append(t)
        time.sleep(0.2)  # 모델 읽는 시간 흉내
        t.start()
        return mock.Mock(poll=lambda: None)

    def shutdown(self):
        es.stop_all()
        for t in self.starts:
            t.join(5)

    def test_model_is_started_once_and_reused(self):
        for _ in range(3):
            self.assertEqual(es.encode(["가나", "다"], "m").tolist(), [[2, 1], [1, 1]])
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(es.running()[0][2]["count"], 3)

    def test_concurrent_searches_start_one(self):
        got = []
        ts = [threading.Thread(target=lambda: got.append(es.encode(["가"], "m"))) for _ in range(5)]
        [t.start() for t in ts]
        [t.join(20) for t in ts]
        self.assertEqual(([g.tolist() for g in got], len(self.starts)), ([[[1, 1]]] * 5, 1))

    def test_stop_and_stale_state(self):
        es.encode(["가"], "m")
        self.assertEqual(es.stop_all(), 1)
        self.starts[0].join(5)
        self.assertEqual(list(es.STATE_DIR.glob("*.json")), [])
        with socket.create_server(("127.0.0.1", 0)) as s:  # 비정상 종료로 상태 파일만 남은 경우
            port = s.getsockname()[1]
        es._state("m").write_text(json.dumps({"port": port, "token": "old", "pid": 1, "version": es._version(), "model": "m"}), encoding="utf-8")
        self.assertEqual(es.encode(["가"], "m").tolist(), [[1, 1]])
        self.assertEqual(len(self.starts), 2)

    def test_changed_tool_restarts(self):
        es.encode(["가"], "m")
        with mock.patch.object(es, "_version", return_value="new"):
            es.encode(["가"], "m")
        self.assertEqual(len(self.starts), 2)

    def test_idle_exit(self):
        with mock.patch.object(es, "idle_seconds", return_value=0.5):
            es.encode(["가"], "m")
            self.starts[0].join(5)
        self.assertFalse(self.starts[0].is_alive())
        self.assertEqual(es.running(), [])

    def test_wrong_token_and_garbage_do_not_kill_it(self):
        es.encode(["가"], "m")
        s = json.loads(es._state("m").read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            es._ask({**s, "token": "x"}, 5, texts=["가"])
        for junk in (b"GET / HTTP/1.1\r\n\r\n", b"[]\n", b""):
            with socket.create_connection(("127.0.0.1", s["port"]), 5) as c:
                c.sendall(junk)
        self.assertEqual(es.encode(["가"], "m").tolist(), [[1, 1]])
        self.assertEqual(len(self.starts), 1)

    def test_torch_fallback_is_shown(self):
        import onnx_embed
        for backend, ready, warned in (("torch", True, True), ("ONNX", True, False), ("torch", False, False)):
            err = io.StringIO()
            with mock.patch.object(onnx_embed, "available", return_value=ready), mock.patch.object(sys, "stderr", err):
                es._warn_if_torch({"backend": backend}, "m")
            self.assertEqual("torch로 켰습니다" in err.getvalue(), warned)

    def test_falls_back_when_unavailable(self):
        with mock.patch.object(es, "_start", return_value=mock.Mock(poll=lambda: 1)):
            self.assertIsNone(es.encode(["가"], "m"))  # 켜다가 죽음 → 직접 계산
        self.assertEqual(list(es.STATE_DIR.glob("*.lock")), [])
        self.assertIsNone(es.encode(["터짐"], "m"))
        [t.join(5) for t in self.starts]
        self.assertFalse(any(t.is_alive() for t in self.starts))  # 답을 못 한 프로세스를 남겨 두지 않는다
        with mock.patch.dict(os.environ, {"RAG_SERVER": "off"}):
            self.assertIsNone(es.encode(["가"], "m"))


if __name__ == "__main__":
    unittest.main()
