"""The product entry point, distinct from historical adapter tests."""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from companion.care.api import ConfirmIn, HealthIn, PlanIn
from companion.contracts.events import CallRequested
from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut, PersonaRef
from companion.dialogue.api import DialogueIn
from companion.main import create_app
from companion.voice.api import Candidate


class FakeAuth:
    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None

    async def authenticate(self, token: str) -> AuthContext | None:
        if token == "device-fixture":
            return AuthContext(
                actor_id="pad_demo_01",
                role="device",
                device_id="pad_demo_01",
                room_id="room_a",
                identity_mode="generic",
            )
        if token == "family-fixture":
            return AuthContext(actor_id="family_demo_a", role="family", identity_mode="generic")
        return None

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return arguments.get("session_id") != "other-session" and (
            operation != "get_elder" or actor.elder_id == arguments.get("elder_id")
        )

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        if payload.device_id != "pad_demo_01" or payload.registration_token != "fixture-only":
            return None
        return LoginOut(access_token="device-fixture", expires_at=datetime(2099, 1, 1, tzinfo=UTC))


class FakeDialogue:
    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        assert operation == "create_dialogue"
        assert actor.elder_id is None
        assert isinstance(arguments["body"], DialogueIn)
        return {
            "reply_text": "请问您想听什么剧种？",
            "route": "clarify",
            "needs_clarification": True,
        }


def test_registered_contract() -> None:
    app = create_app()
    schema = app.openapi()
    # 0011 +2 voiceprints (48→50)，Day06 +2 preferences (50→52)，
    # 2026-12 语音探测 +1 /health/voice → 53，SSE 流式对话 +1 → 54；
    # 手动认领 +2 claim-options/claim → 56，长期记忆 +2 → 58；
    # 真人通话 +6（/rtc/bridge/{offer,ice,close} + /api/v1/calls/{start,finish,list}）→ 64
    # Day09 健康采集会话 +1 → 65
    # Day09 健康采集会话、护工复核查询 +2 → 66
    # 设备凭证重置 +1 /api/v1/devices/{device_id}/credential → 65
    # ★ 上面三行来自三条分支：健康会话(65)+护工复核(66)+凭证重置，合并后共 +3 → 67
    assert schema["paths"]["/api/v1/health-sessions"]["post"]["security"]
    # E24 设备端仅查询本人原会话的恢复状态。
    assert sum(len(operations) for operations in schema["paths"].values()) == 68
    assert "/api/v1/auth/staff" not in schema["paths"]
    assert "/api/v1/auth/family" not in schema["paths"]
    assert schema["paths"]["/rtc/ice"]["post"]["security"]


def test_websocket_fails_closed_without_adapter() -> None:
    app = create_app(authorizer=FakeAuth(), signaling_origins=("https://test",))
    client = TestClient(app)
    path = "/ws/signaling/pad_demo_01"
    with (
        pytest.raises(WebSocketDisconnect) as failure,
        client.websocket_connect(path, headers={"origin": "https://other"}),
    ):
        pytest.fail("unexpected WebSocket connection")
    assert failure.value.code == 1008
    with (
        pytest.raises(WebSocketDisconnect) as failure,
        client.websocket_connect(
            path, headers={"origin": "https://test", "cookie": "device_session=device-fixture"}
        ),
    ):
        pytest.fail("unexpected WebSocket connection")
    assert failure.value.code == 1013


async def test_default_is_fail_closed() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        assert (await client.get("/healthz")).json() == {"status": "ok"}
        result = await client.post(
            "/api/v1/auth/device", json={"device_id": "pad_demo_01", "registration_token": "x"}
        )
        assert result.status_code == 503
        assert result.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
        result = await client.delete("/rtc/session/session1")
        assert result.status_code == 401
        assert result.headers["X-Trace-Id"] == result.json()["trace_id"]


async def test_injected_services_and_role_denials() -> None:
    app = create_app(authorizer=FakeAuth(), domain_ports={"dialogue": FakeDialogue()})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.post(
            "/api/v1/auth/device",
            json={"device_id": "pad_demo_01", "registration_token": "fixture-only"},
        )
        assert result.status_code == 200
        assert "HttpOnly" in result.headers["Set-Cookie"]
        headers = {"Authorization": "Bearer device-fixture"}
        result = await client.post(
            "/api/v1/dialogues",
            headers=headers,
            json={
                "request_id": "request1",
                "thread_id": "thread1",
                "turn_id": "turn1",
                "text": "放一个",
            },
        )
        assert result.json()["data"]["route"] == "clarify"
        assert (await client.get("/api/v1/elders/elder_other", headers=headers)).status_code == 403
        assert (
            await client.delete("/rtc/session/other-session", headers=headers)
        ).status_code == 403
        plan = {
            "medication_label": "教学用药",
            "schedule_times": ["08:00"],
            "starts_on": "2026-12-07",
        }
        assert (
            await client.post("/api/v1/elders/elder_a/medications", headers=headers, json=plan)
        ).status_code == 403
        result = await client.get(
            "/api/v1/family/reports/daily",
            headers={"Authorization": "Bearer family-fixture"},
            params={"elder_id": "elder_a", "business_date": "2026-12-07"},
        )
        assert result.status_code == 503


