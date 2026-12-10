"""独立声纹服务：注册 / 比对 / 删除，默认 127.0.0.1:8766。

- 以 voiceprint_ref 为向量主键，不接收 elder_id；
- 默认 fixed 后端（sha256 派生 192 维），只验证链路与阈值；
- 指定 --model 且安装 audio extra 时启用 CAMPPlus，启动即预热；
- 向量只存内存，72 h TTL，不落盘。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import logging
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

LOG = logging.getLogger("voiceprint")

DIM = 192
# 真机实测：同人 0.60–0.78、异人 0.47–0.48，地板取 0.55，低于此直接返回 null
MIN_SIMILARITY = 0.55
MIN_PCM_BYTES = 48000
MAX_PCM_BYTES = 16 * 1024 * 1024
DEFAULT_TTL_S = 72 * 3600
MODEL_FIXED = "fixed-sha256-192"
MODEL_CAMPLUS = "campplus-zh-cn-16k"


class EmbeddingBackend(Protocol):
    model_version: str

    def embed(self, pcm: bytes) -> list[float]: ...


class EnrollIn(BaseModel):
    pcm_b64: str = Field(min_length=1)
    voiceprint_ref: str = Field(pattern=r"^vpr_[0-9a-f]{24}$")


class Candidate(BaseModel):
    token: str = Field(pattern=r"^cnd_[0-9a-f]{24}$")
    voiceprint_ref: str = Field(pattern=r"^vpr_[0-9a-f]{24}$")


class MatchIn(BaseModel):
    pcm_b64: str = Field(min_length=1)
    candidates: list[Candidate] = Field(min_length=1, max_length=8)


class MatchOut(BaseModel):
    candidate_token: str
    similarity: float
    model_version: str


class FixedBackend:
    """无模型后端：同字节同向量，异音频近似正交。"""

    model_version = MODEL_FIXED

    def embed(self, pcm: bytes) -> list[float]:
        digest = hashlib.sha256(pcm).digest()
        vector: list[float] = []
        while len(vector) < DIM:
            digest = hashlib.sha256(digest).digest()
            vector.extend(byte / 127.5 - 1.0 for byte in digest)
        return vector[:DIM]


class CampPlusBackend:
    """CAMPPlus ONNX；依赖与权重只在语音侧，companion 不加载。"""

    model_version = MODEL_CAMPLUS

    def __init__(self, model_path: Path) -> None:
        import importlib

        sherpa = importlib.import_module("sherpa_onnx")
        config = sherpa.SpeakerEmbeddingExtractorConfig(model=str(model_path), num_threads=1)
        self._extractor = sherpa.SpeakerEmbeddingExtractor(config)

    def embed(self, pcm: bytes) -> list[float]:
        import importlib

        numpy = importlib.import_module("numpy")
        samples = numpy.frombuffer(pcm, dtype="<i2").astype("float32") / 32768.0
        stream = self._extractor.create_stream()
        stream.accept_waveform(16000, samples)
        stream.input_finished()
        return [float(value) for value in self._extractor.compute(stream)]


def build_backend(model_path: str) -> EmbeddingBackend:
    """模型缺失或预热失败时回落 fixed，保证服务可启动。"""
    if not model_path:
        return FixedBackend()
    path = Path(model_path)
    if not path.is_file():
        LOG.warning("声纹模型不存在，回落 fixed：%s", path)
        return FixedBackend()
    try:
        backend = CampPlusBackend(path)
        backend.embed(b"\x00\x00" * 24000)
        return backend
    except Exception:
        LOG.warning("CAMPPlus 初始化/预热失败，回落 fixed", exc_info=True)
        return FixedBackend()


def _decode_pcm(pcm_b64: str) -> bytes:
    try:
        pcm = base64.b64decode(pcm_b64, validate=True)
    except ValueError as exc:
        raise HTTPException(422, "PCM_BASE64_INVALID") from exc
    if not MIN_PCM_BYTES <= len(pcm) <= MAX_PCM_BYTES:
        raise HTTPException(422, "PCM_LENGTH_INVALID")
    if len(pcm) % 2:
        raise HTTPException(422, "PCM_ALIGNMENT_INVALID")
    return pcm


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def _cosine(left: list[float], right: list[float]) -> float:
    return max(-1.0, min(1.0, sum(a * b for a, b in zip(left, right, strict=True))))


def _mask(value: str) -> str:
    return value[:6] + "…" if len(value) > 6 else value


@dataclass
class _Entry:
    vector: list[float]
    created_at: float


@dataclass
class VectorStore:
    ttl_s: float = DEFAULT_TTL_S
    _items: dict[str, _Entry] = field(default_factory=dict)

    def put(self, ref: str, vector: list[float]) -> None:
        self._items[ref] = _Entry(vector, time.monotonic())

    def best(self, vector: list[float], candidates: list[Candidate]) -> tuple[str, float] | None:
        best: tuple[str, float] | None = None
        for candidate in candidates:
            entry = self._items.get(candidate.voiceprint_ref)
            if entry is None:
                continue
            score = _cosine(vector, entry.vector)
            if best is None or score > best[1]:
                best = (candidate.token, score)
        return best

    def delete(self, ref: str) -> bool:
        return self._items.pop(ref, None) is not None

    def prune(self) -> None:
        now = time.monotonic()
        expired = [key for key, entry in self._items.items() if now - entry.created_at > self.ttl_s]
        for key in expired:
            self._items.pop(key, None)


def create_app(token: str, backend: EmbeddingBackend | None = None) -> FastAPI:
    app = FastAPI(title="voiceprint-service")
    active = backend or FixedBackend()
    store = VectorStore()

    def check(authorization: str | None) -> None:
        if not token:
            raise HTTPException(503, "VOICEPRINT_DISABLED")
        if authorization != f"Bearer {token}":
            raise HTTPException(401, "UNAUTHORIZED")

    @app.get("/health")
    async def health() -> dict[str, str]:
        # 只回 status，便于门禁做严格相等判断；模型版本见 enroll/match 响应
        return {"status": "ok"}

    @app.post("/internal/speaker/enroll")
    async def enroll(
        body: EnrollIn, authorization: str | None = Header(default=None)
    ) -> dict[str, object]:
        check(authorization)
        vector = _normalize(active.embed(_decode_pcm(body.pcm_b64)))
        store.put(body.voiceprint_ref, vector)
        LOG.info("声纹注册 ref=%s model=%s", _mask(body.voiceprint_ref), active.model_version)
        return {"enrolled": True, "model_version": active.model_version}

    @app.post("/internal/speaker/match", response_model=MatchOut | None)
    async def match(
        body: MatchIn, authorization: str | None = Header(default=None)
    ) -> MatchOut | None:
        check(authorization)
        store.prune()
        vector = _normalize(active.embed(_decode_pcm(body.pcm_b64)))
        best = store.best(vector, body.candidates)
        if best is None:
            return None
        candidate_token, score = best
        LOG.info("声纹比对 token=%s score=%.4f", _mask(candidate_token), score)
        if score < MIN_SIMILARITY:
            return None
        return MatchOut(
            candidate_token=candidate_token,
            similarity=round(score, 4),
            model_version=active.model_version,
        )

    @app.delete("/internal/speaker/{voiceprint_ref}")
    async def delete(
        voiceprint_ref: str, authorization: str | None = Header(default=None)
    ) -> dict[str, bool]:
        check(authorization)
        return {"deleted": store.delete(voiceprint_ref)}

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="声纹注册/比对服务（独立进程）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--model", default=os.getenv("VOICEPRINT_MODEL_PATH", ""))
    parser.add_argument("--token", default=os.getenv("VOICEPRINT_INTERNAL_TOKEN", ""))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if not args.token:
        raise SystemExit("缺少 VOICEPRINT_INTERNAL_TOKEN，拒绝匿名启动")
    import uvicorn

    uvicorn.run(
        create_app(args.token, build_backend(args.model)),
        host=args.host,
        port=args.port,
    )


if __name__ == "__main__":
    main()
