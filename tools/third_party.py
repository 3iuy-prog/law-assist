#!/usr/bin/env python3
"""IT업무 위탁에 따른 제3자 리스크 점검 헬퍼

data/third_party_risk.json 의 점검 항목을 단계·위탁 유형별로 골라 보여 주고 점검표(CSV/MD)로 낸다.
인용문은 원문과 자동 대조한다(verify): 법률·시행령은 legalize-kr 현행본, 고시·보도자료는 data/third_party_src/ 발췌본.

사용:
  python tools/third_party.py list                              # 전체 항목
  python tools/third_party.py list --type cloud,pinfo           # 위탁 유형에 맞는 항목만 (공통 항목 포함)
  python tools/third_party.py list --stage 계약중 --duty 의무
  python tools/third_party.py show TP-12                        # 근거 원문 인용까지
  python tools/third_party.py export --type cloud -o 점검표.csv  # 결과·증적 칸이 있는 점검표
  python tools/third_party.py verify                            # 인용문 ↔ 원문 대조
  python tools/third_party.py index                             # 점검 항목·근거 원문을 RAG 컬렉션에 넣기
"""
from __future__ import annotations
import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import legalize  # noqa: E402
import rag  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "third_party_risk.json"
SRC = ROOT / "data" / "third_party_src"
COLLECTION = "third_party"
RESULTS = "이행 / 부분이행 / 미이행 / 해당없음"


def load() -> dict:
    return json.loads(DB.read_text(encoding="utf-8"))


def norm(s: str) -> str:
    """대조용 정규화: 개정 표시·마크다운 기호·공백·가운뎃점·따옴표 차이를 없앤다."""
    s = re.sub(r"<(?:개정|신설|단서신설|전문개정|종전)[^>]*>|\[[^\]]*(?:신설|이동)[^\]]*\]", "", s)
    return re.sub(r"[\s*\\ㆍ·•‘’'“”\"]", "", s)


def types_arg(value: str) -> list[str]:
    known = load()["_meta"]["types"]
    got = [t.strip() for t in value.split(",") if t.strip()]
    bad = [t for t in got if t not in known]
    if bad or not got:
        raise argparse.ArgumentTypeError(
            f"위탁 유형 오류: {', '.join(bad) or '(빈 값)'} — 가능: "
            + ", ".join(f"{k}({v})" for k, v in known.items()))
    return got


def select(db: dict, types=None, stage=None, duty=None) -> list[dict]:
    """types를 주면 공통 항목(when 없음)과, when 중 하나라도 해당하는 항목만 남긴다."""
    return [c for c in db["checks"]
            if (not types or not c["when"] or set(c["when"]) & set(types))
            and (not stage or c["stage"] == stage)
            and (not duty or c["duty"] == duty)]


def cite(db: dict, b: dict) -> str:
    s = db["sources"][b["src"]]
    return f"[{s['layer']}] {s['name']} {b['at']}".rstrip()


def _when(db: dict, c: dict) -> str:
    return ", ".join(db["_meta"]["types"][w] for w in c["when"]) or "공통"


def _picked(a) -> tuple[dict, list[dict]]:
    db = load()
    hits = select(db, a.type, a.stage, a.duty)
    if not hits:
        raise SystemExit("❌ 조건에 맞는 항목 없음.")
    return db, hits


def cmd_list(a):
    db, hits = _picked(a)
    print(f"=== {db['_meta']['title']} — {len(hits)}/{len(db['checks'])}건 ===")
    if not a.type:
        print("위탁 유형을 정하면 --type 으로 좁힌다: "
              + ", ".join(f"{k}({v})" for k, v in db["_meta"]["types"].items()))
    for k in dict.fromkeys(c["duty"] for c in hits):
        print(f"[{k}] {db['_meta']['duties'][k]}")
    stage = None
    for c in hits:
        if c["stage"] != stage:
            stage = c["stage"]
            print(f"\n■ {stage}")
        print(f"  {c['id']} [{c['duty']}] {c['check']}  ({_when(db, c)})")
        print("        근거: " + " / ".join(cite(db, b) for b in c["basis"]))


