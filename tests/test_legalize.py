"""legalize.py 조회·개정 분석 회귀 시험 (임시 저장소 사용, 네트워크·vendor 불필요).

실행: python3 -m unittest discover -s tests
"""
import datetime
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))

import legalize  # noqa: E402

REL = "kr/개인정보보호법/법률.md"
# 시스템 인코딩이 UTF-8이 아닌 환경(한국어 Windows 기본값)을 재현한다
ENV = {**os.environ, "PYTHONUTF8": "0", "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0"}
ENV.pop("PYTHONIOENCODING", None)

OLD = """---
제목: 개인정보 보호법
공포일자: 2025-04-01
시행일자: 2025-10-02
---

## 제1장 총칙

##### 제2조 (정의)

이 법에서 사용하는 용어의 뜻은 다음과 같다. <개정 2020.2.4>

  1\\. "개인정보"란 살아 있는 개인에 관한 정보를 말한다.

##### 제8조

삭제 <2020.2.4>

##### 제18조 (이용 제한)

**①** 목적 외로 이용하여서는 아니 된다.

  4\\. 삭제 <2020.2.4>

##### 제20조 (고지)

**①** 고지하여야 한다.

## 제2장 보칙

##### 제32조의2 (인증)

**①** 인증할 수 있다.

**②** 유효기간은 3년으로 한다.

##### 제76조 (특례)

과태료를 부과할 수 없다.

## 부칙

부칙 <제100호,2025.4.1>

이 법은 공포 후 6개월이 경과한 날부터 시행한다.
"""

NEW = (OLD.replace("2025-04-01", "2026-03-10").replace("2025-10-02", "2026-09-11")
       .replace("<개정 2020.2.4>", "<개정 2020.2.4, 2026.3.10>")
       .replace("정보를 말한다.\n", '정보를 말한다.\n  2\\. "인공지능기술"이란 인공지능에 관한 기술을 말한다.\n')
       .replace("삭제 <2020.2.4>\n\n##### 제20조", "삭제<2020.2.4>\n\n##### 제20조")
       .replace("(고지)\n\n**①** 고지하여야 한다.", "\n\n삭제 <2026.3.10>")
       .replace("인증할 수 있다.", "인증할 수 있다. 다만, 대통령령으로 정하는 자는 인증을 받아야 한다. <개정 2026.3.10>")
       + """
부칙 <제200호,2026.3.10>

제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다. 다만, 제32조의2제1항 단서의 개정규정은 2027년 7월 1일부터 시행한다.

제2조(적용례) 제76조의 개정규정은 이 법 시행 이후부터 적용한다.
""")


def law(addenda: str, body: str = "") -> str:
    arts = "".join(f"##### 제{n}조 (제목{n})\n\n본문{n}\n\n" for n in range(1, 8))
    return f"{arts}{body}\n## 부칙\n\n{addenda}\n"


