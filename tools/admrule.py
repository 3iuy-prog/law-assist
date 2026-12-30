#!/usr/bin/env python3
"""admrule-kr 연동 — 행정규칙(고시·세칙 등)의 이름 찾기와 개정본 목록.

legalize-kr의 자매 저장소로, 개정 1건 = 커밋 1개다. 경로가 길어 Windows에서 풀리지 않을 수 있으므로
작업 파일 없이(--no-checkout) 받아 Git에서 바로 읽는다.
  git clone --no-checkout https://github.com/legalize-kr/admrule-kr vendor/admrule-kr   (약 1.2GB)

본문만 있고 부칙과 별표 내용은 없다 → tools/lawapi.py가 법제처 API로 받는다.
"""
from __future__ import annotations
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import legalize  # noqa: E402

REPO = Path(__file__).resolve().parent.parent / "vendor" / "admrule-kr"
REF = "origin/HEAD"  # 원격이 이력을 다시 써도 fetch만으로 따라간다
ALIASES = {
    "안전성확보조치": "개인정보의 안전성 확보조치 기준",
    "안전성확보조치기준": "개인정보의 안전성 확보조치 기준",
    "전자금융감독규정세칙": "전자금융감독규정시행세칙",
    "기반시설점검기준": "주요정보통신기반시설 취약점 분석·평가 기준",
    "ISMS-P고시": "정보보호 및 개인정보보호 관리체계 인증 등에 관한 고시",
    "정보처리위탁규정": "금융회사의 정보처리 업무 위탁에 관한 규정",
}


def git(*args: str, timeout: int | None = None, check: bool = True) -> str:
    return subprocess.run(["git", "-C", str(REPO), "-c", "core.quotepath=false", *args],
                          capture_output=True, encoding="utf-8", check=check, timeout=timeout).stdout


def _key(s: str) -> str:
    return re.sub(r"[\s·ㆍ・]", "", s)


def resolve(name: str) -> str:
    """고시 이름(띄어쓰기·가운뎃점 무관, 별칭) → 본문.md 경로. 없거나 여럿이면 SystemExit."""
    if not REPO.exists():
        raise SystemExit("❌ vendor/admrule-kr 없음 — 고시를 비교하려면 먼저 받는다:\n"
                         f"   git clone --no-checkout https://github.com/legalize-kr/admrule-kr {REPO}")
    want = _key(ALIASES.get(_key(name), name))
    paths = [p for p in git("ls-tree", "-r", "-z", "--name-only", REF).split("\0") if p.endswith("/본문.md")]
    hits = [p for p in paths if _key(p.split("/")[-2]) == want]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise SystemExit(f"❌ 같은 이름의 고시가 여러 개: {name}\n   " + "\n   ".join(hits[:10]))
    near = sorted({p.split("/")[-2] for p in paths if want and want in _key(p.split("/")[-2])}, key=len)
    raise SystemExit(f"❌ 고시를 찾지 못함: {name}" + (f"\n   비슷한 이름: {', '.join(near[:10])}" if near else ""))


def versions(path: str) -> list[dict]:
    """개정본 [{commit, 공포(발령일), 시행, 번호, 일련번호, 종류, text}] 최신 발령순.

    현행본을 다시 올린 커밋이 섞여 있어 일련번호로 중복을 없애고 발령일로 정렬한다.
    경로가 바뀐 고시(소관부처 변경 등)는 지금 경로로 옮긴 뒤의 이력만 나온다.
    """
    commits = git("log", "--format=%H", REF, "--", path).split()
    raw = subprocess.run(["git", "-C", str(REPO), "cat-file", "--batch"], input="".join(f"{c}:{path}\n" for c in commits).encode(),
                         capture_output=True, check=True).stdout
    out: dict[str, dict] = {}
    for commit, text in zip(commits, legalize.parse_batch(raw, len(commits))):
        if text is None:
            continue
        fm = legalize.frontmatter(text)
        serial = fm.get("행정규칙일련번호", commit)
        out.setdefault(serial, {"commit": commit, "공포": fm.get("발령일자", ""), "시행": fm.get("시행일자", ""),
                                "번호": fm.get("발령번호", ""), "일련번호": serial, "종류": fm.get("행정규칙종류", "고시"),
                                "부처": fm.get("소관부처명", ""), "제목": fm.get("행정규칙명", ""), "text": text})
    return sorted(out.values(), key=lambda v: (v["공포"], v["시행"]), reverse=True)


def sync() -> str:
    """하루 한 번 원격을 확인하고 경로 색인을 만든다. 실패하면 경고문을 돌려준다(로컬본으로 계속)."""
    if not REPO.exists():
        return ""
    ok, index = REPO / ".git" / "admrule_sync_ok", REPO / ".git" / "admrule_path_index"
    note = ""
    if not ok.exists() or time.time() - ok.stat().st_mtime >= legalize.FETCH_TTL_HOURS * 3600:
        before = git("rev-parse", REF, check=False)
        try:
            git("fetch", "-q", "origin", timeout=legalize.FETCH_TIMEOUT_SEC)
            ok.touch()
            if git("rev-parse", REF, check=False) != before:
                index.unlink(missing_ok=True)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            note = f"⚠️ admrule-kr 최신화 실패 — {git('log', '-1', '--format=%cs', REF, check=False).strip()} 기준 로컬본"
            print(note, file=sys.stderr)
    if not index.exists():
        print("⏳ 고시 이력 색인 생성 중 (처음 한 번은 1~2분)", file=sys.stderr)
        try:
            git("commit-graph", "write", "--reachable", "--changed-paths", timeout=legalize.INDEX_TIMEOUT_SEC)
            index.touch()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            print("⚠️ 색인 생성 실패(조회는 되지만 느림)", file=sys.stderr)
    return note
