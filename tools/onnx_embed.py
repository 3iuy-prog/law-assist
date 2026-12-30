#!/usr/bin/env python3
"""임베딩 모델을 ONNX로 바꿔 두고 torch 없이 실행한다.

  python tools/onnx_embed.py export [모델]    # 1회. 원본 모델(torch)로 변환하고 결과가 같은지 확인한 뒤 저장
  python tools/onnx_embed.py status

rag.py는 변환본이 있으면 ONNX를 먼저 쓰고, 없거나 실패하면 torch(sentence-transformers)로 넘어간다.
변환본은 data/cache/onnx/에 둔다(모델 크기만큼, KURE-v1은 약 2.3GB). 정밀도를 줄이지 않는다 —
torch로 만든 기존 색인과 그대로 섞어 쓸 수 있어야 하기 때문이다.

실행: onnxruntime, tokenizers, numpy / 변환할 때만: sentence-transformers, onnx, onnxscript
"""
from __future__ import annotations
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

DIR = Path(__file__).resolve().parent.parent / "data" / "cache" / "onnx"
MAX_TOKENS = 512
FORMAT = 1
TOLERANCE = 1e-4  # 같은 문장에 대한 torch와의 최대 성분 차이(정규화된 벡터)
SAMPLES = ["접속기록 보관 기간", "로그", "", " 앞뒤 공백 ", "제29조(안전조치의무) 개인정보처리자는 개인정보가 분실·도난·유출되지 아니하도록 하여야 한다.",
           "password policy & MFA 2.5.4", "| 항 목 | 2.5.4 비밀번호 관리 |\n| - | - |", "정보보호 최고책임자의 지정 및 신고에 관한 사항. " * 60]


def model_dir(model: str) -> Path:
    return DIR / re.sub(r"[^\w.-]+", "--", model)