class Cli(unittest.TestCase):
    """실제 명령을 UTF-8 모드 없이 실행한다."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.repo = Path(tmp.name)
        cls.git("init", "-b", "main")
        cls.commit(REL, OLD, "2025-04-01")
        cls.commit(REL, NEW, "2026-03-10")
        # 이력 백필: 더 오래된 날짜의 커밋이 위에 쌓이면 git log --since가 탐색을 일찍 멈춘다
        for i in range(8):
            cls.commit("kr/다른법/법률.md", str(i), f"1999-01-0{i + 1}")

    @classmethod
    def git(cls, *a, env=None):
        subprocess.run(["git", "-C", str(cls.repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
                       check=True, capture_output=True, env=env)

    @classmethod
    def commit(cls, rel, text, day):
        p = cls.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        d = f"{day}T12:00:00+0900"
        cls.git("add", ".")
        cls.git("commit", "-m", "법률: 개정", env={**os.environ, "GIT_AUTHOR_DATE": d, "GIT_COMMITTER_DATE": d})

    def run_cli(self, *args):
        code = ("import sys, pathlib; sys.path.insert(0, sys.argv.pop(1)); import legalize; "
                "legalize.REPO = pathlib.Path(sys.argv.pop(1)); legalize.main()")
        r = subprocess.run([sys.executable, "-c", code, str(TOOLS), str(self.repo), "--no-sync", *args],
                           capture_output=True, encoding="utf-8", errors="replace", env=ENV, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_history_without_utf8_mode(self):
        self.assertIn("2026-03-10", self.run_cli("history", "개인정보보호법"))

    def test_diff_at_finds_commit_below_backfilled_history(self):
        out = self.run_cli("diff", "개인정보보호법", "--at", "2026-03-10")
        self.assertIn("인공지능기술", out)
        self.assertIn(REL, out)  # 한글 경로가 \354\240… 로 깨지지 않는다

    def test_analyze_at(self):
        out = self.run_cli("analyze", "개인정보보호법", "--at", "2026-03-10", "--detail", "9")
        self.assertIn("■ 개정 조문: 제2조, 제32조의2\n", out)  # 부칙만 늘어난 제76조는 빠진다
        self.assertIn("■ 삭제 조문: 제20조\n", out)
        self.assertIn("연혁 표시만 다름): 제18조\n", out)
        self.assertIn("신설 제2호", out)  # 항이 없는 조문의 호 신설
        self.assertIn("개정 ①", out)
        self.assertIn("- **①** 인증할 수 있다.", out)

    def test_analyze_reports_remaining(self):
        self.assertIn("1건 더 있음", self.run_cli("analyze", "개인정보보호법", "--at", "2026-03-10", "--detail", "1"))

    def test_show_warns_provision_not_in_force(self):
        show = lambda jo, day: self.run_cli("show", "개인정보보호법", "--jo", jo, "--as-of", day)  # noqa: E731
        out = show("32의2", "2026-12-29")
        self.assertIn("일부 시행 전: 제32조의2 — 2027-07-01", out)
        self.assertIn("제32조의2제1항 단서", out)
        self.assertNotIn("시행 전", show("32의2", "2027-07-01"))
        self.assertNotIn("시행 전", show("2", "2026-12-29"))

    def test_bad_date_is_rejected(self):
        for day in ("2026-1-5", "20260105", "오늘", "2026-02-30", ""):
            for cmd in (["show", "개인정보보호법", "--as-of"], ["diff", "개인정보보호법", "--at"], ["analyze", "개인정보보호법", "--at"]):
                with self.subTest(day=day, cmd=cmd[0]):
                    err = io.StringIO()
                    with mock.patch.object(sys, "argv", ["legalize.py", "--no-sync", *cmd, day]), \
                            contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as e:
                        legalize.main()
                    self.assertEqual(e.exception.code, 2)
                    self.assertIn("날짜 형식 오류", err.getvalue())

    def test_versions_skip_commit_that_removed_the_file(self):
        rel = "kr/폐지법/법률.md"
        self.commit(rel, OLD, "2025-04-01")
        (self.repo / rel).unlink()
        self.git("add", ".")
        self.git("commit", "-m", "삭제")
        self.commit(rel, NEW, "2026-03-10")
        with mock.patch.object(legalize, "REPO", self.repo):
            self.assertEqual([(v["공포"], v["시행"]) for v in legalize._versions(rel)],
                             [("2026-03-10", "2026-09-11"), ("2025-04-01", "2025-10-02")])

    def test_show_deleted_vs_missing(self):
        out = self.run_cli("show", "개인정보보호법", "--jo", "8", "--as-of", "2026-12-29")
        self.assertIn("삭제된 조문", out)
        self.assertIn("삭제 <2020.2.4>", out)
        out = self.run_cli("show", "개인정보보호법", "--jo", "999", "--as-of", "2026-12-29")
        self.assertIn("찾지 못함", out)
        self.assertNotIn("삭제된 조문", out)


class Pending(unittest.TestCase):
    def pend(self, text, as_of):
        return [(p["articles"], p["date"]) for p in legalize.pending_provisions(text, as_of)]

    def test_two_dates_in_one_proviso(self):
        t = law("부칙 <제1호,2026.8.11>\n\n이 영은 공포한 날부터 시행한다. 다만, 제2조의 개정규정은 공포 후 3개월이 경과한 "
                "날부터 시행하고, 제3조부터 제5조까지의 개정규정은 공포 후 1년이 경과한 날부터 시행한다.")
        self.assertEqual(self.pend(t, "2026-09-01"),
                         [(["제2조"], "2026-11-12"), (["제3조", "제4조", "제5조"], "2027-08-12")])
        self.assertEqual(self.pend(t, "2026-11-12"), [(["제3조", "제4조", "제5조"], "2027-08-12")])

    def test_itemized_and_delegated_date(self):
        t = law("부칙 <제1호,2023.3.14>\n\n제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다. 다만, 다음 각 호의 개정규정은 "
                "각 호의 구분에 따른 날부터 시행한다.\n\n1. 제2조, 제3조제1항의 개정규정: 공포 후 1년이 경과한 날\n\n"
                "2. 제4조의 개정규정: 공포 후 1년이 경과한 날부터 공포 후 2년이 넘지 아니하는 범위에서 대통령령으로 정하는 날\n\n"
                "제2조(적용례) 제7조의 개정규정은 이 법 시행 이후부터 적용한다.")
        self.assertEqual(self.pend(t, "2023-10-01"), [(["제2조", "제3조"], "2024-03-15"), (["제4조"], None)])
        self.assertEqual(self.pend(t, "2024-06-01"), [(["제4조"], None)])  # 대통령령을 봐야 안다
        self.assertEqual(self.pend(t, "2025-03-15"), [])

    def test_delegated_date_with_upper_bound_only(self):
        t = law("부칙 <제1호,2020.2.4>\n\n이 법은 공포 후 6개월이 경과한 날부터 시행한다. 다만, 다음 각 호의 개정규정은 해당 호에서 정하는 "
                "날부터 시행한다.\n\n1. 제2조의 개정규정: 이 법 공포 후 1년 6개월을 넘지 아니하는 범위에서 대통령령으로 정하는 날")
        self.assertEqual(self.pend(t, "2021-08-04"), [(["제2조"], None)])
        self.assertEqual(self.pend(t, "2021-08-05"), [])

    def test_month_end(self):
        base = legalize.datetime.date(2025, 8, 31)
        self.assertEqual(legalize._after(base, "6개월").isoformat(), "2026-03-01")
        self.assertEqual(legalize._after(base, "30일").isoformat(), "2025-10-01")

    def test_earlier_amendment_not_yet_in_force(self):
        t = law("부칙 <제1호,2025.12.16>\n\n이 법은 공포 후 1년이 경과한 날부터 시행한다.\n\n"
                "부칙 <제2호,2026.9.29>\n\n이 법은 2026년 10월 2일부터 시행한다.",
                "##### 제8조 (가)\n\n가 <개정 2025.12.16>\n\n##### 제9조 (나)\n\n나 <개정 2026.9.29>\n")
        self.assertEqual(self.pend(t, "2026-11-01"), [(["제8조"], "2026-12-17")])
        self.assertEqual(self.pend(t, "2026-12-17"), [])

    def test_other_laws_article_numbers_are_ignored(self):
        t = law("부칙(다른 법) <제1호,2026.3.10>\n\n이 법은 공포한 날부터 시행한다. 다만, 제2조의 개정규정은 2027년 7월 1일부터 시행한다.")
        self.assertEqual(self.pend(t, "2026-12-29"), [])

    def test_unknown_date_is_flagged(self):
        t = law("부칙 <제1호,2024.1.23>\n\n이 법은 공포한 날부터 시행한다. 다만, 제3조의 개정규정은 법률 제19234호 개인정보 보호법 "
                "일부개정법률 부칙 제1조제2호에 따른 시행일부터 시행한다.")
        self.assertEqual(self.pend(t, "2026-12-29"), [(["제3조"], None)])


class Addenda(unittest.TestCase):
    TEXT = law("부칙 <제1호,2023.3.14>\n\n제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다.\n\n"
               "제2조(통지에 관한 적용례) 제3조의 개정규정은 이 법 시행 이후 알게 된 경우부터 적용한다.\n\n"
               "부칙(다른 법) <제2호,2024.1.2>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다.\n\n"
               "제2조(적용례) 제3조의 개정규정은 이 법 시행 이후부터 적용한다.\n\n"
               "부칙 <제3호,2026.3.10>\n\n제1조(시행일) 이 법은 공포한 날부터 시행한다.\n\n"
               "제2조(적용례) ① 제3조의2의 개정규정은 이 법 시행 이후부터 적용한다.\n\n② 제2조부터 제4조까지의 개정규정도 같다.\n\n"
               "제3조(과태료에 관한 경과조치) 제5조에 따른다.")

    def get(self, jo=None, words=("적용례", "경과조치")):
        return [(r["번호"], r["공포"], r["시행"], len(r["articles"])) for r in legalize.addenda_articles(self.TEXT, list(words), jo)]

    def test_newest_first_with_dates_and_without_other_laws(self):
        self.assertEqual(self.get(), [("3", "2026-03-10", "2026-03-10", 2), ("1", "2023-03-14", "2023-09-15", 1)])

    def test_filter_by_article(self):
        self.assertEqual([r[0] for r in self.get("3")], ["3", "1"])  # '제2조부터 제4조까지'에 들어간다
        self.assertEqual([r[0] for r in self.get("3의2")], ["3"])  # 제3조와 섞이지 않는다
        self.assertEqual(self.get("5")[0][3], 1)
        self.assertEqual(self.get("7"), [])  # 부칙 자신의 조 번호는 세지 않는다
        self.assertEqual(self.get("5", ["적용례"]), [])


class Resolve(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for d in ("정보통신기반보호법", "전기통신사업법"):
            (Path(tmp.name) / "kr" / d).mkdir(parents=True)
        p = mock.patch.object(legalize, "REPO", Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_names(self):
        for name, want in {
            "개인정보보호법": "개인정보보호법",
            "개인정보 보호법": "개인정보보호법",
            "정보통신망법": "정보통신망이용촉진및정보보호등에관한법률",
            "신용정보": "신용정보의이용및보호에관한법률",  # 하나로 좁혀지는 이름 일부
            "기반보호법": "정보통신기반보호법",
            "금융실명법": "금융실명거래및비밀보장에관한법률",
            "여전법": "여신전문금융업법",
            "클라우드법": "클라우드컴퓨팅발전및이용자보호에관한법률",
            "전기통신사업법": "전기통신사업법",  # 대상 목록에 없어도 정식명이면 된다
        }.items():
            with self.subTest(name=name):
                self.assertEqual(legalize.resolve(name), want)

    def test_ambiguous_name_lists_candidates(self):
        with self.assertRaises(SystemExit) as e:
            legalize.resolve("정보")
        self.assertIn("모호함", str(e.exception))
        for law_name in ("정보통신망법", "신용정보법", "개인정보보호법"):
            self.assertIn(law_name, str(e.exception))

    def test_unknown_name(self):
        with self.assertRaises(SystemExit) as e:
            legalize.resolve("전기통신")
        self.assertIn("찾지 못함", str(e.exception))
        self.assertIn("전기통신사업법", str(e.exception))  # 제안만 하고 고르지는 않는다
        for name in ("", " ", ".", ".."):
            with self.subTest(name=name), self.assertRaises(SystemExit):
                legalize.resolve(name)


class Units(unittest.TestCase):
    def test_spacing_amendment_is_reported(self):
        d = legalize.diff_units("##### 제1조 (가)\n\n인공지능 기술", "##### 제1조 (가)\n\n인공지능기술 <개정 2026.9.8>")
        self.assertEqual([x[:2] for x in d], [("개정", "본문")])

    def test_text_ending_with_deletion_word_is_not_deletion(self):
        d = legalize.diff_units("##### 제1조 (가)\n\n  1\\. 정정", "##### 제1조 (가)\n\n  1\\. 개인정보의 삭제")
        self.assertEqual([x[:2] for x in d], [("개정", "제1호")])
        d = legalize.diff_units("##### 제1조 (가)\n\n  1의2\\. 정정", "##### 제1조 (가)\n\n  1의2\\. 삭제 <2026.3.10>")
        self.assertEqual([x[:2] for x in d], [("삭제", "제1호의2")])


class Period(unittest.TestCase):
    def test_comma_separated_clauses_and_numbers(self):
        # 정보통신망법 제14080호의 실제 부칙 모양
        text = "".join(f"##### 제{n}조 (가)\n\n나\n\n" for n in (22, 32, 52)) + (
            "## 부칙\n\n부칙 <제14080호,2016.3.22>\n\n제1조(시행일) 이 법은 공포 후 6개월이 경과한 날부터 시행한다. 다만, 제22조의 개정규정은 "
            "공포 후 1년이 경과한 날부터, 제32조제2항ㆍ제3항의 개정규정은 2016년 7월 25일부터, 제52조제4항의 개정규정은 공포한 날부터 시행한다.\n")
        got = [(p["articles"], p["date"], p["번호"]) for p in legalize.pending_provisions(text, "2016-03-21")]
        self.assertEqual(got, [(["제22조"], "2017-03-23", "14080"), (["제32조"], "2016-07-25", "14080"), (["제52조"], "2016-03-22", "14080")])

    def test_clause_naming_the_part_outside_items(self):
        # 정보통신망법 시행령 제25789호: '각 호 외의 부분'은 호로 나열한 부칙이 아니다
        text = ("##### 제16조 (가)\n\n나\n\n## 부칙\n\n부칙 <제25789호,2014.11.28>\n\n제1조(시행일) 이 영은 2014년 11월 29일부터 시행한다. "
                "다만, 제16조제1항 각 호 외의 부분 본문의 개정규정은 2015년 8월 18일부터 시행한다.\n")
        self.assertEqual([(p["articles"], p["date"]) for p in legalize.pending_provisions(text, "2014-12-01")], [(["제16조"], "2015-08-18")])

    def test_dates_that_cannot_be_computed(self):
        base = datetime.date(1998, 9, 16)
        self.assertIsNone(legalize._effective("이 법은 공포한 날이 속하는 달의 다음달 1일부터 시행한다", base))
        lo, hi = legalize._effective("이 법은 공포한 날부터 2년을 넘지 아니하는 범위내에서 대통령령이 정하는 날부터 시행한다", base)
        self.assertNotEqual(lo, hi)

    def test_period_is_counted_from_the_next_day(self):
        d = datetime.date
        for base, term, day in ((d(2025, 2, 5), "1년", d(2026, 2, 6)), (d(2026, 3, 10), "6개월", d(2026, 9, 11)),
                                (d(2021, 11, 30), "6개월", d(2022, 6, 1)),  # 한국농수산대학교 설치법의 실제 시행일
                                (d(2025, 8, 30), "6개월", d(2026, 3, 1)), (d(2026, 1, 1), "30일", d(2026, 2, 1))):
            self.assertEqual(legalize._after(base, term), day)


if __name__ == "__main__":
    unittest.main()
