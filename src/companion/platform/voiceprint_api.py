"""`POST/DELETE /platform/voiceprints` 的编排层（成员 1 域）。

顺序是成员 4 定的，别改：

1. **先** 8766 `enroll`（`voiceprint_ref` 由 HMAC 派生、同一长者恒定，覆盖写）；
   8766 失败 → 503，库里什么都不留（护工重录一次即可，干净）。
2. **再** 写库（撤销旧行 → 插新行 → 插审计，同事务）。
   写库 409（并发输家）**不做补偿删除**：ref 恒定，8766 里那条向量只可能属于同一长者，
   赢家的有效记录就是它的同意依据，删了反而误伤。
3. **撤销**：库事务提交后再回调 8766 DELETE。撤销事实优先，擦除失败只记日志、
   回 `vector_deleted=false`，不回滚也不报错。

`elder_id` 只从授权层取：设备身份一律用 `AuthContext.elder_id`（body 里的值忽略），
护工必须显式传且已在资源级校验过楼栋权限（`authorizer.authorize`）。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError
from companion.platform.idempotency import IdempotencyStore, request_hash
from companion.platform.speaker_port import SpeakerPort
from companion.voice.speaker import derive_voiceprint_ref

LOG = logging.getLogger(__name__)

MIN_SAMPLE_BYTES = 48_000  # 1.5 秒 16k/16bit：与 8766 的 MIN_PCM_BYTES 对齐
MAX_SAMPLE_BYTES = 16 << 20  # 16 MiB：与 8766 的 MAX 对齐
DEFAULT_TTL = timedelta(days=365)
"""库里的有效期只是镜像，不是真相。

