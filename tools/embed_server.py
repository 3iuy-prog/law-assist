#!/usr/bin/env python3
"""임베딩 모델을 메모리에 둔 채 질의 임베딩만 해 주는 로컬 상주 프로세스.

rag.py search가 필요할 때 자동으로 켜고, RAG_SERVER_IDLE분(기본 15) 동안 쓰지 않으면 스스로 꺼진다.
호출마다 모델을 다시 읽는 시간(ONNX 약 2초, torch 약 10초)을 없앤다. 표준 라이브러리 소켓만 쓴다.

- 127.0.0.1에서만 듣고, 실행할 때마다 새로 만든 토큰을 확인한다(data/cache/embed_server/*.json).
- 켜지 못하거나 응답이 없으면 encode()가 None을 돌려주고, rag.py는 예전처럼 직접 모델을 읽는다.
- 끄기: python tools/rag.py server stop   /   쓰지 않기: 환경변수 RAG_SERVER=off
"""
from __future__ import annotations
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

STATE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache" / "embed_server"
START_TIMEOUT_SEC = 90
REPLY_TIMEOUT_SEC = 60
MAX_REQUEST = 1 << 20


def enabled() -> bool:
    return os.environ.get("RAG_SERVER", "").lower() not in ("off", "0", "no", "false")


def idle_seconds() -> float:
    try:
        return max(0.1, float(os.environ.get("RAG_SERVER_IDLE", "15"))) * 60
    except ValueError:
        return 15 * 60


def _state(model: str) -> Path:
    return STATE_DIR / (hashlib.sha256(model.encode()).hexdigest()[:12] + ".json")


def _version() -> str:
    """도구가 바뀌면 옛 코드로 도는 프로세스를 쓰지 않는다."""
    here = Path(__file__).resolve().parent
    return hashlib.sha256(b"".join((here / f).read_bytes() for f in ("embed_server.py", "rag.py", "onnx_embed.py"))
                          + os.environ.get("RAG_EMBED_BACKEND", "auto").lower().encode()).hexdigest()[:12]


def _read_state(path: Path) -> dict | None:
    try:
        s = json.loads(path.read_text(encoding="utf-8"))
        return s if {"port", "token", "pid", "version", "model"} <= s.keys() else None
    except (OSError, ValueError, AttributeError):
        return None


def _drop_state(path: Path, token: str) -> None:
    """내가 본 그 프로세스의 상태 파일일 때만 지운다(그사이 새로 켜진 것은 두고)."""
    s = _read_state(path)
    if s and s["token"] == token:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


# ---------- 클라이언트 ----------
def _ask(state: dict, timeout: float, **req) -> tuple[dict, bytes]:
    with socket.create_connection(("127.0.0.1", state["port"]), timeout=1) as c:  # 같은 PC라 1초면 충분(윈도우는 닫힌 포트에 2초를 쓴다)
        c.settimeout(timeout)
        c.sendall(json.dumps({"token": state["token"], **req}).encode() + b"\n")
        with c.makefile("rb") as f:
            head = json.loads(f.readline(65536))
            if not head.get("ok"):
                raise ValueError(head.get("error", "거부됨"))
            size = int(head.get("bytes", 0))
            body = f.read(size)
    if len(body) != size:
        raise ValueError("응답이 잘림")
    return head, body


def _start(model: str) -> subprocess.Popen:
    kw: dict = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    with open(STATE_DIR / "server.log", "wb") as log:
        return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), model], stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, close_fds=True, cwd=str(Path.home()), **kw)


def _warn_if_torch(s: dict, model: str) -> None:
    """변환본이 있는데도 torch로 켜졌으면 알린다(자세한 오류는 그 프로세스의 로그에만 남는다)."""
    import onnx_embed
    if s.get("backend") == "torch" and os.environ.get("RAG_EMBED_BACKEND", "auto").lower() == "auto" and onnx_embed.available(model):
        print(f"⚠️ ONNX 모델을 쓸 수 없어 torch로 켰습니다(느리고 메모리를 더 씀). 원인: {STATE_DIR / 'server.log'}\n"
              f"   다시 변환: python tools/onnx_embed.py export {model}", file=sys.stderr)


