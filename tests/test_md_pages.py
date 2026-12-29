"""공식 md에 PDF 쪽 표시 붙이기 시험. 실행: python3 -m unittest discover -s tests"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import md_pages  # noqa: E402

A = "위험관리 전담 조직과 담당자를 지정하여 위험평가를 수행하고 설정·변경 등을 이행하여야 한다."
B = "공급망과 구성요소를 식별·목록화하여 관리 계획을 수립하고 절차에 따라 통지하여야 한다."
C = "외부 네트워크 연결 접점을 최소화하고 외부 통신을 식별하여 인가된 경로로 통제하여야 한다."


class Build(unittest.TestCase):
    def test_marks_page_and_keeps_text(self):
        md = f"[별표 1]\n\n| 항목 | 내용 |\n|---|---|\n| 1 | {A} |\n| 2 | {B} |\n"
        # PDF 쪽 문장부호는 자리가 밀려 있다
        text, _ = md_pages.build(md, [A.replace("·", " ") + "·", B.replace("·", " ") + "·", C])
        p1, p2 = re.split(r"<!-- p\.2 -->", text)
        self.assertIn(A, p1)
        self.assertIn(B, p2)
        self.assertIn("| 항목 | 내용 |", p2)          # 쪽이 넘어간 표는 머리행 반복
        self.assertIn("## [별표 1]", p1)

    def test_warns_next_to_unreadable_page(self):
        text, _ = md_pages.build(f"{A}\n\n{B}\n\n{C}\n", [A * 3, "", C * 3])
        self.assertRegex(text, r"warning: 쪽 번호 추정 — 원본 PDF p\.1~2")


if __name__ == "__main__":
    unittest.main()
