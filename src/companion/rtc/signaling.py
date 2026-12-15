"""WebRTC 信令端点：offer / ICE / 关闭。

DEPRECATED —— 历史回归测试用，生产不挂载，勿新增业务（见 companion.rtc 包说明）。
"""

from __future__ import annotations

from aiortc.sdp import candidate_from_sdp
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from companion.api.deps import get_runtime_context
from companion.rtc.peer import PeerManager
from companion.schemas.common import ApiResponse
from companion.security.guards import RuntimeContext, tool_elder_id

router = APIRouter(prefix="/rtc", tags=["rtc"])


def get_peer_manager(request: Request) -> PeerManager:
    return request.app.state.peer_manager


class OfferPayload(BaseModel):
    session_id: str = Field(min_length=1)
    sdp: str = Field(min_length=1)


class IceCandidatePayload(BaseModel):
    """浏览器 RTCIceCandidate.toJSON() 的原样结构。"""

    candidate: str = Field(min_length=1, description="SDP candidate 行")
    sdpMid: str | None = Field(default=None, description="媒体行标识")
    sdpMLineIndex: int | None = Field(default=None, ge=0, description="媒体行索引")


class IcePayload(BaseModel):
    session_id: str = Field(min_length=1)
    candidate: IceCandidatePayload


@router.post("/offer", response_model=ApiResponse[dict])
async def offer(
    payload: OfferPayload,
    ctx: RuntimeContext = Depends(get_runtime_context),
    manager: PeerManager = Depends(get_peer_manager),
) -> ApiResponse[dict]:
    tool_elder_id(ctx)  # 身份闸门：无 elder_id 的 token 在此 403，结果不再传进日志
    try:
        sdp_answer = await manager.create_answer(payload.session_id, payload.sdp)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"SDP 协商失败: {exc}") from exc
    return ApiResponse(data={"sdp": sdp_answer, "session_id": payload.session_id})


@router.post("/ice", response_model=ApiResponse[dict])
async def add_ice(
    payload: IcePayload,
    manager: PeerManager = Depends(get_peer_manager),
) -> ApiResponse[dict]:
    try:
        # aiortc 只接受结构化 RTCIceCandidate（dataclass，含 component/ip/port/priority…），
        # 必须先把浏览器给的 candidate 行解析成对象，直接传 dict 会在内部取 .sdpMid 时 500
        candidate = candidate_from_sdp(payload.candidate.candidate)
        candidate.sdpMid = payload.candidate.sdpMid
        candidate.sdpMLineIndex = payload.candidate.sdpMLineIndex
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"ICE candidate 不合法: {exc}") from exc

    try:
        await manager.add_ice(payload.session_id, candidate)
    except KeyError as exc:
        detail = exc.args[0] if exc.args else "未知 session_id"
        raise HTTPException(status_code=404, detail=detail) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"ICE candidate 不合法: {exc}") from exc
    return ApiResponse(data={"session_id": payload.session_id})


@router.delete("/session/{session_id}", response_model=ApiResponse[dict])
async def close_session(
    session_id: str,
    manager: PeerManager = Depends(get_peer_manager),
) -> ApiResponse[dict]:
    await manager.close(session_id)
    return ApiResponse(data={"session_id": session_id})
