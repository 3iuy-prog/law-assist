#!/usr/bin/env python3
"""공식 Markdown 원문에 PDF 쪽 표시를 붙인다 — PDF 변환 텍스트의 순서가 깨질 때 쓴다.

한글(HWP)에서 만든 일부 PDF는 글자 배치 때문에 추출하면 쉼표·가운뎃점·영문이 엉뚱한 자리로 간다
(예: "설정·변경 등"이 "설정 변경 , · 등"). 부처가 같은 공고에 md를 함께 올렸으면 본문은 md를 그대로 쓰고,
PDF에서는 쪽 번호만 가져온다. 본문 글자는 바꾸지 않는다(제목 표시 '## ' 추가, 그림 링크 제거, 쪽이 넘어간 표의 머리행 반복만).

사용:
  python tools/md_pages.py 공식.md data/kb_src/문서.pdf     # → data/kb_src/문서.md
  python tools/rag.py ingest data/kb_src/문서.md --collection <이름> --append
"""
from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path

HEAD = re.compile(r"\[별[표지][^\]]*\]|부 ?칙|[ⅠⅡⅢⅣⅤ]\. .{2,40}|\d+\. .{2,40}|[<〈][^>〉]{2,40}[>〉]|신.{0,2}구조문대비표")
RULE = re.compile(r"\|[\s:|-]+\|?")


def hangul(s: str) -> str:
    """순서가 안정적인 한글만 남긴다(문장부호·숫자·영문은 PDF에서 자리가 밀린다)."""
    return "".join(re.findall(r"[가-힣]", s))


def grams(s: str, n: int = 4) -> set[str]:
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def locate(lines: list[str], pages: list[str]) -> tuple[list[int | None], set[int], int]:
    """줄마다 시작 쪽을 찾는다. 줄 앞부분의 글자 조각이 많이 겹치는 쪽을 고르되, 쪽이 뒤로 가지 않는
    배정 중 전체 점수가 가장 높은 것을 택한다(한 줄이 잘못 맞아도 뒤가 밀리지 않게). (쪽 목록, 근거가 약한 줄이 있는 쪽, 근거가 약한 긴 줄 수)"""
    pg = [grams(hangul(p)) for p in pages]
    score = []
    for ln in lines:
        g = grams(hangul(ln)[:60])
        score.append([len(g & x) / len(g) * min(len(g), 20) for x in pg] if len(g) >= 3 else None)
    best, back = [0.0] * len(pg), []
    for sc in score:
        prev, arg, top = [], [], 0
        for j in range(len(pg)):
            if best[j] > best[top]:                # 같은 점수면 앞쪽 쪽
                top = j
            arg.append(top)
            prev.append(best[top])
        best = [v + (sc[j] if sc else 0) for j, v in enumerate(prev)]
        back.append(arg)
    j, path = max(range(len(pg)), key=lambda k: (best[k], -k)), []
    for arg in reversed(back):
        path.append(j)
        j = arg[j]
    path.reverse()
    out = [p + 1 if sc and sc[p] > 0 else None for p, sc in zip(path, score)]
    weak = [p + 1 for p, sc, ln in zip(path, score, lines)
            if sc and len(hangul(ln)) >= 14 and sc[p] < 0.5 * min(len(grams(hangul(ln)[:60])), 20)]
    return out, set(weak), len(weak)


def page_mark(p: int, pages: list[str], weak: set[int]) -> list[str]:
    """쪽 표시. 쪽 근거가 약한 줄이 있고 앞뒤에 글자가 추출되지 않는 쪽이 붙어 있으면 본문이 그쪽 것일 수 있으므로 범위를 경고로 남긴다."""
    poor = lambda k: 1 <= k <= len(pages) and len(hangul(pages[k - 1])) < 60
    lo = hi = p
    while poor(lo - 1):
        lo -= 1
    while poor(hi + 1):
        hi += 1
    mark = [f"<!-- p.{p} -->", ""]
    if lo < hi and p in weak:
        mark += [f"<!-- warning: 쪽 번호 추정 — 원본 PDF p.{lo}~{hi} 중 하나(글자가 추출되지 않는 쪽이 있음). "
                 "문구는 공식 md 그대로 -->", ""]
    return mark


def build(md: str, pages: list[str]) -> tuple[str, int]:
    lines = [ln.rstrip() for ln in md.replace("\r\n", "\n").split("\n") if not ln.startswith("![")]
    where, weak, missed = locate(lines, pages)
    page = next((p for p in where if p), 1)
    out, head = page_mark(page, pages, weak), []
    for i, ln in enumerate(lines):
        table = ln.startswith("|")
        if table and not (i and lines[i - 1].startswith("|")):
            head = lines[i:i + 2] if i + 1 < len(lines) and RULE.fullmatch(lines[i + 1]) else []
        p = where[i]
        if p and p > page:
            page = p
            out += [""] + page_mark(page, pages, weak)
            if table and head and ln not in head:
                out += head
        out.append("## " + ln if not table and HEAD.fullmatch(ln.strip()) else ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)) + "\n", missed


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="공식 md 원문에 PDF 쪽 표시 붙이기")
    ap.add_argument("md", type=Path)
    ap.add_argument("pdf", type=Path)
    a = ap.parse_args()
    from pypdf import PdfReader
    pages = [p.extract_text() or "" for p in PdfReader(str(a.pdf)).pages]
    text, missed = build(a.md.read_text(encoding="utf-8"), pages)
    out = a.pdf.with_suffix(".md")
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"✅ {out} — 쪽 표시 {len(re.findall(r'^<!-- p', text, re.M))}개 / PDF {len(pages)}쪽, 쪽 근거가 약한 긴 줄 {missed}개")


if __name__ == "__main__":
    main()
