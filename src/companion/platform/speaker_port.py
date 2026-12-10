"""声纹服务（8766）的内部 HTTP 端口。

只走成员 4 冻结的内部接口：

- `POST /internal/speaker/enroll`  `{voiceprint_ref, pcm_b64}` → `{enrolled, model_version}`
- `DELETE /internal/speaker/{voiceprint_ref}` → `{deleted}`
- `GET /health` → `{"status": "ok"}`（只回 status，版本从 enroll/match 响应取）

边界：本端口只发伪名 `voiceprint_ref` 与 PCM，**不发 `elder_id`、姓名、房间号**；
8766 不可达统一转 `503 VOICEPRINT_VECTOR_UNAVAILABLE`——注册时这意味着"整体不落库"，
撤销时调用方自行降级（撤销事实优先，擦除失败只记日志）。
"""

from __future__ import annotations

import logging
from typing import Any, Protocol, cast

import httpx

from companion.platform.http import ContractError

LOG = logging.getLogger(__name__)

_UNAVAILABLE = "声纹服务暂不可用，本次未写入任何声纹记录。"


class SpeakerPort(Protocol):
    async def enroll(self, voiceprint_ref: str, pcm_b64: str) -> dict[str, Any]: ...

    async def delete(self, voiceprint_ref: str) -> bool: ...

    async def health(self) -> dict[str, Any]: ...


def _unavailable(cause: object) -> ContractError:
    LOG.warning("声纹服务不可用：%s", type(cause).__name__)
    return ContractError(503, "VOICEPRINT_VECTOR_UNAVAILABLE", _UNAVAILABLE)


class HttpSpeakerPort:
    """真库形态/内存形态共用：地址与内部 token 由配置注入，不读环境变量。"""

    def __init__(self, base_url: str, token: str, timeout: float = 10.0) -> None:
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    async def enroll(self, voiceprint_ref: str, pcm_b64: str) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(
                    f"{self._base}/internal/speaker/enroll",
                    json={"voiceprint_ref": voiceprint_ref, "pcm_b64": pcm_b64},
                    headers=self._headers,
                )
        except httpx.HTTPError as error:
            raise _unavailable(error) from error
        if resp.status_code >= 400:
            # 4xx 是调用方参数问题（ref 形状/PCM 太短），5xx 才是服务侧不可用
            if resp.status_code < 500:
                raise ContractError(
                    422, "VOICEPRINT_SAMPLE_INVALID", "声纹服务拒绝了这次注册样本。"
                )
            raise _unavailable(resp.status_code)
        return cast(dict[str, Any], resp.json())

    async def delete(self, voiceprint_ref: str) -> bool:
        """物理抹除向量；幂等（`{deleted}` 无论真删还是本来就没有都算成功）。"""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.delete(
                    f"{self._base}/internal/speaker/{voiceprint_ref}", headers=self._headers
                )
        except httpx.HTTPError as error:
            LOG.warning("撤销后擦除向量失败（撤销已生效）：%s", type(error).__name__)
            return False
        if resp.status_code >= 400:
            LOG.warning("撤销后擦除向量被拒：status=%s", resp.status_code)
            return False
        body = resp.json() if resp.content else {}
        return bool(body.get("deleted", True))

    async def health(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(f"{self._base}/health")
        except httpx.HTTPError as error:
            raise _unavailable(error) from error
        if resp.status_code >= 400:
            raise _unavailable(resp.status_code)
        return cast(dict[str, Any], resp.json())


class UnavailableSpeakerPort:
    """未配 `VOICEPRINT_INTERNAL_TOKEN` 时的占位：一律 503，不假装成功。"""

    async def enroll(self, voiceprint_ref: str, pcm_b64: str) -> dict[str, Any]:
        raise ContractError(503, "VOICEPRINT_VECTOR_UNAVAILABLE", _UNAVAILABLE)

    async def delete(self, voiceprint_ref: str) -> bool:
        return False

    async def health(self) -> dict[str, Any]:
        raise ContractError(503, "VOICEPRINT_VECTOR_UNAVAILABLE", _UNAVAILABLE)