def available(model: str) -> bool:
    """변환본과 실행 패키지가 있는가. import하지 않고 확인한다."""
    import importlib.util
    try:
        meta = json.loads((model_dir(model) / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (meta.get("model") == model and meta.get("format") == FORMAT
            and all(importlib.util.find_spec(m) for m in ("onnxruntime", "tokenizers", "numpy")))


class OnnxModel:
    """SentenceTransformer.encode와 같은 결과(정규화된 float32 행렬)를 내는 최소 구현."""

    def __init__(self, path: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
        self.tok = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tok.enable_truncation(MAX_TOKENS)
        self.tok.enable_padding(pad_id=self.meta["pad_id"], pad_token=self.meta["pad_token"])
        opt = ort.SessionOptions()
        opt.log_severity_level = 3
        self.sess = ort.InferenceSession(str(path / "model.onnx"), opt, providers=["CPUExecutionProvider"])

    def encode(self, texts: list[str], batch_size: int = 16, show_progress: bool = False):
        import numpy as np
        out = np.empty((len(texts), self.meta["dim"]), dtype=np.float32)
        order = sorted(range(len(texts)), key=lambda i: -len(texts[i]))  # 비슷한 길이끼리 묶어 채움(padding)을 줄인다
        for n in range(0, len(order), batch_size):
            idx = order[n:n + batch_size]
            enc = self.tok.encode_batch([texts[i].strip() if self.meta["strip"] else texts[i] for i in idx])
            out[idx] = self.sess.run(None, {"input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                                            "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64)})[0]
            if show_progress:
                print(f"\r   {min(n + batch_size, len(order))}/{len(order)}", end="", file=sys.stderr, flush=True)
        if show_progress:
            print(file=sys.stderr)
        return out


def load(model: str) -> OnnxModel:
    return OnnxModel(model_dir(model))


def export(model: str) -> None:
    import importlib.util
    import os
    lack = [m for m in ("torch", "sentence_transformers", "onnx", "onnxscript", "onnxruntime") if not importlib.util.find_spec(m)]
    if lack:
        raise SystemExit(f"❌ 변환에 필요한 패키지 없음: {', '.join(lack)}\n   python -m pip install sentence-transformers onnx onnxscript onnxruntime")
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    import gc
    import numpy as np
    import torch
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import rag
    print(f"원본 모델 읽는 중: {model}")
    st = rag.load_torch(model)
    names = [type(m).__name__ for m in st]
    if names != ["Transformer", "Pooling", "Normalize"] or st[1].get_config_dict().get("pooling_mode") not in ("cls", ["cls"], ("cls",)) \
            and not st[1].get_config_dict().get("pooling_mode_cls_token"):
        raise SystemExit(f"❌ 지원하지 않는 구조({names}) — 첫 토큰(CLS) 풀링 + 정규화 모델만 변환한다")
    want = st.encode(SAMPLES, normalize_embeddings=True, convert_to_numpy=True)
    tok = st.tokenizer

    class Wrap(torch.nn.Module):
        def __init__(self, body):
            super().__init__()
            self.body = body

        def forward(self, input_ids, attention_mask):
            h = self.body(input_ids=input_ids, attention_mask=attention_mask).last_hidden_state[:, 0]
            return torch.nn.functional.normalize(h, p=2, dim=1)

    final, tmp = model_dir(model), model_dir(model).with_name(model_dir(model).name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)  # 지난번에 중단된 변환의 흔적(이 도구가 만든 폴더)
    tmp.mkdir(parents=True)
    try:
        print("ONNX로 변환 중 (몇 분 걸릴 수 있음)")
        wrap = Wrap(st[0].auto_model).eval()
        ids = torch.randint(5, 1000, (2, 24))
        batch, seq = torch.export.Dim("batch"), torch.export.Dim("seq", max=MAX_TOKENS)
        with torch.no_grad():
            torch.onnx.export(wrap, (ids, torch.ones_like(ids)), str(tmp / "model.onnx"), dynamo=True, external_data=True,
                              input_names=["input_ids", "attention_mask"], output_names=["sentence_vector"],
                              dynamic_shapes={"input_ids": {0: batch, 1: seq}, "attention_mask": {0: batch, 1: seq}})
        tok.backend_tokenizer.save(str(tmp / "tokenizer.json"))
        meta = {"format": FORMAT, "model": model, "dim": int(want.shape[1]), "pad_id": tok.pad_token_id, "pad_token": tok.pad_token, "strip": True}
        del wrap, st
        gc.collect()
        print("torch 결과와 비교 중")
        best = None
        for strip in (True, False):  # sentence-transformers가 앞뒤 공백을 떼는지는 판본마다 다르다
            (tmp / "meta.json").write_text(json.dumps({**meta, "strip": strip}, ensure_ascii=False), encoding="utf-8")
            m = OnnxModel(tmp)
            diff = float(np.abs(m.encode(SAMPLES, batch_size=3) - want).max())
            del m
            gc.collect()
            if best is None or diff < best[0]:
                best = (diff, strip)
            if diff <= TOLERANCE:
                break
        if best[0] > TOLERANCE:
            raise SystemExit(f"❌ torch와 결과가 다름(최대 차이 {best[0]:.2e} > {TOLERANCE:.0e}) — 저장하지 않음")
        shutil.rmtree(final, ignore_errors=True)
        tmp.replace(final)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    size = sum(f.stat().st_size for f in final.iterdir()) / 1e9
    print(f"✅ 저장: {final} ({size:.1f}GB, torch와 최대 차이 {best[0]:.1e})")


def main() -> None:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import embed_server
    import rag
    ap = argparse.ArgumentParser(description="임베딩 모델의 ONNX 변환")
    ap.add_argument("action", choices=["export", "status"])
    ap.add_argument("model", nargs="?", default=rag.DEFAULT_MODEL)
    a = ap.parse_args()
    if a.action == "status":
        print(f"{a.model}: " + (f"ONNX 사용 가능 ({model_dir(a.model)})" if available(a.model) else "ONNX 변환본 없음 → torch 사용"))
        return
    embed_server.stop_all()  # 켜 둔 모델이 파일을 잡고 있으면 바꿀 수 없고, 다음 검색부터 새 변환본을 써야 한다
    export(a.model)


if __name__ == "__main__":
    main()
