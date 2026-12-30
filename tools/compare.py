#!/usr/bin/env python3
"""신구대조표 — 두 시점(또는 개정 1건)의 법령·고시를 항 단위로 비교해 엑셀로 만든다.

단어 단위로 비교해 개정 전 열의 삭제된 말은 빨간 취소선, 개정 후 열의 추가된 말은 파란 굵은 글씨로 표시한다.

사용:
  python tools/compare.py 개인정보보호법 --from 2026-01-01 --to 2027-03-09       # 두 날짜의 시행본 비교
  python tools/compare.py 전자금융거래법 전자금융감독규정 --from 2026-01-01      # 고시도 된다. --to 생략 = 오늘
  python tools/compare.py 개인정보보호법 --at 2026-09-08 --kind 법률             # 그날 공포된 개정 1건
  옵션: --kind 법률 시행령 (법령만, 기본: 둘 다), -o 파일.xlsx, --force(덮어쓰기), --no-sync, --no-annex(별표 생략)

날짜는 '시행 중이던 날' 기준이다(--at만 공포·발령일). 본칙 → 부칙 → 별표 순으로 싣는다.
<개정 …> 같은 연혁 표시만 달라진 조문은 싣지 않는다. 띄어쓰기 개정은 싣는다.
원문: 법령은 legalize-kr, 고시는 admrule-kr, 별표와 고시 부칙은 법제처 API(인증키 LAW_OC 필요).
"""
from __future__ import annotations
import argparse
import datetime
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import admrule  # noqa: E402
import lawapi  # noqa: E402
import legalize  # noqa: E402

KINDS = ["법률", "시행령", "시행규칙"]
ISSUER = {"법률": "법률", "시행령": "대통령령", "시행규칙": "시행규칙"}
COLUMNS = [("조문", 22), ("항", 7), ("구분", 11), ("개정 전", 72), ("개정 후", 72),
           ("개정일", 12), ("시행일", 19), ("근거", 18), ("비고", 40)]
CELL_MAX = 32767  # 엑셀 셀 글자 수 한도


# ---------- 본문 정리·분할 ----------
def clean(s: str) -> str:
    """마크다운 표기와 연혁 표시(<개정 …>, [본조신설 …])를 걷어 낸 읽기용 본문."""
    s = re.sub(r"</img>", "", re.sub(r"<img[^>]*>", "[그림]", s))
    s = re.sub(r"＜([^＜＞\n]*\d{4}\.[^＜＞\n]*)＞|<종전[^<>\n]*이동>|\[종전[^\[\]\n]*이동\]", "", s)
    s = re.sub(r"<[^<>]*\d{4}\.[^<>]*>|\[[^\[\]]*\d{4}\.[^\[\]]*\]", "", s)
    s = re.sub(r"\\([^\w\s])", r"\1", s.replace("**", ""))
    return "\n".join(x for x in (re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()) if x)


def same(a: str, b: str) -> bool:
    """낱말이 모두 같은가. '인공지능 기술' → '인공지능기술' 같은 띄어쓰기 개정은 다른 것으로 본다."""
    return [k for k, _ in tokens(a)] == [k for k, _ in tokens(b)]


def split_article(article: str) -> tuple[str, list[tuple[str, str]]]:
    """조문 → (제목, [(항 번호, 본문)]). 항이 없는 조문은 번호가 빈 한 덩어리."""
    head, _, body = article.partition("\n")
    m = re.search(r"[(（](.*)[)）]\s*$", clean(head))
    paras: list[list] = [["", []]]
    for line in body.splitlines():
        p = legalize._UNIT_RES[0][1].match(line.strip())
        if p:
            paras.append([_circled(p.group(1)), []])
        paras[-1][1].append(line)
    # 원문이 16항부터 '⑯'과 '<16>'을 섞어 쓰고 번호를 겹쳐 적기도 한다 → 번호를 떼고 한 가지로 다시 붙인다
    out = [(no, (no + " " if no else "") + _bare(no, clean("\n".join(lines)))) for no, lines in paras]
    out = [(no, t.strip()) for no, t in out]
    return (m.group(1) if m else ""), [(no, t) for no, t in out if t]


def _circled(no: str) -> str:
    """'<16>' → '⑯'. 35를 넘으면 그대로 둔다."""
    m = re.fullmatch(r"<(\d+)>", no)
    n = int(m.group(1)) if m else 0
    return chr(0x245F + n) if 1 <= n <= 20 else chr(0x3251 + n - 21) if 21 <= n <= 35 else no


def _bare(no: str, text: str) -> str:
    """항 번호를 뺀 본문."""
    return re.sub(r"^(?:(?:[①-⑳㉑-㉟]|<\d+>)\s*)+", "", text) if no else text


def moved_from(old: dict[str, str], new: dict[str, str]) -> dict[str, str]:
    """{새 조 번호: 종전 조 번호}. legalize-kr에는 '[제N조에서 이동]' 표시가 없어 내용 유사도로 추정한다."""
    def words(a):
        return [k for k, _ in tokens(" ".join(_bare(no, t) for no, t in split_article(a)[1]))]
    gone = {k: words(v) for k, v in old.items() if not legalize.is_deleted(v) and (k not in new or legalize.is_deleted(new[k]))}
    come = {k: words(v) for k, v in new.items() if not legalize.is_deleted(v) and (k not in old or legalize.is_deleted(old[k]))}
    scores = []
    for a, x in gone.items():
        for b, y in come.items():
            m = SequenceMatcher(None, x, y, autojunk=False)
            if min(len(x), len(y)) >= 8 and m.quick_ratio() >= 0.6 and m.ratio() >= 0.6:  # 짧은 조문은 우연히 닮는다
                scores.append((m.ratio(), a, b))
    out: dict[str, str] = {}
    for _, a, b in sorted(scores, reverse=True):
        if b not in out and a not in out.values():
            out[b] = a
    return out


