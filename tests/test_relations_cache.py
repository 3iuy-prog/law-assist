"""시행령 위임 관계의 기준본·캐시 선택 시험 (임시 폴더 사용, 네트워크·legalize-kr 불필요).

실행: python3 -m unittest discover -s tests
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import legalize  # noqa: E402
import relations  # noqa: E402

DECREE = "##### 제30조 (안전성 확보 조치)\n\n법 제29조에 따라 다음 각 호의 조치를 해야 한다.\n"
LAW = "개인정보보호법"


class DelegationCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo, rel = root / "legalize", root / "relations"
        self.repo.mkdir()
        rel.mkdir()
        decree = self.repo / "시행령.md"
        decree.write_text(DECREE, encoding="utf-8")
        self.base = rel / "legalize_시행령_위임.json"
        self.cache = root / "cache" / "relations" / self.base.name
        self.write(self.base, "old", "기준본")
        self.head = "old"
        for obj, name, val in (
                (relations, "REL_DIR", rel), (relations, "DELEG_FILE", self.base),
                (relations, "DELEG_CACHE", self.cache),
                (relations, "legalize_state", lambda: f"legalize-kr {self.head} (마지막 원격 확인 x)"),
                (relations, "law_titles", lambda law, kind: ({"제29조": "안전조치의무"}, "")),
                (legalize, "REPO", self.repo), (legalize, "LAWS", [LAW]),
                (legalize, "law_path", lambda law, kind: decree),
                (legalize, "_inforce_commit", lambda rel, day: None)):
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.before = self.base.read_bytes()

    def write(self, path, commit, name):
        path.parent.mkdir(parents=True, exist_ok=True)
        r = {"from": {"type": "decree", "law": LAW, "id": "제30조", "name": name},
             "to": {"type": "law", "name": LAW, "kind": "법률", "article": "제29조", "title_in_source": ""},
             "relation": "근거", "status": "verified"}
        path.write_text(json.dumps({"_meta": {"source": "t", "legalize": f"legalize-kr {commit} (x)"},
                                    "relations": [r]}, ensure_ascii=False), encoding="utf-8")

    def names(self):
        with mock.patch("sys.stderr"):
            return [r["from"]["name"] for r in relations.by_law(LAW, "29")]

    def test_same_commit_uses_base(self):
        self.assertEqual(self.names(), ["기준본"])
        self.assertFalse(self.cache.exists())

    def test_new_commit_writes_cache_only(self):
        self.head = "new"
        self.assertEqual(self.names(), ["안전성 확보 조치"])
        self.assertEqual(self.base.read_bytes(), self.before)
        self.assertEqual([p.name for p in self.cache.parent.iterdir()], [self.cache.name])

    def test_cache_reused(self):
        self.head = "new"
        self.names()
        with mock.patch.object(relations, "extract_delegations", side_effect=AssertionError("재추출")):
            self.assertEqual(self.names(), ["안전성 확보 조치"])

    def test_broken_cache_rebuilt(self):
        self.head = "new"
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text("{", encoding="utf-8")
        self.assertEqual(self.names(), ["안전성 확보 조치"])

    def test_updated_base_replaces_cache(self):
        self.write(self.cache, "older", "옛 캐시")
        self.assertEqual(self.names(), ["기준본"])
        self.assertFalse(self.cache.exists())

    def test_without_legalize_uses_base(self):
        self.write(self.cache, "new", "남은 캐시")
        with mock.patch.object(legalize, "REPO", self.repo / "none"):
            self.assertEqual(self.names(), ["기준본"])


if __name__ == "__main__":
    unittest.main()
