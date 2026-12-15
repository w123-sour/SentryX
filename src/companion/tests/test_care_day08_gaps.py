"""Day08 E10-C/D and E11, including duplicate deliveries on separate connections."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from companion.care.sources import verified_source
from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn, DialogueOut
from companion.dialogue.defaults import build_dialogue_port
from companion.domain import models
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.tests.test_care_day07_phase3_postgres import (
    DATABASE,
    START,
    FakeClock,
    care_app,
    care_port,
    committed_sessions,
    contexts,
    headers,
    isolated_sessions,
    seed_platform,
    token_for,
)
from companion.tests.test_voice_turn_id_frozen import _channel, _runtime
from companion.voice.turns import TurnRegistry

ORDERS = "/api/v1/work-orders"
START_SESSION = "/api/v1/health-sessions"
HEALTH = "/api/v1/health-records"
PENDING = HEALTH + "/pending-review"
TEXT = "快来帮我，我胸口疼"
postgres = pytest.mark.skipif(not DATABASE, reason="Requires migrated TEST_DATABASE_URL")


async def test_final_registry_scope_and_cancellation() -> None:
    runtime = _runtime([])
    channel = _channel("sess_verify")
    runtime._channels[channel.device_id] = channel
    actor = AuthContext(
        actor_id=channel.device_id,
        role="device",
        device_id=channel.device_id,
        binding_version=1,
        identity_mode="verified",
        elder_id="elder_test",
    )

    def verify(device: str, binding: int, turn: str, text: str) -> bool:
        return verified_source(
            runtime,
            actor.model_copy(update={"device_id": device, "binding_version": binding}),
            turn,
            text,
        )

    for kind in ("asr_partial", "asr_final"):
        await runtime._emit_transcript(channel, {"type": "call_text", "kind": kind, "text": TEXT})
        turn = channel.turn_id
        assert turn
        assert verify(channel.device_id, 1, turn, TEXT) == (kind == "asr_final")
    assert not verify("foreign", 1, turn, TEXT)
    assert not verify(channel.device_id, 2, turn, TEXT)
    assert not verify(channel.device_id, 1, turn, "不同内容")
    channel.session_id = "sess_other"
    assert not verify(channel.device_id, 1, turn, TEXT)
    channel.session_id = "sess_verify"
    runtime.turn_verifier.cancel(channel.device_id, channel.session_id, turn)
    assert not verify(channel.device_id, 1, turn, TEXT)
    runtime._channels.clear()
    await runtime.aclose()


@pytest.mark.parametrize(
    "purpose,status", [("health", "accepted"), ("health", "declined"), ("medication", "accepted")]
)
async def test_health_call_requires_matching_server_offer(purpose: str, status: str) -> None:
    runtime = _runtime([])
    channel = _channel("sess_calls")
    runtime._channels[channel.device_id] = channel
    now = datetime.now(UTC)
    envelope = {"event_id": "event_1", "occurred_at": now.isoformat(), "trace_id": "trace_1"}
    response = json.dumps(
        {
            **envelope,
            "event_type": "call.response.v1",
            "payload": {"call_id": "call_1", "status": status},
        }
    )
    verify = runtime.verify_health_call
    await runtime._handle_client_event(channel, response)
    assert not verify(channel.device_id, 1, "call_1")
    runtime._pending_calls[channel.device_id] = {
        **envelope,
        "event_type": "call.requested.v1",
        "payload": {
            "device_id": channel.device_id,
            "purpose": purpose,
            "call_id": "call_1",
            "reference_id": "ref_1",
            "expires_at": (now + timedelta(minutes=1)).isoformat(),
        },
    }
    await runtime._handle_client_event(channel, response)
    assert verify(channel.device_id, 1, "call_1") == (purpose == "health" and status == "accepted")
    assert not verify(channel.device_id, 2, "call_1")
    assert not verify(channel.device_id, 1, "call_other")
    runtime._channels.clear()
    await runtime.aclose()


@postgres
async def test_source_window_and_tombstone(monkeypatch: pytest.MonkeyPatch) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        runtime = _runtime([])
        now = 0.0
        runtime._turns = TurnRegistry(clock=lambda: now)
        channel = _channel("sess_window")
        channel.device_id = seed.device
        runtime._channels[seed.device] = channel
        writes = care_port(
            sessions, platform, PlatformAuthorizer(platform), FakeClock(START), runtime
        )
        device = headers(await token_for(platform, contexts(seed)["device"]))
        async with care_app(monkeypatch, sessions, platform, writes) as client:
            thread = (await client.post(START_SESSION, headers=device)).json()["data"]["thread_id"]

            async def record(source: str) -> int:
                return (
                    await client.post(
                        HEALTH,
                        headers=device,
                        json={
                            "thread_id": thread,
                            "source_event_id": source,
                            "chief_complaint": TEXT,
                        },
                    )
                ).status_code

            await runtime._handle_client_event(
                channel,
                json.dumps(
                    {
                        "event_type": "speech.cancel.v1",
                        "payload": {"turn_id": "sess_window-1", "reason": "interrupted"},
                    }
                ),
            )
            for kind in ("asr_partial", "asr_final"):
                await runtime._emit_transcript(
                    channel, {"type": "call_text", "kind": kind, "text": TEXT}
                )
                assert await record(channel.turn_id) == 403
            await runtime._emit_transcript(
                channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
            )
            expired = channel.turn_id
            now = 600.01
            assert await record(expired) == 403
            assert await platform.owns_active_thread(thread, contexts(seed)["device"])
            await runtime._emit_transcript(
                channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
            )
            valid = channel.turn_id
            for _ in range(129):
                await runtime._emit_transcript(
                    channel, {"type": "call_text", "kind": "asr_final", "text": "下一句"}
                )
            now += 599.99
            assert await record(valid) == 200
            assert await record(valid) == 200
            now += 1.0
            assert await record(valid) == 403
        runtime._channels.clear()
        await runtime.aclose()


@postgres
async def test_room_help_and_minimal_staff_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        actors = contexts(seed)
        actors["unknown"] = actors["device"].model_copy(
            update={"identity_mode": "generic", "elder_id": None}
        )
        auth = {k: headers(await token_for(platform, v), "order-test") for k, v in actors.items()}
        async with care_app(monkeypatch, sessions, platform, writes) as client:
            body = {
                "kind": "help_request",
                "source_event_id": "sos-" + uuid4().hex,
                "detail": "不可信内容",
            }
            for key in ("elder_id", "room_id", "device_id"):
                assert (
                    await client.post(ORDERS, headers=auth["unknown"], json={**body, key: "forged"})
                ).status_code == 422
            response = await client.post(ORDERS, headers=auth["unknown"], json=body)
            assert response.status_code == 200, response.text
            order = response.json()["data"]
            assert order["elder_id"] is None and order["room_id"] == seed.room
            assert order["device_id"] == seed.device and order["building_id"] == seed.building
            assert body["detail"] not in order["detail"]
            assert (await client.post(ORDERS, headers=auth["unknown"], json=body)).json()[
                "data"
            ] == order
            assert (await client.post(ORDERS, headers=auth["device"], json=body)).status_code == 403
            assert (await client.get(ORDERS, headers=auth["outside"])).json()["data"]["items"] == []
            assert (await client.get(ORDERS, headers=auth["staff"])).json()["data"]["items"] == [
                order
            ]
            assert (await client.get(ORDERS, headers=auth["doctor"])).json()["data"]["items"] == []
            for value in (165, 180):
                thread = (await client.post(START_SESSION, headers=auth["device"])).json()["data"][
                    "thread_id"
                ]
                result = await client.post(
                    HEALTH,
                    headers=auth["device"],
                    json={"thread_id": thread, "systolic": value, "chief_complaint": "私密主诉"},
                )
                assert result.status_code == 200, result.text
            for role in ("doctor", "family", "device", "unknown"):
                assert (await client.get(PENDING, headers=auth[role])).status_code == 403
            assert (await client.get(PENDING, headers=auth["outside"])).json()["data"]["total"] == 0
            page = await client.get(PENDING, headers=auth["staff"])
            assert page.status_code == 200, page.text
            items = {r["grade"]: r for r in page.json()["data"]["items"]}
            assert set(items) == {"yellow", "red"}
            for grade, r in items.items():
                assert set(r) == {
                    "record_id",
                    "thread_id",
                    "elder_id",
                    "recorded_at",
                    "grade",
                    "review_state",
                    "order_id",
                }
                assert r["order_id"]
                review = await client.post(
                    "/api/v1/health/hitl/resume",
                    headers={**auth["staff"], "Idempotency-Key": "review-" + grade},
                    json={"thread_id": r["thread_id"], "decision": "confirm", "note": "教学核对"},
                )
                assert review.status_code == (200 if grade == "yellow" else 403), review.text
                if grade == "yellow":
                    receipt = review.json()["data"]
                    assert receipt["systolic"] is None and receipt["chief_complaint"] is None
                    assert not receipt["matched_rules"]
                else:
                    follow_up = await client.post(
                        "/api/v1/health/hitl/resume",
                        headers={**auth["doctor"], "Idempotency-Key": "follow-up-red"},
                        json={
                            "thread_id": r["thread_id"],
                            "decision": "follow_up",
                            "note": "继续观察",
                        },
                    )
                    assert follow_up.json()["data"]["review_state"] == "pending_doctor"
            assert (await client.get(PENDING, headers=auth["staff"])).json()["data"]["items"] == [
                items["red"]
            ]
            # 无主求助不挂在长者名下，committed_sessions 按长者清理不会覆盖它。
            async with sessions.begin() as session:
                await session.execute(
                    delete(models.WorkOrder).where(
                        models.WorkOrder.source_event_id == body["source_event_id"]
                    )
                )


@postgres
@pytest.mark.parametrize("sequence", ["race", "closed", "sensitive", "red_first"])
async def test_compound_turn(monkeypatch: pytest.MonkeyPatch, sequence: str) -> None:
    async with committed_sessions() as (sessions, prefix):
        seed = await seed_platform(sessions, prefix)
        platform = SqlPlatformRepository(sessions)
        runtime = _runtime([])
        channel = _channel("sess_" + prefix)
        channel.device_id = seed.device
        runtime._channels[seed.device] = channel
        await runtime._emit_transcript(
            channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
        )
        turn = channel.turn_id
        assert turn
        writes = care_port(
            sessions,
            platform,
            PlatformAuthorizer(platform),
            FakeClock(START),
            runtime,
        )
        device = headers(await token_for(platform, contexts(seed)["device"]), "order-" + prefix)
        staff = await token_for(platform, contexts(seed)["staff"])
        doctor = headers(await token_for(platform, contexts(seed)["doctor"]))
        async with care_app(monkeypatch, sessions, platform, writes) as client:
            thread = (await client.post(START_SESSION, headers=device)).json()["data"]["thread_id"]
            record = {"source_event_id": turn, "chief_complaint": TEXT, "thread_id": thread}
            help_body = {"kind": "help_request", "source_event_id": turn, "detail": TEXT}
            for url, payload in ((HEALTH, record), (ORDERS, help_body)):
                assert (
                    await client.post(
                        url, headers=device, json={**payload, "source_event_id": "sess_forged-1"}
                    )
                ).status_code == 403
            if sequence in ("closed", "sensitive"):
                initial = await client.post(ORDERS, headers=device, json=help_body)
                assert initial.status_code == 200, initial.text
                order = initial.json()["data"]
                if sequence == "closed":
                    for op, data in (
                        ("claim", {"expected_version": 1}),
                        ("close", {"expected_version": 2, "resolution": "已处理"}),
                    ):
                        res = await client.post(
                            f"{ORDERS}/{order['order_id']}/{op}",
                            headers=headers(staff, op + "-compound"),
                            json=data,
                        )
                        assert res.status_code == 200, res.text
                else:
                    dialogue = build_dialogue_port(care=writes)
                    answer = await dialogue.execute(
                        "create_dialogue",
                        contexts(seed)["device"],
                        {
                            "body": DialogueIn(
                                request_id=prefix, thread_id=thread, turn_id=turn, text=TEXT
                            )
                        },
                    )
                    assert isinstance(answer, DialogueOut) and answer.route == "handoff"
                    elevated = await client.get(
                        f"{ORDERS}/{order['order_id']}", headers=headers(staff)
                    )
                    assert elevated.json()["data"]["kind"] == "sensitive_event"
            if sequence == "red_first":
                assert (await client.post(HEALTH, headers=device, json=record)).status_code == 200
            first, second, helped = await asyncio.gather(
                client.post(HEALTH, headers=device, json=record),
                client.post(HEALTH, headers=device, json=record),
                client.post(ORDERS, headers=device, json=help_body),
            )
            for response in (first, second, helped):
                assert response.status_code == 200, response.text
            saved = first.json()["data"]
            assert saved == second.json()["data"]
            assert saved["source_event_id"] == turn and saved["grade"] == "red"
            assert saved["order_id"] == helped.json()["data"]["order_id"]
            assert (
                await client.post(HEALTH, headers=device, json={**record, "systolic": 160})
            ).status_code == 409
            listed = await client.get(f"/api/v1/elders/{seed.elder}/health-records", headers=doctor)
            assert listed.json()["data"]["items"] == [saved]
            async with sessions() as session:
                row = (
                    await session.scalars(
                        select(models.WorkOrder).where(models.WorkOrder.elder_id == seed.elder)
                    )
                ).one()
                assert row.status == "open" and row.type == "health_alert"
                assert row.assignee_id is None and row.closed_at is None and row.resolution is None
                if sequence != "race":
                    assert row.version == {"closed": 4, "sensitive": 3, "red_first": 1}[sequence]
        runtime._channels.clear()
        await runtime.aclose()