def pair_paragraphs(old: list[tuple[str, str]], new: list[tuple[str, str]]) -> list[tuple]:
    """항끼리 짝짓기 [(구|None, 신|None)]. 항이 끼어들어 번호가 밀려도 내용이 같은 항끼리 맞춘다."""
    scores = []
    for i, (no, t) in enumerate(old):
        a = [k for k, _ in tokens(_bare(no, t))]
        for j, (mo, u) in enumerate(new):
            r = SequenceMatcher(None, a, [k for k, _ in tokens(_bare(mo, u))], autojunk=False).ratio()
            if r >= 0.5:
                scores.append((r + (0.05 if no == mo else 0), -abs(i - j), i, j))
    left, right = {}, {}
    for _, _, i, j in sorted(scores, reverse=True):
        if i not in left and j not in right:
            left[i], right[j] = j, i
    for i, (no, _) in enumerate(old):  # 전문 개정: 내용은 달라도 같은 번호면 나란히 놓는다
        j = next((j for j, (mo, _) in enumerate(new) if mo == no and j not in right), None)
        if i not in left and j is not None:
            left[i], right[j] = j, i
    out, done = [], set()
    for j, n in enumerate(new):
        if j in right:
            for i in range(right[j]):  # 사라진 항은 원래 있던 자리 근처에 둔다
                if i not in left and i not in done:
                    out.append((old[i], None)); done.add(i)
        out.append((old[right[j]] if j in right else None, n))
    return out + [(o, None) for i, o in enumerate(old) if i not in left and i not in done]


# ---------- 단어 비교 ----------
def tokens(s: str) -> list[tuple[str, str]]:
    """[(비교용 단어, 뒤 공백까지 포함한 원문)]. 문장부호와 가운뎃점은 따로 떼고, 가운뎃점 모양 차이는 무시한다."""
    return [("ㆍ" if w in "·ㆍ・" else w, w + sp) for w, sp in re.findall(r"([^\W·ㆍ・]+|[^\s])(\s*)", s)]


def word_diff(old: str, new: str) -> tuple[list[tuple[str, bool]], list[tuple[str, bool]]]:
    """(구 조각들, 신 조각들). 조각 = (글, 바뀐 부분인가)."""
    a, b = tokens(old), tokens(new)
    ops = [[tag != "equal", i1, i2, j1, j2] for tag, i1, i2, j1, j2 in
           SequenceMatcher(None, [k for k, _ in a], [k for k, _ in b], autojunk=False).get_opcodes()]
    for n in range(1, len(ops) - 1):  # 바뀐 말 사이에 문장부호만 우연히 같으면 한 덩어리로 본다
        _, i1, i2, *_ = ops[n]
        if not ops[n][0] and i2 - i1 <= 2 and not any(re.match(r"[^\W·ㆍ・]", k) for k, _ in a[i1:i2]):
            ops[n][0] = True

    def join(toks, lo, hi):
        out: list[list] = []
        for op in ops:
            text = "".join(t for _, t in toks[op[lo]:op[hi]])
            if text and out and out[-1][1] == op[0]:
                out[-1][0] += text
            elif text:
                out.append([text, op[0]])
        return [(t, c) for t, c in out]
    return join(a, 1, 2), join(b, 3, 4)


# ---------- 조문 비교 ----------
def compare_articles(old: dict[str, str], new: dict[str, str]) -> list[dict]:
    """바뀐 항 목록. 행 = {jo, src, title, para, how, old, new, note}. old·new는 word_diff 조각, src는 종전 조 번호."""
    rows = []
    moves = moved_from(old, new)
    sources = set(moves.values())
    pairs = {k: moves.get(k) or (k if k in old and k not in sources else None) for k in new}
    order = list(new)
    for k in old:  # 통째로 없어진 조문은 구법의 앞 조문 뒤에 끼운다
        if k not in new and k not in sources:
            pairs[k] = k
            prev = [x for x in list(old)[: list(old).index(k)] if x in order]
            order.insert(order.index(prev[-1]) + 1 if prev else 0, k)
    for jo in order:
        src = pairs[jo]
        o, n = old.get(src) if src else None, new.get(jo)
        o = None if o and legalize.is_deleted(o) else o
        gone = bool(n and legalize.is_deleted(n))
        n = None if gone else n
        ot, op = split_article(o) if o else ("", [])
        nt, np = split_article(n) if n else ("", [])

        def row(para, how, a, b, note=""):
            rows.append({"jo": jo, "src": src or jo, "title": nt or ot, "para": para, "how": how, "old": a, "new": b, "note": note})

        if o and not n:
            for no, t in op:
                row(no, "조 삭제", [(t, True)], [("삭제", True)] if gone else [])
            continue
        if n and not o:
            for no, t in np:
                row(no, "조 신설", [], [(t, True)])
            continue
        if not o or (o == n and src == jo):
            continue
        if src != jo:
            row("제목", "조 이동", *word_diff(f"{src}({ot})", f"{jo}({nt})"), f"종전 {src}에서 이동한 것으로 추정(내용 유사도) — 원문 확인")
        elif not same(ot, nt):
            row("제목", "제목 변경", *word_diff(ot, nt))
        for x, y in pair_paragraphs(op, np):
            if x is None:
                row(y[0], "신설", [], [(y[1], True)])
            elif y is None:
                row(x[0], "삭제", [(x[1], True)], [])
            elif not same(x[1], y[1]):
                moved = f"종전 {x[0]}" if x[0] != y[0] and x[0] else ""
                if _bare(*y) == "삭제":
                    row(y[0], "삭제", [(x[1], True)], [(y[1], True)])
                else:
                    how = "항 번호 변경" if moved and same(_bare(*x), _bare(*y)) else "개정"
                    row(y[0], how, *word_diff(x[1], y[1]), moved)
    return rows


