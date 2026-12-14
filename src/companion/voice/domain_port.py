"""voice 域 DomainPort：把已鉴权的 HTTP 操作映射到 SpeechRuntime。"""

from __future__ import annotations

from typing import cast

from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError
from companion.voice.api import BridgeIceIn, BridgeOfferIn, IceIn, OfferIn
from companion.voice.runtime import SpeechError, SpeechRuntime


class VoiceDomainPort:
    def __init__(self, runtime: SpeechRuntime) -> None:
        self.runtime = runtime

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        # bridge_* 是真人通话：护工（staff，无 device_id）也可调用，靠 JWT 角色鉴权；
        # 其余 rtc_*/upload_audio 仍是设备专属。
        is_bridge = operation.startswith("bridge_")
        if not is_bridge and actor.device_id is None:
            raise ContractError(403, "VOICE_FORBIDDEN", "仅设备可以访问该语音接口")
        try:
            return await self._dispatch(operation, actor, arguments)
        except SpeechError as exc:
            raise self._http_error(exc) from exc

    async def _dispatch(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        device_id = actor.device_id
        if operation == "upload_audio":
            # Day03 不接语音服务上传：明确 503，不伪造 final、不直连 ASR。
            raise ContractError(503, "SPEECH_UPLOAD_NOT_WIRED", "Day03 未接语音服务上传")
        if operation == "rtc_offer":
            assert device_id is not None
            offer = cast(OfferIn, arguments["body"])
            session_id, answer = await self.runtime.offer(
                device_id,
                actor.binding_version,
                offer.sdp,
                offer.session_id,
            )
            return {"session_id": session_id, "sdp": answer, "type": "answer"}
        if operation == "rtc_ice":
            assert device_id is not None
            ice = cast(IceIn, arguments["body"])
            await self.runtime.ice(
                device_id,
                ice.session_id,
                ice.candidate.model_dump(),
            )
            return {"session_id": ice.session_id, "accepted": True}
        if operation == "rtc_close":
            assert device_id is not None
            closed = await self.runtime.close(device_id, str(arguments["session_id"]))
            return {"session_id": arguments["session_id"], "closed": closed}
        if operation == "bridge_offer":
            bridge_offer = cast(BridgeOfferIn, arguments["body"])
            sdp = await self.runtime.bridge_offer(
                actor.role, actor.actor_id, bridge_offer.room_id, bridge_offer.sdp
            )
            return {"sdp": sdp, "room_id": bridge_offer.room_id, "type": "answer"}
        if operation == "bridge_ice":
            bridge_ice = cast(BridgeIceIn, arguments["body"])
            await self.runtime.bridge_ice(
                actor.role, actor.actor_id, bridge_ice.room_id, bridge_ice.candidate.model_dump()
            )
            return {"room_id": bridge_ice.room_id, "accepted": True}
        if operation == "bridge_close":
            room_id = str(arguments["room_id"])
            await self.runtime.bridge_close(actor.role, actor.actor_id, room_id)
            return {"room_id": room_id, "closed": True}
        raise ContractError(404, "VOICE_OPERATION", f"未知语音操作：{operation}")

    @staticmethod
    def _http_error(exc: SpeechError) -> ContractError:
        status = {
            "SPEECH_UNAVAILABLE": 503,
            "SPEECH_LOGIN": 502,
            "SESSION_NOT_FOUND": 404,
            "SESSION_FORBIDDEN": 403,
            "SPEECH_FORBIDDEN": 403,
            "RTC_BUSY": 409,
            "RTC_TIMEOUT": 504,
            "RTC_NEGOTIATION": 400,
            "SPEECH_CONFIG": 500,
        }.get(exc.code, 502)
        return ContractError(status, exc.code, exc.message)
