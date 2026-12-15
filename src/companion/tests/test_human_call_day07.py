"""真人通话（长者↔护工，紧急帮助）契约与桥接逻辑验证。

覆盖：
1. 契约事件：purpose=human_staff、call.connected/ended、CallResponse 新状态可校验；
   旧 medication/health 事件仍向后兼容。
2. 8765 桥接房间：两路 join 后交叉转发、任一方 close 整体销毁、AI 会话不受影响。
3. voice 域：staff 无 device_id 也能走 bridge_* 操作；非 bridge 仍要求设备身份。
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest

# 8765 信令服务是 scripts/ 下的独立进程，不在 companion 包内；为测桥接逻辑临时入 path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from companion.care.sql_calls import CallFinish, CallStartOut, SqlCallRecords
from companion.contracts.events import (
    CallConnected,
    CallConnectedPayload,
    CallEnded,
    CallEndedPayload,
    CallRequested,
    CallRequestedPayload,
    CallResponse,
    CallResponsePayload,
)
from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError
from companion.voice.domain_port import VoiceDomainPort

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


def _envelope(event_type: str, payload: object) -> dict[str, object]:
    return {
        "event_id": uuid4().hex,
        "event_type": event_type,
        "version": 1,
        "occurred_at": NOW,
        "trace_id": uuid4().hex,
        "payload": payload,
    }


def test_human_call_requested_contract() -> None:
    event = CallRequested.model_validate(
        _envelope(
            "call.requested.v1",
            CallRequestedPayload(
                call_id="call_001",
                device_id="pad_demo_01",
                purpose="human_staff",
                reference_id="call_001",
                expires_at=NOW,
                caller_id="pad_demo_01",
                caller_role="device",
                callee_id="staff_demo_a",
                callee_role="staff",
                room_id="room_abc",
            ),
        )
    )
    assert event.payload.purpose == "human_staff"
    assert event.payload.room_id == "room_abc"
    assert event.payload.callee_id == "staff_demo_a"


def test_legacy_medication_call_still_valid() -> None:
    """旧外呼事件不带真人字段，必须仍可校验（向后兼容）。"""
    event = CallRequested.model_validate(
        _envelope(
            "call.requested.v1",
            CallRequestedPayload(
                call_id="call_002",
                device_id="pad_demo_01",
                purpose="medication",
                reference_id="rem_001",
                expires_at=NOW,
            ),
        )
    )
    assert event.payload.caller_id is None
    assert event.payload.room_id is None


def test_call_response_new_statuses() -> None:
    for status in ("accepted", "declined", "busy", "no_answer"):
        response = CallResponse.model_validate(
            _envelope("call.response.v1", CallResponsePayload(call_id="call_001", status=status))
        )
        assert response.payload.status == status


def test_call_metadata_events() -> None:
    connected = CallConnected.model_validate(
        _envelope(
            "call.connected.v1",
            CallConnectedPayload(
                call_id="call_001",
                room_id="room_abc",
                elder_id="elder_001",
                staff_id="staff_demo_a",
                connected_at=NOW,
            ),
        )
    )
    assert connected.payload.staff_id == "staff_demo_a"
    ended = CallEnded.model_validate(
        _envelope(
            "call.ended.v1",
            CallEndedPayload(
                call_id="call_001",
                room_id="room_abc",
                ended_at=NOW,
                duration_ms=42000,
                end_reason="hangup_elder",
            ),
        )
    )
    assert ended.payload.duration_ms == 42000


class _FakeBridgeRuntime:
    async def bridge_offer(self, role: str, actor_id: str, room_id: str, sdp: str) -> str:
        assert role in ("device", "staff")
        return f"answer-for-{room_id}"

    async def bridge_ice(self, role: str, actor_id: str, room_id: str, candidate: object) -> None:
        return None

    async def bridge_close(self, role: str, actor_id: str, room_id: str) -> None:
        return None

    async def offer(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("bridge 操作不应走到 AI offer")


@pytest.mark.asyncio
async def test_staff_without_device_id_can_use_bridge_operations() -> None:
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")
    port = VoiceDomainPort(_FakeBridgeRuntime())  # type: ignore[arg-type]
    body = SimpleNamespace(room_id="room_abc", sdp="v=0", model_dump=lambda: {})
    out = cast(dict[str, object], await port.execute("bridge_offer", staff, {"body": body}))
    assert out["room_id"] == "room_abc"
    assert out["sdp"] == "answer-for-room_abc"


@pytest.mark.asyncio
async def test_non_bridge_still_requires_device_identity() -> None:
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")
    port = VoiceDomainPort(_FakeBridgeRuntime())  # type: ignore[arg-type]
    with pytest.raises(ContractError) as exc:
        await port.execute("rtc_offer", staff, {"body": SimpleNamespace()})
    assert exc.value.status_code == 403


class _FakePC:
    def __init__(self) -> None:
        self.tracks: list[object] = []
        self.closed = False

    def addTrack(self, track: object) -> None:
        self.tracks.append(track)

    async def close(self) -> None:
        self.closed = True


class _FakeTrack:
    def __init__(self, kind: str = "audio") -> None:
        self.kind = kind


@pytest.mark.asyncio
async def test_bridge_room_cross_wires_and_tears_down() -> None:
    """两路 join 后音轨交叉转发，关房间整体销毁；重复 join 不重复挂轨。"""
    from voice_signaling_service import (  # type: ignore[import-not-found]
        BridgeSession,
        SignalingService,
    )

    svc = SignalingService("", False, "", set())
    a = BridgeSession(room_id="r1", peer_code="pad", role="device", pc=_FakePC())
    b = BridgeSession(room_id="r1", peer_code="staff", role="staff", pc=_FakePC())

    svc._join_bridge(a)
    assert not a.wired_to  # 第一路只建房间，等对端

    ta, tb = _FakeTrack(), _FakeTrack()
    a.incoming.append(ta)
    b.incoming.append(tb)
    svc._join_bridge(b)

    assert a.peer is b and b.peer is a
    assert ta in b.pc.tracks and tb in a.pc.tracks  # 交叉转发
    svc._join_bridge(b)  # 幂等
    assert len(b.pc.tracks) == 1 and len(a.pc.tracks) == 1

    await svc._close_room("r1", "hangup")
    assert "r1" not in svc._rooms and a.closed and b.closed


class _StubSession:
    def __init__(self, busy: bool = False) -> None:
        self.commits = 0
        self.added: list[object] = []
        self.busy = busy
        self.queries: list[object] = []

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def execute(self, stmt: object) -> None:
        self.queries.append(stmt)
        return None

    async def scalar(self, stmt: object) -> str | None:
        self.queries.append(stmt)
        return "call_existing" if self.busy else None

    async def commit(self) -> None:
        self.commits += 1


class _StubSessionCtx:
    def __init__(self, session: _StubSession) -> None:
        self.session = session

    async def __aenter__(self) -> _StubSession:
        return self.session

    async def __aexit__(self, *args: object) -> None:
        return None


def _call_start_actor() -> AuthContext:
    return AuthContext(
        actor_id="pad_demo_01",
        role="device",
        elder_id="elder_001",
        device_id="pad_demo_01",
        room_id="room_a",
        identity_mode="verified",
    )


@pytest.mark.asyncio
async def test_start_without_online_staff_falls_back_to_work_order() -> None:
    """无在线护工：不再抛 503，改返回 work_order 让前端建求助工单兜底。"""
    from companion.care.sql_calls import SqlCallRecords

    session = _StubSession()
    records = SqlCallRecords(
        lambda: _StubSessionCtx(session),  # type: ignore[arg-type]
        clock=lambda: NOW,
        resolve_building=lambda _e: asyncio.sleep(0, result="b1"),
        online_staff=lambda: [],
    )
    body = SimpleNamespace(elder_id="elder_001", staff_id=None)
    out = cast(
        CallStartOut,
        await records.execute("start_human_call", _call_start_actor(), {"body": body}),
    )
    assert out.status == "work_order"
    assert session.commits == 0  # 无人接听，不写通话记录


@pytest.mark.asyncio
async def test_start_when_staff_busy_returns_busy_without_record() -> None:
    """护工已有未终态通话：第二通直接回 busy，不写记录、不推送。

    回归"两个长者同时呼叫同一护工，第二通响铃顶掉第一通"——现在第二通在
    后端就被拦下并回退留言工单，不再产生一条悬挂的 ringing。
    走真实 SQL 判定路径（stub 查库返回已有通话），不注入 staff_busy。
    """
    from companion.care.sql_calls import SqlCallRecords

    session = _StubSession(busy=True)
    pushed: list[dict[str, object]] = []

    async def push_staff(_s: str, event: dict[str, object]) -> bool:
        pushed.append(event)
        return True

    records = SqlCallRecords(
        lambda: _StubSessionCtx(session),  # type: ignore[arg-type]
        clock=lambda: NOW,
        resolve_building=lambda _e: asyncio.sleep(0, result="b1"),
        online_staff=lambda: ["staff_demo_a"],
        push_staff=push_staff,
    )
    body = SimpleNamespace(elder_id="elder_001", staff_id=None)
    out = cast(
        CallStartOut,
        await records.execute("start_human_call", _call_start_actor(), {"body": body}),
    )
    assert out.status == "busy"
    assert session.commits == 0  # 忙线不写通话记录
    assert session.added == []
    assert pushed == []  # 也不推来电，护工端响铃槽不会被顶掉


@pytest.mark.asyncio
async def test_busy_check_ignores_stale_rows_so_staff_not_locked_forever() -> None:
    """忙线判定必须带时效窗口：悬挂的 ringing/accepted 不能把护工永久锁死。

    通话链路没有超时收口，前端掉线会留下永远未终态的记录；若无窗口，
    一次历史悬挂就会让该护工之后所有呼叫都被回退成留言工单。
    """
    from companion.care.sql_calls import IN_CALL_STALE_AFTER, RINGING_STALE_AFTER, SqlCallRecords

    session = _StubSession(busy=False)
    records = SqlCallRecords(
        lambda: _StubSessionCtx(session),  # type: ignore[arg-type]
        clock=lambda: NOW,
        resolve_building=lambda _e: asyncio.sleep(0, result="b1"),
        online_staff=lambda: ["staff_demo_a"],
        push_staff=lambda _s, _e: asyncio.sleep(0, result=True),
    )
    body = SimpleNamespace(elder_id="elder_001", staff_id=None)
    out = cast(
        CallStartOut,
        await records.execute("start_human_call", _call_start_actor(), {"body": body}),
    )
    assert out.status == "ringing"  # 查库无未终态通话：正常发起

    # 判定 SQL 必须同时按状态和时效过滤
    select_stmts = [q for q in session.queries if "call_records" in str(q)]
    assert select_stmts, "忙线检测应查询 call_records"
    sql = str(select_stmts[-1])
    assert "created_at" in sql
    # 通话态的窗口锚点必须和收口任务一致：按接听时间算，不是按发起时间。
    # 只看 created_at 会在"发起满 2 小时但刚接听不久"时提前判空闲，
    # 而收口任务还没扫到——护工仍在通话中却又被派了新来电。
    assert "connected_at" in sql
    assert "coalesce" in sql.lower()
    params = select_stmts[-1].compile().params  # type: ignore[attr-defined]
    flat: list[str] = []
    for value in params.values():
        if isinstance(value, (list, tuple, set)):
            flat.extend(str(v) for v in value)
        else:
            flat.append(str(value))
    assert "ringing" in flat  # 响铃态占用护工
    assert any(v in ("accepted", "connected") for v in flat)  # 通话态占用护工
    assert RINGING_STALE_AFTER < IN_CALL_STALE_AFTER


@pytest.mark.asyncio
async def test_start_with_failed_push_falls_back_to_work_order() -> None:
    """护工被选中但推送失败：记录终态化 no_answer，同样回退工单。"""
    from companion.care.sql_calls import SqlCallRecords

    session = _StubSession()
    records = SqlCallRecords(
        lambda: _StubSessionCtx(session),  # type: ignore[arg-type]
        clock=lambda: NOW,
        resolve_building=lambda _e: asyncio.sleep(0, result="b1"),
        online_staff=lambda: ["staff_demo_a"],
        push_staff=lambda _s, _e: asyncio.sleep(0, result=False),
    )
    body = SimpleNamespace(elder_id="elder_001", staff_id=None)
    out = cast(
        CallStartOut,
        await records.execute("start_human_call", _call_start_actor(), {"body": body}),
    )
    assert out.status == "work_order"
    assert session.commits == 2  # 一次建 ringing，一次终态化 no_answer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("online", "busy", "push_ok", "reason", "status"),
    [
        ([], False, True, "no_staff", "work_order"),
        (["staff_demo_a"], True, True, "busy", "busy"),
        (["staff_demo_a"], False, False, "push_failed", "work_order"),
    ],
)
async def test_start_without_answer_files_backend_fallback_order(
    online: list[str], busy: bool, push_ok: bool, reason: str, status: str
) -> None:
    """发起阶段就没接通的三条路径，后端都要先建一张兜底工单。

    回归"平板端那次建单失败，这条 SOS 就没有任何工单"——现在后端先建一张，
    幂等键与平板端统一（sos-{call_id}），平板随后那次建单会命中同一来源事件。
    设备与房间必须用发起方自己的会话值：与平板端建单同源，合并时不会被判现场不一致。
    """
    from companion.care.sql_calls import SqlCallRecords

    session = _StubSession(busy=busy)
    orders: list[tuple[str, str, str, str, str | None, str | None]] = []

    async def fallback_order(
        call_id: str,
        elder_id: str,
        building_id: str,
        why: str,
        device_id: str | None = None,
        room_id: str | None = None,
    ) -> None:
        orders.append((call_id, elder_id, building_id, why, device_id, room_id))

    records = SqlCallRecords(
        lambda: _StubSessionCtx(session),  # type: ignore[arg-type]
        clock=lambda: NOW,
        resolve_building=lambda _e: asyncio.sleep(0, result="b1"),
        online_staff=lambda: online,
        push_staff=lambda _s, _e: asyncio.sleep(0, result=push_ok),
        fallback_order=fallback_order,
    )
    body = SimpleNamespace(elder_id="elder_001", staff_id=None)

    out = cast(
        CallStartOut,
        await records.execute("start_human_call", _call_start_actor(), {"body": body}),
    )

    assert out.status == status
    assert len(orders) == 1
    call_id, elder_id, building_id, why, device_id, room_id = orders[0]
    assert call_id == out.call_id  # 幂等键来源：平板端用 'sos-' + call_id
    assert (elder_id, building_id, why) == ("elder_001", "b1", reason)
    assert (device_id, room_id) == ("pad_demo_01", "room_a")


# ---------- 悬挂通话收口：响铃超时 → no_answer，接听后掉线 → ended ----------


class _ReapResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _ReapSession:
    """按执行顺序回放：第一条 UPDATE 是响铃收口，第二条是掉线收口，其后是时长补写。"""

    def __init__(
        self,
        ringing_rows: list[tuple[Any, ...]] | None = None,
        dropped_rows: list[tuple[Any, ...]] | None = None,
    ) -> None:
        self.results = [list(ringing_rows or []), list(dropped_rows or [])]
        self.commits = 0
        self.statements: list[Any] = []

    async def execute(self, stmt: Any) -> _ReapResult:
        self.statements.append(stmt)
        rows = self.results.pop(0) if self.results else []
        return _ReapResult(rows)

    async def commit(self) -> None:
        self.commits += 1


class _ReapSessionCtx:
    def __init__(self, session: _ReapSession) -> None:
        self.session = session

    async def __aenter__(self) -> _ReapSession:
        return self.session

    async def __aexit__(self, *args: object) -> None:
        return None


def _reap_records(
    session: _ReapSession,
    staff_events: list[dict[str, object]],
    elder_events: list[dict[str, object]],
    closed: list[str],
    orders: list[tuple[str, str, str, str]] | None = None,
    order_error: Exception | None = None,
) -> SqlCallRecords:
    async def push_staff(_target: str, event: dict[str, object]) -> bool:
        staff_events.append(event)
        return True

    async def push_elder(_target: str, event: dict[str, object]) -> bool:
        elder_events.append(event)
        return True

    async def close_room(room_id: str) -> int:
        closed.append(room_id)
        return 2

    fallback_order = None
    if orders is not None:

        async def fallback_order(
            call_id: str,
            elder_id: str,
            building_id: str,
            reason: str,
            device_id: str | None = None,
            room_id: str | None = None,
        ) -> None:
            if order_error is not None:
                raise order_error
            orders.append((call_id, elder_id, building_id, reason))

    return SqlCallRecords(
        lambda: _ReapSessionCtx(session),  # type: ignore[arg-type]
        clock=lambda: NOW,
        resolve_building=lambda _e: asyncio.sleep(0, result="b1"),
        push_staff=push_staff,
        push_elder=push_elder,
        close_room=close_room,
        fallback_order=fallback_order,
    )


@pytest.mark.asyncio
async def test_expire_stale_ringing_closes_row_notifies_and_files_order() -> None:
    """悬挂的 ringing 被收口成 no_answer，并按 call_id 补一张求助工单。

    回归"护工掉线/没点接听，这条记录永远停在 ringing，长者的 SOS 也没人跟进"——
    现在超窗即收口、按终态通知两端、销毁 8765 房间，并补单。
    """
    from companion.care.sql_calls import RINGING_STALE_AFTER

    session = _ReapSession([("call_stale", "elder_001", "staff_demo_a", "room_stale", "b1")])
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _reap_records(session, staff_events, elder_events, closed, orders)

    expired = await records.expire_stale_calls()

    assert expired == 1
    assert session.commits == 1
    assert closed == ["room_stale"]
    assert [e["event_type"] for e in elder_events] == ["call.response.v1", "call.ended.v1"]
    response = cast(dict[str, object], elder_events[0]["payload"])
    assert response["status"] == "no_answer"
    ended = cast(dict[str, object], elder_events[1]["payload"])
    assert ended["end_reason"] == "timeout"
    assert [e["event_type"] for e in staff_events] == ["call.ended.v1"]
    # 超时必须补单，否则这条求助只剩一条终态通话记录
    assert orders == [("call_stale", "elder_001", "b1", "timeout")]

    # 收口条件必须同时限定 status='ringing' 和 created_at 超窗：
    # 否则会把刚发起的响铃、或已经被接听的通话误改成终态。
    stmt = session.statements[0]
    sql = str(stmt)
    assert "call_records" in sql
    assert "created_at" in sql
    params = stmt.compile().params
    values = [str(v) for v in params.values()]
    assert "ringing" in values
    assert "no_answer" in values
    cutoffs = [v for v in params.values() if isinstance(v, datetime)]
    assert NOW - RINGING_STALE_AFTER in cutoffs  # created_at 阈值
    assert NOW in cutoffs  # ended_at


@pytest.mark.asyncio
async def test_expire_stale_calls_closes_dropped_in_call_without_order() -> None:
    """接听后掉线的通话收口成 ended：通知两端、关房间、写时长，但不补工单。

    那一通已经接通过，长者已经和护工对上话；掉线只做收口，不该再压一张求助单。
    """
    from companion.care.sql_calls import IN_CALL_STALE_AFTER

    started = NOW - IN_CALL_STALE_AFTER - timedelta(hours=1)
    session = _ReapSession(
        [],
        [("call_drop", "elder_001", "staff_demo_a", "room_drop", started, started)],
    )
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _reap_records(session, staff_events, elder_events, closed, orders)

    expired = await records.expire_stale_calls()

    assert expired == 1
    assert closed == ["room_drop"]
    assert [e["event_type"] for e in elder_events] == ["call.ended.v1"]
    assert [e["event_type"] for e in staff_events] == ["call.ended.v1"]
    ended = cast(dict[str, object], elder_events[0]["payload"])
    assert ended["end_reason"] == "timeout"
    assert ended["duration_ms"] == int((NOW - started).total_seconds() * 1000)
    assert orders == []  # 掉线不补单

    # 判定必须认 accepted/connected，且按 connected_at（缺省回退 created_at）算窗口
    stmt = session.statements[1]
    params = stmt.compile().params
    flat: list[str] = []
    for value in params.values():
        if isinstance(value, (list, tuple, set)):
            flat.extend(str(v) for v in value)
        else:
            flat.append(str(value))
    assert any(v in ("accepted", "connected") for v in flat)
    assert "ended" in flat


@pytest.mark.asyncio
async def test_expire_stale_calls_survives_fallback_order_failure() -> None:
    """补单失败不能拖垮收口：通知与关房间照常，错误只留痕。"""
    session = _ReapSession([("call_stale", "elder_001", "staff_demo_a", "room_stale", "b1")])
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _reap_records(
        session, staff_events, elder_events, closed, orders, RuntimeError("db down")
    )

    assert await records.expire_stale_calls() == 1
    assert closed == ["room_stale"]
    assert [e["event_type"] for e in elder_events] == ["call.response.v1", "call.ended.v1"]
    assert orders == []


@pytest.mark.asyncio
async def test_expire_stale_calls_without_rows_notifies_nobody() -> None:
    """没有悬挂通话时什么都不做：不推事件、不关房间、不补单。"""
    session = _ReapSession()
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _reap_records(session, staff_events, elder_events, closed, orders)

    assert await records.expire_stale_calls() == 0
    assert staff_events == []
    assert elder_events == []
    assert closed == []
    assert orders == []


@pytest.mark.asyncio
async def test_call_reaper_job_sweeps_periodically_and_stops_on_exit() -> None:
    """收口任务按周期扫描，退出上下文后不再扫；单轮异常不能拖垮循环。"""
    from companion.care.call_reaper import CallReaperJob

    sweeps: list[int] = []

    class _Records:
        async def expire_stale_calls(self) -> int:
            sweeps.append(1)
            if len(sweeps) == 1:
                raise RuntimeError("db down")
            return 0

    job = CallReaperJob(
        records=cast(SqlCallRecords, _Records()),
        poll_interval=timedelta(seconds=0.01),
    )
    async with job.running():
        await asyncio.sleep(0.08)
    assert len(sweeps) >= 2  # 第一轮抛错后循环仍然继续
    after_exit = len(sweeps)
    await asyncio.sleep(0.05)
    assert len(sweeps) == after_exit


@pytest.mark.asyncio
async def test_bridge_offer_rebuilds_stale_room_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一身份残留旧房间时再发起新通话：主动清理旧通道重建，不再被 SESSION_FORBIDDEN 拒绝。

    回归护工第二遍接听失败：上一通没走到 /rtc/bridge/close，旧 channel 占着身份。
    """
    from companion.voice import runtime as runtime_mod

    rt = runtime_mod.SpeechRuntime(
        runtime_mod.SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test")
    )

    class _FakeWS:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def send(self, text: str) -> None:
            self.sent.append(text)

        async def close(self) -> None:
            return None

    async def fake_connect(_url: str) -> _FakeWS:
        return _FakeWS()

    async def fake_login(_ws: object, _uid: str, _role: str) -> None:
        return None

    async def fake_flush(_key: object, _rid: str, _channel: object) -> None:
        return None

    monkeypatch.setattr(rt, "_connect", fake_connect)
    monkeypatch.setattr(rt, "_bridge_login", fake_login)
    monkeypatch.setattr(rt, "_flush_bridge_ice", fake_flush)

    key = ("staff", "staff_demo_a")
    stale_ws = _FakeWS()
    stale = runtime_mod.BridgeChannel(
        role="staff",
        actor_id="staff_demo_a",
        room_id="old_room",
        uid="staff-staff_demo_a",
        ws=stale_ws,
    )
    rt._bridge_channels[key] = stale

    # 新房间 offer：旧通道被清理、建新通道、发出 offer，且不再抛 SESSION_FORBIDDEN
    task = asyncio.create_task(rt.bridge_offer("staff", "staff_demo_a", "new_room", "v=0 offer"))
    await asyncio.sleep(0)  # 让 offer 发出并挂到 answer future
    new_channel = rt._bridge_channels[key]
    assert new_channel is not stale
    assert new_channel.room_id == "new_room"
    assert any("new_room" in frame for frame in new_channel.ws.sent)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ---------- 服务端收口：终态通知两端 + 销毁桥接房间 ----------