# ---------- 부칙 ----------
def split_addenda(text: str) -> dict[str, tuple[str, list[tuple[str, str]]]]:
    """{'제21445호,2026.3.10': (머리글, [(조, 본문)])}"""
    m = legalize._ADDENDA_RE.search(text)
    part = text[m.start():] if m else ""
    heads = list(re.finditer(r"^(?:#+[ \t]*)?(부칙[^\n<]*<([^>\n]*\d{4}\.[^>\n]*)>)", part, re.M))
    out: dict[str, tuple[str, list[tuple[str, str]]]] = {}
    for h, nxt in zip(heads, [*heads[1:], None]):
        body = part[h.end(): nxt.start() if nxt else len(part)]
        arts: list[list[str]] = []
        for piece in re.split(r"^(?=제\d+조(?:의\d+)?\s*\()", body, flags=re.M):
            a = re.match(r"제(\d+)조(의\d+)?\s*\(", piece)
            no = f"제{a.group(1)}조{a.group(2) or ''}" if a else ""
            last = int(re.search(r"\d+", arts[-1][0]).group()) if arts and arts[-1][0] else 0
            # 다른 법률을 고치는 부칙은 남의 조문을, 부칙을 고친 부칙은 바뀔 문구("아래의 내용으로 시행됨")를 인용한다.
            # 번호가 이어지지 않으면 앞 조의 일부로 본다
            if arts and not (a and (int(a.group(1)) == last + 1 or (int(a.group(1)) == last and a.group(2)))):
                arts[-1][1] += piece
            elif clean(piece):
                arts.append([no, piece])
        key = re.sub(r"\s", "", h.group(2)).rstrip(".")
        out.setdefault(key, (re.sub(r"\s+", " ", h.group(1)), [(n, clean(t)) for n, t in arts]))
    return out


def compare_addenda(old: str, new: str) -> list[dict]:
    """새로 붙은 부칙과, 나중에 고쳐진 기존 부칙."""
    a, b, rows = split_addenda(old), split_addenda(new), []
    for key, (head, arts) in b.items():
        d = re.search(r"(\d{4})\.(\d+)\.(\d+)", key)
        base = {"jo": head, "src": head, "title": "", "note": "", "시행일": "", "근거": key.split(",")[0],
                "개정일": "{}-{:0>2}-{:0>2}".format(*d.groups()) if d else ""}
        if key not in a:
            rows += [{**base, "para": no, "how": "부칙 신설", "old": [], "new": [(t, True)]} for no, t in arts]
            continue
        before = dict(a[key][1])
        for no, t in arts:
            o = before.get(no, "")
            if squash(o) != squash(t):  # 옛 부칙은 원문 데이터의 띄어쓰기가 흔들려 무시한다
                x, y = word_diff(o, t)
                rows.append({**base, "para": no, "how": "부칙 개정", "old": x, "new": y, "개정일": "",
                             "note": "이미 있던 부칙의 문구가 바뀜"})
    return rows


# ---------- 별표 ----------
_LINE = "\u2500-\u257f"  # 표를 그리는 선 문자 전체
_FLAT = "─━═┄┅┈┉╌╍"  # 그중 가로선
_BULLET = re.compile(r"\s*(?:\d+(?:의\d+)?[.)]|[가-힣][.)]\s|\(?\d+\)|[①-⑳㉑-㉟⑴-⒇ⓐ-ⓩ※○●■□◇◆▶•*-]|비고|제\d+[조장절])")


def squash(s: str) -> str:
    return re.sub(r"[\s·ㆍ・]", "", s)


def annex_units(text: str) -> list[str]:
    """별표 본문 → 비교 단위(문단 또는 표의 한 행 '칸 | 칸').

    원문은 고정 폭으로 줄을 꺾고 표를 선 문자로 그린다. 앞쪽이 한 줄만 늘어도 뒤가 모두 밀리므로
    꺾인 줄을 잇고 표의 행을 칸별로 합친 뒤 비교한다.
    """
    out: list[str] = []
    row: list[list[str]] = []
    fresh = True

    def flush():
        cells = [" ".join(x for x in c if x) for c in row]
        if any(cells):
            out.append(" | ".join(cells))
        row.clear()
    for raw in clean_annex(text).splitlines():
        line = raw.strip()
        if re.search(f"[{_LINE}]", line) and re.search(f"[^{_LINE}\\s]", line):
            # 세로선·교차점에서 칸을 나눈다. 일부 칸에만 가로선이 있는 줄(세로로 합친 칸)도 행의 경계로 본다
            inner = re.sub(f"^[{_LINE}]|[{_LINE}]$", "", line)
            cells = [re.sub(f"[{_FLAT}]+", "", c).strip() for c in re.split(f"(?![{_FLAT}])[{_LINE}]", inner)]
            if re.search(f"[{_FLAT}]{{2}}", line) or (row and len(row) != len(cells)):
                flush()
            if not row:
                row.extend([] for _ in cells)
            if len(row) == len(cells):
                for c, x in zip(row, cells):
                    c.append(x)
            fresh = True
            continue
        flush()
        if not line or re.fullmatch(f"[{_LINE}\\s-]+", line):
            fresh = True
        elif fresh or _BULLET.match(line) or not out:
            out.append(line)
            fresh = False
        else:
            out[-1] += " " + line
    flush()
    return out


