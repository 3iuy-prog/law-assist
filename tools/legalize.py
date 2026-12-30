#!/usr/bin/env python3
"""legalize-kr 연동 헬퍼 — 컴플라이언스 AI

로컬 vendor/legalize-kr(법령 Markdown + Git 개정이력)에서
법령 조회 / 특정 조문 추출 / 개정이력 / 개정 diff 를 제공한다.
법제처 MCP가 '실시간 원문 조회'라면, 이 헬퍼는 'Git 기반 개정이력·diff'(P3) 담당.

사용:
  python tools/legalize.py list
  python tools/legalize.py show 개인정보보호법 --jo 21
  python tools/legalize.py show 개인정보보호법 --as-of 2026-07-16   # 그날 시행 중이던 현행본
  python tools/legalize.py addenda 개인정보보호법 --jo 34         # 그 조문의 적용례·경과조치(개정별 공포일·시행일 포함)
  python tools/legalize.py history 개인정보보호법
  python tools/legalize.py diff 개인정보보호법 --at 2023-03-14   # 해당 개정 커밋의 변경분
  python tools/legalize.py sync                                  # 원격 최신본으로 즉시 동기화

주의: 기본 show는 최신 '공포'본(HEAD)을 보여준다. 시행일이 미래면 '⚠️ 시행예정본' 경고가 뜨며,
      오늘 현행을 원하면 --as-of <오늘> 을 쓴다. (공포 != 시행)

동기화: 매 실행 시 원격(origin) 최신 여부를 확인하고 뒤처져 있으면 자동으로 맞춘다
      (확인은 성공 기준 하루 1회로 제한, --no-sync 로 생략 가능. 실패하면 조회 결과에 기준일 표시). legalize-kr은 이력 백필로
      force-push되는 경우가 있어 pull 대신 fetch + reset --hard 를 쓴다.
"""
from __future__ import annotations
import argparse
import calendar
import datetime
import re
import subprocess
import sys
import time
from pathlib import Path

TODAY = datetime.date.today().isoformat()

REPO = Path(__file__).resolve().parent.parent / "vendor" / "legalize-kr"
FETCH_TTL_HOURS = 24  # 원격 확인 최소 간격
FETCH_TIMEOUT_SEC = 600  # 원격이 이력을 다시 쓰면 커밋 10만 개 이상을 새로 받는다(60초로는 실패했음)
SYNC_OK = REPO / ".git" / "legalize_sync_ok"  # 최신 확인에 '성공'한 시각. FETCH_HEAD는 실패해도 갱신될 수 있어 쓰지 않는다
PATH_INDEX = REPO / ".git" / "legalize_path_index"  # 경로 색인을 만들었다는 표시. 새 이력을 받으면 지워서 다시 만든다
INDEX_TIMEOUT_SEC = 300
stale_note = ""  # 최신화에 실패했으면 조회 결과에 붙일 기준일 안내

# 대상 법률: 친숙한 별칭 → legalize-kr 디렉토리명(공백 제거)
LAWS = {
    "전자금융거래법": "전자금융거래법",
    "정보통신망법": "정보통신망이용촉진및정보보호등에관한법률",
    "신용정보법": "신용정보의이용및보호에관한법률",
    "개인정보보호법": "개인정보보호법",
    "위치정보법": "위치정보의보호및이용등에관한법률",
}
# 원문 조회·개정 분석만 지원하는 법률. relations.py의 시행령 관계 추출은 LAWS만 대상으로 한다
EXTRA_LAWS = {
    "정보통신기반보호법": "정보통신기반보호법",
    "전자서명법": "전자서명법",
    "금융실명법": "금융실명거래및비밀보장에관한법률",
    "클라우드컴퓨팅법": "클라우드컴퓨팅발전및이용자보호에관한법률",
    "여신전문금융업법": "여신전문금융업법",
}
SHORT_NAMES = {"여전법": "여신전문금융업법", "클라우드법": "클라우드컴퓨팅법"}  # 이름 일부로는 못 찾는 약칭
KINDS = ["법률", "시행령", "시행규칙"]  # 시행세칙/고시는 행정규칙 → admrule.py


def resolve(name: str) -> str:
    """별칭·정식명(띄어쓰기 무관)·이름 일부를 디렉토리명으로 변환.

    이름 일부는 대상 법률 중 하나로만 좁혀질 때 쓴다. 여럿이면 엉뚱한 법을 조용히 고르지 않고 후보를 보여 준다.
    """
    key = re.sub(r"\s", "", name)
    targets = {**LAWS, **EXTRA_LAWS}
    if key in targets:
        return targets[key]
    if key in SHORT_NAMES:
        return targets[SHORT_NAMES[key]]
    dirs = [d.name for d in (REPO / "kr").iterdir() if d.is_dir()] if (REPO / "kr").is_dir() else []
    if key in dirs:
        return key
    hits = [a for a, d in targets.items() if key and (key in a or key in d)]
    if len(hits) == 1:
        return targets[hits[0]]
    if hits:
        raise SystemExit(f"❌ 법령 이름이 모호함: {name}\n   후보: {', '.join(hits)}")
    near = sorted((d for d in dirs if key and key in d), key=len)
    more = f" 외 {len(near) - 10}건" if len(near) > 10 else ""
    raise SystemExit(f"❌ 법령을 찾지 못함: {name}\n   대상: {', '.join(targets)}"
                     + (f"\n   이름이 비슷한 법령(정식명으로 다시 조회): {', '.join(near[:10])}{more}" if near else "")
                     + "\n   시행령·시행규칙은 --kind로 지정한다. 고시·감독규정은 여기에 없다(법령 MCP로 조회).")