def _notify_records(
    staff_events: list[dict[str, object]],
    elder_events: list[dict[str, object]],
    closed: list[str],
) -> SqlCallRecords:
    async def push_staff(_target: str, event: dict[str, object]) -> bool:
        staff_events.append(event)
        return True

    async def push_elder(_target: str, event: dict[str, object]) -> bool:
        elder_events.append(event)
        return True

    async def close_room(room_id: str) -> int:
        closed.append(room_id)
        return 2

    return SqlCallRecords(
        lambda: None,  # type: ignore[arg-type]
        clock=lambda: NOW,
        resolve_building=lambda _e: asyncio.sleep(0, result="b1"),
        push_staff=push_staff,
        push_elder=push_elder,
        close_room=close_room,
    )


@pytest.mark.asyncio
async def test_finish_ended_notifies_both_sides_and_closes_room() -> None:
    """长者挂断：两端都收到 call.ended.v1，8765 房间由服务端收口。

    回归"长者端挂断后护工端还显示通话中"——之前 finish 只改库，不通知对端。
    """
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    records = _notify_records(staff_events, elder_events, closed)
    elder = AuthContext(
        actor_id="pad_demo_01", role="device", device_id="pad_demo_01", identity_mode="generic"
    )

    await records._notify_finish(
        elder,
        CallFinish(call_id="call_1", status="ended", end_reason="hangup_elder"),
        staff_id="staff_demo_a",
        elder_id="elder_demo_a",
        room_id="room_1",
        duration_ms=1200,
        now=NOW,
    )

    assert closed == ["room_1"]
    assert [e["event_type"] for e in elder_events] == ["call.ended.v1"]
    assert [e["event_type"] for e in staff_events] == ["call.ended.v1"]
    payload = cast(dict[str, object], staff_events[0]["payload"])
    assert payload["end_reason"] == "hangup_elder"
    assert payload["duration_ms"] == 1200


