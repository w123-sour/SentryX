"""WebRTC 信令端点：offer / ICE / 关闭。"""

from __future__ import annotations

from typing import Any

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


class IcePayload(BaseModel):
    session_id: str = Field(min_length=1)
    candidate: dict[str, Any]


@router.post("/offer", response_model=ApiResponse[dict])
async def offer(
    payload: OfferPayload,
    ctx: RuntimeContext = Depends(get_runtime_context),
    manager: PeerManager = Depends(get_peer_manager),
) -> ApiResponse[dict]:
    elder_id = tool_elder_id(ctx)
    try:
        sdp_answer = await manager.create_answer(payload.session_id, payload.sdp, elder_id)
    except Exception as exc:  # noqa: BLE001 - 信令层统一转 400
        raise HTTPException(status_code=400, detail=f"SDP 协商失败: {exc}") from exc
    return ApiResponse(data={"sdp": sdp_answer, "session_id": payload.session_id})


@router.post("/ice", response_model=ApiResponse[dict])
async def add_ice(
    payload: IcePayload,
    manager: PeerManager = Depends(get_peer_manager),
) -> ApiResponse[dict]:
    try:
        await manager.add_ice(payload.session_id, payload.candidate)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ApiResponse(data={"session_id": payload.session_id})


@router.delete("/session/{session_id}", response_model=ApiResponse[dict])
async def close_session(
    session_id: str,
    manager: PeerManager = Depends(get_peer_manager),
) -> ApiResponse[dict]:
    await manager.close(session_id)
    return ApiResponse(data={"session_id": session_id})
