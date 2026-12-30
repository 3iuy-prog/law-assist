"""신구대조표 시험 (임시 저장소 사용, 네트워크·vendor 불필요).

실행: python3 -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import admrule  # noqa: E402
import compare  # noqa: E402
import lawapi  # noqa: E402
import legalize  # noqa: E402
from test_legalize import NEW, OLD, REL, Cli  # noqa: E402

try:
    import openpyxl
except ImportError:
    openpyxl = None


def marked(parts):
    return [t.strip() for t, changed in parts if changed]


def art(no, body, title="가"):
    return {f"제{no}조": f"##### 제{no}조 ({title})\n\n{body}"}


class WordDiff(unittest.TestCase):
    def test_only_changed_words_are_marked(self):
        a, b = "제44조의7에 따른 정보를 수집·이용한다.", "제44조의7제1항에 따른 정보를 수집ㆍ이용한다."
        old, new = compare.word_diff(a, b)
        self.assertEqual((marked(old), marked(new)), (["제44조의7에"], ["제44조의7제1항에"]))
        self.assertEqual(("".join(t for t, _ in old), "".join(t for t, _ in new)), (a, b))  # 원문 보존

    def test_punctuation_does_not_split_a_replaced_phrase(self):
        old, new = compare.word_diff("정보가 분실ㆍ도난ㆍ유출되지 않게", "정보가 유출등이 되지 않게")
        self.assertEqual((marked(old), marked(new)), (["분실ㆍ도난ㆍ유출되지"], ["유출등이 되지"]))


class Articles(unittest.TestCase):
    def rows(self, old, new):
        return [(r["jo"], r["para"], r["how"], r["note"]) for r in compare.compare_articles(old, new)]

    def test_inserted_paragraph_shifts_numbers(self):
        old = art(1, "**①** 사업자는 이용자를 보호한다.\n\n**②** 정부는 자율규제 활동을 지원할 수 있다.")
        new = art(1, "**①** 사업자는 이용자를 보호한다.\n\n**②** 정부는 개선을 권고한다. <신설 2026.1.1>\n\n"
                     "**③** 정부는 자율규제 활동을 지원할 수 있다.")
        self.assertEqual(self.rows(old, new), [("제1조", "②", "신설", ""), ("제1조", "③", "항 번호 변경", "종전 ②")])

    def test_history_marks_and_numbering_style_are_ignored(self):
        old = art(1, "**①** 가나다.\n\n**⑯** 라마바. <개정 2020.1.1>")
        new = art(1, "**①** 가나다. <개정 2026.1.1>\n\n**<16>** <16> 라마바.")
        self.assertEqual(self.rows(old, new), [])

    def test_spacing_amendment_is_kept(self):
        self.assertEqual(self.rows(art(1, "인공지능 기술을 쓴다."), art(1, "인공지능기술을 쓴다.")), [("제1조", "", "개정", "")])

    def test_moved_article_is_not_delete_and_add(self):
        body = "인증의 특례 대상은 중기업으로서 다음 각 호의 어느 하나에 해당하는 자로 한다."
        rows = self.rows({**art(1, "목적"), **art(2, body)}, {**art(1, "목적"), **art(9, body.replace("특례", "차등적용"))})
        self.assertEqual([r[:3] for r in rows], [("제9조", "제목", "조 이동"), ("제9조", "", "개정")])
        self.assertIn("추정", rows[0][3])

    def test_deleted_and_removed_articles(self):
        old = {**art(1, "하나"), **art(2, "둘"), **art(3, "셋")}
        new = {**art(1, "하나"), "제2조": "##### 제2조\n\n삭제 <2026.1.1>"}
        self.assertEqual([r[:3] for r in self.rows(old, new)], [("제2조", "", "조 삭제"), ("제3조", "", "조 삭제")])


class Repo(Cli):
    """test_legalize의 임시 저장소로 시점 비교와 엑셀 출력을 확인한다."""

    def setUp(self):
        for p in (mock.patch.object(legalize, "REPO", self.repo),
                  mock.patch.object(lawapi, "fetch", side_effect=lawapi.ApiError("시험 중 연결 없음"))):
            p.start()
            self.addCleanup(p.stop)

    def compare(self, start=None, end=None, at=None):
        return compare.compare_law("개인정보보호법", "법률", start, end, at)

    def test_dates_and_pending_note(self):
        r = {(x["jo"], x["para"]): x for x in self.compare("2026-01-01", "2026-12-30")["rows"]}
        self.assertEqual(set(r), {("제2조", ""), ("제20조", "①"), ("제32조의2", "①"),
                                  ("부칙 <제200호,2026.3.10>", "제1조"), ("부칙 <제200호,2026.3.10>", "제2조")})
        x = r["제32조의2", "①"]
        self.assertEqual((x["개정일"], x["시행일"]), ("2026-03-10", "2026-09-11\n(일부 2027-07-01)"))
        self.assertIn("2027-07-01 시행 예정", x["note"])
        self.assertEqual(r["제2조", ""]["note"], "")

    def test_provision_that_came_into_force_without_text_change(self):
        rows = self.compare("2026-12-30", "2027-07-01")["rows"]
        self.assertEqual([(x["jo"], x["how"], x["시행일"]) for x in rows], [("제32조의2", "시행 도래", "2027-07-01")])

    def test_single_amendment_matches_date_range(self):
        pick = lambda res: [(x["jo"], x["para"], x["how"], x["old"], x["new"]) for x in res["rows"]]  # noqa: E731
        self.assertEqual(pick(self.compare(at="2026-03-10")), pick(self.compare("2026-01-01", "2026-12-30")))

    def test_api_failure_is_reported(self):
        self.assertIn("별표를 비교하지 못함: 시험 중 연결 없음", self.compare(at="2026-03-10")["missing"][0])

    @unittest.skipUnless(openpyxl, "openpyxl 없음")
    def test_xlsx_rich_text(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "표.xlsx"
            compare.write_xlsx([self.compare("2026-01-01", "2026-12-30")], out, "시험")
            wb = openpyxl.load_workbook(out, rich_text=True)
            self.assertEqual(wb.sheetnames, ["개요", "개인정보보호법 법률"])
            rows = {ws_row[0].value.split("\n")[0]: ws_row for ws_row in wb.worksheets[1].iter_rows(min_row=2)}
            styled = lambda c: [(b.text, bool(b.font.strike), bool(b.font.b)) for b in c.value]  # noqa: E731
            self.assertEqual(styled(rows["제20조"][3]), [("① 고지하여야 한다.", True, False)])
            new = styled(rows["제32조의2"][4])
            self.assertEqual(new[0], ("① 인증할 수 있다. ", False, False))
            self.assertEqual(new[1], ("다만, 대통령령으로 정하는 자는 인증을 받아야 한다.", False, True))
            wb.close()


class Addenda(unittest.TestCase):
    OLD = "## 부칙\n\n부칙 <제1호,2020.1.1>\n\n이 법은 공포한 날부터 시행한다.\n"

    def test_only_new_addenda_split_by_article(self):
        new = self.OLD + ("\n부칙(다른 법) <제2호,2026.3.10>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다.\n\n"
                          "제2조(다른 법률의 개정) 「가법」 일부를 다음과 같이 개정한다.\n제37조(벌칙) 중 \"갑\"을 \"을\"로 한다.\n")
        rows = compare.compare_addenda(self.OLD, new)
        self.assertEqual([(r["jo"], r["para"], r["how"], r["개정일"]) for r in rows],
                         [("부칙(다른 법) <제2호,2026.3.10>", f"제{n}조", "부칙 신설", "2026-03-10") for n in (1, 2)])
        self.assertIn("제37조(벌칙) 중", rows[1]["new"][0][0])  # 인용된 남의 조문은 나누지 않는다

    def test_notice_addenda_without_line_breaks(self):
        text = lawapi.addenda({"부칙": {"부칙내용": ["부칙 <제2026-56호, 2026. 12. 17.>제1조(시행일) 이 규정은 고시한 날부터 시행한다. "
                                                  "다만, 제9조는 2027년 7월 1일부터 시행한다.제2조(경과조치) 종전 규정에 따른다."]}})
        self.assertEqual([r["para"] for r in compare.compare_addenda("", text)], ["제1조", "제2조"])
        pend = legalize.pending_provisions("##### 제9조 (가)\n\n나\n\n" + text, "2026-12-20")
        self.assertEqual([(p["date"], p["articles"]) for p in pend], [("2027-07-01", ["제9조"])])


    def test_clause_about_a_reused_article_number_is_ignored(self):
        text = ("##### 제3조 (통지)\n\n알린다.\n  [본조신설 {}]\n\n## 부칙\n\n부칙 <제7호,2015. 3. 18.>\n\n"
                "제1조(시행일) 이 규정은 고시한 날부터 시행한다. 다만, 제3조의 개정규정은 기관이 성립한 날부터 시행한다.\n")
        self.assertEqual(legalize.pending_provisions(text.format("2025. 2. .5."), "2026-12-30"), [])
        for same_or_older in ("2015. 3. 18.", "2014. 1. 1."):
            self.assertEqual(legalize.pending_provisions(text.format(same_or_older), "2026-12-30")[0]["articles"], ["제3조"])

    def test_quoted_future_text_stays_in_its_article(self):
        new = self.OLD.replace("이 법은", "제1조(시행일) 이 법은") + "\n[제2호에 의하여 아래의 내용으로 시행됨.\n\n제1조(시행일) 이 법은 2030년 1월 1일부터 시행한다.]\n"
        self.assertEqual([(r["para"], r["how"]) for r in compare.compare_addenda("", new)], [("제1조", "부칙 신설")])

    def test_notice_style_effective_dates(self):
        import datetime
        base = datetime.date(2025, 2, 5)
        for clause, day in (("고시 후 6개월이 경과한 날부터", "2025-08-06"), ("발령 후 1년이 경과한 날부터", "2026-02-06"),
                            ("2002. 10. 1.부터", "2002-10-01"), ("발령한 날부터", "2025-02-05")):
            self.assertEqual(legalize._effective(clause, base)[0], day)


class Annexes(unittest.TestCase):
    def rows(self, old, new, kind="별표"):
        k = (kind, "1")
        res = compare.compare_annexes({k: ("기준", old)} if old else {}, {k: ("기준", new)} if new else {})
        return [(r["how"], marked(r["old"]), marked(r["new"])) for r in res]

    def test_rewrapped_lines_are_not_changes(self):
        self.assertEqual(self.rows("1. 과징금은 매출액에 부과기\n준율을 곱한다.", "1. 과징금은 매출액에 부\n과기준율을 곱한다. <개정 2026. 1. 1.>"), [])

    def test_table_cells_are_joined_and_compared(self):
        t = "┌───┬───┐\n│위반  │금액  │\n│행위  │      │\n├───┼───┤\n│미신고│{}│\n└───┴───┘"
        self.assertEqual(compare.annex_units(t.format("100만원")), ["위반 행위 | 금액", "미신고 | 100만원"])
        self.assertEqual(self.rows(t.format("100만원"), t.format("300만원")), [("별표 개정", ["100만원"], ["300만원"])])

    def test_long_annex_is_shortened_and_paged(self):
        body = "가나다라 " * 600
        row = compare.compare_annexes({("별표", "1"): ("기준", body + "갑 " + body)}, {("별표", "1"): ("기준", body + "을 " + body)})
        self.assertEqual([(marked(r["old"]), marked(r["new"])) for r in row], [(["갑"], ["을"])])
        self.assertLess(sum(len(t) for t, _ in row[0]["new"]), 300)
        parts = [("하나\n둘 " * 50, False), ("셋 " * 900, True)]
        pages = compare.paginate(parts)
        self.assertGreater(len(pages), 1)
        self.assertEqual("".join(t for p in pages for t, _ in p), "".join(t for t, _ in parts))  # 나눠도 글자는 그대로

    def test_new_annex_and_forms(self):
        self.assertEqual(self.rows("", "1. 가"), [("별표 신설", [], ["1. 가"])])
        self.assertEqual(self.rows("이름:", "성명:", "별지"), [("서식 개정", [], [])])


class Api(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.cache = Path(d.name)
        for p in (mock.patch.object(lawapi, "CACHE", self.cache), mock.patch.dict(os.environ, {"LAW_OC": "secretkey"})):
            p.start()
            self.addCleanup(p.stop)

    def test_cache_and_version_check(self):
        doc = {"법령": {"기본정보": {"공포일자": "20260310"}, "별표": {"별표단위": {
            "별표번호": "0001", "별표가지번호": "02", "별표구분": "별표", "별표제목": "기준 <개정 2026. 3. 10.>", "별표내용": [["가", "나"]]}}}}
        self.cache.joinpath("law_7.json").write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(lawapi.annexes(lawapi.fetch("law", "7", "2026-03-10")), {("별표", "1의2"): ("기준", "가\n나")})
        with self.assertRaises(lawapi.ApiError):
            lawapi.fetch("law", "7", "2025-01-01")

    def test_error_does_not_leak_key(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("https://x/?OC=secretkey")):
            with self.assertRaises(lawapi.ApiError) as e:
                lawapi.fetch("law", "8", "2026-03-10")
        self.assertNotIn("secretkey", str(e.exception))
        self.assertEqual(list(self.cache.iterdir()), [])


class Notice(unittest.TestCase):
    """작업 파일 없는 admrule-kr 모양의 임시 저장소."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        repo = Path(d.name)
        run = lambda *a: subprocess.run(["git", "-C", d.name, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *a],  # noqa: E731
                                        check=True, capture_output=True)
        run("init", "-q")
        f = repo / "위원회" / "고시" / "보호조치 기준" / "본문.md"
        f.parent.mkdir(parents=True)
        for serial, day, body in (("1", "2025-01-01", "10자리"), ("2", "2026-07-01", "12자리"), ("2", "2026-07-01", "12자리 ")):
            f.write_text(f"---\n행정규칙일련번호: '{serial}'\n행정규칙명: 보호조치 기준\n행정규칙종류: 고시\n발령번호: 2026-{serial}\n"
                         f"발령일자: '{day}'\n시행일자: '{day}'\n---\n\n# 보호조치 기준\n\n##### 제1조 (암호)\n\n암호는 {body} 이상으로 한다.\n", encoding="utf-8")
            run("add", "-A")
            run("commit", "-qm", serial)
        for p in (mock.patch.object(admrule, "REPO", repo), mock.patch.object(admrule, "REF", "HEAD"),
                  mock.patch.object(lawapi, "fetch", side_effect=lawapi.ApiError("시험 중 연결 없음"))):
            p.start()
            self.addCleanup(p.stop)

    def test_compare_notice(self):
        res = compare.compare_law("보호조치기준", None, "2026-01-01", "2026-12-30", None)
        self.assertEqual([(r["jo"], r["how"], marked(r["old"]), marked(r["new"]), r["근거"]) for r in res["rows"]],
                         [("제1조", "개정", ["10자리"], ["12자리"], "고시 제2026-2호")])
        self.assertIn("별표·부칙을 비교하지 못함", res["missing"][0])

    def run_cli(self, *argv):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["admrule.py", "--no-sync", *argv]), contextlib.redirect_stdout(out):
            admrule.main()
        return out.getvalue()

    def test_show_picks_version_in_force(self):
        now = self.run_cli("show", "보호조치기준", "--jo", "1", "--as-of", "2026-07-01")
        self.assertIn("12자리", now)
        self.assertIn("부칙을 확인하지 못함", now)  # 조문별 시행일을 모른다는 사실을 숨기지 않는다
        past = self.run_cli("show", "보호조치기준", "--jo", "1", "--as-of", "2026-06-30")
        self.assertIn("10자리", past)
        self.assertNotIn("12자리", past)
        self.assertIn("2026-07-01 시행", past)
        with self.assertRaises(SystemExit):
            self.run_cli("show", "보호조치기준", "--as-of", "2024-12-31")

    def test_show_warns_provisions_not_yet_in_force(self):
        doc = {"부칙": {"부칙내용": ["부칙 <제2026-2호, 2026. 7. 1.>제1조(시행일) 이 고시는 발령한 날부터 시행한다. "
                                 "다만, 제1조는 2027년 1월 1일부터 시행한다."]}}
        with mock.patch.object(lawapi, "fetch", return_value=doc):
            out = self.run_cli("show", "보호조치기준", "--jo", "1", "--as-of", "2026-12-30")
            self.assertIn("2027-01-01 시행 예정", out)
            self.assertNotIn("시행 예정", self.run_cli("show", "보호조치기준", "--jo", "1", "--as-of", "2027-01-01"))

    def test_find_ignores_spacing_and_reports_missing(self):
        out = self.run_cli("show", "보호조치기준", "--find", "암호 는12 자리")
        self.assertRegex(out, r"제1조 \(암호\)\n  암호는 12자리 +이상으로 한다")
        self.assertIn("조문 없음", self.run_cli("show", "보호조치기준", "--find", "퇴직"))
        self.assertIn("제9조를 찾지 못함", self.run_cli("show", "보호조치기준", "--jo", "1", "9"))

    def test_label_hides_placeholder_number(self):
        self.assertEqual([admrule.label({"종류": "세칙", "번호": n}) for n in ("9999", "", "3")], ["세칙", "세칙", "세칙 제3호"])

    def test_unknown_notice_suggests_similar(self):
        with self.assertRaises(SystemExit) as e:
            admrule.resolve("보호조치")
        self.assertIn("보호조치 기준", str(e.exception))

    def test_body_without_articles(self):
        got = compare.body_sections("---\n행정규칙명: x\n---\n\n# x\n\n머리말\n□ 점검 항목\n  o 하나\n")
        self.assertEqual(list(got), ["본문", "□ 점검 항목"])


for _name in [n for n in dir(Cli) if n.startswith("test_")]:
    setattr(Repo, _name, None)  # 상속한 시험은 test_legalize에서 이미 돌린다
del Cli

if __name__ == "__main__":
    unittest.main()