@pytest.mark.asyncio
async def test_staff_decline_tells_elder_and_closes_room() -> None:
    """护工拒接：长者端收到 call.response.v1(declined) + call.ended.v1，不再干等。"""
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    records = _notify_records(staff_events, elder_events, closed)
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")

    await records._notify_finish(
        staff,
        CallFinish(call_id="call_2", status="declined", end_reason="user_declined"),
        staff_id="staff_demo_a",
        elder_id="elder_demo_a",
        room_id="room_2",
        duration_ms=0,
        now=NOW,
    )

    assert closed == ["room_2"]
    assert [e["event_type"] for e in elder_events] == ["call.response.v1", "call.ended.v1"]
    response = cast(dict[str, object], elder_events[0]["payload"])
    assert response["status"] == "declined"
    # user_declined 不在契约枚举里，按发起方角色归一成 hangup_staff
    ended = cast(dict[str, object], elder_events[1]["payload"])
    assert ended["end_reason"] == "hangup_staff"


@pytest.mark.asyncio
async def test_accepted_keeps_room_open() -> None:
    """接听成功：只告诉长者"已接听"，房间必须留着，否则通话刚通就被拆。"""
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    records = _notify_records(staff_events, elder_events, closed)
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")

    await records._notify_finish(
        staff,
        CallFinish(call_id="call_3", status="accepted"),
        staff_id="staff_demo_a",
        elder_id="elder_demo_a",
        room_id="room_3",
        duration_ms=0,
        now=NOW,
    )

    assert closed == []
    assert staff_events == []
    assert [e["event_type"] for e in elder_events] == ["call.response.v1"]
    payload = cast(dict[str, object], elder_events[0]["payload"])
    assert payload["status"] == "accepted"


