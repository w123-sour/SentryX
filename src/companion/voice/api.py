"""Authenticated RTC registration, upload boundaries, and signaling handoff."""

from contextlib import suppress
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, WebSocket
from pydantic import Field, model_validator

from companion.contracts.models import Contract, Id, Score
from companion.contracts.models import Response as Result
from companion.contracts.ports import AuthContext, Authorizer, DomainPort
from companion.platform.http import (
    ERROR_RESPONSES,
    Actor,
    envelope,
    expose,
    require_access,
    unavailable,
)

MAX_AUDIO_BYTES = 10 * 1024 * 1024


class OfferIn(Contract):
    sdp: str = Field(min_length=1, max_length=65536)
    type: Literal["offer"]
    session_id: Id | None = None
    call_id: Id | None = None


class OfferOut(Contract):
    session_id: Id
    sdp: str
    type: Literal["answer"]


class Candidate(Contract):
    candidate: str = Field(min_length=1, max_length=4096)
    sdpMid: str | None = None
    sdpMLineIndex: int | None = Field(default=None, strict=True, ge=0)

    @model_validator(mode="after")
    def require_media_identity(self) -> "Candidate":
        if not self.sdpMid and self.sdpMLineIndex is None:
            raise ValueError("an ICE candidate requires a media identity")
        return self


class IceIn(Contract):
    session_id: Id
    candidate: Candidate


class IceOut(Contract):
    session_id: Id
    accepted: bool


class Closed(Contract):
    session_id: Id
    closed: bool


class AudioOut(Contract):
    turn_id: Id
    kind: Literal["final"] = "final"
    text: str = Field(max_length=1000)
    confidence: Score | None = None


class SignalingPort(Protocol):
    async def serve(
        self,
        socket: WebSocket,
        actor: AuthContext,
        *,
        candidates: list[dict[str, str]] | None = None,
    ) -> None: ...


router = APIRouter(tags=["voice"])
DEVICES = ("device",)
# 真人通话端点：device（长者）与 staff（护工）都能进；有 room_id 才走桥接。
HUMAN_CALLERS = ("device", "staff")
expose(router, "voice", "POST", "/rtc/offer", "rtc_offer", OfferOut, body=OfferIn, roles=DEVICES)
expose(router, "voice", "POST", "/rtc/ice", "rtc_ice", IceOut, body=IceIn, roles=DEVICES)
expose(router, "voice", "DELETE", "/rtc/session/{session_id}", "rtc_close", Closed, roles=DEVICES)


class BridgeOfferIn(Contract):
    sdp: str = Field(min_length=1, max_length=65536)
    room_id: Id
    type: Literal["offer"]


class BridgeOfferOut(Contract):
    sdp: str
    room_id: Id
    type: Literal["answer"]


class BridgeIceIn(Contract):
    room_id: Id
    candidate: Candidate


class BridgeIceOut(Contract):
    room_id: Id
    accepted: bool


class BridgeCloseOut(Contract):
    room_id: Id
    closed: bool


expose(
    router,
    "voice",
    "POST",
    "/rtc/bridge/offer",
    "bridge_offer",
    BridgeOfferOut,
    body=BridgeOfferIn,
    roles=HUMAN_CALLERS,
)
expose(
    router,
    "voice",
    "POST",
    "/rtc/bridge/ice",
    "bridge_ice",
    BridgeIceOut,
    body=BridgeIceIn,
    roles=HUMAN_CALLERS,
)
expose(
    router,
    "voice",
    "DELETE",
    "/rtc/bridge/{room_id}",
    "bridge_close",
    BridgeCloseOut,
    roles=HUMAN_CALLERS,
)