def cmd_show(a):
    db = load()
    hits = [c for c in db["checks"] if c["id"] == a.id.upper()]
    if not hits:
        raise SystemExit(f"❌ {a.id} 없음. list로 확인.")
    c = hits[0]
    print(f"■ {c['id']} [{c['duty']}] {c['check']}\n   단계: {c['stage']} | 적용: {_when(db, c)}")
    for b in c["basis"]:
        s = db["sources"][b["src"]]
        print(f"   - {cite(db, b)} ({s['version']})\n     \"{b['quote']}\"")
    if c["isms"]:
        print("   - [인증기준] ISMS-P " + ", ".join(c["isms"]))
    print(f"   구분: {db['_meta']['duties'][c['duty']]}")
    print(f"   증적: {c['evidence']}")
    if c.get("note"):
        print(f"   유의: {c['note']}")


def cmd_export(a):
    db, hits = _picked(a)
    head = ["번호", "단계", "구분", "적용", "점검 항목", "근거", "ISMS-P", "확인할 증적", "유의", "점검 결과", "확인 내용"]
    rows = [[c["id"], c["stage"], c["duty"], _when(db, c), c["check"],
             "\n".join(cite(db, b) for b in c["basis"]), ", ".join(c["isms"]),
             c["evidence"], c.get("note", ""), "", ""] for c in hits]
    if a.format == "csv":
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows([head] + rows)
        out = buf.getvalue()
    else:
        cell = lambda x: x.replace("|", "\\|").replace("\n", "<br>")
        out = "\n".join("| " + " | ".join(map(cell, r)) + " |"
                        for r in [head, ["---"] * len(head)] + rows) + "\n"
    if not a.out:
        print(out, end="")
        return
    p = Path(a.out)
    if p.exists() and not a.force:
        raise SystemExit(f"❌ 이미 있음: {p} (덮어쓰려면 --force)")
    # 엑셀이 한글 CSV를 바로 열 수 있도록 BOM을 붙인다
    p.write_text(out, encoding="utf-8-sig" if a.format == "csv" else "utf-8", newline="")
    print(f"✅ {len(rows)}건 → {p}  (점검 결과: {RESULTS})")


def _law_text(src: dict, as_of: str) -> tuple[str, dict]:
    rel = legalize.law_path(src["law"], src["kind"]).relative_to(legalize.REPO).as_posix()
    v = legalize._inforce_commit(rel, as_of)
    if not v:
        raise SystemExit(f"❌ {src['name']}: {as_of} 기준 시행본을 찾지 못함.")
    return legalize.git("show", f"{v['commit']}:{rel}"), v