@pytest.mark.asyncio
async def test_close_bridge_room_closes_only_matching_legs() -> None:
    """按 room_id 收口只关该房间的两条腿，别把别的通话一起拆了。"""
    from companion.voice import runtime as runtime_mod

    rt = runtime_mod.SpeechRuntime(
        runtime_mod.SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test")
    )

    class _FakeWS:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def send(self, text: str) -> None:
            self.sent.append(text)

        async def close(self) -> None:
            return None

    def _channel(role: str, actor_id: str, room_id: str) -> object:
        return runtime_mod.BridgeChannel(
            role=role, actor_id=actor_id, room_id=room_id, uid=f"{role}-{actor_id}", ws=_FakeWS()
        )

    rt._bridge_channels[("device", "pad_demo_01")] = _channel("device", "pad_demo_01", "room_x")
    rt._bridge_channels[("staff", "staff_demo_a")] = _channel("staff", "staff_demo_a", "room_x")
    rt._bridge_channels[("staff", "staff_other")] = _channel("staff", "staff_other", "room_y")

    closed = await rt.close_bridge_room("room_x")

    assert closed == 2
    assert ("device", "pad_demo_01") not in rt._bridge_channels
    assert ("staff", "staff_demo_a") not in rt._bridge_channels
    assert ("staff", "staff_other") in rt._bridge_channels