def clean_annex(s: str) -> str:
    s = re.sub(r"</img>", "", re.sub(r"<img[^>]*>", "[그림]", s))
    return re.sub(r"<(?:개정|신설|삭제|전문개정|제목개정)?[^<>\n]*\d{4}\.[^<>]*>", "", s)


def annex_diff(old: str, new: str) -> tuple[list, list]:
    """word_diff와 같되, 줄이 꺾인 자리만 달라 띄어쓰기가 어긋난 곳은 바뀐 것으로 보지 않는다."""
    a, b = tokens(old), tokens(new)
    left, right = [], []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, [k for k, _ in a], [k for k, _ in b], autojunk=False).get_opcodes():
        x, y = "".join(t for _, t in a[i1:i2]), "".join(t for _, t in b[j1:j2])
        changed = tag != "equal" and squash(x) != squash(y)
        for side, t in ((left, x), (right, y)):
            if t and side and side[-1][1] == changed:
                side[-1] = (side[-1][0] + t, changed)
            elif t:
                side.append((t, changed))
    return left, right


def shorten(parts: list, keep: int = 120) -> list:
    """바뀌지 않은 긴 구간의 가운데를 '…'로 줄인다. 별표는 표의 한 칸이 수천 자라 바뀐 곳이 묻힌다."""
    out = []
    for n, (t, c) in enumerate(parts):
        head, tail = (keep if n else 0), (keep if n < len(parts) - 1 else 0)
        if not c and len(t) > head + tail + 40 and len(parts) > 1:
            t = t[:head] + " … " + t[len(t) - tail:]
        out.append((t, c))
    return out


def paginate(parts: list, lines: int = 24, width: int = 42) -> list[list]:
    """엑셀 행 높이 한도(409pt)에 들어가도록 문구를 여러 행으로 나눈다."""
    pages, used = [[]], 0
    for t, c in parts:
        for piece in re.findall(rf"[^\n]{{1,{width}}}\n?|\n", t):
            if used >= lines:
                pages.append([])
                used = 0
            page = pages[-1]
            if page and page[-1][1] == c:
                page[-1] = (page[-1][0] + piece, c)
            else:
                page.append((piece, c))
            used += 1 if piece.endswith("\n") or len(piece) == width else 0
    return [x for x in pages if x]