def law_path(name: str, kind: str) -> Path:
    p = REPO / "kr" / resolve(name) / f"{kind}.md"
    if not p.exists():
        avail = [f.stem for f in (REPO / "kr" / resolve(name)).glob("*.md")]
        raise SystemExit(f"❌ 없음: {name}/{kind}.md (보유: {', '.join(avail)})")
    return p


def git(*args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(REPO), "-c", "core.quotepath=false", *args],
        capture_output=True, encoding="utf-8", check=True,  # 시스템 인코딩(cp949)에 맡기면 한글 원문에서 실패한다
    ).stdout


def _git_try(*args: str, timeout: int | None = None) -> subprocess.CompletedProcess:
    """실패해도 예외를 던지지 않는 git 실행 (동기화 전용)."""
    return subprocess.run(
        ["git", "-C", str(REPO), *args],
        capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
    )


def _remote_ref() -> str:
    r = _git_try("symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else "origin/main"


def sync(force: bool = False) -> None:
    """원격 최신본으로 맞춘 뒤, 이력 조회용 경로 색인이 없으면 만든다."""
    _sync_remote(force)
    _ensure_path_index()


def _ensure_path_index() -> None:
    """git commit-graph에 '커밋별 변경 경로' 색인을 넣는다.

    색인이 없으면 법령 하나의 이력을 볼 때마다 커밋 10만여 개를 훑어 3~20초가 걸린다. 색인은 속도에만
    영향을 주고 결과는 같으므로, 만들지 못해도 경고만 하고 진행한다.
    """
    if PATH_INDEX.exists():
        return
    print("⏳ 이력 색인 생성 중 (처음 한 번은 1~2분, 이후 새 개정을 받았을 때는 몇 초)", file=sys.stderr)
    try:
        r = _git_try("commit-graph", "write", "--reachable", "--changed-paths", timeout=INDEX_TIMEOUT_SEC)
        why = r.stderr.strip() if r.returncode else ""
    except subprocess.TimeoutExpired:
        why = "시간 초과"
    if why:
        print(f"⚠️ 이력 색인 생성 실패(조회는 되지만 느림): {why}", file=sys.stderr)
    else:
        PATH_INDEX.touch()


def _sync_remote(force: bool = False) -> None:
    """원격 최신본으로 자동 동기화. 오프라인이면 경고 후 로컬본으로 진행.

    force-push(이력 재작성)에도 대응해야 하므로 fetch + reset --hard 를 쓰되,
    vendor 저장소에 로컬 수정이 있으면 건드리지 않는다.
    상태 메시지는 stdout 파싱을 깨지 않도록 stderr로 낸다.
    """
    if not force and SYNC_OK.exists():
        if time.time() - SYNC_OK.stat().st_mtime < FETCH_TTL_HOURS * 3600:
            return  # 최근에 최신 확인 성공
    try:
        r = _git_try("fetch", "origin", timeout=FETCH_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        return _stale(f"fetch 시간 초과({FETCH_TIMEOUT_SEC}초)")
    if r.returncode != 0:
        return _stale("fetch 실패(오프라인?)")
    remote = _remote_ref()
    local = _git_try("rev-parse", "HEAD").stdout.strip()
    target = _git_try("rev-parse", remote).stdout.strip()
    if not target:
        return _stale(f"원격 기준({remote})을 찾지 못함")
    if local != target:
        if _git_try("status", "--porcelain").stdout.strip():
            return _stale("vendor/legalize-kr에 로컬 수정이 있어 건너뜀, 수정을 치우고 `legalize.py sync` 실행")
        old = _git_try("log", "-1", "--format=%h %cs").stdout.strip()
        r = _git_try("reset", "--hard", remote)
        if r.returncode != 0:
            return _stale(f"reset 실패: {r.stderr.strip()}")
        PATH_INDEX.unlink(missing_ok=True)
        new = _git_try("log", "-1", "--format=%h %cs").stdout.strip()
        print(f"🔄 legalize-kr 최신본 동기화: {old} → {new}", file=sys.stderr)
    SYNC_OK.touch()


def _stale(reason: str) -> None:
    """최신화 실패를 알리고, 조회 결과에도 로컬본 기준일을 남긴다. 다음 실행에서 다시 시도한다."""
    global stale_note
    day = _git_try("log", "-1", "--format=%cs").stdout.strip() or "미상"
    stale_note = f"⚠️ legalize-kr 최신화 실패 — {day} 기준 로컬본 (이후 개정 미반영 가능)"
    print(f"{stale_note} / 사유: {reason}", file=sys.stderr)


def frontmatter(text: str) -> dict:
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    fm = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line and not line.startswith((" ", "-")):
                k, _, v = line.partition(":")
                fm[k.strip()] = v.strip().strip("'\"")
    return fm


JO_FORMS = "허용 형식: 21, 21조, 제21, 제21조, 21의3, 21조의3, 제21의3, 제21조의3 (항·호는 넣지 않는다)"
_JO_RE = re.compile(r"(?:제)?([1-9]\d*)(?:조)?(?:의([1-9]\d*))?")


def norm_jo(jo: str) -> str:
    """조문 번호를 '제N조' 또는 '제N조의M'으로 정규화한다. 형식이 맞지 않으면 ValueError.

    crossmap.py·relations.py도 이 함수를 쓴다. 잘못된 형식을 그대로 넘겨 '조회 결과 없음'으로
    끝나지 않도록, 형식 오류는 조회 전에 실패시킨다.
    """
    m = _JO_RE.fullmatch(jo.strip()) if isinstance(jo, str) else None
    if not m:
        raise ValueError(f"조문 번호 형식 오류: {jo!r} — {JO_FORMS}")
    return f"제{m.group(1)}조" + (f"의{m.group(2)}" if m.group(2) else "")


def jo_arg(value: str) -> str:
    """argparse type: 형식 오류면 인자 파싱 단계에서 종료 코드 2로 실패(동기화·조회 전)."""
    try:
        return norm_jo(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


_ADDENDA_RE = re.compile(r"^#+\s*부칙", re.M)
_HEAD_RE = re.compile(r"^#+[ \t]*(?:(제\d+조(?:의\d+)?)(?=[ \t(（]|$)|제\d+(?:편|장|절|관)(?:의\d+)?)", re.M)


def _body(text: str) -> str:
    """부칙을 뺀 본칙. 부칙이 마지막 조문에 붙으면 부칙만 늘어도 그 조문이 '개정'으로 잡힌다."""
    m = _ADDENDA_RE.search(text)
    return text[: m.start()] if m else text


def extract_all_articles(text: str) -> dict[str, str]:
    """본칙의 조문 dict {제N조: 본문}. 삭제 조문('##### 제8조' + '삭제 <…>')도 담는다."""
    body = _body(text)
    heads = list(_HEAD_RE.finditer(body))
    out: dict[str, str] = {}
    for i, h in enumerate(heads):
        if h.group(1):  # 편·장·절·관 제목은 조문의 끝을 알리는 데만 쓴다
            end = heads[i + 1].start() if i + 1 < len(heads) else len(body)
            out.setdefault(h.group(1), body[h.start():end].strip())
    return out


def date_arg(value: str) -> str:
    """argparse type: YYYY-MM-DD만 받는다. 날짜를 문자열로 비교하므로 '2026-1-5' 같은 값은 엉뚱한 시행본을 고른다."""
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        datetime.date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"날짜 형식 오류: {value!r} — YYYY-MM-DD로 쓴다 (예: 2026-01-05)") from None
    return value


def extract_article(text: str, jo: str) -> str | None:
    """'제21조' 형태 조문 하나를 추출. 없으면 None."""
    return extract_all_articles(text).get(norm_jo(jo))


def is_deleted(article: str) -> bool:
    """조문 전체가 삭제됐는지. 항·호 하나만 삭제된 것은 해당하지 않는다."""
    return bool(re.fullmatch(r"#+[^\n]*\n\s*삭제\s*(?:<[^>]*>)?\s*", article + "\n"))


# --- 조문별 시행일 (부칙) -------------------------------------------------
_PROMULGATED_RE = re.compile(r"^(?:#+[ \t]*)?부칙[ \t]*(\(.*\))?[ \t]*<[^>\n]*?(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?>", re.M)
_JO = r"제\d+조(?:의\d+)?"


_TERM = r"((?:\d+\s*(?:년|개월|월|일)\s*)+)"  # '6개월', '1년 6개월'


def _after(base: datetime.date, term: str) -> datetime.date:
    """'공포 후 N개월이 경과한 날' = 기간 만료일의 다음 날 (2026-03-10 공포 + 6개월 → 2026-09-11).

    공포일을 빼고 다음 날부터 역(曆)으로 센다(행정기본법 제7조, 민법 제160조). 월말 공포가 갈린다:
    2021-11-30 + 6개월은 12월 1일부터 세므로 5월 31일에 끝나고 2022-06-01에 시행한다.
    """
    n = {u: int(v) for v, u in re.findall(r"(\d+)\s*(년|개월|월|일)", term)}
    start = base + datetime.timedelta(days=1)
    y, m = divmod(start.year * 12 + start.month - 1 + n.get("년", 0) * 12 + n.get("개월", 0) + n.get("월", 0), 12)
    last = calendar.monthrange(y, m + 1)[1]
    # 마지막 달에 해당일이 없으면 그 달 말일에 끝난다
    day = datetime.date(y, m + 1, start.day) if start.day <= last else datetime.date(y, m + 1, last) + datetime.timedelta(days=1)
    return day + datetime.timedelta(days=n.get("일", 0))


def _effective(clause: str, base: datetime.date) -> tuple[str, str] | None:
    """시행일 문구 → (이른 날, 늦은 날). 대통령령에 맡긴 범위가 아니면 둘이 같다. 판정 불가면 None."""
    m = re.search(r"(\d{4})[년.]\s*(\d{1,2})[월.]\s*(\d{1,2})[일.]\s*(?:부터|$)", clause)
    if m:
        d = datetime.date(*map(int, m.groups())).isoformat()
        return d, d
    m = re.search(rf"(?:공포|고시|발령)(?:한\s*날부터|일부터|일로부터)?\s*후?\s*{_TERM}이\s*(?:경과한|지난)\s*날", clause)
    lo = _after(base, m.group(1)).isoformat() if m else base.isoformat()
    if re.search(r"대통령령(?:으로|이)\s*정하는\s*날", clause):  # 실제 날짜는 대통령령에 있고, 부칙으로는 범위만 안다
        r = re.search(rf"{_TERM}[이을]\s*(?:넘지|초과하지)", clause)
        return (lo, _after(base, r.group(1)).isoformat()) if r else None
    if m:
        return lo, lo
    if re.search(r"(?:공포|고시|발령)한\s*날(?!이\s*속하는)", clause):
        return base.isoformat(), base.isoformat()
    return None


def _clause_articles(clause: str, known: list[str]) -> list[str]:
    """부칙 단서가 가리키는 본칙 조문. '제23조부터 제25조까지'·'제29조 내지 제32조'는 펼친다."""
    c = re.sub(r"\([^()]*\)|[「『][^」』]*[」』]\s*" + _JO + r"|부칙\s*" + _JO, " ", clause)
    out = re.findall(_JO, c)
    for a, b in re.findall(rf"({_JO})(?:부터|\s*내지)\s*({_JO})", c):
        if a in known and b in known:
            out += known[known.index(a): known.index(b) + 1]
    return [k for k in known if k in out]


def _created_after(article: str, base: datetime.date) -> bool:
    """조문이 base보다 나중에 신설됐는가. 그렇다면 base의 부칙이 가리킨 것은 같은 번호를 쓰던 옛 조문이다."""
    m = re.search(r"\[본조\s*신설\s*(\d{4})[.\s]+(\d{1,2})[.\s]+(\d{1,2})", article)  # 원문에 '2025. 2. .5.' 같은 오기가 있다
    return bool(m) and tuple(map(int, m.groups())) > (base.year, base.month, base.day)


def pending_provisions(text: str, as_of: str) -> list[dict]:
    """이 공포본에 실려 있지만 as_of에는 시행 전이거나 시행일을 판정하지 못한 규정.

    공포본에는 아직 시행되지 않은 부분도 함께 담겨 있으므로 부칙을 읽어 가려낸다.
      1) 부칙 단서: "다만, 제N조의 개정규정은 …부터 시행한다" (각 호로 나열한 형태 포함)
      2) 앞서 공포된 개정의 시행일 자체가 as_of 이후인 경우: 그 공포일의 개정 표시가 있는 조문
    반환: {articles, date(없으면 None), clause(부칙 원문), 공포, 번호(공포·발령번호, 없으면 ""),
           타법(다른 법의 부칙인가)}
    """
    m = _ADDENDA_RE.search(text)
    if not m:
        return []
    articles, addenda = extract_all_articles(text), text[m.start():]
    known, out = list(articles), []
    heads = list(_PROMULGATED_RE.finditer(addenda))
    for i, h in enumerate(heads):
        base = datetime.date(*map(int, h.groups()[1:]))
        no = re.search(r"제\s*([\d-]+)\s*호", h.group(0)[h.group(0).rfind("<"):])
        number = no.group(1).lstrip("0") if no else ""
        block = addenda[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(addenda)]
        block = re.split(r"^\s*제2조(?:의\d+)?\s*\(", block, maxsplit=1, flags=re.M)[0]
        s = re.search(r"이\s*(?:(?:법|영|규칙|규정|세칙|기준|훈령|지침)은|(?:고시|예규)는).*?시행한다\.?", block, re.S)
        if not s:
            continue

        def add(clause: str, names: list[str], eff: tuple[str, str] | None):
            if eff and eff[1] <= as_of:
                return  # 이미 시행
            live = [k for k in names if not _created_after(articles[k], base)]
            if names and not live:
                return
            names = live
            date = eff[0] if eff and eff[0] == eff[1] else None  # 범위로만 정해졌으면 날짜를 단정하지 않는다
            out.append({"articles": names, "date": date,
                        "clause": " ".join(clause.split()), "공포": base.isoformat(), "번호": number, "타법": bool(h.group(1))})

        main = _effective(s.group(0), base)
        if main and main[1] > as_of:
            mark = re.compile(rf"[<\[][^>\]]*(?<!\d){base.year}\.\s*{base.month}\.\s*{base.day}(?!\d)[^>\]]*[>\]]")
            names = [k for k, v in articles.items() if mark.search(v)]
            if names:
                add(s.group(0), names, main)
        if h.group(1):  # 부칙(다른 법 이름): 단서의 조문 번호는 그 다른 법의 것이다
            continue
        t = re.match(r"\s*다만,?\s*(.*?시행한다)", block[s.end():], re.S)
        if not t:
            continue
        if re.search(r"(?:각|해당)\s*호(?!\s*외)", t.group(1)):
            items = re.split(r"^\s*\d+\\?\.\s+", block[s.end() + t.end():], flags=re.M)[1:]
            clauses = [re.split(r"^\s*(?:제\d+조(?:의\d+)?\s*\(|[②-⑳])", x, maxsplit=1, flags=re.M)[0] for x in items]
        else:
            clauses = re.split(r"(?<=시행하고),?|(?<=시행하며),?|(?<=시작하고),?|(?<=[날일]부터),(?=\s*(?:제\d|별표|별지|법률|대통령령))", t.group(1))
        for c in clauses:
            names = _clause_articles(c, known)
            if names or "별표" in c or "별지" in c:
                add(c, names, _effective(c, base))
    return out


def addenda_articles(text: str, words: list[str], jo: str | None = None) -> list[dict]:
    """부칙 조문 중 words가 하나라도 나오는 것을 개정별로(최신 공포순). jo를 주면 본칙의 그 조문을 다루는 것만.

    '이 법 시행 이후'가 언제부터인지 알 수 있도록 그 개정의 공포일·시행일을 함께 준다.
    '부칙(다른 법)'의 조문은 그 다른 법에 관한 것이라 뺀다.
    반환: {공포, 번호, 시행(판정 못 하면 None), 시행문구, articles: [원문]}
    """
    m = _ADDENDA_RE.search(text)
    if not m:
        return []
    addenda, known = text[m.start():], list(extract_all_articles(text))
    if jo and norm_jo(jo) not in known:
        known.append(norm_jo(jo))
    heads, out = list(_PROMULGATED_RE.finditer(addenda)), []
    for i, h in enumerate(heads):
        if h.group(1):
            continue
        base = datetime.date(*map(int, h.groups()[1:]))
        block = addenda[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(addenda)]
        parts = [" ".join(x.split()) for x in re.split(rf"^(?=\s*{_JO}\s*\()", block, flags=re.M) if x.strip()]
        hits = [x for x in parts if any(w in x for w in words)
                and (not jo or norm_jo(jo) in _clause_articles(re.sub(rf"^{_JO}", "", x), known))]
        if not hits:
            continue
        clause = next((x for x in parts if re.search(r"시행한다", x)), "")
        eff = _effective(re.split(r"다만,", clause)[0], base) if clause else None
        no = re.search(r"제\s*([\d-]+)\s*호", h.group(0)[h.group(0).rfind("<"):])
        out.append({"공포": base.isoformat(), "번호": no.group(1).lstrip("0") if no else "",
                    "시행": eff[0] if eff and eff[0] == eff[1] else None, "시행문구": clause, "articles": hits})
    return sorted(out, key=lambda r: r["공포"], reverse=True)


def pending_lines(text: str, as_of: str, jo: str | None = None) -> list[str]:
    """시행 전 규정 경고문. jo를 주면 그 조문에 걸린 것만."""
    out = []
    for p in pending_provisions(text, as_of):
        if jo and norm_jo(jo) not in p["articles"]:
            continue
        where = norm_jo(jo) if jo else (", ".join(p["articles"]) or "별표·별지")
        if p["date"]:
            out.append(f"  ⚠️ 일부 시행 전: {where} — {p['date']} 시행 예정 규정 포함 (기준일 {as_of} 현재 미적용)")
        else:
            out.append(f"  ⚠️ 시행일 확인 필요: {where} — 부칙만으로 시행일을 판정하지 못함")
        out.append(f"     부칙({p['공포']} 공포): \"{p['clause']}\"")
    return out


# --- 조문 비교 (analyze) --------------------------------------------------
_UNIT_RES = (
    (1, re.compile(r"\*\*([①-⑳㉑-㉟]|<\d+>)\*\*")),
    (2, re.compile(r"(\d+(?:의\d+)?)\\?\.(?=\s|$)")),
    (3, re.compile(r"([가-힣](?:의\d+)?)\\?\.(?=\s|$)")),
)


def _units(article: str) -> dict[str, str]:
    """조문을 제목/본문/항/호/목 단위로 나눈다. 예: {'제목':…, '본문':…, '① 제2호 가목':…}"""
    head, _, body = article.partition("\n")
    out, path, key = {"제목": head.lstrip("# ").strip()}, ["", "", ""], "본문"
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        for level, rx in _UNIT_RES:
            m = rx.match(s)
            if m:
                num, _, sub = m.group(1).partition("의")
                name = (num, f"제{num}호", f"{num}목")[level - 1] + (f"의{sub}" if sub else "")
                path[level - 1:] = [name] + [""] * (3 - level)
                key = base = " ".join(x for x in path if x)
                n = 2
                while key in out:  # 같은 번호가 되풀이되면 덮어쓰지 않는다
                    key, n = f"{base} ({n})", n + 1
                break
        out[key] = f"{out[key]}\n{s}" if key in out else s
    return out


def _plain(s: str) -> str:
    """개정 연혁 표시(<개정 …>, [본조신설 …])를 뺀 실제 문구. 띄어쓰기도 개정 대상이므로 남긴다."""
    return re.sub(r"\s+", " ", re.sub(r"<[^<>]*\d{4}\.[^<>]*>|\[[^\[\]]*\d{4}\.[^\[\]]*\]", "", s)).strip()


def diff_units(old: str, new: str) -> list[tuple[str, str, str, str]]:
    """바뀐 항·호·목 [(신설|삭제|개정, 위치, 구 문구, 신 문구)]. 연혁 표시만 바뀐 것은 뺀다."""
    a, b = _units(old), _units(new)
    out = []
    for k in [*b, *(k for k in a if k not in b)]:
        o, n = a.get(k, ""), b.get(k, "")
        if _plain(o) == _plain(n):
            continue
        gone = not n or re.fullmatch(r"(?:\*\*[^*]+\*\*|[\d가-힣]+\\?\.)?\s*삭제", _plain(n))
        out.append(("신설" if not o else "삭제" if gone else "개정", k, o, n))
    return out


def _commit_at(rel: str, at: str | None) -> tuple[str, str]:
    """(commit, 공포일자) 반환. at=None이면 최신 개정."""
    if at:
        # --since는 커밋 날짜가 섞인 이력에서 탐색을 일찍 멈춰 커밋을 놓친다 → 전체 이력에서 날짜를 직접 비교
        hs = [ln.split("|")[0] for ln in git("log", "--format=%H|%cs", "--", rel).splitlines() if ln.endswith(f"|{at}")]
        if not hs:
            raise SystemExit(f"❌ {at}자 개정 커밋 없음. history로 날짜 확인.")
        if len(hs) > 1:
            print(f"⚠️ {at}자 개정이 {len(hs)}건 — 마지막 1건만 표시. history로 확인.", file=sys.stderr)
        h, date = hs[0], at
    else:
        line = git("log", "--format=%H|%ci", "-1", "--", rel).strip()
        h, date = line.split("|")[0], line.split("|")[1][:10]
    return h, date


def cmd_analyze(a):
    """개정 1건을 조문별 신설/삭제/개정으로 구조화 (P3 LLM 입력)."""
    p = law_path(a.name, a.kind)
    rel = p.relative_to(REPO).as_posix()
    commit, date = _commit_at(rel, a.at)
    new = git("show", f"{commit}:{rel}")
    try:
        old = git("show", f"{commit}~1:{rel}")
    except subprocess.CalledProcessError:
        old = ""  # 최초 제정
    A_old, A_new = extract_all_articles(old), extract_all_articles(new)
    gone = {k for k in A_new if is_deleted(A_new[k])}
    was_gone = {k for k in A_old if is_deleted(A_old[k])}
    added = [k for k in A_new if k not in gone and (k not in A_old or k in was_gone)]
    removed = [k for k in A_old if k not in was_gone and (k not in A_new or k in gone)]
    both = [k for k in A_new if k in A_old and k not in gone | was_gone and A_new[k] != A_old[k]]
    units = {k: diff_units(A_old[k], A_new[k]) for k in both}
    changed = [k for k in both if units[k]]
    cosmetic = [k for k in both if not units[k]]

    print(f"=== 개정 분석: {a.name} ({a.kind}) — {date} 개정 (커밋 {commit[:8]}) ===")
    print(f"신설 {len(added)} · 삭제 {len(removed)} · 개정 {len(changed)}\n")
    if added:
        print(f"■ 신설 조문: {', '.join(added)}")
    if removed:
        print(f"■ 삭제 조문: {', '.join(removed)}")
    if changed:
        print(f"■ 개정 조문: {', '.join(changed)}")
    if cosmetic:
        print(f"□ 문구 변경 없음(연혁 표시만 다름): {', '.join(cosmetic)}")
    if a.detail and changed:
        print("\n--- 개정 조문 변경 상세 (항·호·목 단위) ---")
        for k in changed[: a.detail]:
            print(f"\n[{k}]")
            for how, where, o, n in units[k]:
                print(f"  {how} {where}")
                if o:
                    print("    - " + o.replace("\n", "\n      "))
                if n:
                    print("    + " + n.replace("\n", "\n      "))
        if len(changed) > a.detail:
            print(f"\n(개정 조문 {len(changed) - a.detail}건 더 있음 — --detail {len(changed)})")
    print("\n※ 위 구조를 LLM이 '변경 요약 + 영향 통제항목 + 대응 체크리스트'로 가공(P3).")


def cmd_list(_):
    print("=== 대상 법률 (legalize-kr 보유) ===")
    for alias, d in {**LAWS, **EXTRA_LAWS}.items():
        kinds = [f.stem for f in sorted((REPO / "kr" / d).glob("*.md"))]
        fm = frontmatter((REPO / "kr" / d / "법률.md").read_text(encoding="utf-8"))
        print(f"  {alias:10s} → {d}")
        print(f"     구분: {', '.join(kinds)} | 시행일: {fm.get('시행일자','?')} | 상태: {fm.get('상태','?')}")


def _versions(rel: str) -> list[dict]:
    """법령 파일의 모든 공포본을 (commit, 공포일, 시행일)로. 최신 공포순."""
    out = []
    commits = git("log", "--format=%H", "--", rel).split()
    for commit, text in zip(commits, _read_blobs([f"{c}:{rel}" for c in commits])):
        if text is not None:
            fm = frontmatter(text)
            out.append({"commit": commit, "공포": fm.get("공포일자", ""), "시행": fm.get("시행일자", "")})
    return out


def _read_blobs(specs: list[str]) -> list[str | None]:
    """'커밋:경로' 여러 개를 git 한 번으로 읽는다. 그 커밋에 파일이 없으면 None."""
    raw = subprocess.run(["git", "-C", str(REPO), "cat-file", "--batch"], input="".join(f"{s}\n" for s in specs).encode(),
                         capture_output=True, check=True).stdout
    return parse_batch(raw, len(specs))


def parse_batch(raw: bytes, count: int) -> list[str | None]:
    """git cat-file --batch 출력 → 파일 내용들. 없는 객체는 None."""
    out, pos = [], 0
    for _ in range(count):
        end = raw.index(b"\n", pos)
        head, pos = raw[pos:end], end + 1
        if head.endswith(b" missing"):
            out.append(None)
            continue
        size = int(head.rsplit(b" ", 1)[1])
        out.append(raw[pos:pos + size].decode("utf-8").replace("\r\n", "\n"))
        pos += size + 1  # 내용 뒤의 줄바꿈
    return out


def _inforce_commit(rel: str, as_of: str) -> dict | None:
    """as_of 날짜에 시행 중인 버전 = 시행일 <= as_of 인 버전 중 **공포일이 가장 늦은 것**.

    legalize-kr의 각 공포본은 그 이전 개정을 누적해 담는다(시행 전인 부분 포함). 그래서 '시행일이 가장
    늦은 것'을 고르면, 나중에 공포됐지만 먼저 시행된 개정을 놓친다.
    예) 신용정보법: 2026-03-10 공포(시행 09-11) → 2026-05-12 공포(시행 08-13, 제44조의2 신설).
        11-11 기준 옛 규칙은 03-10본을 골라 제44조의2가 없는 본문을 '현행'으로 냈다. 05-12본에는
        03-10 개정 내용이 누적돼 있다(03-10에서 추가된 줄 15/15 포함 확인).
    작업 사본(최신 공포본)이 이미 시행 중이면 그것이 답이므로 이력을 뒤지지 않는다(속도)."""
    p = REPO / rel
    if p.exists():
        fm = frontmatter(p.read_text(encoding="utf-8"))
        if fm.get("시행일자") and str(fm["시행일자"]) <= as_of:
            head = git("log", "-1", "--format=%H", "--", rel).strip()
            if head:
                return {"commit": head, "공포": str(fm.get("공포일자", "")), "시행": str(fm["시행일자"])}
    cands = [v for v in _versions(rel) if v["시행"] and v["시행"] <= as_of]
    return max(cands, key=lambda v: (v["공포"], v["시행"])) if cands else None


def cmd_show(a):
    p = law_path(a.name, a.kind)
    rel = p.relative_to(REPO).as_posix()
    banner = ""
    if a.as_of:  # 그 날짜에 시행 중이던 버전 선택
        v = _inforce_commit(rel, a.as_of)
        if not v:
            raise SystemExit(f"❌ {a.as_of} 기준 시행본을 찾지 못함.")
        text = git("show", f"{v['commit']}:{rel}")
        banner = f"  📅 as-of {a.as_of} 시행본 (공포 {v['공포']})\n"
    else:
        text = p.read_text(encoding="utf-8")
    fm = frontmatter(text)
    효 = fm.get("시행일자", "?")
    # ⚠️ 최신 공포본이 아직 시행 전(시행일 > 오늘)이면 경고
    if not a.as_of and 효 != "?" and 효 > TODAY:
        inforce = _inforce_commit(rel, TODAY)
        eff = inforce["시행"] if inforce else "미상"
        banner = (f"  ⚠️ 시행예정본: 시행일 {효} > 오늘 {TODAY} (아직 현행 아님)\n"
                  f"     오늘 현행: 시행 {eff}본 — 현행 조회는 `--as-of {TODAY}` 사용\n")
    print(f"# {fm.get('제목', a.name)} ({a.kind})  시행 {효} / 공포 {fm.get('공포일자','?')}")
    if stale_note:
        print(f"  {stale_note}")
    if banner:
        print(banner, end="")
    for line in pending_lines(text, a.as_of or TODAY, a.jo):
        print(line)
    print(f"  출처: {fm.get('출처','')}\n")
    if a.jo:
        art = extract_article(text, a.jo)
        if art and is_deleted(art):
            print(f"🗑️ {norm_jo(a.jo)}는 삭제된 조문이다 (조회 실패 아님)\n")
        print(art if art else f"⚠️ {norm_jo(a.jo)}를 찾지 못함"
              + (" (해당 시점 미시행/미신설일 수 있음)" if a.as_of else ""))
    else:
        body = re.sub(r"^---\n.*?\n---\n", "", text, flags=re.S)
        print(body[: a.limit] + ("\n…(생략)" if len(body) > a.limit else ""))


def cmd_addenda(a):
    rel = law_path(a.name, a.kind).relative_to(REPO).as_posix()
    day = a.as_of or TODAY
    v = _inforce_commit(rel, day)
    if not v:
        raise SystemExit(f"❌ {day} 기준 시행본을 찾지 못함.")
    rows = addenda_articles(git("show", f"{v['commit']}:{rel}"), a.find, a.jo)
    print(f"=== {a.name} ({a.kind}) 부칙 — {'·'.join(a.find)}" + (f", {a.jo} 관련" if a.jo else "") + f" ({day} 기준 시행본, 최신 공포순) ===")
    if stale_note:
        print(f"  {stale_note}")
    if not rows:
        print("⚠️ 해당하는 부칙 조문 없음")
    for r in rows:
        print(f"\n■ 제{r['번호']}호, {r['공포']} 공포 — 시행(부칙 본문) {r['시행'] or '확인 필요'}")
        print(f"  {r['시행문구']}")
        for x in r["articles"]:
            if x != r["시행문구"]:
                print(f"  • {x}")


def cmd_sync(_):
    sync(force=True)
    head = _git_try("log", "-1", "--format=%h %cs %s").stdout.strip()
    print(f"현재 legalize-kr HEAD: {head}")


def cmd_history(a):
    p = law_path(a.name, a.kind)
    rel = p.relative_to(REPO).as_posix()
    log = git("log", "--format=%h | %ci | %s", "--", str(rel))
    print(f"=== 개정이력: {a.name} ({a.kind}) ===")
    print("커밋   | 공포일자                  | 내용")
    print(log if log.strip() else "(이력 없음)")


def cmd_diff(a):
    p = law_path(a.name, a.kind)
    rel = p.relative_to(REPO).as_posix()
    if a.at:  # 특정 개정일 커밋의 변경분
        commit, _ = _commit_at(rel, a.at)
        print(f"=== {a.name} ({a.kind}) — {a.at} 개정 diff (커밋 {commit[:8]}) ===\n")
        print(git("show", "--format=%ci %s", commit, "--", rel))
    else:  # 최근 두 개정 비교
        hashes = git("log", "--format=%H", "-2", "--", rel).split()
        if len(hashes) < 2:
            raise SystemExit("❌ 비교할 개정이 2개 미만.")
        print(f"=== {a.name} ({a.kind}) — 직전 개정 대비 최신 diff ===\n")
        print(git("diff", hashes[1], hashes[0], "--", rel))


def main():
    # Windows 콘솔(cp949)에서 이모지·특수문자 출력 시 UnicodeEncodeError 방지
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="legalize-kr 연동 헬퍼")
    ap.add_argument("--no-sync", action="store_true",
                    help="원격 최신 여부 확인 생략 (오프라인/속도 우선 시)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="대상 법률 목록").set_defaults(func=cmd_list)

    sub.add_parser("sync", help="원격 최신본으로 즉시 동기화").set_defaults(func=cmd_sync)

    s = sub.add_parser("show", help="법령/조문 조회")
    s.add_argument("name"); s.add_argument("--kind", default="법률", choices=KINDS)
    s.add_argument("--jo", type=jo_arg, help="조문 번호 (예: 21, 제21조, 21의3). " + JO_FORMS)
    s.add_argument("--as-of", dest="as_of", type=date_arg, metavar="YYYY-MM-DD",
                   help="그 날짜에 시행 중이던 버전 조회 (기본: 최신 공포본, 시행 전이면 경고)")
    s.add_argument("--limit", type=int, default=3000)
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("addenda", help="부칙의 적용례·경과조치를 공포일·시행일과 함께 조회")
    s.add_argument("name"); s.add_argument("--kind", default="법률", choices=KINDS)
    s.add_argument("--jo", type=jo_arg, help="본칙의 이 조문을 다루는 것만")
    s.add_argument("--find", nargs="+", default=["적용례", "경과조치"], metavar="낱말", help="부칙 조문에서 찾을 말 (기본: 적용례 경과조치)")
    s.add_argument("--as-of", dest="as_of", type=date_arg, metavar="YYYY-MM-DD", help="그 날짜에 시행 중이던 버전 (기본: 오늘)")
    s.set_defaults(func=cmd_addenda)

    s = sub.add_parser("history", help="개정이력")
    s.add_argument("name"); s.add_argument("--kind", default="법률", choices=KINDS)
    s.set_defaults(func=cmd_history)

    s = sub.add_parser("diff", help="개정 diff")
    s.add_argument("name"); s.add_argument("--kind", default="법률", choices=KINDS)
    s.add_argument("--at", type=date_arg, metavar="YYYY-MM-DD", help="특정 개정일")
    s.set_defaults(func=cmd_diff)

    s = sub.add_parser("analyze", help="개정 조문별 신설/삭제/개정 구조화(P3)")
    s.add_argument("name"); s.add_argument("--kind", default="법률", choices=KINDS)
    s.add_argument("--at", type=date_arg, metavar="YYYY-MM-DD", help="특정 개정일 (기본: 최신 개정)")
    s.add_argument("--detail", type=int, default=0, help="개정 조문 상세 N건 표시")
    s.set_defaults(func=cmd_analyze)

    a = ap.parse_args()  # 인자 형식 오류(예: --jo)는 여기서 종료 코드 2로 끝난다 — 저장소 확인·동기화 전
    if not REPO.exists():
        raise SystemExit(f"❌ vendor/legalize-kr 없음. 먼저 clone 필요:\n"
                         f"   git clone https://github.com/legalize-kr/legalize-kr {REPO}")
    if a.cmd != "sync" and not a.no_sync:
        sync()
    a.func(a)


if __name__ == "__main__":
    main()
