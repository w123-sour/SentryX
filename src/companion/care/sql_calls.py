"""真人通话（长者↔护工）元数据仓储与领域操作。

只落元数据，不碰音频。楼栋由 elder 反查，写进记录供看板按楼栋授权过滤。
发起时生成 call_id / room_id 并写 ringing 行；接听、结束各补一次状态；
状态用条件 UPDATE（WHERE status=...）保证乱序回执不会覆盖终态。
响铃超时与接听后掉线的悬挂行由 expire_stale_calls() 收口成终态；
求助落空（超时 / 拒接 / 忙线 / 未接听）时按 call_id 幂等补一张求助工单。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.contracts.events import CallEnded, CallResponse
from companion.contracts.models import Contract, Id, Instant
from companion.contracts.ports import AuthContext
from companion.domain.models import CallRecord
from companion.platform.http import ContractError

LOG = logging.getLogger(__name__)

TERMINAL = frozenset({"declined", "busy", "no_answer", "ended"})
# 护工回执里"长者求助落空"的三种状态：拒接、忙线（正在接听另一位长者）、明确未接听。
# 这三种都发生在还没接通过（ringing）时，必须补一张求助工单，否则长者按下的 SOS
# 只剩一条终态通话记录，没人跟进。
UNANSWERED_STATUSES = frozenset({"declined", "busy", "no_answer"})
# call.ended.v1 契约只认这四种；前端传来的其它 reason（如 user_declined）按角色归一。
END_REASONS = frozenset({"hangup_elder", "hangup_staff", "timeout", "transport_error"})
# 忙线判定只认这两个时效窗口内的未终态通话。窗口与收口任务（expire_stale_calls）
# 用同一组阈值：收口任务要等下一轮扫描才生效，判定侧必须自己带窗口，否则一个
# 刚悬挂的脏行会在被收口前把护工锁成忙线，之后所有呼叫都被回退成留言工单。
# 响铃本该几秒内被接或被拒，超过 5 分钟视为悬挂；通话中按最近接听时间算，
# 留 2 小时容纳长通话。
RINGING_STALE_AFTER = timedelta(minutes=5)
IN_CALL_STALE_AFTER = timedelta(hours=2)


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
        staff_busy: Callable[[str], Awaitable[bool]] | None = None,
        fallback_order: (
            Callable[[str, str, str, str, str | None, str | None], Awaitable[object]] | None
        ) = None,
    ) -> None:
        self._sessions = sessions
        self._clock = clock
        self._resolve_building = resolve_building
        self._push_staff = push_staff
        self._online_staff = online_staff
        self._push_elder = push_elder
        self._close_room = close_room
        self._staff_busy = staff_busy
        self._fallback_order = fallback_order

    async def _ensure_fallback_order(
        self,
        call_id: str,
        elder_id: str,
        building_id: str,
        reason: str,
        device_id: str | None = None,
        room_id: str | None = None,
    ) -> None:
        """长者求助落空后补一张求助工单，幂等键用 call_id。

        覆盖四种落空：发起阶段就没接通（无护工在线 / 护工忙线 / 来电推送失败）、
        响铃超时收口，以及护工主动回 declined / busy / no_answer。长者按了 SOS
        却没人接，如果只把通话记录收口成终态，这条求助就彻底消失了。

        幂等键与平板端建单统一（sos-{call_id}）：发起阶段后端先建一张，平板端随后
        那次建单会命中同一来源事件直接返回已有工单，不会出两张。device_id/room_id
        由发起方传入时用发起方自己的设备会话，与平板端建单同源，合并时不会因现场
        不一致被拒；后台收口没有发起方，才回落到按长者反查。

        建单失败只记日志：收口与通知不能被工单链路拖垮，但必须留痕待查。
        """
        if self._fallback_order is None:
            LOG.warning("通话兜底建单未装配，长者求助可能无人跟进 call=%s", call_id)
            return
        try:
            await self._fallback_order(call_id, elder_id, building_id, reason, device_id, room_id)
        except Exception as error:
            LOG.error("通话兜底建单失败 call=%s error_type=%s", call_id, type(error).__name__)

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

    async def _is_staff_busy(self, session: Any, staff_id: str) -> bool:
        """该护工是否已有未终态通话（响铃中 / 已接听 / 通话中）。

        用 advisory lock 按 staff_id 串行化「检查+写入」窗口：两个长者同时呼叫
        同一护工时，第二个必须看到第一个刚写的 ringing，否则忙线检测形同虚设。
        测试可注入 staff_busy 回调绕开数据库。

        忙碌只认时效窗口内的记录：收口任务要等下一轮扫描才生效，一个刚悬挂的脏行
        在被收口前仍会把护工锁成忙线，之后所有呼叫都被回退成留言工单。
        """
        if self._staff_busy is not None:
            return await self._staff_busy(staff_id)
        await session.execute(
            select(func.pg_advisory_xact_lock(func.hashtext("call_busy:" + staff_id)))
        )
        now = self._clock()
        return (
            await session.scalar(
                select(CallRecord.call_id)
                .where(
                    CallRecord.staff_id == staff_id,
                    or_(
                        and_(
                            CallRecord.status == "ringing",
                            CallRecord.created_at >= now - RINGING_STALE_AFTER,
                        ),
                        and_(
                            CallRecord.status.in_(("accepted", "connected")),
                            # 锚点必须和收口任务一致（coalesce(connected_at, created_at)）：
                            # 只看 created_at 会在"发起满 2 小时但刚接听不久"的窗口里提前
                            # 判空闲，而收口任务还没扫到——护工仍在通话中却又被派了新来电。
                            func.coalesce(CallRecord.connected_at, CallRecord.created_at)
                            >= now - IN_CALL_STALE_AFTER,
                        ),
                    ),
                )
                .limit(1)
            )
        ) is not None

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
            # 前端仍会调 createHelpOrder；后端这里先建同一张单兜底（幂等键统一），
            # 平板那次建单失败也不再让 SOS 落空。
            LOG.info("真人通话无在线护工，回退留言工单 elder=%s", elder_id)
            await self._ensure_fallback_order(
                call_id, elder_id, building, "no_staff", actor.device_id, actor.room_id
            )
            return CallStartOut(call_id=call_id, room_id=room_id, status="work_order")
        busy = False
        async with self._sessions() as session:
            # 忙线检测与写入放在同一事务、同一 advisory lock 下，避免两个并发
            # 请求都判空闲后各自写 ringing（那样第二通仍会顶掉第一通响铃）。
            busy = await self._is_staff_busy(session, staff_id)
            if not busy:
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
        if busy:
            # 忙线：不出记录、不推来电，直接回退留言工单（后端先建一张兜底）。
            LOG.info("真人通话护工忙线，回退留言工单 elder=%s staff=%s", elder_id, staff_id)
            await self._ensure_fallback_order(
                call_id, elder_id, building, "busy", actor.device_id, actor.room_id
            )
            return CallStartOut(call_id=call_id, room_id=room_id, status="busy")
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
                    .where(CallRecord.call_id == call_id, CallRecord.status == "ringing")
                    .values(
                        status="no_answer",
                        end_reason="push_failed",
                        ended_at=self._clock(),
                    )
                )
                await session.commit()
            await self._ensure_fallback_order(
                call_id, elder_id, building, "push_failed", actor.device_id, actor.room_id
            )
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
            building_id = row.building_id
            expected_status = row.status
            values: dict[str, object] = {"status": payload.status}
            if payload.status in TERMINAL:
                values["end_reason"] = payload.end_reason
                values["ended_at"] = now
                if row.connected_at is not None:
                    duration_ms = max(0, int((now - row.connected_at).total_seconds() * 1000))
                    values["duration_ms"] = duration_ms
            elif payload.status == "accepted":
                values["connected_at"] = payload.connected_at or now
            # 状态守卫（compare-and-swap）：只改仍处于刚才读到的那一状态的行。
            # 否则"护工接听"与"超时收口"并发时，收口先落地写成 no_answer 并已通知
            # 两端、销毁房间，接听回执随后无条件覆盖成 accepted——库里显示通话中，
            # 实际房间早没了，两端状态互相矛盾。
            result = await session.execute(
                update(CallRecord)
                .where(
                    CallRecord.call_id == payload.call_id,
                    CallRecord.status == expected_status,
                )
                .values(**values)
            )
            rowcount = getattr(result, "rowcount", None)
            applied = -1 if rowcount is None else int(rowcount)
            if applied == 0:
                # 并发的收口任务或对端回执先落地：这条回执已过期，
                # 按当前状态幂等返回，绝不能再通知对端（对端已经收过终态）。
                current = await session.scalar(
                    select(CallRecord.status).where(CallRecord.call_id == payload.call_id)
                )
                LOG.info(
                    "通话回执过期，未覆盖并发状态 call=%s wanted=%s current=%s",
                    payload.call_id,
                    payload.status,
                    current,
                )
                return CallFinishOut(call_id=payload.call_id, status=current or expected_status)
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
        if payload.status in UNANSWERED_STATUSES and expected_status == "ringing":
            # 护工拒接 / 忙线 / 明确未接听：长者的 SOS 不能只变成一条终态记录就消失。
            # 只在"从未接通过"（原状态 ringing）时补单：已经接通过的通话不该再压
            # 一张求助单（与掉线收口不补单同一原则）。幂等键是 call_id，重复回执不会重单。
            await self._ensure_fallback_order(
                payload.call_id, elder_id, building_id, payload.status
            )
        return CallFinishOut(
            call_id=payload.call_id,
            status=payload.status,
            duration_ms=values.get("duration_ms"),
        )

    async def expire_stale_calls(self) -> int:
        """收口悬挂通话：响铃超时 → no_answer，接听/通话中掉线 → ended。

        通话链路没有别的超时收口：护工端掉线或没点接听时，记录会永远停在未终态，
        长者端一直显示"正在呼叫"。两条条件 UPDATE 都带状态守卫并 RETURNING：
        与护工回执并发时只收口仍处于该状态的行，不会把刚被接听的通话误改终态。

        响铃超时另外补一张求助工单（幂等键 call_id），否则长者按了 SOS 却没人接，
        这条求助就彻底消失了。通话中掉线只收口、不补单——那一通已经接通过。
        """
        now = self._clock()
        async with self._sessions() as session:
            expired_ringing = list(
                (
                    await session.execute(
                        update(CallRecord)
                        .where(
                            CallRecord.status == "ringing",
                            CallRecord.created_at < now - RINGING_STALE_AFTER,
                        )
                        .values(status="no_answer", end_reason="timeout", ended_at=now)
                        .returning(
                            CallRecord.call_id,
                            CallRecord.elder_id,
                            CallRecord.staff_id,
                            CallRecord.room_id,
                            CallRecord.building_id,
                        )
                    )
                ).all()
            )
            dropped = list(
                (
                    await session.execute(
                        update(CallRecord)
                        .where(
                            CallRecord.status.in_(("accepted", "connected")),
                            func.coalesce(CallRecord.connected_at, CallRecord.created_at)
                            < now - IN_CALL_STALE_AFTER,
                        )
                        .values(status="ended", end_reason="timeout", ended_at=now)
                        .returning(
                            CallRecord.call_id,
                            CallRecord.elder_id,
                            CallRecord.staff_id,
                            CallRecord.room_id,
                            CallRecord.connected_at,
                            CallRecord.created_at,
                        )
                    )
                ).all()
            )
            durations: dict[str, int] = {}
            for dropped_row in dropped:
                started = dropped_row[4] or dropped_row[5]
                duration = max(0, int((now - started).total_seconds() * 1000))
                durations[dropped_row[0]] = duration
                await session.execute(
                    update(CallRecord)
                    .where(CallRecord.call_id == dropped_row[0], CallRecord.status == "ended")
                    .values(duration_ms=duration)
                )
            await session.commit()
        for ringing_row in expired_ringing:
            call_id, elder_id, staff_id, room_id, building_id = (
                ringing_row[0],
                ringing_row[1],
                ringing_row[2],
                ringing_row[3],
                ringing_row[4],
            )
            LOG.info("真人通话响铃超时，自动收口 no_answer call=%s", call_id)
            await self._notify_closed(
                role="system",
                trace_id=uuid4().hex,
                payload=CallFinish(call_id=call_id, status="no_answer", end_reason="timeout"),
                staff_id=staff_id,
                elder_id=elder_id,
                room_id=room_id,
                duration_ms=0,
                now=now,
            )
            await self._ensure_fallback_order(call_id, elder_id, building_id, "timeout")
        for dropped_row in dropped:
            call_id, elder_id, staff_id, room_id = (
                dropped_row[0],
                dropped_row[1],
                dropped_row[2],
                dropped_row[3],
            )
            LOG.info("真人通话掉线超时，自动收口 ended call=%s", call_id)
            await self._notify_closed(
                role="system",
                trace_id=uuid4().hex,
                payload=CallFinish(call_id=call_id, status="ended", end_reason="timeout"),
                staff_id=staff_id,
                elder_id=elder_id,
                room_id=room_id,
                duration_ms=durations.get(call_id, 0),
                now=now,
            )
        return len(expired_ringing) + len(dropped)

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
        await self._notify_closed(
            role=actor.role,
            trace_id=getattr(actor, "trace_id", None),
            payload=payload,
            staff_id=staff_id,
            elder_id=elder_id,
            room_id=room_id,
            duration_ms=duration_ms,
            now=now,
        )

    async def _notify_closed(
        self,
        *,
        role: str,
        trace_id: str | None,
        payload: CallFinish,
        staff_id: str,
        elder_id: str,
        room_id: str,
        duration_ms: int,
        now: datetime,
    ) -> None:
        """终态/接听通知对端并收口房间；发起方可以是长者、护工或超时收口任务。"""
        trace = trace_id or uuid4().hex
        envelope: dict[str, Any] = {
            "event_id": uuid4().hex,
            "version": 1,
            "occurred_at": now.isoformat(),
            "trace_id": trace,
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
            else ("hangup_staff" if role == "staff" else "hangup_elder")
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