def test_validation_and_call_event() -> None:
    for fields in (
        {"schedule_times": ["09:00", "09:00"]},
        {"schedule_times": ["25:10"]},
        {"schedule_times": ["09:00"], "ends_on": "2026-12-06"},
    ):
        with pytest.raises(ValidationError):
            PlanIn.model_validate(
                {"medication_label": "模拟计划", "starts_on": "2026-12-07", **fields}
            )
    with pytest.raises(ValidationError):
        ConfirmIn.model_validate({"reminder_id": "r1", "confirmed": False, "thread_id": "t1"})
    with pytest.raises(ValidationError):
        HealthIn.model_validate({"thread_id": "t1", "systolic": 0})
    with pytest.raises(ValidationError):
        Candidate.model_validate({"candidate": "candidate:test"})
    event = CallRequested.model_validate(
        {
            "event_id": "e1",
            "occurred_at": "2026-12-07T08:00:00+08:00",
            "trace_id": "trace1",
            "payload": {
                "call_id": "c1",
                "device_id": "d1",
                "purpose": "medication",
                "reference_id": "r1",
                "expires_at": "2026-12-07T08:01:00+08:00",
            },
        }
    )
    assert event.occurred_at.hour == 0 and event.event_type == "call.requested.v1"


# Day06 G1 契约增量：call.requested.v1 的 plan_snapshot 三可选字段。
# 基线事件（无三字段）必须照常解析，三字段缺省 None，保证旧 outbox 行兼容。
_BASE_EVENT: dict[str, Any] = {
    "event_id": "e1",
    "occurred_at": "2026-12-07T08:00:00+08:00",
    "trace_id": "trace1",
    "payload": {
        "call_id": "c1",
        "device_id": "d1",
        "purpose": "medication",
        "reference_id": "r1",
        "expires_at": "2026-12-07T08:01:00+08:00",
    },
}


def test_call_requested_legacy_event_defaults_to_none() -> None:
    """旧格式载荷（无快照三字段）照常解析，三字段缺省 None。"""
    event = CallRequested.model_validate(_BASE_EVENT)
    assert event.payload.plan_id is None
    assert event.payload.medication_label is None
    assert event.payload.schedule_times is None


def test_call_requested_snapshot_round_trip() -> None:
    """带快照的新格式载荷，model_dump -> validate 往返一致。"""
    raw = {
        **_BASE_EVENT,
        "payload": {
            **_BASE_EVENT["payload"],
            "plan_id": "plan_demo_01",
            "medication_label": "模拟用药 A",
            "schedule_times": ["08:00", "20:00"],
        },
    }
    event = CallRequested.model_validate(raw)
    dumped = event.model_dump(mode="json")
    # Instant 会归一化到 UTC、dump 会补出 version/event_type 默认值，
    # 因此不断言 dumped == raw；验证往返一致性 + 三字段值原样保留。
    assert CallRequested.model_validate(dumped) == event
    assert dumped["payload"]["plan_id"] == "plan_demo_01"
    assert dumped["payload"]["medication_label"] == "模拟用药 A"
    assert dumped["payload"]["schedule_times"] == ["08:00", "20:00"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("plan_id", ""),  # Id 必填 1..64，空串非法
        ("plan_id", "p" * 65),  # 超 64 字符
        ("plan_id", "bad:id"),  # 含非法字符（Id 仅允许 [A-Za-z0-9_-]）
        ("medication_label", "药" * 129),  # Label 上限 128
    ],
)
def test_call_requested_snapshot_rejects_invalid_fields(field: str, value: object) -> None:
    """plan_id / medication_label 走冻结类型约束，非法值必须拒绝。"""
    raw = {
        **_BASE_EVENT,
        "payload": {**_BASE_EVENT["payload"], field: value},
    }
    with pytest.raises(ValidationError):
        CallRequested.model_validate(raw)
