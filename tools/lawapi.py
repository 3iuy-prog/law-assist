#!/usr/bin/env python3
"""법제처 국가법령정보 공동활용 API — 개정본 하나의 별표와 (고시) 부칙.

인증키는 환경변수 LAW_OC 또는 저장소의 .env(LAW_OC=…)에서 읽는다. 키는 URL에 들어가므로 오류 문구에 URL을 싣지 않는다.
받은 응답은 data/cache/lawapi/에 두고 다시 쓴다(개정본은 바뀌지 않는다. 새로 받으려면 파일을 지운다).
"""
from __future__ import annotations
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "cache" / "lawapi"
URL = "https://www.law.go.kr/DRF/lawService.do"
TIMEOUT_SEC = 30
SPEC = {"law": ("MST", "법령", "기본정보", "공포일자"), "admrul": ("ID", "AdmRulService", "행정규칙기본정보", "발령일자")}


class ApiError(Exception):
    pass


def api_key() -> str:
    if os.environ.get("LAW_OC"):
        return os.environ["LAW_OC"]
    env = ROOT / ".env"
    m = re.search(r"^\s*(?:export\s+)?LAW_OC\s*=\s*[\"']?([^\"'\s#]+)", env.read_text(encoding="utf-8"), re.M) if env.exists() else None
    if not m:
        raise ApiError("법제처 API 인증키(LAW_OC) 없음 — README의 STEP 3 참고")
    return m.group(1)


def fetch(target: str, serial: str, date: str) -> dict:
    """개정본 1개의 원문. date(YYYY-MM-DD)가 응답의 공포·발령일과 다르면 다른 판본이므로 쓰지 않는다."""
    param, root, info, day = SPEC[target]
    if not re.fullmatch(r"\d+", serial):
        raise ApiError(f"일련번호 형식 오류: {serial!r}")
    cached = CACHE / f"{target}_{serial}.json"
    try:
        body = json.loads(cached.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        q = urllib.parse.urlencode({"OC": api_key(), "target": target, "type": "JSON", param: serial})
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{URL}?{q}", headers={"User-Agent": "kr-compliance-ai"}),
                                        timeout=TIMEOUT_SEC) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise ApiError(f"법제처 API 오류(HTTP {e.code})") from None
        except (OSError, ValueError):  # 연결 실패·시간 초과·JSON 아님(키 오류면 안내 페이지가 온다)
            raise ApiError("법제처 API 응답을 받지 못함(연결 또는 인증키 확인)") from None
        if not isinstance(body, dict) or root not in body:
            raise ApiError("법제처 API가 원문을 주지 않음(인증키 또는 일련번호 확인)")
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_name(f"{cached.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cached)
    doc = body[root]
    got = str(doc.get(info, {}).get(day, ""))
    if got != date.replace("-", ""):
        raise ApiError(f"API 판본의 {day}({got})가 {date}와 다름")
    return doc


def _flat(x) -> str:
    return "\n".join(_flat(i) for i in x) if isinstance(x, list) else str(x or "")


def _list(x) -> list:
    return x if isinstance(x, list) else [x] if x else []


def annexes(doc: dict) -> dict[tuple[str, str], tuple[str, str]]:
    """{(별표|서식|…, '1의2'): (제목, 본문)}. 파일로만 있는 별표는 본문이 비어 있다."""
    out = {}
    for u in _list((doc.get("별표") or {}).get("별표단위")):
        no, sub = int(u.get("별표번호") or 0), int(u.get("별표가지번호") or 0)
        key = (str(u.get("별표구분") or "별표"), f"{no}" + (f"의{sub}" if sub else ""))
        title = re.sub(r"\s+", " ", re.sub(r"<[^<>]*\d{4}\.[^<>]*>", "", _flat(u.get("별표제목")))).strip()
        out[key] = (title, _flat(u.get("별표내용")))
    return out


def addenda(doc: dict) -> str:
    """고시 부칙 전체를 legalize-kr과 같은 모양('## 부칙' 아래 '부칙 <제N호, 날짜>' 덩어리)으로."""
    blocks = []
    for text in _list((doc.get("부칙") or {}).get("부칙내용")):
        text = _flat(text).strip()
        text = re.sub(r"^(부\s*칙[^\n<]*<[^>\n]*>)\s*", lambda m: re.sub(r"^부\s*칙", "부칙", m.group(1)) + "\n\n", text)
        # 원문이 줄바꿈 없이 이어져 있다: "…시행한다.제2조(경과조치) …"
        blocks.append(re.sub(r"(?<=[.\]>)])\s*(?=제\d+조(?:의\d+)?\s*\([^)]*\))", "\n\n", text))
    return "## 부칙\n\n" + "\n\n".join(blocks) + "\n" if blocks else ""