# ---------- 回执状态守卫：接听与超时收口并发时不能互相覆盖 ----------


class _FinishResult:
    def __init__(self, row: object | None = None, rowcount: int = 1) -> None:
        self._row = row
        self.rowcount = rowcount

    def scalar_one_or_none(self) -> object | None:
        return self._row


class _FinishSession:
    """按语句类型分流：SELECT 回行、UPDATE 回受影响行数。"""

    def __init__(self, rows: list[object], update_rowcount: int = 1) -> None:
        self.rows = list(rows)
        self.update_rowcount = update_rowcount
        self.commits = 0
        self.statements: list[Any] = []

    async def execute(self, stmt: Any) -> _FinishResult:
        self.statements.append(stmt)
        if str(stmt).lstrip().upper().startswith("UPDATE"):
            return _FinishResult(rowcount=self.update_rowcount)
        return _FinishResult(row=self.rows.pop(0) if self.rows else None)

    async def scalar(self, stmt: Any) -> str | None:
        self.statements.append(stmt)
        row = self.rows.pop(0) if self.rows else None
        return getattr(row, "status", None)

    async def commit(self) -> None:
        self.commits += 1


class _FinishSessionCtx:
    def __init__(self, session: _FinishSession) -> None:
        self.session = session

    async def __aenter__(self) -> _FinishSession:
        return self.session

    async def __aexit__(self, *args: object) -> None:
        return None


