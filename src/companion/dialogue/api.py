"""Dialogue wire contract; decision and tool engines plug in through the domain port."""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import model_validator

from companion.contracts.models import Contract, Id, Score, Text
from companion.contracts.ports import AuthContext, DomainPort
from companion.platform.http import (
    ERROR_RESPONSES,
    Actor,
    ContractError,
    expose,
    require_access,
    unavailable,
)

logger = logging.getLogger(__name__)

Route = Literal["direct", "clarify", "agent", "handoff", "fallback"]


class DialogueIn(Contract):
    request_id: Id
    thread_id: Id
    turn_id: Id
    text: Text
    locale: str = "zh-CN"


class MediaAction(Contract):
    type: Literal["play", "pause", "resume", "next", "set_volume", "standby"]
    media_id: Id | None = None
    volume: Score | None = None

    @model_validator(mode="after")
    def required_argument(self) -> "MediaAction":
        # next 由 pad 依据当前播放项推进，不需要后端预知 media_id；
        # play 必须带服务端核验过的 media_id。
        if self.type == "play" and self.media_id is None:
            raise ValueError("this action requires a media ID")
        if self.type == "set_volume" and self.volume is None:
            raise ValueError("this action requires a volume")
        return self


class DialogueOut(Contract):
    reply_text: Text
    route: Route
    needs_clarification: bool
    client_action: MediaAction | None = None


@dataclass(frozen=True)
class DialogueEvent:
    """SSE 事件：delta=增量文本，done=最终结果，error=失败。"""

    event: str
    data: dict[str, object]


router = APIRouter(prefix="/api/v1", tags=["dialogue"])
expose(
    router,
    "dialogue",
    "POST",
    "/dialogues",
    "create_dialogue",
    DialogueOut,
    body=DialogueIn,
    roles=("device", "staff"),
)


@router.post(
    "/dialogues/stream",
    operation_id="stream_dialogue",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}, **ERROR_RESPONSES},
)
async def stream_dialogue(request: Request, actor: Actor, body: DialogueIn) -> StreamingResponse:
    """SSE 流式对话：与 POST /dialogues 同语义，回复文本按增量帧下发。"""
    if actor.role not in ("device", "staff"):
        raise HTTPException(403, "当前角色无权执行此操作。")
    await require_access(request, actor, "create_dialogue", {"body": body})
    provider: DomainPort | None = request.app.state.domain_ports.get("dialogue")
    if provider is None:
        raise unavailable()
    return StreamingResponse(
        _dialogue_sse(provider, body, actor, request.state.trace_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _dialogue_sse(
    provider: DomainPort, body: DialogueIn, actor: AuthContext, trace_id: str
) -> AsyncIterator[str]:
    """把 domain 事件编码成 SSE；响应头已发出，失败只能走 error 事件。"""
    try:
        stream = getattr(provider, "stream", None)
        if stream is None:
            # 不实现流式的旧端口：整段下发，前端仍按 delta 处理
            value = await provider.execute(
                "create_dialogue", actor, {"body": body, "trace_id": trace_id}
            )
            if isinstance(value, Contract):
                data = value.model_dump(mode="json")
            elif isinstance(value, dict):
                data = value
            else:
                raise TypeError("dialogue port returned unsupported result")
            yield _sse("delta", {"text": data["reply_text"]})
            yield _sse("done", data)
            return
        async for event in stream(body, actor, trace_id=trace_id):
            yield _sse(event.event, event.data)
    except ContractError as error:
        yield _sse(
            "error",
            {"status": error.status_code, "code": error.code, "message": str(error.detail)},
        )
    except Exception as error:
        # 流已开始，异常不能再转 HTTP 状态码；只记类型，不带用户文本
        logger.warning("dialogue stream failed: %s", type(error).__name__)
        yield _sse(
            "error",
            {"status": 500, "code": "INTERNAL_ERROR", "message": "服务暂时无法处理请求。"},
        )
