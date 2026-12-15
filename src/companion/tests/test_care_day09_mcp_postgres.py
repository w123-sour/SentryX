"""Day09 阶段二：MCP 工单链路在真实库上的来源、摘要、去重与看板可见性。"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import Order, OrderIn
from companion.care.sql_port import VOICE_ORDER_DETAILS
from companion.dialogue.api import DialogueIn, DialogueOut
from companion.dialogue.defaults import build_dialogue_port
from companion.dialogue.trace import InMemoryTraceSink
from companion.domain import models
from companion.mcp.audit import InMemoryMcpAuditSink
from companion.mcp.care_server import PortCareWorkOrderBusiness
from companion.mcp.client import McpCareWorkOrderTool
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.platform.http import ContractError
from companion.tests.test_care_day07_phase3_postgres import (
    DATABASE,
    START,
    FakeClock,
    care_app,
    care_port,
    committed_sessions,
    contexts,
    headers,
    seed_platform,
    token_for,
)
from companion.tests.test_voice_turn_id_frozen import _channel, _runtime
from companion.voice.turns import TurnRegistry

ORDERS = "/api/v1/work-orders"
TEXT = "快来帮我，我的银行卡密码是 123456，房间的灯坏了"
postgres = pytest.mark.skipif(not DATABASE, reason="Requires migrated TEST_DATABASE_URL")


@postgres
async def test_mcp_work_order_source_summary_and_dedup(monkeypatch: pytest.MonkeyPatch) -> None:
    prefix = uuid4().hex
    async with committed_sessions() as (sessions, seed_prefix):
        seed = await seed_platform(sessions, seed_prefix)
        platform = SqlPlatformRepository(sessions)
        runtime = _runtime([])
        now = 0.0
        runtime._turns = TurnRegistry(clock=lambda: now)
        channel = _channel("sess_" + prefix)
        channel.device_id = seed.device
        runtime._channels[seed.device] = channel
        writes = care_port(
            sessions, platform, PlatformAuthorizer(platform), FakeClock(START), runtime
        )
        actors = contexts(seed)
        device = actors["device"]

        async def final_turn() -> str:
            await runtime._emit_transcript(
                channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
            )
            turn = channel.turn_id
            assert turn
            return turn

        async def create(turn: str, kind: str = "help_request", detail: str = TEXT) -> Order:
            result = await writes.execute(
                "create_work_order",
                device,
                {"body": OrderIn(source_event_id=turn, kind=kind, detail=detail)},
            )
            assert isinstance(result, Order)
            return result

        # T01：有效定稿事件分别提交求助与安全事项，返回真实工单与状态。
        help_order = await create(await final_turn())
        assert (help_order.kind, help_order.status) == ("help_request", "open")
        assert help_order.elder_id == seed.elder and help_order.building_id == seed.building
        assert help_order.detail == VOICE_ORDER_DETAILS["help_request"]
        assert TEXT not in help_order.detail

        sensitive_order = await create(await final_turn(), "sensitive_event")
        assert (sensitive_order.kind, sensitive_order.status) == ("sensitive_event", "open")
        assert sensitive_order.detail == VOICE_ORDER_DETAILS["sensitive_event"]
        assert TEXT not in sensitive_order.detail

        # T02：伪造来源被拒，且不新增工单；身份字段由契约拒绝。
        before = await _order_ids(sessions, seed.elder)
        with pytest.raises(ContractError) as forged:
            await create("sess_forged-1")
        assert forged.value.status_code == 403
        assert await _order_ids(sessions, seed.elder) == before

        # T03：partial 不产生新工单，过期定稿事件同样拒绝。
        await runtime._emit_transcript(
            channel, {"type": "call_text", "kind": "asr_partial", "text": TEXT}
        )
        with pytest.raises(ContractError) as partial:
            await create(channel.turn_id or "")
        assert partial.value.status_code == 403
        assert await _order_ids(sessions, seed.elder) == before

        expired_turn = await final_turn()
        now = 600.01
        with pytest.raises(ContractError) as expired:
            await create(expired_turn)
        assert expired.value.status_code == 403
        assert await _order_ids(sessions, seed.elder) == before

        # T04：漏服、健康告警、身份核验不得由设备工具创建。
        fresh = await final_turn()
        for kind in ("missed_dose", "health_alert", "identity_verify"):
            with pytest.raises(ContractError) as denied:
                await create(fresh, kind)
            assert denied.value.status_code == 403
        assert await _order_ids(sessions, seed.elder) == before

        # T08：同一合法事件重复提交（协议调用编号不同）返回原单，工单数不变。
        replay_turn = await final_turn()
        first = await create(replay_turn)
        second = await create(replay_turn)
        assert first.order_id == second.order_id
        assert len(await _order_ids(sessions, seed.elder)) == len(before) + 1

        # T05/T06：真实 HTTP 按键入口保持原行为，语音摘要不泄漏到任何工单。
        auth = {
            role: headers(await token_for(platform, actors[role]), "order-" + prefix)
            for role in ("device", "staff", "outside")
        }
        unknown = actors["device"].model_copy(update={"identity_mode": "generic", "elder_id": None})
        auth["unknown"] = headers(await token_for(platform, unknown), "order-" + prefix)
        async with care_app(monkeypatch, sessions, platform, writes) as client:
            unverified_body = {
                "kind": "help_request",
                "source_event_id": "sos-" + prefix,
                "detail": TEXT,
            }
            created = await client.post(ORDERS, headers=auth["unknown"], json=unverified_body)
            assert created.status_code == 200, created.text
            unverified = created.json()["data"]
            assert unverified["elder_id"] is None and TEXT not in unverified["detail"]
            repeated = await client.post(ORDERS, headers=auth["unknown"], json=unverified_body)
            assert repeated.json()["data"]["order_id"] == unverified["order_id"]

            call_source = "sos-" + uuid4().hex
            call_body = {
                "kind": "help_request",
                "source_event_id": call_source,
                "detail": "人工呼叫未接听，请回电",
            }
            verified = await client.post(ORDERS, headers=auth["device"], json=call_body)
            assert verified.status_code == 200, verified.text
            assert verified.json()["data"]["detail"] == call_body["detail"]
            assert (await client.post(ORDERS, headers=auth["device"], json=call_body)).json()[
                "data"
            ]["order_id"] == verified.json()["data"]["order_id"]

            board = await client.get(ORDERS, headers=auth["staff"])
            assert board.status_code == 200, board.text
            board_ids = {item["order_id"] for item in board.json()["data"]["items"]}
            assert {
                help_order.order_id,
                sensitive_order.order_id,
                verified.json()["data"]["order_id"],
            } <= board_ids
            outside = await client.get(ORDERS, headers=auth["outside"])
            assert outside.json()["data"]["items"] == []

        async with sessions() as session:
            rows = (
                await session.scalars(
                    select(models.WorkOrder).where(
                        models.WorkOrder.source_event_id.in_(
                            [
                                help_order.source_event_id,
                                sensitive_order.source_event_id,
                                unverified_body["source_event_id"],
                                call_source,
                            ]
                        )
                    )
                )
            ).all()
            assert len(rows) == 4
            assert all(TEXT not in (row.detail or "") for row in rows)
            assert len({row.source_event_id for row in rows}) == 4

        # 无主求助不挂在长者名下，committed_sessions 按长者清理不会覆盖它，这里显式删除。
        async with sessions.begin() as session:
            await session.execute(
                delete(models.WorkOrder).where(
                    models.WorkOrder.source_event_id.in_(
                        [
                            help_order.source_event_id,
                            sensitive_order.source_event_id,
                            unverified_body["source_event_id"],
                            call_source,
                        ]
                    )
                )
            )

        runtime._channels.clear()
        await runtime.aclose()


@postgres
async def test_e26_dialogue_to_mcp_single_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """E26：求助规则经同进程 MCP 调用 Care，回执、数据库、审计与看板一致。"""
    prefix = uuid4().hex
    async with committed_sessions() as (sessions, seed_prefix):
        seed = await seed_platform(sessions, seed_prefix)
        platform = SqlPlatformRepository(sessions)
        runtime = _runtime([])
        now = 0.0
        runtime._turns = TurnRegistry(clock=lambda: now)
        channel = _channel("sess_" + prefix)
        channel.device_id = seed.device
        runtime._channels[seed.device] = channel
        writes = care_port(
            sessions, platform, PlatformAuthorizer(platform), FakeClock(START), runtime
        )
        actors = contexts(seed)
        device = actors["device"]
        await runtime._emit_transcript(
            channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
        )
        turn = channel.turn_id
        assert turn

        audit = InMemoryMcpAuditSink()
        tool = McpCareWorkOrderTool(business=PortCareWorkOrderBusiness(writes), audit=audit)
        traces = InMemoryTraceSink()
        dialogue = build_dialogue_port(care=writes, work_orders=tool, traces=traces)
        body = DialogueIn(
            request_id="req-" + prefix,
            thread_id="thread-" + prefix,
            turn_id=turn,
            text=TEXT,
        )

        outcome = await dialogue.execute("create_dialogue", device, {"body": body})
        assert isinstance(outcome, DialogueOut) and outcome.route == "handoff"
        trace = traces.records[-1]
        assert trace.ux_code == "UX-09" and trace.work_order_created
        order_id = trace.work_order_id
        assert order_id

        async with sessions() as session:
            rows = (
                await session.scalars(
                    select(models.WorkOrder).where(models.WorkOrder.source_event_id == turn)
                )
            ).all()
        assert len(rows) == 1
        assert (
            rows[0].order_id == order_id and rows[0].detail == VOICE_ORDER_DETAILS["help_request"]
        )
        assert TEXT not in rows[0].detail

        assert len(audit.records) == 1
        recorded = audit.records[0]
        assert (recorded.order_id, recorded.status, recorded.attempts) == (order_id, "open", 1)
        assert recorded.turn_id == turn and recorded.code is None

        trace = traces.records[-1]
        assert trace.ux_code == "UX-09" and trace.work_order_id == order_id
        assert "care.work_order.create" in trace.tool_calls

        auth = {
            role: headers(await token_for(platform, actors[role]), "order-" + prefix)
            for role in ("staff", "outside")
        }
        async with care_app(monkeypatch, sessions, platform, writes) as client:
            board = await client.get(ORDERS, headers=auth["staff"])
            assert board.status_code == 200, board.text
            assert order_id in {item["order_id"] for item in board.json()["data"]["items"]}
            outside = await client.get(ORDERS, headers=auth["outside"])
            assert outside.json()["data"]["items"] == []

        # 同 request_id 重放走对话缓存；新 request_id 同 turn 再走一次 MCP，业务仍只有一单。
        repeated = await dialogue.execute("create_dialogue", device, {"body": body})
        assert repeated == outcome
        assert len(traces.records) == 1
        again = body.model_copy(update={"request_id": "req2-" + prefix})
        second = await dialogue.execute("create_dialogue", device, {"body": again})
        assert isinstance(second, DialogueOut) and second.route == "handoff"
        assert traces.records[-1].work_order_id == order_id
        assert len(audit.records) == 2 and len({item.call_id for item in audit.records}) == 2
        async with sessions() as session:
            total = await session.scalar(
                select(func.count())
                .select_from(models.WorkOrder)
                .where(models.WorkOrder.source_event_id == turn)
            )
        assert total == 1

        runtime._channels.clear()
        await runtime.aclose()


async def _order_ids(sessions: async_sessionmaker[AsyncSession], elder_id: str) -> set[str]:
    async with sessions() as session:
        rows = await session.scalars(
            select(models.WorkOrder).where(models.WorkOrder.elder_id == elder_id)
        )
        return {row.order_id for row in rows}