@router.post("/api/v1/audio/upload", response_model=Result[AudioOut], responses=ERROR_RESPONSES)
async def audio_upload(
    request: Request,
    actor: Actor,
    file: Annotated[UploadFile, File()],
    turn_id: Annotated[Id, Form()],
    request_id: Annotated[Id, Form()],
    thread_id: Annotated[Id, Form()],
) -> dict[str, object]:
    if actor.role != "device":
        raise HTTPException(403, "仅已认证设备可以上传音频。")
    await require_access(
        request, actor, "upload_audio", {"thread_id": thread_id, "turn_id": turn_id}
    )
    if file.content_type not in {"audio/wav", "audio/x-wav", "audio/pcm", "audio/l16"}:
        raise HTTPException(422, "音频格式必须为 WAV 或 PCM。")
    audio = await file.read(MAX_AUDIO_BYTES + 1)
    if not audio or len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(422, "音频为空或超过大小上限。")
    provider: DomainPort | None = request.app.state.domain_ports.get("voice")
    if provider is None:
        raise unavailable()
    data = await provider.execute(
        "upload_audio",
        actor,
        {
            "audio": audio,
            "content_type": file.content_type,
            "turn_id": turn_id,
            "request_id": request_id,
            "thread_id": thread_id,
        },
    )
    return envelope(request, data)


@router.websocket("/ws/signaling/{device_id}")
async def signaling(socket: WebSocket, device_id: Id) -> None:
    origin = socket.headers.get("origin")
    if origin not in socket.app.state.signaling_origins:
        await socket.close(1008)
        return
    provider: Authorizer | None = socket.app.state.authorizer
    token = socket.cookies.get("device_session")
    actor = await provider.authenticate(token) if provider and token else None
    if provider is None or actor is None or actor.role != "device" or actor.device_id != device_id:
        await socket.close(1008)
        return
    if not await provider.authorize(actor, "signaling", {"device_id": device_id}):
        await socket.close(1008)
        return
    port: SignalingPort | None = socket.app.state.signaling_port
    if port is None:
        await socket.close(1013)
        return
    # 候选由平台侧派生（单人间/已 verified/密钥未配置时为空），voice 域只做转发
    candidates: list[dict[str, str]] = []
    lister = getattr(provider, "voiceprint_candidates", None)
    if lister is not None:
        with suppress(Exception):
            candidates = list(await lister(actor))
    await port.serve(socket, actor, candidates=candidates)


@router.websocket("/ws/device-calls/{elder_id}")
async def device_calls(socket: WebSocket, elder_id: Id) -> None:
    """长者端通话事件通道：护工接听/拒接/挂断时由 care 域推事件给平板。

    鉴权与 /ws/signaling 同源（device_session cookie），只允许长者本人的设备；
    事件只读，不接受上行指令。
    """
    origin = socket.headers.get("origin")
    if origin not in socket.app.state.signaling_origins:
        await socket.close(1008)
        return
    provider: Authorizer | None = socket.app.state.authorizer
    token = socket.cookies.get("device_session")
    actor = await provider.authenticate(token) if provider and token else None
    if provider is None or actor is None or actor.role != "device" or actor.elder_id != elder_id:
        await socket.close(1008)
        return
    if not await provider.authorize(actor, "signaling", {"device_id": actor.device_id}):
        await socket.close(1008)
        return
    runtime = getattr(socket.app.state, "speech_runtime", None)
    if runtime is None:
        await socket.close(1013)
        return
    await socket.accept()
    runtime.attach_elder_socket(elder_id, socket)
    try:
        while True:
            await socket.receive_text()  # 平板侧只收事件；回执走 HTTP
    except Exception:
        pass
    finally:
        runtime.detach_elder_socket(elder_id, socket)


@router.websocket("/ws/calls/{staff_id}")
async def staff_calls(socket: WebSocket, staff_id: Id) -> None:
    """护工真人通话通知通道：浏览器 WS 用 ?token=<JWT> 鉴权（localStorage 取不到 header）。"""
    origin = socket.headers.get("origin")
    if origin not in socket.app.state.signaling_origins:
        await socket.close(1008)
        return
    provider: Authorizer | None = socket.app.state.authorizer
    token = socket.query_params.get("token") or ""
    actor = await provider.authenticate(token) if provider and token else None
    if provider is None or actor is None or actor.role != "staff" or actor.actor_id != staff_id:
        await socket.close(1008)
        return
    if not await provider.authorize(actor, "signaling", {"staff_id": staff_id}):
        await socket.close(1008)
        return
    runtime = getattr(socket.app.state, "speech_runtime", None)
    if runtime is None:
        await socket.close(1013)
        return
    await socket.accept()
    runtime.attach_staff_socket(staff_id, socket)
    try:
        while True:
            await socket.receive_text()  # 护工侧回执走 HTTP；此 WS 只收推送
    except Exception:
        pass
    finally:
        runtime.detach_staff_socket(staff_id, socket)
