"""声纹判定、稳定伪名与一次性候选注册表。

语音服务只接触 candidate_token 与 voiceprint_ref；elder_id 只留在 companion。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Literal

# 真机实测（GitHub CAMPPlus，2 位长者真人录音，6 s 窗口）：
# 同人 0.700 / 0.779；异人 0.528 / 0.674（其中一段有明显底噪，区分度被压缩）。
# 原 0.90/0.85/0.80 是规格假设值，真机同人也达不到，改为按实测留余量：
# verified ≥0.75，confirm 0.70–0.75，candidate 0.65–0.70，其余 generic。
LOCK_SIMILARITY = 0.75
CONFIRM_SIMILARITY = 0.70
CANDIDATE_SIMILARITY = 0.65
MAX_CANDIDATES = 8

IdentityMode = Literal["verified", "confirm", "candidate", "generic"]


@dataclass(frozen=True)
class SpeakerMatch:
    candidate_token: str
    similarity: float
    model_version: str = "unknown"

    def __post_init__(self) -> None:
        if not 0.0 <= self.similarity <= 1.0:
            raise ValueError("similarity 必须在 0–1 之间")


@dataclass(frozen=True)
class IdentityDecision:
    """candidate 档不携带 elder_id，避免下游误用个人数据。"""

    mode: IdentityMode
    elder_id: str | None
    confidence: float
    reason: str


def derive_voiceprint_ref(secret: str, elder_id: str) -> str:
    """稳定伪名：vpr_ + HMAC-SHA256(secret, elder_id)[:24]；密钥为空拒绝。"""
    if not secret:
        raise ValueError("VOICEPRINT_REF_SECRET 未配置")
    digest = hmac.new(secret.encode("utf-8"), elder_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"vpr_{digest[:24]}"


def decide_identity(match: SpeakerMatch | None, tokens: dict[str, str]) -> IdentityDecision:
    """四档回退；未知 token 与低置信一律 generic。"""
    if match is None:
        return IdentityDecision("generic", None, 0.0, "no_match")
    elder_id = tokens.get(match.candidate_token)
    if elder_id is None:
        return IdentityDecision("generic", None, match.similarity, "unknown_token")
    if match.similarity >= LOCK_SIMILARITY:
        return IdentityDecision("verified", elder_id, match.similarity, "lock")
    if match.similarity >= CONFIRM_SIMILARITY:
        return IdentityDecision("confirm", elder_id, match.similarity, "confirm")
    if match.similarity >= CANDIDATE_SIMILARITY:
        return IdentityDecision("candidate", None, match.similarity, "candidate_only")
    return IdentityDecision("generic", None, match.similarity, "below_threshold")


class CandidateRegistry:
    """会话内 token ↔ elder_id 映射；token 一次性、不可推导身份。"""

    def __init__(self, limit: int = MAX_CANDIDATES) -> None:
        self._limit = limit
        self._by_token: dict[str, str] = {}
        self._by_elder: dict[str, str] = {}

    def issue(self, elder_id: str) -> str:
        existing = self._by_elder.get(elder_id)
        if existing is not None:
            return existing
        if len(self._by_token) >= self._limit:
            raise ValueError("candidate_limit")
        token = f"cnd_{secrets.token_hex(12)}"
        self._by_token[token] = elder_id
        self._by_elder[elder_id] = token
        return token

    def resolve(self, token: str) -> str | None:
        return self._by_token.get(token)

    def mapping(self) -> dict[str, str]:
        return dict(self._by_token)

    def clear(self) -> None:
        self._by_token.clear()
        self._by_elder.clear()
