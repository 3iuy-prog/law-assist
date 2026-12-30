"""legalize-kr 자동 동기화 시험 (임시 저장소 사용, 네트워크 불필요).

실행: python3 -m unittest discover -s tests
"""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import legalize  # noqa: E402


def git(d, *a):
    subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
                   check=True, capture_output=True)


class Sync(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.origin, self.repo = Path(tmp.name) / "origin", Path(tmp.name) / "repo"
        self.origin.mkdir()
        git(self.origin, "init", "-b", "main")
        self.commit("1")
        subprocess.run(["git", "clone", str(self.origin), str(self.repo)], check=True, capture_output=True)
        self.ok = self.repo / ".git" / "legalize_sync_ok"
        for name, val in (("REPO", self.repo), ("SYNC_OK", self.ok),
                          ("PATH_INDEX", self.repo / ".git" / "legalize_path_index"), ("stale_note", "")):
            p = mock.patch.object(legalize, name, val)
            p.start()
            self.addCleanup(p.stop)

    def commit(self, text):
        (self.origin / "a.md").write_text(text)
        git(self.origin, "add", ".")
        git(self.origin, "commit", "-m", text)

    def sync(self):
        with contextlib.redirect_stderr(io.StringIO()) as e:
            legalize.sync()
        return e.getvalue()

    def test_timeout_is_reported_and_retried(self):
        self.commit("2")
        real = legalize._git_try

        def slow(*a, **k):
            if a[0] == "fetch":
                (self.repo / ".git" / "FETCH_HEAD").touch()  # 실패해도 시각이 갱신되는 상황
                raise subprocess.TimeoutExpired("git", 1)
            return real(*a, **k)

        with mock.patch.object(legalize, "_git_try", slow):
            self.assertIn("시간 초과", self.sync())
        self.assertIn("기준 로컬본", legalize.stale_note)
        self.assertFalse(self.ok.exists())
        self.assertIn("최신본 동기화", self.sync())  # 다음 실행에서 곧바로 재시도
        self.assertEqual((self.repo / "a.md").read_text(), "2")

    def test_success_is_checked_once_a_day(self):
        self.sync()
        self.assertTrue(self.ok.exists())
        self.commit("2")
        self.assertEqual(self.sync(), "")
        self.assertEqual((self.repo / "a.md").read_text(), "1")

    def test_path_index_is_built_once_and_after_new_history(self):
        calls, real = [], legalize._git_try

        def spy(*a, **k):
            calls.append(a[0])
            return real(*a, **k)

        with mock.patch.object(legalize, "_git_try", spy):
            self.sync()
            self.assertEqual(calls.count("commit-graph"), 1)
            self.sync()
            self.assertEqual(calls.count("commit-graph"), 1)
            self.commit("2")
            self.ok.unlink()
            self.sync()
            self.assertEqual(calls.count("commit-graph"), 2)

    def test_path_index_failure_does_not_stop_lookup(self):
        real = legalize._git_try

        def broken(*a, **k):
            if a[0] == "commit-graph":
                raise subprocess.TimeoutExpired("git", 1)
            return real(*a, **k)

        with mock.patch.object(legalize, "_git_try", broken):
            self.assertIn("색인 생성 실패", self.sync())
        self.assertFalse(legalize.PATH_INDEX.exists())  # 다음 실행에서 다시 시도
        self.assertTrue(self.ok.exists())

    def test_local_changes_are_kept(self):
        self.commit("2")
        (self.repo / "a.md").write_text("mine")
        self.assertIn("로컬 수정", self.sync())
        self.assertEqual((self.repo / "a.md").read_text(), "mine")
        self.assertFalse(self.ok.exists())


if __name__ == "__main__":
    unittest.main()