def compare_annexes(old: dict, new: dict) -> list[dict]:
    """별표는 바뀐 곳마다 한 행. 서식은 바뀐 사실만 싣는다(빈칸과 선이 대부분이라 글자 비교가 읽히지 않는다)."""
    rows = []
    for key in [*new, *(k for k in old if k not in new)]:
        kind, no = key
        form = kind in ("별지", "서식")
        label = kind if no == "0" else f"{kind} {no}" + (" 서식" if kind == "별지" else "")
        (ot, o), (nt, n) = old.get(key, ("", "")), new.get(key, ("", ""))

        def row(how, a, b, note=""):
            rows.append({"jo": label, "src": label, "title": nt or ot, "para": "", "how": how, "old": a, "new": b,
                         "note": note, "key": key})
        if key not in old or key not in new:
            how, text, mark = ("신설", n, 1) if key in new else ("삭제", o, 0)
            what = "서식" if form else "별표"
            units = [] if form else annex_units(text)
            if not units:
                side = [(f"({what} 본문 생략 — 원문 확인)", True)]
                row(f"{what} {how}", *(([], side) if mark else (side, [])))
            pages = paginate([("\n".join(units), True)]) if units else []
            for k, side in enumerate(pages, 1):
                row(f"{what} {how}", *(([], side) if mark else (side, [])), f"({k}/{len(pages)})" if len(pages) > 1 else "")
            continue
        if squash(clean_annex(o)) == squash(clean_annex(n)):
            if squash(ot) != squash(nt):
                row("별표 제목 변경" if not form else "서식 제목 변경", *word_diff(ot, nt))
            continue
        if form:
            row("서식 개정", [("(본문 생략)", False)], [("(바뀐 곳 있음 — 원문 서식 확인)", False)])
            continue
        a, b = annex_units(o), annex_units(n)
        for tag, i1, i2, j1, j2 in SequenceMatcher(None, [squash(x) for x in a], [squash(x) for x in b], autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            p, q = annex_diff("\n".join(a[i1:i2]), "\n".join(b[j1:j2]))
            if not any(c for _, c in p + q):
                continue
            if i1 and j1:  # 어디가 바뀌었는지 알 수 있게 바로 앞 단위의 끝을 붙인다
                p, q = [(a[i1 - 1][-120:] + "\n", False), *p], [(b[j1 - 1][-120:] + "\n", False), *q]
            left, right = paginate(shorten(p)), paginate(shorten(q))
            total = max(len(left), len(right))
            for k in range(total):
                row("별표 개정", left[k] if k < len(left) else [], right[k] if k < len(right) else [],
                    f"({k + 1}/{total})" if total > 1 else "")
    return rows


# ---------- 원문 ----------
def load(name: str, kind: str | None) -> dict:
    """비교할 규정 하나. kind가 None이면 고시(admrule-kr)."""
    if kind is None:
        path = admrule.resolve(name)
        vs = admrule.versions(path)
        for v in vs:
            v["articles"] = body_sections(v["text"])
            v["근거"] = f"{v['종류']} 제{v['번호']}호" if v["번호"] not in ("", "9999") else f"{v['종류']} {v['공포']} 개정"
        return {"name": vs[0]["제목"] or name, "title": vs[0]["제목"] or name, "kind": vs[0]["종류"], "target": "admrul", "versions": vs}
    rel = legalize.law_path(name, kind).relative_to(legalize.REPO).as_posix()
    return {"name": name, "title": name, "kind": kind, "target": "law", "rel": rel, "versions": legalize._versions(rel)}


def body_sections(text: str) -> dict[str, str]:
    """조문 dict. 조문 없이 '□ 제목' 식으로 쓴 고시는 그 단위를 조문처럼 다룬다."""
    arts = legalize.extract_all_articles(text)
    if arts:
        return arts
    body = re.sub(r"^#[^\n]*\n", "", re.sub(r"^---\n.*?\n---\n", "", legalize._body(text), flags=re.S).lstrip())
    out: dict[str, str] = {}
    for piece in re.split(r"^(?=\s*□)", body, flags=re.M):
        head, _, rest = piece.strip().partition("\n")
        if head.startswith("□"):
            out[re.sub(r"\s+", " ", head)] = f"{head}\n{rest}"
        elif piece.strip():
            out["본문"] = f"본문\n{piece}"
    return out


def _fill(v: dict, src: dict) -> dict:
    if "text" not in v:
        v["text"] = legalize.git("show", f"{v['commit']}:{src['rel']}")
        fm = legalize.frontmatter(v["text"])
        v["articles"] = legalize.extract_all_articles(v["text"])
        v["제목"], v["일련번호"] = fm.get("제목", src["name"]), fm.get("법령MST", "")
        v["번호"] = fm.get("공포번호", "").lstrip("0")
        v["근거"] = f"{ISSUER[src['kind']]} 제{fm.get('공포번호', '?').lstrip('0')}호"
    return v


def _effective_dates(v: dict, jo: str) -> str:
    """이 개정에서 그 조문의 시행일. 부칙 단서로 따로 정한 날이 있으면 함께 적는다."""
    before = (datetime.date.fromisoformat(v["공포"]) - datetime.timedelta(days=1)).isoformat()
    if "clauses" not in v:
        v["clauses"] = [p for p in legalize.pending_provisions(v["text"], before) if p["공포"] == v["공포"]
                        and (not p["번호"] or not v.get("번호") or p["번호"] == v["번호"])
                        and not p["타법"]]  # 같은 날 공포된 다른 개정과 섞지 않는다. 다른 법의 부칙이면 이 법의 등록 시행일만 쓴다
    extra = sorted({p["date"] or "미확인" for p in v["clauses"] if _hits(p, jo) and p["date"] != v["시행"]})
    return v["시행"] + (f"\n(일부 {', '.join(extra)})" if extra else "")


def _hits(p: dict, jo: str) -> bool:
    """부칙 단서 p가 이 조문(또는 '별표 9')에 관한 것인가."""
    m = re.fullmatch(r"(별표|별지|서식|붙임) (\d+(?:의\d+)?)(?: 서식)?", jo)
    return bool(re.search(rf"{m.group(1)}\s*(?:제\s*)?{m.group(2)}(?![\d의])", p["clause"])) if m else jo in p["articles"]


def _pending_note(pend: list[dict], jo: str, day: str) -> list[str]:
    return [f"⚠ {day} 현재 일부 시행 전({p['date'] + ' 시행 예정' if p['date'] else '시행일 확인 필요'}): {p['clause']}"
            for p in pend if _hits(p, jo)]


def compare_law(name: str, kind: str | None, start: str | None, end: str | None, at: str | None, annex: bool = True) -> dict:
    src = load(name, kind)
    label = f"{src['title']} {src['kind']}" if kind else src["title"]
    versions = src["versions"]  # 최신 공포순
    if at:
        days = [n for n, v in enumerate(versions) if v["공포"] == at]  # 같은 날 여러 건이면 모두 묶는다
        if not days:
            raise SystemExit(f"❌ {label}: {at}자 개정 없음. 최근 개정: {', '.join(v['공포'] for v in versions[:5])}")
        i, j = days[0], days[-1] + 1
        if j >= len(versions):
            raise SystemExit(f"❌ {label}: {at} 이전 판본이 없다.")
        end = versions[i]["시행"]
    else:
        picks = []
        for day in (end, start):
            # 시행 중인 판본 = 시행일이 지난 것 중 공포일이 가장 늦은 것 (legalize._inforce_commit과 같은 규칙)
            n = next((n for n, v in enumerate(versions) if v["시행"] and v["시행"] <= day), None)
            if n is None:
                raise SystemExit(f"❌ {label}: {day}에 시행 중인 판본이 저장소에 없다. 가장 이른 판본은 {versions[-1]['시행']} 시행.")
            picks.append(n)
        i, j = picks
    chain = [_fill(v, src) for v in versions[i: j + 1]]
    new, old = chain[0], chain[-1]

    # 별표와 고시 부칙은 API에서만 얻는다. 못 받으면 빠졌다는 사실을 표에 남긴다
    missing: list[str] = []
    docs: list[dict] = []
    if annex or not kind:
        try:
            docs = [lawapi.fetch(src["target"], v["일련번호"], v["공포"]) for v in (chain if annex else chain[:1])]
        except lawapi.ApiError as e:
            missing.append(f"{'별표를' if kind else '별표·부칙을'} 비교하지 못함: {e}" + ("" if kind else " → 조문별 시행일도 확인되지 않음"))
    else:
        missing.append("별표는 비교하지 않음(--no-annex)")
    if not kind and not annex:
        missing.append("별표는 비교하지 않음(--no-annex)")
    if docs and not kind:
        full = lawapi.addenda(docs[0])  # 최신 판본의 부칙에 지난 부칙이 모두 들어 있다
        for v in chain:
            v["text"] = legalize._body(v["text"]) + "\n" + _addenda_until(full, v["공포"])
            v.pop("clauses", None)

    rows = compare_articles(old["articles"], new["articles"])
    touched: dict[str, list[dict]] = {}  # 조문마다 비교 구간에서 그 조문을 바꾼 개정들

    def touch(k, v):
        if not any(v is x for x in touched.setdefault(k, [])):
            touched[k].append(v)
    for later, earlier in zip(chain, chain[1:]):
        for r in compare_articles(earlier["articles"], later["articles"]):
            touch(r["jo"], later)
    if annex and docs:
        tables = [lawapi.annexes(d) for d in docs]
        annex_rows = compare_annexes(tables[-1], tables[0])
        for n, later in enumerate(chain[:-1]):
            for r in compare_annexes(tables[n + 1], tables[n]):
                touch(r["jo"], later)
        blank = [k if no == "0" else f"{k} {no}" for (k, no), (_, t) in tables[0].items() if k not in ("별지", "서식") and not squash(t)]
        if blank:
            missing.append(f"본문이 파일로만 있어 비교하지 못한 별표: {', '.join(blank)}")
    else:
        annex_rows = []

    pend_new = legalize.pending_provisions(new["text"], end)
    for r in rows + annex_rows:
        by = [v for v in chain[:-1] if any(v is x for k in (r["jo"], r["src"]) for x in touched.get(k, []))]
        r["개정일"] = "\n".join(v["공포"] for v in by)
        r["시행일"] = "\n".join(_effective_dates(v, r["jo"]) for v in by)
        r["근거"] = "\n".join(v["근거"] for v in by)
        r["note"] = "\n".join(([r["note"]] if r["note"] else []) + _pending_note(pend_new, r["jo"], end))

    if not at:
        rows = _arrivals(rows, old, new, pend_new, start)
    return {"name": src["name"], "kind": src["kind"], "old": old, "new": new, "between": chain[:-1],
            "rows": rows + compare_addenda(old["text"], new["text"]) + annex_rows, "missing": missing,
            "title": new.get("제목") or src["title"], "sheet": f"{src['name']} {src['kind']}" if kind else src["name"]}


def _addenda_until(full: str, day: str) -> str:
    """부칙 묶음에서 day까지 공포된 것만."""
    heads = list(legalize._PROMULGATED_RE.finditer(full))
    keep = [full[h.start(): n.start() if n else len(full)] for h, n in zip(heads, [*heads[1:], None])
            if "{}-{:0>2}-{:0>2}".format(*h.groups()[1:]) <= day]
    return "## 부칙\n\n" + "".join(keep) if keep else ""


def _arrivals(rows: list[dict], old: dict, new: dict, pend_new: list[dict], start: str) -> list[dict]:
    """글자는 그대로인데 두 날짜 사이에 시행일이 온 규정(부칙 단서)을 끼운다 — 문구 비교로는 드러나지 않는다."""
    still = {(p["공포"], p["clause"]) for p in pend_new}
    pos = {k: n for n, k in enumerate(new["articles"])}
    rows = list(rows)
    for p in legalize.pending_provisions(old["text"], start):
        if (p["공포"], p["clause"]) in still:
            continue
        base = {"how": "시행 도래", "old": [], "개정일": p["공포"], "시행일": p["date"] or "미확인", "근거": "부칙",
                "note": f"비교 구간 안에 시행된 규정: {p['clause']}", "para": ""}
        if not p["articles"]:
            m = re.search(r"(별표|별지)\s*(?:제\s*)?\d+(?:의\d+)?", p["clause"])
            jo = m.group(0) if m else "별표"
            rows.append({**base, "jo": jo, "src": jo, "title": "", "new": [("(비고의 부칙 문구 참고)", False)]})
        for jo in p["articles"]:
            if jo not in pos or legalize.is_deleted(new["articles"][jo]):
                continue
            title, paras = split_article(new["articles"][jo])
            at = next((n for n, x in enumerate(rows) if pos.get(x["jo"], -1) > pos[jo]), len(rows))
            rows.insert(at, {**base, "jo": jo, "src": jo, "title": title, "new": [("\n".join(t for _, t in paras), False)]})
    return rows


# ---------- 엑셀 ----------
def _lines(text: str, width: float) -> int:
    """열 너비에서 차지할 줄 수 추정(한글은 2칸)."""
    return sum(max(1, -(-sum(2 if ord(c) > 0x2E7F or c in "①②③④⑤⑥⑦⑧⑨⑩" else 1 for c in ln) // int(width - 2)))
               for ln in (text.split("\n") or [""]))


def write_xlsx(results: list[dict], path: Path, scope: str) -> None:
    from openpyxl import Workbook
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    FONT, SIZE = "맑은 고딕", 10
    plain = InlineFont(rFont=FONT, sz=SIZE)
    gone = InlineFont(rFont=FONT, sz=SIZE, strike=True, color="FFC00000")
    added = InlineFont(rFont=FONT, sz=SIZE, b=True, color="FF0000FF")
    head_fill = PatternFill("solid", fgColor="FFB7DEE8")
    line = Side(style="thin", color="FFBFBFBF")
    box = Border(left=line, right=line, top=line, bottom=line)
    wrap = Alignment(vertical="top", wrap_text=True)

    def put(ws, r, c, value, bold=False, fill=None, center=False):
        cell = ws.cell(r, c, value)
        cell.font = Font(name=FONT, size=SIZE, bold=bold)
        cell.border = box
        cell.alignment = Alignment(horizontal="center", vertical="center" if bold else "top", wrap_text=True) if center else wrap
        if fill:
            cell.fill = fill
        return cell

    def rich(parts, mark):
        parts = [(t, c) for t, c in parts if t]
        if not parts:
            return "-"
        if sum(len(t) for t, _ in parts) > CELL_MAX:
            room, cut = CELL_MAX - 40, []
            for t, c in parts:
                cut.append((t[:room], c))
                room -= len(t[:room])
            parts = [*[x for x in cut if x[0]], ("\n…(엑셀 셀 한도로 생략 — 원문 확인)", False)]
        return CellRichText(*[TextBlock(mark if c else plain, t) for t, c in parts])

    wb = Workbook()
    ws = wb.active
    ws.title = "개요"
    for col, w in zip("ABCDEFGH", (34, 10, 30, 30, 9, 9, 9, 60)):
        ws.column_dimensions[col].width = w
    ws["A1"] = "신구대조표"
    ws["A1"].font = Font(name=FONT, size=14, bold=True)
    info = [f"비교 기준: {scope}", f"작성일: {legalize.TODAY}"]
    if legalize.stale_note:
        info.append(legalize.stale_note)
    for n, t in enumerate(info, 2):
        ws.cell(n, 1, t).font = Font(name=FONT, size=SIZE)
    r = len(info) + 2
    ws.cell(r, 1, CellRichText(TextBlock(plain, "표시: "), TextBlock(gone, "삭제된 말"), TextBlock(plain, " / "), TextBlock(added, "추가된 말")))
    r += 2
    for c, t in enumerate(("법령", "구분", "개정 전", "개정 후", "신설", "개정", "삭제", "비교 구간의 개정(공포일 · 시행일)"), 1):
        put(ws, r, c, t, True, head_fill, True)

    def ver(v):
        return f"공포 {v['공포']}\n시행 {v['시행']}"
    for res in results:
        r += 1
        hows = [x["how"] for x in res["rows"]]
        cnt = [sum(h.endswith("신설") for h in hows), sum(not h.endswith(("신설", "삭제", "도래")) for h in hows), sum(h.endswith("삭제") for h in hows)]
        hist = "\n".join(f"{v['근거']} · {v['공포']} · {v['시행']}" for v in res["between"]) or "없음"
        for c, t in enumerate((res["title"], res["kind"], ver(res["old"]), ver(res["new"]), *cnt, hist), 1):
            put(ws, r, c, t, center=c in (2, 5, 6, 7))
        ws.row_dimensions[r].height = max(30, 14 * (hist.count("\n") + 1) + 4)
    r += 2
    for res in results:
        for t in res["missing"]:
            ws.cell(r, 1, f"⚠ {res['title']} ({res['kind']}): {t}").font = Font(name=FONT, size=SIZE, bold=True, color="FFC00000")
            r += 1
    for t in ("건수는 표의 행 수다(본칙은 항, 부칙은 조, 별표는 바뀐 곳마다 한 행).",
              "별표는 꺾인 줄을 이어 붙이고 표를 '칸 | 칸'으로 풀어 실었다. 붙여 쓸 말 사이에 빈칸이 들어갈 수 있다. 바뀌지 않은 긴 구간은 …로 줄였다. 서식은 바뀐 사실만 실었다.",
              "<개정 …> 등 연혁 표시와 가운뎃점 모양만 달라진 조문은 싣지 않았다.",
              "개정 전·후는 각 기준일에 시행 중이던 공포본이다. 공포본에 함께 실린 시행 전 규정은 비고에 ⚠로 표시했다.",
              "출처: 국가법령정보센터 원문(legalize-kr·admrule-kr·법제처 API). 참고용이며, 확정본에 쓰기 전 법제처 원문과 대조한다."):
        ws.cell(r, 1, "※ " + t).font = Font(name=FONT, size=9, color="FF595959")
        r += 1

    used = {"개요"}
    for res in results:
        name = re.sub(r"[\[\]:*?/\\]", " ", res["sheet"])[:31]
        n, base = 2, name
        while name in used:
            name, n = f"{base[:27]} ({n})", n + 1
        used.add(name)
        ws = wb.create_sheet(name)
        for c, (t, w) in enumerate(COLUMNS, 1):
            put(ws, 1, c, t, True, head_fill, True)
            ws.column_dimensions[ws.cell(1, c).column_letter].width = w
        for r, x in enumerate(res["rows"], 2):
            jo = x["jo"] + (f"\n({x['title']})" if x["title"] else "")
            vals = [jo, x["para"], x["how"], rich(x["old"], gone), rich(x["new"], added), x["개정일"], x["시행일"], x["근거"], x["note"]]
            for c, v in enumerate(vals, 1):
                put(ws, r, c, v, center=c in (2, 3, 6, 7, 8))
            need = max(_lines(str(v), COLUMNS[c][1]) for c, v in enumerate(vals))
            ws.row_dimensions[r].height = min(409, need * 15 + 4)  # 409 = 엑셀 행 높이 한도
        if not res["rows"]:
            put(ws, 2, 1, "변경 없음")
        ws.freeze_panes = "D2"
        ws.auto_filter.ref = f"A1:I{max(2, len(res['rows']) + 1)}"
        ws.print_title_rows = "1:1"
    for ws in wb:  # A4 가로, 너비를 한 쪽에 맞춤
        ws.page_setup.orientation, ws.page_setup.paperSize = "landscape", 9
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
    try:
        wb.save(path)
    except PermissionError:
        raise SystemExit(f"❌ 저장 실패: {path} — 엑셀에서 열려 있으면 닫고 다시 실행") from None


def targets(name: str, kinds: list[str] | None) -> list[str | None]:
    """이 이름으로 비교할 구분들. 법령이 아니면 고시로 보고 [None]."""
    try:
        have = {f.stem for f in (legalize.REPO / "kr" / legalize.resolve(name)).glob("*.md")}
    except SystemExit as law_error:
        try:
            admrule.resolve(name)
        except SystemExit as notice_error:
            raise SystemExit(f"{str(law_error).splitlines()[0]}\n{notice_error}") from None
        return [None]
    return list(kinds or [k for k in ("법률", "시행령") if k in have])


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="신구대조표(엑셀) 생성")
    ap.add_argument("names", nargs="+", metavar="법령")
    ap.add_argument("--kind", nargs="+", choices=KINDS, help="기본: 법률 시행령")
    ap.add_argument("--from", dest="start", type=legalize.date_arg, metavar="YYYY-MM-DD", help="개정 전 기준일(그날 시행 중이던 본)")
    ap.add_argument("--to", dest="end", type=legalize.date_arg, metavar="YYYY-MM-DD", help="개정 후 기준일(기본: 오늘)")
    ap.add_argument("--at", type=legalize.date_arg, metavar="YYYY-MM-DD", help="공포일. 그 개정 1건만 직전 공포본과 비교")
    ap.add_argument("-o", "--out", help="저장할 .xlsx (기본: 현재 폴더에 자동 이름)")
    ap.add_argument("--force", action="store_true", help="같은 이름의 파일을 덮어쓴다")
    ap.add_argument("--no-annex", action="store_true", help="별표를 비교하지 않는다(API 호출 줄임)")
    ap.add_argument("--no-sync", action="store_true", help="원격 최신 여부 확인 생략")
    a = ap.parse_args()
    if bool(a.at) == bool(a.start) or (a.at and a.end):
        ap.error("--from(과 --to) 또는 --at 중 하나로 비교 시점을 정한다")
    a.end = a.end or (None if a.at else legalize.TODAY)
    if a.start and a.start >= a.end:
        ap.error("--from은 --to보다 앞선 날짜여야 한다")
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        raise SystemExit("❌ openpyxl 필요: python3 -m pip install --user openpyxl") from None
    if not legalize.REPO.exists():
        raise SystemExit("❌ vendor/legalize-kr 없음 — docs/03-legalize-integration.md의 설치 참고")
    out = Path(a.out or f"신구대조표_{'_'.join(a.names)}_{a.at + '공포' if a.at else a.start + '_' + a.end}.xlsx".replace(" ", ""))
    if out.suffix.lower() != ".xlsx":
        ap.error("출력 파일은 .xlsx여야 한다")
    if out.exists() and not a.force:
        raise SystemExit(f"❌ 이미 있음: {out} (덮어쓰려면 --force)")
    stale = []
    if not a.no_sync:
        legalize.sync()
        stale = [x for x in (legalize.stale_note, admrule.sync()) if x]

    results = []
    for name in a.names:
        kinds = targets(name, a.kind)
        for kind in kinds:
            if a.at and (len(kinds) > 1 or len(a.names) > 1) and a.at not in {v["공포"] for v in load(name, kind)["versions"]}:
                continue  # 여러 규정을 함께 볼 때는 그날 개정된 것만 싣는다
            results.append(compare_law(name, kind, a.start, a.end, a.at, not a.no_annex))
    if not results:
        raise SystemExit(f"❌ {a.at}에 공포된 개정 없음. legalize.py history로 날짜 확인.")
    write_xlsx(results, out, f"{a.at} 공포 개정 ↔ 직전 공포본" if a.at else f"{a.start} 시행본 → {a.end} 시행본")
    for res in results:
        jos = list(dict.fromkeys(r["jo"] for r in res["rows"]))
        print(f"{res['title']} ({res['kind']}): 공포 {res['old']['공포']} → {res['new']['공포']} · "
              f"조문 {len(jos)}개 {len(res['rows'])}행" + (f" — {', '.join(jos[:12])}{' …' if len(jos) > 12 else ''}" if jos else " (변경 없음)"))
        for t in res["missing"]:
            print(f"  ⚠️ {t}")
    for t in stale:
        print(t)
    print(f"✅ {out}")


if __name__ == "__main__":
    main()