def _call_row(status: str = "ringing") -> SimpleNamespace:
    return SimpleNamespace(
        call_id="call_race",
        staff_id="staff_demo_a",
        elder_id="elder_001",
        room_id="room_race",
        building_id="b1",
        status=status,
        connected_at=None,
    )


def _finish_records(
    session: _FinishSession,
    staff_events: list[dict[str, object]],
    elder_events: list[dict[str, object]],
    closed: list[str],
    orders: list[tuple[str, str, str, str]] | None = None,
) -> SqlCallRecords:
    async def push_staff(_target: str, event: dict[str, object]) -> bool:
        staff_events.append(event)
        return True

    async def push_elder(_target: str, event: dict[str, object]) -> bool:
        elder_events.append(event)
        return True

    async def close_room(room_id: str) -> int:
        closed.append(room_id)
        return 2

    fallback_order = None
    if orders is not None:

        async def fallback_order(
            call_id: str,
            elder_id: str,
            building_id: str,
            reason: str,
            device_id: str | None = None,
            room_id: str | None = None,
        ) -> None:
            orders.append((call_id, elder_id, building_id, reason))

    return SqlCallRecords(
        lambda: _FinishSessionCtx(session),  # type: ignore[arg-type]
        clock=lambda: NOW,
        resolve_building=lambda _e: asyncio.sleep(0, result="b1"),
        push_staff=push_staff,
        push_elder=push_elder,
        close_room=close_room,
        fallback_order=fallback_order,
    )


