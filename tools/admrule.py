#!/usr/bin/env python3
"""admrule-kr 연동 — 행정규칙(고시·세칙 등)의 조문 조회와 개정본 목록.

사용법:
  python3 tools/admrule.py show 전자금융감독규정 --jo 13 37의5        # 오늘 시행 중인 본문의 조문 원문
  python3 tools/admrule.py show 표준지침 --find 유출                  # 그 말이 나오는 조문과 문장 찾기
  python3 tools/admrule.py show 안전성확보조치 --jo 5 --as-of 2026-06-30   # 그날 시행 중이던 본문
  python3 tools/admrule.py history 전자금융감독규정                   # 개정본 목록

legalize-kr의 자매 저장소로, 개정 1건 = 커밋 1개다. 경로가 길어 Windows에서 풀리지 않을 수 있으므로
작업 파일 없이(--no-checkout) 받아 Git에서 바로 읽는다.
  git clone --no-checkout https://github.com/legalize-kr/admrule-kr vendor/admrule-kr   (약 1.2GB)

본문만 있고 부칙과 별표 내용은 없다 → tools/lawapi.py가 법제처 API로 받는다.
"""
from __future__ import annotations
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lawapi  # noqa: E402
import legalize  # noqa: E402

REPO = Path(__file__).resolve().parent.parent / "vendor" / "admrule-kr"
REF = "origin/HEAD"  # 원격이 이력을 다시 써도 fetch만으로 따라간다
ALIASES = {
    "안전성확보조치": "개인정보의 안전성 확보조치 기준",
    "안전성확보조치기준": "개인정보의 안전성 확보조치 기준",
    "전자금융감독규정세칙": "전자금융감독규정시행세칙",
    "표준지침": "표준 개인정보 보호지침",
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
        raise SystemExit("❌ vendor/admrule-kr 없음 — 고시를 조회·비교하려면 먼저 받는다:\n"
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


def label(v: dict) -> str:
    """'고시 제2026-9호'. 9999는 번호 없이 발령된 세칙에 법제처가 넣는 값이라 쓰지 않는다."""
    return v["종류"] + (f" 제{v['번호']}호" if v["번호"] not in ("", "9999") else "")


def in_force(vs: list[dict], as_of: str) -> dict | None:
    """as_of에 시행 중인 개정본(최신 발령순 목록에서 이미 시행된 첫 번째)."""
    return next((v for v in vs if v["시행"] and v["시행"] <= as_of), None)


def _find(articles: dict[str, str], word: str) -> list[str]:
    out = []
    for body in articles.values():
        head, *lines = [x.strip() for x in body.splitlines() if x.strip()]
        hits = [x for x in lines if _key(word) in _key(x)]
        if hits or _key(word) in _key(head):
            out.append("\n".join([head.lstrip("# ")] + [f"  {x}" for x in hits]))
    return out


def cmd_show(a) -> None:
    vs, as_of = versions(resolve(a.name)), a.as_of or legalize.TODAY
    v = in_force(vs, as_of)
    if not v:
        raise SystemExit(f"❌ {as_of} 기준 시행본을 찾지 못함 (받은 이력은 {vs[-1]['시행']} 시행본부터)" if vs
                         else f"❌ 개정본을 읽지 못함: {a.name}")
    print(f"# {v['제목'] or a.name} ({label(v)})  시행 {v['시행']} / 발령 {v['공포']}  — {as_of} 기준 시행본")
    if a.note:
        print(f"  {a.note}")
    for w in reversed([x for x in vs if x["시행"] > as_of and x["공포"] <= legalize.TODAY]):
        print(f"  ⚠️ 이후 시행되는 개정본 있음: {label(w)} — {w['시행']} 시행 (발령 {w['공포']}). 아래는 그 전 본문이다")
    try:  # admrule-kr에는 부칙이 없다. 부칙을 못 읽으면 조문별 시행일을 모른다는 사실을 알린다
        text = legalize._body(v["text"]) + "\n" + lawapi.addenda(lawapi.fetch("admrul", v["일련번호"], v["공포"]))
        lines = [x for jo in a.jo or [None] for x in legalize.pending_lines(text, as_of, jo)]
        print("".join(f"{x}\n" for x in lines), end="")
    except lawapi.ApiError as e:
        print(f"  ⚠️ 부칙을 확인하지 못함: {e} → 조문별 시행일이 다를 수 있다(미확인)")
    print(f"  출처: {legalize.frontmatter(v['text']).get('출처', '')}\n")
    articles = legalize.extract_all_articles(v["text"])
    if a.find:
        found = _find({k: t for k, t in articles.items() if not a.jo or k in a.jo}, a.find)
        print("\n\n".join(found) if found else f"⚠️ '{a.find}'이(가) 나오는 조문 없음 (별표·부칙은 찾지 않는다)")
    elif a.jo:
        for jo in a.jo:
            art = articles.get(jo)
            if art and legalize.is_deleted(art):
                print(f"🗑️ {jo}는 삭제된 조문이다 (조회 실패 아님)\n")
            print((art or f"⚠️ {jo}를 찾지 못함" + ("" if articles else " (조문 형식이 아닌 고시 — --jo 없이 조회)")) + "\n")
    else:
        body = re.sub(r"^---\n.*?\n---\n", "", legalize._body(v["text"]), flags=re.S).strip()
        print(body[:a.limit] + ("\n…(생략 — --jo·--find로 좁히거나 --limit을 늘린다)" if len(body) > a.limit else ""))


def cmd_history(a) -> None:
    vs = versions(resolve(a.name))
    print(f"=== 개정본: {vs[0]['제목'] if vs else a.name} ===")
    now = in_force(vs, legalize.TODAY)
    for v in vs:
        print(f"발령 {v['공포']} | 시행 {v['시행']} | {label(v)}" + ("  ← 현행" if v is now else ""))


def main() -> None:
    for s in (sys.stdout, sys.stderr):  # Windows 콘솔(cp949)에서 특수문자 출력 오류 방지
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="고시·세칙 등 행정규칙 원문 조회")
    ap.add_argument("--no-sync", action="store_true", help="원격 최신 여부 확인 생략")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="시행 중인 본문·조문 조회")
    s.add_argument("name")
    s.add_argument("--jo", type=legalize.jo_arg, nargs="+", help="조문 번호 여러 개 가능. " + legalize.JO_FORMS)
    s.add_argument("--find", metavar="낱말", help="이 말이 나오는 조문과 문장만 (띄어쓰기 무시)")
    s.add_argument("--as-of", dest="as_of", type=legalize.date_arg, metavar="YYYY-MM-DD", help="그날 시행 중이던 본문 (기본: 오늘)")
    s.add_argument("--limit", type=int, default=3000)
    s.set_defaults(func=cmd_show)
    s = sub.add_parser("history", help="개정본 목록")
    s.add_argument("name")
    s.set_defaults(func=cmd_history)
    a = ap.parse_args()
    a.note = "" if a.no_sync else sync()
    a.func(a)


if __name__ == "__main__":
    main()
