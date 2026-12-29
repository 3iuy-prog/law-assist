"""IT업무 위탁 제3자 리스크 점검 시험.

실행: python3 -m unittest discover -s tests
"""
import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "third_party.py"
sys.path.insert(0, str(ROOT / "tools"))

import legalize  # noqa: E402
import third_party as tp  # noqa: E402

DB = tp.load()


def only_files(db):
    """legalize-kr 없이 대조할 수 있게 발췌본 근거만 남긴다."""
    db = copy.deepcopy(db)
    for c in db["checks"]:
        c["basis"] = [b for b in c["basis"] if "file" in db["sources"][b["src"]]]
    return db


class Data(unittest.TestCase):
    def test_schema(self):
        m, ids = DB["_meta"], [c["id"] for c in DB["checks"]]
        self.assertEqual(len(ids), len(set(ids)))
        for c in DB["checks"]:
            with self.subTest(id=c["id"]):
                self.assertIn(c["stage"], m["stages"])
                self.assertIn(c["duty"], m["duties"])
                self.assertLessEqual(set(c["when"]), set(m["types"]))
                self.assertTrue(c["basis"] and c["evidence"])
                for b in c["basis"]:
                    self.assertIn(b["src"], DB["sources"])

    def test_duty_needs_binding_source(self):
        """'의무' 항목은 법령·행정규칙 근거가 있어야 한다(가이드라인만으로 의무라 하지 않는다)."""
        for c in DB["checks"]:
            if c["duty"] == "의무":
                with self.subTest(id=c["id"]):
                    layers = {DB["sources"][b["src"]]["layer"] for b in c["basis"]}
                    self.assertTrue(layers & {"법령", "행정규칙·고시"})

    def test_sector_standard_needs_association_source(self):
        """'업권기준' 항목은 협회 가이드라인 근거가 있어야 한다."""
        for c in DB["checks"]:
            if c["duty"] == "업권기준":
                with self.subTest(id=c["id"]):
                    self.assertIn("업권 가이드라인", {DB["sources"][b["src"]]["layer"] for b in c["basis"]})

    def test_isms_codes_exist(self):
        known = set()
        for f in (ROOT / "data" / "relations").glob("ISMS-P*.json"):
            for r in json.loads(f.read_text(encoding="utf-8"))["relations"]:
                known.add(r["from"]["id"])
        self.assertLessEqual({i for c in DB["checks"] for i in c["isms"]}, known)


class Quotes(unittest.TestCase):
    def test_excerpts_match(self):
        errors, _, _ = tp.check_quotes(only_files(DB), legalize.TODAY)
        self.assertEqual(errors, [])

    @unittest.skipUnless((legalize.REPO / "kr").is_dir(), "vendor/legalize-kr 없음")
    def test_laws_match(self):
        errors, _, used = tp.check_quotes(DB, legalize.TODAY)
        self.assertEqual(errors, [])
        self.assertIn("전자금융거래법", used)

    def test_detects_altered_and_misplaced_quote(self):
        db = only_files(DB)
        b = next(b for c in db["checks"] for b in c["basis"] if b["at"] == "제60조제1항제11호")
        good = b["quote"]
        b["quote"] = good.replace("연1회", "연2회")
        self.assertEqual(len(tp.check_quotes(db, legalize.TODAY)[0]), 1)
        b["quote"], b["at"] = good, "제61조"  # 문구는 맞지만 조문이 틀린 경우
        self.assertEqual(len(tp.check_quotes(db, legalize.TODAY)[0]), 1)


class Rag(unittest.TestCase):
    @unittest.skipUnless((legalize.REPO / "kr").is_dir(), "vendor/legalize-kr 없음")
    def test_chunks_cover_checks_and_sources(self):
        chunks = tp.rag_chunks(DB, legalize.TODAY)
        at = {(c["source"], c["page"]) for c in chunks}
        for c in DB["checks"]:
            self.assertIn((DB["_meta"]["title"] + " 항목", c["id"]), at)
            for b in c["basis"]:
                if b["src"] in tp.missing_sources(DB):
                    continue
                self.assertIn((DB["sources"][b["src"]]["name"], tp.section_key(b["at"])), at)


class MissingFiles(unittest.TestCase):
    """협회·금감원 자료가 없는 환경(저장소를 새로 복제한 경우)."""

    def test_skips_and_reports(self):
        with tempfile.TemporaryDirectory() as d:
            for s in DB["sources"].values():
                if s.get("layer") == "행정규칙·고시":
                    (Path(d) / s["file"]).write_bytes((tp.SRC / s["file"]).read_bytes())
            out = io.StringIO()
            with mock.patch.object(tp, "SRC", Path(d)), contextlib.redirect_stdout(out):
                self.assertEqual(set(tp.missing_sources(DB)), {"fss", "kofia", "kofiac"})
                self.assertEqual(tp.check_quotes(only_files(DB), legalize.TODAY)[0], [])
                skipped = tp.report_missing(DB)
        want = sum(b["src"] in ("fss", "kofia", "kofiac") for c in DB["checks"] for b in c["basis"])
        self.assertEqual(skipped, want)
        self.assertIn("미확인", out.getvalue())

    def test_binding_sources_are_committed(self):
        """고시·세칙 발췌본은 저장소에 있어야 한다(빠지면 '의무' 근거를 대조할 수 없다)."""
        self.assertFalse([k for k in tp.missing_sources(DB) if DB["sources"][k]["layer"] == "행정규칙·고시"])


class Select(unittest.TestCase):
    def test_type_keeps_common_and_drops_others(self):
        got = tp.select(DB, types=["cloud"])
        self.assertTrue(any(not c["when"] for c in got))
        self.assertTrue(any("cloud" in c["when"] for c in got))
        self.assertTrue(all(not c["when"] or "cloud" in c["when"] for c in got))


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True,
                              encoding="utf-8", timeout=60)

    def test_bad_type_exits_2(self):
        r = self.run_cli("list", "--type", "없는유형")
        self.assertEqual(r.returncode, 2)
        self.assertIn("위탁 유형 오류", r.stderr)

    def test_export_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "점검표.csv"
            self.assertEqual(self.run_cli("export", "--type", "cloud", "-o", str(out)).returncode, 0)
            before = out.read_bytes()
            self.assertTrue(before.startswith(b"\xef\xbb\xbf"))
            self.assertNotEqual(self.run_cli("export", "-o", str(out)).returncode, 0)
            self.assertEqual(out.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