@pytest.mark.asyncio
async def test_finish_losing_race_with_reaper_never_overwrites_terminal() -> None:
    """护工接听与超时收口并发：收口先落地，接听回执不能把终态改回 accepted。

    回归"接听回执无条件 UPDATE 覆盖终态"——收口任务上线后这条竞态会真的发生：
    收口已通知两端并销毁房间，接听再覆盖成 accepted 会让库里显示通话中、
    实际房间早没了。过期回执必须幂等返回当前状态，且不得再通知对端。
    """
    session = _FinishSession([_call_row("ringing"), _call_row("no_answer")], update_rowcount=0)
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _finish_records(session, staff_events, elder_events, closed, orders)
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")

    out = cast(
        Any,
        await records.execute(
            "finish_human_call",
            staff,
            {"body": CallFinish(call_id="call_race", status="accepted")},
        ),
    )

    assert out.status == "no_answer"  # 按当前终态幂等返回，不覆盖
    assert session.commits == 0  # 没写进去
    assert elder_events == []  # 也不再通知：对端已经收过终态
    assert staff_events == []
    assert closed == []
    assert orders == []  # 赢下竞态的一方（收口）已经补过单，落败方不得再补一张

    # UPDATE 必须带状态守卫（WHERE status = 读到的状态）
    updates = [s for s in session.statements if str(s).lstrip().upper().startswith("UPDATE")]
    assert updates, "应发出带守卫的 UPDATE"
    assert "status" in str(updates[-1])


@pytest.mark.asyncio
async def test_finish_applies_and_notifies_when_no_race() -> None:
    """没有并发时照常写入并通知对端，守卫不能把正常回执也挡掉。"""
    session = _FinishSession([_call_row("ringing")], update_rowcount=1)
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _finish_records(session, staff_events, elder_events, closed, orders)
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")

    out = cast(
        Any,
        await records.execute(
            "finish_human_call",
            staff,
            {"body": CallFinish(call_id="call_race", status="accepted")},
        ),
    )

    assert out.status == "accepted"
    assert session.commits == 1
    assert [e["event_type"] for e in elder_events] == ["call.response.v1"]
    assert closed == []  # 接听后房间必须留着
    assert orders == []  # 接听成功不补单


@pytest.mark.asyncio
async def test_finish_declined_files_fallback_order() -> None:
    """护工拒接：按 call_id 补一张求助工单，长者的 SOS 不能只变成一条 declined。"""
    session = _FinishSession([_call_row("ringing")], update_rowcount=1)
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _finish_records(session, staff_events, elder_events, closed, orders)
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")

    out = cast(
        Any,
        await records.execute(
            "finish_human_call",
            staff,
            {
                "body": CallFinish(
                    call_id="call_race", status="declined", end_reason="user_declined"
                )
            },
        ),
    )

    assert out.status == "declined"
    assert orders == [("call_race", "elder_001", "b1", "declined")]
    assert [e["event_type"] for e in elder_events] == ["call.response.v1", "call.ended.v1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["busy", "no_answer"])
async def test_finish_busy_or_no_answer_files_fallback_order(status: str) -> None:
    """护工忙线 / 明确未接听：同样按 call_id 补一张求助工单。

    忙线是真实路径：8765 桥接不允许同一护工同时在两个房间，第二通 answer() 会被
    拒绝并回 busy——那一通长者按下的 SOS 同样没人跟进，不能只留一条终态记录。
    """
    session = _FinishSession([_call_row("ringing")], update_rowcount=1)
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _finish_records(session, staff_events, elder_events, closed, orders)
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")

    out = cast(
        Any,
        await records.execute(
            "finish_human_call",
            staff,
            {"body": CallFinish(call_id="call_race", status=status)},
        ),
    )

    assert out.status == status
    assert orders == [("call_race", "elder_001", "b1", status)]
    assert [e["event_type"] for e in elder_events] == ["call.response.v1", "call.ended.v1"]
    assert closed == ["room_race"]  # 终态必须收口桥接房间


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["declined", "busy", "no_answer"])
async def test_finish_after_connected_never_files_second_order(status: str) -> None:
    """已经接通过的通话不再补单：那一通护工已经服务过，不该再压一张求助单。"""
    session = _FinishSession([_call_row("accepted")], update_rowcount=1)
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _finish_records(session, staff_events, elder_events, closed, orders)
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")

    out = cast(
        Any,
        await records.execute(
            "finish_human_call",
            staff,
            {"body": CallFinish(call_id="call_race", status=status)},
        ),
    )

    assert out.status == status
    assert orders == []  # 补单只针对"从未接通过"的求助


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["declined", "busy", "no_answer"])
async def test_replayed_finish_receipt_never_files_second_order(status: str) -> None:
    """同一条回执重放（前端重试 / 网络重发）：终态幂等早退，不补第二张单、不再通知。

    幂等键虽然能挡住重复落库，但重复的通知会让长者端反复播报"已通知工作人员"，
    重复的补单调用也会多打一次建单事务——这一层必须自己挡住。
    """
    session = _FinishSession([_call_row(status)], update_rowcount=1)
    staff_events: list[dict[str, object]] = []
    elder_events: list[dict[str, object]] = []
    closed: list[str] = []
    orders: list[tuple[str, str, str, str]] = []
    records = _finish_records(session, staff_events, elder_events, closed, orders)
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")

    out = cast(
        Any,
        await records.execute(
            "finish_human_call",
            staff,
            {"body": CallFinish(call_id="call_race", status=status)},
        ),
    )

    assert out.status == status  # 幂等返回当前终态
    assert session.commits == 0  # 不再写
    assert orders == []
    assert elder_events == []
    assert staff_events == []
    assert closed == []