语音侧（成员 4）自 B 方案裁决（2026-12-15）起把向量存 Redis（语音侧专用键空间
vpr:，AOF 持久化、重启不丢），TTL 365 天与本字段互为镜像；`voiceprint_ref` 由
`vpr_ + HMAC(secret, elder_id)[:24]` 派生、同一长者恒定，重注册在同一个 ref 上覆盖写。
所以库里的 TTL 按年记：写 72 小时会让每条记录第二天就"过期"，护工天天重录。
真正让声纹失效的是 `revoke`（软删除 + 8766 DELETE → Redis DEL），不是这个字段。
（历史注：旧文档曾称"#79 起向量长期落盘"，与当时内存 72h 实现不符，本次一并修正。）
"""

_ENROLL_OP = "voiceprints.enroll"


class VoiceprintStore(Protocol):
    """声纹元数据存储：真库 `SqlVoiceprintRegistry` 与内存实现同合同。"""

    async def enroll(
        self,
        *,
        elder_id: str,
        actor_id: str,
        actor_role: str,
        method: str,
        note: str | None = None,
        ttl: timedelta = DEFAULT_TTL,
    ) -> dict[str, Any]: ...

    async def revoke(
        self,
        *,
        elder_id: str,
        actor_id: str,
        actor_role: str,
        method: str,
        note: str | None = None,
    ) -> datetime: ...

    async def clear_vector_pending(self, elder_id: str) -> None:
        """向量擦除成功后清待办标记；失败就留着给巡检补删。"""
        ...


@dataclass
class _Active:
    elder_id: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None


@dataclass
class InMemoryVoiceprintStore:
    """单进程实现：给 `platform_store=memory` 与测试用，规则与真库一致。"""

    _active: dict[str, _Active] = field(default_factory=dict)
    _consents: list[dict[str, Any]] = field(default_factory=list)
    # 撤销后待擦除的 elder_id：擦除成功即清，失败留账（与真库 vector_delete_pending 同义）
    _pending_erase: set[str] = field(default_factory=set)

    async def enroll(
        self,
        *,
        elder_id: str,
        actor_id: str,
        actor_role: str,
        method: str,
        note: str | None = None,
        ttl: timedelta = DEFAULT_TTL,
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        previous = self._active.get(elder_id)
        revoked_previous = previous is not None and previous.revoked_at is None
        if previous is not None and revoked_previous:
            previous.revoked_at = now
        self._active[elder_id] = _Active(elder_id=elder_id, created_at=now, expires_at=now + ttl)
        consent = {
            "consent_id": f"vpc_{secrets.token_hex(12)}",
            "elder_id": elder_id,
            "actor_id": actor_id,
            "actor_role": actor_role,
            "action": "enroll",
            "method": method,
            "note": note,
            "created_at": now,
        }
        self._consents.append(consent)
        return {
            "elder_id": elder_id,
            "consent_id": consent["consent_id"],
            "revoked_previous": revoked_previous,
            "created_at": now,
            "expires_at": now + ttl,
        }

    async def revoke(
        self,
        *,
        elder_id: str,
        actor_id: str,
        actor_role: str,
        method: str,
        note: str | None = None,
    ) -> datetime:
        now = datetime.now(UTC)
        active = self._active.get(elder_id)
        if active is None or active.revoked_at is not None:
            raise ContractError(404, "VOICEPRINT_NOT_FOUND", "该长者没有有效声纹。")
        active.revoked_at = now
        self._pending_erase.add(elder_id)
        self._consents.append(
            {
                "consent_id": f"vpc_{secrets.token_hex(12)}",
                "elder_id": elder_id,
                "actor_id": actor_id,
                "actor_role": actor_role,
                "action": "revoke",
                "method": method,
                "note": note,
                "created_at": now,
            }
        )
        return now

    async def clear_vector_pending(self, elder_id: str) -> None:
        self._pending_erase.discard(elder_id)

    async def active(self, elder_id: str) -> dict[str, Any] | None:
        """内存版与真库同义：被撤销或过期都算没有。"""
        active = self._active.get(elder_id)
        if active is None or active.revoked_at is not None:
            return None
        if active.expires_at <= datetime.now(UTC):
            return None
        return {
            "elder_id": elder_id,
            "created_at": active.created_at,
            "expires_at": active.expires_at,
        }

    def pending_erase(self) -> frozenset[str]:
        """测试用：还没擦干净的 elder_id。"""
        return frozenset(self._pending_erase)

    def consents(self, elder_id: str) -> list[dict[str, Any]]:
        """测试用：按时间倒序取审计行。"""
        rows = [row for row in self._consents if row["elder_id"] == elder_id]
        return sorted(rows, key=lambda row: row["created_at"], reverse=True)


class VoiceprintService:
    """两个端点的全部业务规则；不碰 HTTP，也不碰 SQL 细节。"""

    def __init__(
        self,
        store: VoiceprintStore,
        speaker: SpeakerPort,
        secret: str,
        idempotency: IdempotencyStore,
    ) -> None:
        self._store = store
        self._speaker = speaker
        self._secret = secret
        self._idem = idempotency

    # ---------- 对外操作 ----------

    async def enroll(
        self,
        *,
        actor: AuthContext,
        elder_id: str | None,
        pcm_b64: str,
        sample_ms: int,
        method: str,
        note: str | None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        target = self._resolve_elder(actor, elder_id)
        pcm = self._validate_sample(pcm_b64)
        payload = {
            "elder_id": target,
            "pcm_sha256": hashlib.sha256(pcm).hexdigest(),
            "sample_ms": sample_ms,
            "method": method,
            "note": note,
        }
        digest = request_hash(payload)
        replayed = await self._idem.replay(_ENROLL_OP, actor.actor_id, idempotency_key, digest)
        if replayed is not None:
            LOG.info("声纹注册幂等回放 actor=%s", actor.actor_id[:6])
            return replayed

        ref = self._ref_for(target)
        enrolled = await self._speaker.enroll(ref, base64.b64encode(pcm).decode("ascii"))
        record = await self._store.enroll(
            elder_id=target,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            method=method,
            note=note,
        )
        created_at = record["created_at"]
        created_at_value = (
            created_at.isoformat() if isinstance(created_at, datetime) else created_at
        )
        result = {
            "elder_id": target,
            "voiceprint_ref": ref,
            "revoked_previous": bool(record["revoked_previous"]),
            "model_version": str(enrolled.get("model_version") or "unknown"),
            "consent_id": str(record["consent_id"]),
            "created_at": created_at_value,
        }
        await self._idem.remember(_ENROLL_OP, actor.actor_id, idempotency_key, digest, result)
        return result

    async def revoke(
        self,
        *,
        actor: AuthContext,
        elder_id: str | None,
        method: str,
        note: str | None,
    ) -> dict[str, Any]:
        target = self._resolve_elder(actor, elder_id)
        revoked_at = await self._store.revoke(
            elder_id=target,
            actor_id=actor.actor_id,
            actor_role=actor.role,
            method=method,
            note=note,
        )
        # 撤销已提交，擦除是副作用：失败只降级 vector_deleted，不动撤销事实，
        # 并把「待擦除」留在库里（vector_delete_pending），别只写一行日志就丢账
        vector_deleted = await self._speaker.delete(self._ref_for(target))
        if not vector_deleted:
            LOG.warning("撤销已生效但向量未擦除，待巡检补删 elder=%s", target[:6])
        else:
            await self._store.clear_vector_pending(target)
        return {"revoked_at": revoked_at, "vector_deleted": bool(vector_deleted)}

    # ---------- 规则 ----------

    def _resolve_elder(self, actor: AuthContext, elder_id: str | None) -> str:
        if actor.role == "device":
            # 设备端只认服务端上下文：body 里的 elder_id 一律忽略，避免被伪造成别人
            if actor.identity_mode != "verified" or not actor.elder_id:
                raise ContractError(403, "VOICEPRINT_FORBIDDEN", "设备尚未识别本人，不能操作声纹。")
            if elder_id is not None and elder_id != actor.elder_id:
                LOG.warning(
                    "忽略设备传入的 elder_id（与上下文不一致）device=%s", actor.actor_id[:6]
                )
            return actor.elder_id
        if actor.role in ("staff", "operator"):
            if not elder_id:
                raise ContractError(
                    422, "VOICEPRINT_ELDER_REQUIRED", "护工/运营操作声纹必须指定 elder_id。"
                )
            return elder_id
        raise ContractError(403, "VOICEPRINT_FORBIDDEN", "该身份不能操作声纹。")

    def _ref_for(self, elder_id: str) -> str:
        if not self._secret:
            raise ContractError(
                503, "VOICEPRINT_VECTOR_UNAVAILABLE", "声纹伪名密钥未配置，声纹功能关闭。"
            )
        return derive_voiceprint_ref(self._secret, elder_id)

    @staticmethod
    def _validate_sample(pcm_b64: str) -> bytes:
        try:
            pcm = base64.b64decode(pcm_b64, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ContractError(
                422, "VOICEPRINT_SAMPLE_INVALID", "pcm_b64 不是合法的 base64。"
            ) from error
        if not MIN_SAMPLE_BYTES <= len(pcm) <= MAX_SAMPLE_BYTES:
            raise ContractError(
                422,
                "VOICEPRINT_SAMPLE_INVALID",
                f"PCM 长度须在 {MIN_SAMPLE_BYTES}–{MAX_SAMPLE_BYTES} 字节之间。",
            )
        return pcm
