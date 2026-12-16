"""Run the Care browser checks on a disposable local companion_test transaction."""

import asyncio
import json
import os
import socket
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import uvicorn
from sqlalchemy import select
from sqlalchemy.engine import make_url
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from companion import main
from companion.care.api import Order, OrderIn
from companion.care.work_order_recovery import RecoveryOutcome, WorkOrderRecoveryService
from companion.contracts.ports import AuthContext
from companion.dialogue import defaults
from companion.domain import models
from companion.mcp.audit import InMemoryMcpAuditSink
from companion.mcp.care_server import PortCareWorkOrderBusiness
from companion.platform.db_store import SqlPlatformRepository
from companion.tests.test_care_day07_phase3_postgres import (
    START,
    FakeClock,
    RecordingPublisher,
    contexts,
    isolated_sessions,
    make_plan,
    make_reminder,
    seed_platform,
    tick,
    token_for,
)
from companion.tests.test_voice_turn_id_frozen import _channel, _runtime


async def check(mp: pytest.MonkeyPatch) -> None:
    url = os.environ["TEST_DATABASE_URL"]
    db = make_url(url)
    if db.database != "companion_test" or db.host not in ("localhost", "127.0.0.1"):
        raise ValueError("Use the isolated local companion_test database")
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        plan = await make_plan(sessions, platform, contexts(seed)["doctor"], seed.elder, "教学用药")
        await make_reminder(sessions, plan)
        clock = FakeClock(START)
        publisher = RecordingPublisher()
        publisher.fail = False
        await tick(sessions, platform, clock, plan.plan_id, publisher)
        (call,) = publisher.calls
        mp.setattr(main, "_now_utc", lambda: clock.now)
        tokens = {k: await token_for(platform, v) for k, v in contexts(seed).items()}
        registration = uuid4().hex
        async with sessions.begin() as session:
            session.add(
                models.DeviceRegistration(device_id=seed.device, registration_token=registration)
            )

        events: list[dict[str, object]] = []
        runtime = _runtime(events)
        channel = _channel("sess_" + uuid4().hex)
        channel.device_id = seed.device
        runtime._channels[seed.device] = channel
        for text in (
            "快来帮我，测试甲",
            "快来帮我，测试乙",
            "快来帮我，测试丙",
            "快来帮我，测试丁",
        ):
            await runtime._emit_transcript(
                channel, {"type": "call_text", "kind": "asr_final", "text": text}
            )
        logout_turn = channel.turn_id
        assert logout_turn and len(events) == 4
        outage_payload = events[2]["payload"]
        assert isinstance(outage_payload, dict)
        outage_turn = str(outage_payload["turn_id"])
        payload = events[1]["payload"]
        assert isinstance(payload, dict)
        fault_turn = str(payload["turn_id"])
        audit = InMemoryMcpAuditSink()
        mp.setattr(defaults, "LoggingMcpAuditSink", lambda: audit)
        mp.setattr(runtime, "probe", AsyncMock(return_value=True))
        mp.setattr(main, "_speech", runtime)
        mp.setattr(main, "_ensure_signaling_service", lambda *_: None)
        mp.setattr(main, "create_session_factory", lambda engine: sessions)
        settings = main.get_settings().model_copy(
            update={
                "database_url": url,
                "platform_store": "db",
                "dialogue_port": "real",
                "mcp_tool_enabled": True,
                "mcp_tool_max_retries": 1,
                "tts_adapter": "mock",
            }
        )
        mp.setattr(main, "get_settings", lambda: settings)
        mp.setattr(defaults, "get_settings", lambda: settings)

        # Exercise failures both before delivery and after the actual Care write.
        original = PortCareWorkOrderBusiness.__call__
        lost: list[str] = []
        unavailable: list[str] = []

        async def drop_reply(
            self: PortCareWorkOrderBusiness, body: OrderIn, actor: AuthContext
        ) -> Order:
            if body.source_event_id in (outage_turn, logout_turn):
                unavailable.append(body.source_event_id)
                raise TimeoutError
            order = await original(self, body, actor)
            if body.source_event_id == fault_turn and len(lost) < 2:
                lost.append(order.order_id)
                raise TimeoutError
            return order

        mp.setattr(PortCareWorkOrderBusiness, "__call__", drop_reply)
        app = main.create_app(
            authorizer=main._default_authorizer,
            pad_dist=Path("frontend/pad"),
            web_dist=Path("frontend/web"),
        )
        lock = asyncio.Lock()
        # A rollback-only fixture shares one connection, unlike a production pool.
        run_due = WorkOrderRecoveryService.run_due

        async def serialized_pass(service: WorkOrderRecoveryService) -> RecoveryOutcome | None:
            async with lock:
                return await run_due(service)

        mp.setattr(WorkOrderRecoveryService, "run_due", serialized_pass)

        @app.middleware("http")
        async def serialize(request: Request, call_next: RequestResponseEndpoint) -> Response:
            async with lock:
                return await call_next(request)

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            host, port = sock.getsockname()
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("server startup failed")
                    await asyncio.sleep(0.05)
                data = dict(
                    url=f"http://{host}:{port}",
                    tokens=tokens,
                    elder=seed.elder,
                    events=events,
                    call=call.model_dump(mode="json"),
                    cred=dict(device_id=seed.device, registration_token=registration),
                )
                child = await asyncio.create_subprocess_exec(
                    "node", "scripts/care_phase4_browser.cjs", stdin=asyncio.subprocess.PIPE
                )
                try:
                    async with asyncio.timeout(90):
                        await child.communicate(json.dumps(data).encode())
                finally:
                    if child.returncode is None:
                        child.kill()
                        await child.wait()
                assert child.returncode == 0
                assert len(lost) == 2 and lost[0] == lost[1]
                assert len(unavailable) == 4
                assert any(r.order_id and r.turn_id != fault_turn for r in audit.records)
                assert any(
                    r.turn_id == fault_turn
                    and r.attempts == 2
                    and r.code == "DEPENDENCY_UNAVAILABLE"
                    for r in audit.records
                )
                async with lock, sessions() as session:
                    orders = (
                        await session.scalars(
                            select(models.WorkOrder).where(
                                models.WorkOrder.elder_id == seed.elder,
                                models.WorkOrder.type == "help_request",
                            )
                        )
                    ).all()
                    assert len(orders) == 4
                    assert sum(o.source_event_id == logout_turn for o in orders) == 1
                    assert sum(o.source_event_id == outage_turn for o in orders) == 1
                    receipts = (
                        await session.scalars(
                            select(models.CareIdempotencyReceipt).where(
                                models.CareIdempotencyReceipt.target_id == seed.elder,
                                models.CareIdempotencyReceipt.operation
                                == "voice_order_recovery_v1",
                            )
                        )
                    ).all()
                    assert len(receipts) == 3 and all(
                        row.response["state"] == "done" for row in receipts
                    )
                    assert {row.response["order_id"] for row in receipts} == {
                        o.order_id
                        for o in orders
                        if o.source_event_id in (fault_turn, outage_turn, logout_turn)
                    }
                    assert [o.order_id for o in orders if o.source_event_id == fault_turn] == [
                        lost[0]
                    ]
                    assert all(o.detail and "测试" not in o.detail for o in orders)
                assert len(audit.records) == 4
                assert {r.turn_id for r in audit.records} == {o.source_event_id for o in orders}
                print("PASS MCP audit, three durable recoveries, one order per turn")
                for record in audit.records:
                    case = {
                        fault_turn: "lost_reply",
                        outage_turn: "before_write",
                        logout_turn: "session_changed_before_response",
                    }.get(record.turn_id, "normal")
                    assert record.attempts == (1 if case == "normal" else 2)
                    assert record.code == (None if case == "normal" else "DEPENDENCY_UNAVAILABLE")
                    print(
                        "AUDIT",
                        json.dumps(
                            {
                                "scenario": case,
                                "call_id": record.call_id,
                                "turn_id": record.turn_id,
                                "code": record.code,
                                "attempts": record.attempts,
                                "elapsed_ms": record.elapsed_ms,
                                "foreground_order_id": record.order_id,
                                "database_order_id": next(
                                    o.order_id
                                    for o in orders
                                    if o.source_event_id == record.turn_id
                                ),
                            }
                        ),
                    )
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=15)


if __name__ == "__main__":
    with pytest.MonkeyPatch.context() as patch:
        asyncio.run(check(patch))