@pytest.mark.asyncio
async def test_call_fallback_order_keys_on_call_id_and_locates_scene() -> None:
    """兜底工单用 call_id 做幂等键，并带上设备与物理房间（不是桥接房间）。

    幂等键必须与平板端建单一致（sos-{call_id}）：发起阶段后端先建一张，平板端随后
    那次建单命中同一来源事件直接返回已有工单，不会给同一次求助出两张单。
    """
    from companion.care.sql_port import call_fallback_order

    captured: dict[str, Any] = {}

    class _Repo:
        async def create_order(
            self,
            elder_id: str,
            building_id: str,
            body: Any,
            created_at: datetime,
            device_id: str,
            room_id: str,
        ) -> str:
            captured.update(
                elder_id=elder_id,
                building_id=building_id,
                body=body,
                created_at=created_at,
                device_id=device_id,
                room_id=room_id,
            )
            return "wo_1"

    async def device_room(_elder_id: str) -> tuple[str, str]:
        return "pad_demo_01", "room_a"

    create = call_fallback_order(cast(Any, _Repo()), device_room, lambda: NOW)
    assert create is not None
    await create("call_1", "elder_001", "b1", "timeout")

    assert captured["body"].source_event_id == "sos-call_1"
    assert captured["body"].kind == "help_request"
    assert captured["device_id"] == "pad_demo_01"
    assert captured["room_id"] == "room_a"
    assert captured["building_id"] == "b1"


@pytest.mark.asyncio
async def test_call_fallback_order_uses_caller_scene_without_resolver() -> None:
    """发起方带了设备与房间时直接用，不再反查：与平板端建单同源，合并不会被判不一致。"""
    from companion.care.sql_port import call_fallback_order

    captured: dict[str, Any] = {}

    class _Repo:
        async def create_order(
            self,
            elder_id: str,
            building_id: str,
            body: Any,
            created_at: datetime,
            device_id: str,
            room_id: str,
        ) -> str:
            captured.update(device_id=device_id, room_id=room_id, body=body)
            return "wo_1"

    async def device_room(_elder_id: str) -> None:
        raise AssertionError("带了现场就不应再反查")

    create = call_fallback_order(cast(Any, _Repo()), device_room, lambda: NOW)
    assert create is not None
    await create("call_1", "elder_001", "b1", "push_failed", "pad_demo_01", "room_a")

    assert (captured["device_id"], captured["room_id"]) == ("pad_demo_01", "room_a")
    assert captured["body"].source_event_id == "sos-call_1"


@pytest.mark.asyncio
async def test_call_fallback_order_refuses_when_scene_is_ambiguous() -> None:
    """长者没有唯一可派单设备时不猜：抛错由调用方留痕，不建错房间的单。"""
    from companion.care.sql_port import call_fallback_order

    class _Repo:
        async def create_order(self, *args: Any, **kwargs: Any) -> str:
            raise AssertionError("歧义时不应建单")

    async def device_room(_elder_id: str) -> None:
        return None

    create = call_fallback_order(cast(Any, _Repo()), device_room, lambda: NOW)
    assert create is not None
    with pytest.raises(ContractError):
        await create("call_1", "elder_001", "b1", "declined")


def test_call_fallback_order_disabled_without_resolver() -> None:
    """没装配设备解析时返回 None：通话侧只记日志，不静默建错单。"""
    from companion.care.sql_port import call_fallback_order

    assert call_fallback_order(cast(Any, object()), None, lambda: NOW) is None


@pytest.mark.asyncio
async def test_call_fallback_order_uses_default_detail_for_unknown_reason() -> None:
    """新增状态忘了配文案时也要把单建出来：求助不能因为一句文案缺失而消失。"""
    from companion.care.sql_port import CALL_FALLBACK_DEFAULT_DETAIL, call_fallback_order

    captured: dict[str, Any] = {}

    class _Repo:
        async def create_order(self, elder_id: str, building_id: str, body: Any, *args: Any) -> str:
            captured["body"] = body
            return "wo_1"

    async def device_room(_elder_id: str) -> tuple[str, str]:
        return "pad_demo_01", "room_a"

    create = call_fallback_order(cast(Any, _Repo()), device_room, lambda: NOW)
    assert create is not None
    await create("call_1", "elder_001", "b1", "some_new_status")

    assert captured["body"].detail == CALL_FALLBACK_DEFAULT_DETAIL
    assert captured["body"].source_event_id == "sos-call_1"
