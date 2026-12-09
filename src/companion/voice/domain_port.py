"""voice 域 DomainPort：把已鉴权的 HTTP 操作映射到 SpeechRuntime。"""

from __future__ import annotations

from typing import cast

from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError
from companion.voice.api import IceIn, OfferIn
from companion.voice.runtime import SpeechError, SpeechRuntime


class VoiceDomainPort:
    def __init__(self, runtime: SpeechRuntime) -> None:
        self.runtime = runtime

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if actor.device_id is None:
            raise ContractError(403, "VOICE_FORBIDDEN", "仅设备可以访问语音接口")
        try:
            return await self._dispatch(operation, actor, arguments)
        except SpeechError as exc:
            raise self._http_error(exc) from exc

    async def _dispatch(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        device_id = actor.device_id
        assert device_id is not None
        if operation == "upload_audio":
            # Day03 不接语音服务上传：明确 503，不伪造 final、不直连 ASR。
            raise ContractError(503, "SPEECH_UPLOAD_NOT_WIRED", "Day03 未接语音服务上传")
        if operation == "rtc_offer":
            offer = cast(OfferIn, arguments["body"])
            session_id, answer = await self.runtime.offer(
                device_id,
                actor.binding_version,
                offer.sdp,
                offer.session_id,
            )
            return {"session_id": session_id, "sdp": answer, "type": "answer"}
        if operation == "rtc_ice":
            ice = cast(IceIn, arguments["body"])
            await self.runtime.ice(
                device_id,
                ice.session_id,
                ice.candidate.model_dump(),
            )
            return {"session_id": ice.session_id, "accepted": True}
        if operation == "rtc_close":
            closed = await self.runtime.close(device_id, str(arguments["session_id"]))
            return {"session_id": arguments["session_id"], "closed": closed}
        raise ContractError(404, "VOICE_OPERATION", f"未知语音操作：{operation}")

    @staticmethod
    def _http_error(exc: SpeechError) -> ContractError:
        status = {
            "SPEECH_UNAVAILABLE": 503,
            "SPEECH_LOGIN": 502,
            "SESSION_NOT_FOUND": 404,
            "SESSION_FORBIDDEN": 403,
            "RTC_BUSY": 409,
            "RTC_TIMEOUT": 504,
            "RTC_NEGOTIATION": 400,
            "SPEECH_CONFIG": 500,
        }.get(exc.code, 502)
        return ContractError(status, exc.code, exc.message)