def sections(text: str) -> dict[str, str]:
    """발췌본을 조문('제60조')·별표('별표5-2')·쪽('2쪽') 단위로 나눈다."""
    heads = list(re.finditer(
        r"^(?:(제\d+조(?:의\d+)?)\(|[<【\[]별표 ?([\d의-]+|평가방법)[>】\]]|<!-- p\.(\d+) -->|(부칙 \([\d.]+\)))",
        text, re.M))
    out = {}
    for i, h in enumerate(heads):
        key = h[1] or h[4] or (f"별표{h[2]}" if h[2] else f"{h[3]}쪽")
        out[key] = text[h.start(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
    return out


def section_key(at: str) -> str:
    """근거 위치('제60조제1항제7호', '별표 5-2 완료 단계', '2쪽')에서 조문·별표·쪽만 뽑는다."""
    m = re.match(r"제\d+조(?:의\d+)?|별표 ?(?:[\d의-]+|평가방법)|\d+쪽", at)
    if not m:
        raise ValueError(f"근거 위치 형식 오류: {at!r}")
    return m.group(0).replace(" ", "")


def missing_sources(db: dict) -> dict[str, str]:
    """발췌본 파일이 없는 근거 {키: 이름}. 협회·금감원 자료는 저작물이라 저장소에 없다(.gitignore)."""
    return {k: s["name"] for k, s in db["sources"].items() if "file" in s and not (SRC / s["file"]).exists()}


def report_missing(db: dict) -> int:
    """파일이 없어 대조하지 못한 인용을 알리고 건수를 돌려준다."""
    missing = missing_sources(db)
    for k, name in missing.items():
        n = sum(b["src"] == k for c in db["checks"] for b in c["basis"])
        print(f"⚠️ 미확인: {name} — data/third_party_src/{db['sources'][k]['file']} 없음, 인용 {n}건을 대조하지 못함")
    return sum(b["src"] in missing for c in db["checks"] for b in c["basis"])


def check_quotes(db: dict, as_of: str) -> tuple[list[str], list[str], dict]:
    """(오류, 경고, 법령별 시행일). 경고 = 공포됐지만 시행 전인 최신본에서 문구가 달라진 경우.
    발췌본 파일이 없는 근거는 대조하지 않는다(report_missing으로 따로 알린다)."""
    errors, warns, used, cache, missing = [], [], {}, {}, missing_sources(db)
    for c in db["checks"]:
        for b in c["basis"]:
            s, key = db["sources"][b["src"]], b["src"]
            if key in missing:
                continue
            where, q = f"{c['id']} {cite(db, b)}", norm(b["quote"])
            if "file" in s:
                if key not in cache:
                    cache[key] = sections((SRC / s["file"]).read_text(encoding="utf-8"))
                if q not in norm(cache[key].get(section_key(b["at"]), "")):
                    errors.append(f"{where}: 발췌본의 해당 조문에 없는 문구")
                continue
            if key not in cache:
                text, v = _law_text(s, as_of)
                head = legalize.law_path(s["law"], s["kind"]).read_text(encoding="utf-8")
                cache[key], used[s["name"]] = (text, head), v["시행"]
            text, head = cache[key]
            jo = section_key(b["at"])
            if q not in norm(legalize.extract_article(text, jo) or ""):
                errors.append(f"{where}: 현행 조문에 없는 문구")
            elif q not in norm(legalize.extract_article(head, jo) or ""):
                warns.append(f"{where}: 최신 공포본(시행 전)에서 문구가 바뀜 — 시행일 확인")
    return errors, warns, used


def cmd_verify(a):
    db = load()
    errors, warns, used = check_quotes(db, a.as_of)
    n = sum(len(c["basis"]) for c in db["checks"])
    print(f"=== 인용문 대조: 항목 {len(db['checks'])}건 · 인용 {n}건 (기준일 {a.as_of}) ===")
    for name, eff in used.items():
        print(f"  [법령] {name}: 시행 {eff}본")
    missing = missing_sources(db)
    for k, s in db["sources"].items():
        if "file" in s and k not in missing:
            print(f"  [{s['layer']}] {s['name']}: {s['version']} 발췌본 (수집 {s['fetched']})")
    for w in warns:
        print("⚠️ " + w)
    skipped = report_missing(db)
    print("※ 고시는 legalize-kr에 없다. 개정 여부는 법령 MCP로 확인하고, 바뀌었으면 발췌본부터 갱신한다.")
    if errors:
        raise SystemExit("\n".join("❌ " + e for e in errors))
    print(f"✅ 인용 {n}건 중 {n - skipped}건 원문과 일치, {skipped}건 미확인" if skipped
          else f"✅ 인용 {n}건 모두 원문과 일치")


def rag_chunks(db: dict, as_of: str) -> list[dict]:
    """RAG 청크: 점검 항목(위치 = TP-번호)과 근거 원문(위치 = 조문·별표·쪽).
    고시·보도자료는 발췌본 전부, 법령은 점검 항목이 인용한 조문만 넣는다. 기준본은 section에 남긴다."""
    out = []

    def add(source, page, section, text):
        for t in rag.chunk(text):
            out.append({"source": source, "page": page, "section": section, "text": t})

    for c in db["checks"]:
        lines = [f"{c['id']} [{c['duty']}] {c['check']}", f"단계: {c['stage']} / 적용: {_when(db, c)}"]
        lines += [f"근거: {cite(db, b)} ({db['sources'][b['src']]['version']}) \"{b['quote']}\"" for b in c["basis"]]
        if c["duty"] != "의무":
            lines.append(f"구분: {db['_meta']['duties'][c['duty']]}")
        if c["isms"]:
            lines.append("인증기준: ISMS-P " + ", ".join(c["isms"]))
        lines.append(f"증적: {c['evidence']}")
        if c.get("note"):
            lines.append(f"유의: {c['note']}")
        # 한 항목은 나누지 않는다(의무/업권기준/권고 구분과 근거가 떨어지면 안 됨)
        out.append({"source": db["_meta"]["title"] + " 항목", "page": c["id"],
                    "section": f"{db['_meta']['title']} > {c['stage']}", "text": "\n".join(lines)})
    missing = missing_sources(db)
    for key, s in db["sources"].items():
        if key in missing:
            continue
        if "file" in s:
            for at, text in sections((SRC / s["file"]).read_text(encoding="utf-8")).items():
                text = re.sub(r"^<!--.*?-->\n?", "", text)
                add(s["name"], at, f"{s['layer']} · {s['name']} ({s['version']})", text)
            continue
        text, v = _law_text(s, as_of)
        cited = {section_key(b["at"]): None for c in db["checks"] for b in c["basis"] if b["src"] == key}
        for jo in cited:
            add(s["name"], jo, f"{s['layer']} · {s['name']} (시행 {v['시행']}본)", legalize.extract_article(text, jo))
    return out


def cmd_index(a):
    db = load()
    errors, _, _ = check_quotes(db, a.as_of)
    if errors:                                # 원문과 어긋난 인용을 지식베이스에 넣지 않는다
        raise SystemExit("\n".join("❌ " + e for e in errors))
    if report_missing(db):
        print("   → 점검 항목의 인용은 넣지만 이 자료들의 원문은 컬렉션에서 빠진다")
    chunks = rag_chunks(db, a.as_of)
    model = rag.DEFAULT_MODEL if rag.dense_available() else None
    # 이 컬렉션은 항상 통째로 다시 만든다. 다른 문서는 여기에 넣지 않는다
    meta = rag.write_collection(COLLECTION, chunks, model)
    print(f"✅ '{COLLECTION}': 점검 항목 {len(db['checks'])}건 + 근거 원문, 청크 {meta['n']}개, 임베딩 {model or '없음'}")


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="IT업무 위탁 제3자 리스크 점검")
    ap.add_argument("--no-sync", action="store_true", help="legalize-kr 최신 여부 확인 생략(verify)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    meta = load()["_meta"]

    def filters(s):
        s.add_argument("--type", type=types_arg, help="위탁 유형(쉼표로 여러 개): "
                       + ", ".join(f"{k}={v}" for k, v in meta["types"].items()))
        s.add_argument("--stage", choices=meta["stages"])
        s.add_argument("--duty", choices=list(meta["duties"]))

    s = sub.add_parser("list", help="점검 항목 목록"); filters(s); s.set_defaults(func=cmd_list)
    s = sub.add_parser("show", help="항목 1건의 근거 원문"); s.add_argument("id"); s.set_defaults(func=cmd_show)
    s = sub.add_parser("export", help="점검표 출력"); filters(s)
    s.add_argument("--format", choices=["csv", "md"], default="csv")
    s.add_argument("-o", "--out"); s.add_argument("--force", action="store_true", help="있는 파일 덮어쓰기")
    s.set_defaults(func=cmd_export)
    s = sub.add_parser("verify", help="인용문을 원문과 대조")
    s.add_argument("--as-of", type=legalize.date_arg, default=legalize.TODAY, metavar="YYYY-MM-DD"); s.set_defaults(func=cmd_verify)
    s = sub.add_parser("index", help="점검 항목·근거 원문을 RAG 컬렉션에 넣기(전체 재생성)")
    s.add_argument("--as-of", type=legalize.date_arg, default=legalize.TODAY, metavar="YYYY-MM-DD"); s.set_defaults(func=cmd_index)

    a = ap.parse_args()
    if a.cmd in ("verify", "index") and not a.no_sync:
        legalize.sync()
    a.func(a)


if __name__ == "__main__":
    main()
