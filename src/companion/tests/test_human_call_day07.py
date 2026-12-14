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
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest

# 8765 信令服务是 scripts/ 下的独立进程，不在 companion 包内；为测桥接逻辑临时入 path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from companion.care.sql_calls import CallStartOut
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
    def __init__(self) -> None:
        self.commits = 0
        self.added: list[object] = []

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def execute(self, stmt: object) -> None:
        return None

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