def _ensure(model: str) -> dict | None:
    """켜져 있는 프로세스의 상태. 없으면 켜고 준비될 때까지 기다린다. 못 켜면 None."""
    path = _state(model)
    s = _read_state(path)
    if s and s["version"] == _version():
        return s
    if s:
        _stop(path, s)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    try:
        if time.time() - lock.stat().st_mtime > START_TIMEOUT_SEC:
            lock.unlink()  # 켜다가 죽은 흔적
    except OSError:
        pass
    proc = None
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
        mine = True
    except OSError:
        mine = False  # 다른 검색이 켜는 중 — 두 개를 띄우지 않고 기다린다
    try:
        if mine:
            print("⏳ 임베딩 모델을 켜는 중 (다음 검색부터는 바로 됩니다)", file=sys.stderr)
            proc = _start(model)
        end = time.time() + START_TIMEOUT_SEC
        while time.time() < end:
            s = _read_state(path)
            if s and s["version"] == _version():
                if mine:
                    _warn_if_torch(s, model)
                return s
            if (proc and proc.poll() is not None) or (not mine and not lock.exists()):
                return None
            time.sleep(0.1)
        if proc:
            proc.kill()
        return None
    finally:
        if mine:
            lock.unlink(missing_ok=True)


def encode(texts: list[str], model: str):
    """질의 임베딩 행렬. 상주 프로세스를 쓸 수 없으면 None."""
    if not enabled():
        return None
    import numpy as np
    for _ in range(2):  # 상태 파일만 남고 프로세스가 죽었으면 한 번 새로 켠다
        try:
            s = _ensure(model)
        except OSError:
            return None
        if s is None:
            return None
        try:
            head, body = _ask(s, REPLY_TIMEOUT_SEC, texts=texts)
            return np.frombuffer(body, dtype=np.float32).reshape(head["shape"])
        except (OSError, ValueError, KeyError):
            _stop(_state(model), s)  # 살아 있는데 답을 못 하는 것이면 끄고, 죽었으면 상태 파일만 지운다
    return None


def _stop(path: Path, s: dict) -> bool:
    try:
        _ask(s, 5, cmd="stop")
        ok = True
    except (OSError, ValueError):
        ok = False
    _drop_state(path, s["token"])
    return ok


def running() -> list[tuple[Path, dict, dict]]:
    out = []
    for path in sorted(STATE_DIR.glob("*.json")) if STATE_DIR.exists() else []:
        s = _read_state(path)
        if not s:
            continue
        try:
            out.append((path, s, _ask(s, 5, cmd="ping")[0]))
        except (OSError, ValueError):
            _drop_state(path, s["token"])
    return out


def stop_all() -> int:
    return sum(_stop(path, s) for path, s, _ in running())


# ---------- 상주 프로세스 ----------
def serve(model: str, encoder, backend: str = "") -> None:
    path, token, idle = _state(model), secrets.token_hex(32), idle_seconds()
    started, count = time.time(), 0
    with socket.create_server(("127.0.0.1", 0)) as srv:
        srv.settimeout(idle)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        with open(os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump({"port": srv.getsockname()[1], "token": token, "pid": os.getpid(), "version": _version(), "model": model, "backend": backend}, f)
        os.replace(tmp, path)
        try:
            deadline = time.monotonic() + idle
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                srv.settimeout(left)
                try:
                    c, _ = srv.accept()
                except (socket.timeout, TimeoutError):
                    return
                with c:
                    try:
                        c.settimeout(10)
                        with c.makefile("rb") as f:
                            req = json.loads(f.readline(MAX_REQUEST))
                        if not hmac.compare_digest(str(req.get("token", "")).encode(), token.encode()):
                            c.sendall(b'{"ok": false, "error": "token"}\n')
                            continue  # 모르는 접속은 꺼질 시각을 늦추지 않는다
                        if req.get("cmd") == "stop":
                            c.sendall(b'{"ok": true}\n')
                            return
                        if req.get("cmd") == "ping":
                            c.sendall(json.dumps({"ok": True, "uptime": time.time() - started, "count": count,
                                                  "left": deadline - time.monotonic()}).encode() + b"\n")
                            continue
                        emb = encoder(req["texts"])
                        body = emb.tobytes()
                        c.sendall(json.dumps({"ok": True, "shape": list(emb.shape), "bytes": len(body)}).encode() + b"\n" + body)
                        count += 1
                        deadline = time.monotonic() + idle
                    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                        print(type(e).__name__, file=sys.stderr, flush=True)  # 질의 내용은 남기지 않는다
        finally:
            _drop_state(path, token)


def main() -> None:
    model = sys.argv[1]
    os.environ["HF_HUB_OFFLINE"] = "1"  # 모델이 없으면 여기서 몰래 받지 않고 실패한다 → rag.py가 안내하며 받는다
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import rag
    rag.dense_encode(["준비"], model)
    serve(model, lambda texts: rag.dense_encode(texts, model), rag.backend_name(model))


if __name__ == "__main__":
    main()
