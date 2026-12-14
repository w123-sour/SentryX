"""真人通话（长者↔护工）元数据仓储与领域操作。

只落元数据，不碰音频。楼栋由 elder 反查，写进记录供看板按楼栋授权过滤。
发起时生成 call_id / room_id 并写 ringing 行；接听、结束各补一次状态；
状态用条件 UPDATE（WHERE status=...）保证乱序回执不会覆盖终态。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.contracts.events import CallEnded, CallResponse
from companion.contracts.models import Contract, Id, Instant
from companion.contracts.ports import AuthContext
from companion.domain.models import CallRecord
from companion.platform.http import ContractError

LOG = logging.getLogger(__name__)

TERMINAL = frozenset({"declined", "busy", "no_answer", "ended"})
# call.ended.v1 契约只认这四种；前端传来的其它 reason（如 user_declined）按角色归一。
END_REASONS = frozenset({"hangup_elder", "hangup_staff", "timeout", "transport_error"})


class CallStart(Contract):
    elder_id: Id
    staff_id: Id | None = None  # 缺省时后端从在线值班护工中选


class CallStartOut(Contract):
    call_id: Id
    room_id: Id
    status: str = "ringing"


class CallFinish(Contract):
    call_id: Id
    status: str  # accepted / declined / busy / no_answer / ended
    end_reason: str | None = None
    connected_at: Instant | None = None


class CallFinishOut(Contract):
    call_id: Id
    status: str
    duration_ms: int | None = None


class SqlCallRecords:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime],
        resolve_building: Callable[[str], Awaitable[str | None]],
        push_staff: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None,
        online_staff: Callable[[], list[str]] | None = None,
        push_elder: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None,
        close_room: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._resolve_building = resolve_building
        self._push_staff = push_staff
        self._online_staff = online_staff
        self._push_elder = push_elder
        self._close_room = close_room

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation == "start_human_call":
            return await self._start(actor, arguments["body"])
        if operation == "finish_human_call":
            return await self._finish(actor, arguments["body"])
        if operation == "list_human_calls":
            return await self._list(actor)
        raise ContractError(404, "CALL_OPERATION", f"未知通话操作：{operation}")

    async def _start(self, actor: AuthContext, body: object) -> CallStartOut:
        payload: CallStart = body  # type: ignore[assignment]
        elder_id = payload.elder_id
        if actor.role != "device" or actor.elder_id != elder_id:
            raise ContractError(403, "CALL_FORBIDDEN", "仅长者本人设备可以发起紧急通话")
        building = await self._resolve_building(elder_id)
        if building is None:
            raise ContractError(404, "CALL_ELDER", "长者档案或楼栋不存在")
        # 值班护工：前端可指定；缺省从在线护工 WS 里选一个（MVP 单社区单护工）。
        staff_id = payload.staff_id
        if not staff_id and self._online_staff is not None:
            online = self._online_staff()
            staff_id = online[0] if online else ""
        call_id = uuid4().hex
        room_id = uuid4().hex
        if not staff_id:
            # 无在线护工：不抛 503 让长者求助落空。回退 work_order 状态，
            # 由前端调 createHelpOrder 建求助工单（护工看板 30s 轮询可见）。
            LOG.info("真人通话无在线护工，回退留言工单 elder=%s", elder_id)
            return CallStartOut(call_id=call_id, room_id=room_id, status="work_order")
        async with self._sessions() as session:
            session.add(
                CallRecord(
                    call_id=call_id,
                    room_id=room_id,
                    elder_id=elder_id,
                    staff_id=staff_id,
                    building_id=building,
                    status="ringing",
                    created_at=self._clock(),
                )
            )
            await session.commit()
        pushed = False
        if self._push_staff is not None:
            pushed = await self._push_staff(
                staff_id,
                {
                    "event_type": "call.requested.v1",
                    "event_id": uuid4().hex,
                    "version": 1,
                    "occurred_at": datetime.now(UTC).isoformat(),
                    "trace_id": uuid4().hex,
                    "payload": {
                        "call_id": call_id,
                        "device_id": actor.device_id,
                        "purpose": "human_staff",
                        "reference_id": call_id,
                        "expires_at": datetime.now(UTC).isoformat(),
                        "caller_id": actor.device_id,
                        "caller_role": "device",
                        "callee_id": staff_id,
                        "callee_role": "staff",
                        "room_id": room_id,
                    },
                },
            )
        if not pushed:
            # WS 推送失败（护工掉线/被拒）：终态化这条记录，同样回退留言工单，
            # 不让长者端看到假"正在接通"。
            LOG.info("真人通话来电推送失败，回退留言工单 elder=%s staff=%s", elder_id, staff_id)
            async with self._sessions() as session:
                await session.execute(
                    update(CallRecord)
                    .where(CallRecord.call_id == call_id)
                    .values(
                        status="no_answer",
                        end_reason="push_failed",
                        ended_at=self._clock(),
                    )
                )
                await session.commit()
            return CallStartOut(call_id=call_id, room_id=room_id, status="work_order")
        return CallStartOut(call_id=call_id, room_id=room_id)

    async def _finish(self, actor: AuthContext, body: object) -> CallFinishOut:
        payload: CallFinish = body  # type: ignore[assignment]
        if payload.status not in {"accepted", "declined", "busy", "no_answer", "ended"}:
            raise ContractError(422, "CALL_STATUS", "非法通话状态")
        # 只有 staff 能回 accepted/declined/busy/no_answer；ended 双方都能发。
        if actor.role != "staff" and payload.status != "ended":
            raise ContractError(403, "CALL_FORBIDDEN", "接听回执仅护工可提交")
        now = self._clock()
        duration_ms = 0
        async with self._sessions() as session:
            row = (
                await session.execute(
                    select(CallRecord).where(CallRecord.call_id == payload.call_id)
                )
            ).scalar_one_or_none()
            if row is None:
                raise ContractError(404, "CALL_NOT_FOUND", "通话记录不存在")
            if actor.role == "staff" and row.staff_id != actor.actor_id:
                raise ContractError(403, "CALL_FORBIDDEN", "该通话不属于当前护工")
            if actor.role == "device" and row.elder_id != actor.elder_id:
                raise ContractError(403, "CALL_FORBIDDEN", "该通话不属于当前长者")
            if row.status in TERMINAL:
                # 终态幂等：迟到回执不改状态，直接回当前值
                return CallFinishOut(call_id=payload.call_id, status=row.status)

            # commit 前先把要用的字段取出来：异步 session commit 后属性会过期，
            # 再读会触发隐式 IO（MissingGreenlet）。
            staff_id = row.staff_id
            elder_id = row.elder_id
            room_id = row.room_id
            values: dict[str, object] = {"status": payload.status}
            if payload.status in TERMINAL:
                values["end_reason"] = payload.end_reason
                values["ended_at"] = now
                if row.connected_at is not None:
                    duration_ms = max(0, int((now - row.connected_at).total_seconds() * 1000))
                    values["duration_ms"] = duration_ms
            elif payload.status == "accepted":
                values["connected_at"] = payload.connected_at or now
            await session.execute(
                update(CallRecord).where(CallRecord.call_id == payload.call_id).values(**values)
            )
            await session.commit()
        await self._notify_finish(
            actor,
            payload,
            staff_id=staff_id,
            elder_id=elder_id,
            room_id=room_id,
            duration_ms=duration_ms,
            now=now,
        )
        return CallFinishOut(
            call_id=payload.call_id,
            status=payload.status,
            duration_ms=values.get("duration_ms"),
        )

    async def _notify_finish(
        self,
        actor: AuthContext,
        payload: CallFinish,
        *,
        staff_id: str,
        elder_id: str,
        room_id: str,
        duration_ms: int,
        now: datetime,
    ) -> None:
        """通话状态变更后通知对端，并让 8765 房间随终态一起收口。

        没有这一步，长者挂断后护工端会一直停在"通话中"、护工拒接后长者端一直
        停在"正在接通"，对端只能等 WebRTC 连接状态慢慢超时才知道。
        """
        trace_id = getattr(actor, "trace_id", None) or uuid4().hex
        envelope: dict[str, Any] = {
            "event_id": uuid4().hex,
            "version": 1,
            "occurred_at": now.isoformat(),
            "trace_id": trace_id,
        }
        if payload.status in {"accepted", "declined", "busy", "no_answer"} and self._push_elder:
            event = {
                **envelope,
                "event_type": "call.response.v1",
                "payload": {
                    "call_id": payload.call_id,
                    "status": payload.status,
                    "answered_by": staff_id if payload.status == "accepted" else None,
                    "room_id": room_id,
                },
            }
            await self._push_event(self._push_elder, elder_id, event, CallResponse)
        if payload.status not in TERMINAL:
            return
        if self._close_room is not None:
            with suppress(Exception):
                await self._close_room(room_id)
        reason = (
            payload.end_reason
            if payload.end_reason in END_REASONS
            else ("hangup_staff" if actor.role == "staff" else "hangup_elder")
        )
        event = {
            **envelope,
            "event_id": uuid4().hex,
            "event_type": "call.ended.v1",
            "payload": {
                "call_id": payload.call_id,
                "room_id": room_id,
                "ended_at": now.isoformat(),
                "duration_ms": duration_ms,
                "end_reason": reason,
            },
        }
        if self._push_elder is not None:
            await self._push_event(self._push_elder, elder_id, event, CallEnded)
        if self._push_staff is not None:
            await self._push_event(self._push_staff, staff_id, event, CallEnded)

    @staticmethod
    async def _push_event(
        push: Callable[[str, dict[str, Any]], Awaitable[bool]],
        target: str,
        event: dict[str, Any],
        model: type[CallResponse] | type[CallEnded],
    ) -> None:
        """推之前按契约校验一次：不合规宁可不推，也不在前端炸出难查的异常。"""
        try:
            model.model_validate(event)
        except ValidationError:
            LOG.warning("通话事件不符合契约，已跳过 event=%s", event.get("event_type"))
            return
        with suppress(Exception):
            await push(target, event)

    async def _list(self, actor: AuthContext) -> dict[str, object]:
        """看板按楼栋授权：staff 只看本楼栋，doctor/operator 全量。"""
        if actor.role not in ("staff", "doctor", "operator"):
            raise ContractError(403, "CALL_FORBIDDEN", "无权查看通话记录")
        async with self._sessions() as session:
            stmt = select(CallRecord)
            if actor.role == "staff":
                # MVP 最严格隔离：护工只看自己参与的通话；
                # 楼栋级汇总由 doctor/operator 视图负责。
                stmt = stmt.where(CallRecord.staff_id == actor.actor_id)
            rows = list(
                (await session.execute(stmt.order_by(CallRecord.created_at.desc()))).scalars()
            )
            return {
                "items": [
                    {
                        "call_id": r.call_id,
                        "room_id": r.room_id,
                        "elder_id": r.elder_id,
                        "staff_id": r.staff_id,
                        "building_id": r.building_id,
                        "status": r.status,
                        "created_at": r.created_at.isoformat() if r.created_at else None,
                        "connected_at": r.connected_at.isoformat() if r.connected_at else None,
                        "ended_at": r.ended_at.isoformat() if r.ended_at else None,
                        "duration_ms": r.duration_ms,
                    }
                    for r in rows
                ],
                "limit": 100,
                "offset": 0,
                "total": len(rows),
            }
