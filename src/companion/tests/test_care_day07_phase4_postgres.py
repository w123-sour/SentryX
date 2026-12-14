"""G3 第四阶段：E25 用药计划变更、医生审批与提醒快照的真库闭环。"""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from httpx import Response
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import Plan
from companion.care.reminders import ensure_due_reminders
from companion.care.sql_receipts import ReceiptScope
from companion.contracts.ports import AuthContext
from companion.domain import models
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.tests.test_care_day05_postgres import (
    START,
    RecordingPublisher,
    ScopedReminderRepository,
)
from companion.tests.test_care_day07_phase3_postgres import (
    DATABASE,
    Seed,
    care_app,
    care_port,
    committed_sessions,
    contexts,
    isolated_sessions,
    make_plan,
    make_reminder,
    seed_platform,
    tick,
    token_for,
)
from companion.tests.test_care_reminder_timeline import FakeClock

pytestmark = pytest.mark.skipif(
    not DATABASE, reason="TEST_DATABASE_URL must point to a migrated PostgreSQL test database"
)

CHANGES = "/api/v1/medication-plan-changes"


def headers(token: str, key: str | None = None) -> dict[str, str]:
    result = {"Authorization": f"Bearer {token}"}
    if key is not None:
        result["Idempotency-Key"] = key
    return result


def change_body(plan: Plan, version: int, **changes: object) -> dict[str, object]:
    return {
        "elder_id": plan.elder_id,
        "plan_id": plan.plan_id,
        "base_plan_version": version,
        "changes": changes,
        "reason": "教学用药调整",
    }


async def plan_row(
    sessions: async_sessionmaker[AsyncSession], plan_id: str
) -> models.MedicationPlan:
    async with sessions() as session:
        row = await session.get(models.MedicationPlan, plan_id)
        assert row is not None
        return row


async def cleanup_changes(
    sessions: async_sessionmaker[AsyncSession], seed: Seed, change_ids: list[str]
) -> None:
    async with sessions.begin() as session:
        await session.execute(
            delete(models.CareIdempotencyReceipt).where(
                or_(
                    models.CareIdempotencyReceipt.target_id.in_(change_ids or [""]),
                    models.CareIdempotencyReceipt.actor_id.in_(
                        (seed.staff, seed.doctor, seed.outside_staff)
                    ),
                )
            )
        )
        await session.execute(
            delete(models.MedicationPlanChange).where(
                models.MedicationPlanChange.elder_id == seed.elder
            )
        )


async def test_e25_staff_apply_doctor_reject_then_approve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        plan = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药A")
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        change_ids: list[str] = []

        async with care_app(monkeypatch, sessions, platform, writes) as client:
            staff_token = await token_for(platform, actors["staff"])
            doctor_token = await token_for(platform, actors["doctor"])

            # A：护工提交后仍是 A / v1，医生端能看到同一条待审批申请。
            submitted = await client.post(
                CHANGES,
                headers=headers(staff_token, "apply-1"),
                json=change_body(plan, 1, medication_label="教学用药B"),
            )
            assert submitted.status_code == 200, submitted.text
            pending = submitted.json()["data"]
            change_ids.append(pending["change_id"])
            assert (pending["status"], pending["base_plan_version"]) == ("pending", 1)
            row = await plan_row(sessions, plan.plan_id)
            assert (row.version, row.medication_label) == (1, "教学用药A")

            doctor_list = await client.get(
                CHANGES, params={"status": "pending"}, headers=headers(doctor_token)
            )
            assert doctor_list.status_code == 200
            assert [item["change_id"] for item in doctor_list.json()["data"]["items"]] == [
                pending["change_id"]
            ]

            # B：驳回不改计划，审批人、时间与意见可追溯。
            rejected = await client.post(
                f"{CHANGES}/{pending['change_id']}/review",
                headers=headers(doctor_token, "review-reject"),
                json={"decision": "reject", "note": "剂量说明不清"},
            )
            assert rejected.status_code == 200, rejected.text
            rejected_data = rejected.json()["data"]
            assert rejected_data["status"] == "rejected"
            assert rejected_data["reviewed_by"] == seed.doctor
            assert rejected_data["review_note"] == "剂量说明不清"
            assert rejected_data["reviewed_at"] is not None
            row = await plan_row(sessions, plan.plan_id)
            assert (row.version, row.medication_label) == (1, "教学用药A")

            # C：重新申请后批准，计划进入 B / v2，未申请字段保持原值。
            again = await client.post(
                CHANGES,
                headers=headers(staff_token, "apply-2"),
                json=change_body(plan, 1, medication_label="教学用药B"),
            )
            assert again.status_code == 200, again.text
            approved_id = again.json()["data"]["change_id"]
            change_ids.append(approved_id)
            approved = await client.post(
                f"{CHANGES}/{approved_id}/review",
                headers=headers(doctor_token, "review-approve"),
                json={"decision": "approve", "note": "已核对医嘱"},
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()["data"]["status"] == "approved"
            row = await plan_row(sessions, plan.plan_id)
            assert (row.version, row.medication_label) == (2, "教学用药B")
            assert row.schedule_times == ["08:00"]
            assert row.starts_on == START.date()

            staff_list = await client.get(
                CHANGES, params={"elder_id": seed.elder}, headers=headers(staff_token)
            )
            statuses = {
                item["change_id"]: item["status"] for item in staff_list.json()["data"]["items"]
            }
            assert statuses == {change_ids[0]: "rejected", approved_id: "approved"}

        await cleanup_changes(sessions, seed, change_ids)


async def test_e25_direct_update_blocks_stale_request_then_resubmit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        plan = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药A")
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        change_ids: list[str] = []

        async with care_app(monkeypatch, sessions, platform, writes) as client:
            staff_token = await token_for(platform, actors["staff"])
            doctor_token = await token_for(platform, actors["doctor"])
            body = change_body(plan, 1, medication_label="教学用药B")
            stale_id = (
                await client.post(CHANGES, headers=headers(staff_token, "stale-apply"), json=body)
            ).json()["data"]["change_id"]
            change_ids.append(stale_id)

            # D：审批前医生直接把计划改成 C / v2。
            direct = await client.patch(
                f"/api/v1/elders/{seed.elder}/medications/{plan.plan_id}",
                headers=headers(doctor_token, "direct-update"),
                json={"medication_label": "教学用药C", "expected_version": 1},
            )
            assert direct.status_code == 200, direct.text
            assert direct.json()["data"]["version"] == 2
            stale_patch = await client.patch(
                f"/api/v1/elders/{seed.elder}/medications/{plan.plan_id}",
                headers=headers(doctor_token),
                json={"medication_label": "过期操作", "expected_version": 1},
            )
            assert stale_patch.status_code == 409
            row = await plan_row(sessions, plan.plan_id)
            assert (row.version, row.medication_label) == (2, "教学用药C")

            # 旧申请不能覆盖新版本，且仍保持待处理。
            blocked = await client.post(
                f"{CHANGES}/{stale_id}/review",
                headers=headers(doctor_token, "stale-review"),
                json={"decision": "approve", "note": "按旧版本批准"},
            )
            assert blocked.status_code == 409
            assert blocked.json()["error"]["code"] == "STATE_CONFLICT"
            row = await plan_row(sessions, plan.plan_id)
            assert (row.version, row.medication_label) == (2, "教学用药C")
            async with sessions() as session:
                stale = await session.get(models.MedicationPlanChange, stale_id)
                assert stale is not None and stale.status == "pending"
                # 直接修改保留独立回执，不应伪造护工申请。
                receipt = (
                    await session.scalars(
                        select(models.CareIdempotencyReceipt).where(
                            models.CareIdempotencyReceipt.operation == "update_plan",
                            models.CareIdempotencyReceipt.target_id == plan.plan_id,
                        )
                    )
                ).one()
                assert receipt.actor_id == seed.doctor
                assert receipt.created_at is not None
                assert receipt.response["request"]["expected_version"] == 1
                assert receipt.response["result"] == {
                    "elder_id": seed.elder,
                    "version": 2,
                    "before": {"medication_label": "教学用药A"},
                    "after": {"medication_label": "教学用药C"},
                    "trace_id": direct.headers["X-Trace-Id"],
                }
                requests = await session.scalar(
                    select(func.count())
                    .select_from(models.MedicationPlanChange)
                    .where(models.MedicationPlanChange.plan_id == plan.plan_id)
                )
                assert requests == 1

            rejected = await client.post(
                f"{CHANGES}/{stale_id}/review",
                headers=headers(doctor_token, "stale-reject"),
                json={"decision": "reject", "note": "计划已改版"},
            )
            assert rejected.status_code == 200
            resubmitted = await client.post(
                CHANGES,
                headers=headers(staff_token, "apply-v2"),
                json=change_body(plan, 2, medication_label="教学用药B"),
            )
            assert resubmitted.status_code == 200, resubmitted.text
            fresh_id = resubmitted.json()["data"]["change_id"]
            change_ids.append(fresh_id)
            approved = await client.post(
                f"{CHANGES}/{fresh_id}/review",
                headers=headers(doctor_token, "review-v2"),
                json={"decision": "approve", "note": "按新版本批准"},
            )
            assert approved.status_code == 200, approved.text
            row = await plan_row(sessions, plan.plan_id)
            assert (row.version, row.medication_label) == (3, "教学用药B")

        await cleanup_changes(sessions, seed, change_ids)


async def test_e25_direct_update_rolls_back_on_receipt_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        doctor = contexts(seed)["doctor"]
        plan = await make_plan(sessions, platform, doctor, seed.elder, "教学用药A")
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        token = await token_for(platform, doctor)

        def fail_save(*args: object, **kwargs: object) -> None:
            raise RuntimeError("receipt unavailable")

        monkeypatch.setattr(ReceiptScope, "save", fail_save)
        async with care_app(monkeypatch, sessions, platform, writes) as client:
            response = await client.patch(
                f"/api/v1/elders/{seed.elder}/medications/{plan.plan_id}",
                headers=headers(token),
                json={"medication_label": "教学用药B", "expected_version": 1},
            )
            assert response.status_code == 500
        row = await plan_row(sessions, plan.plan_id)
        assert (row.version, row.medication_label) == (1, "教学用药A")


async def test_e25_permissions_and_revoked_binding_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        plan = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药A")
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        doctor_token = await token_for(platform, actors["doctor"])
        staff_token = await token_for(platform, actors["staff"])
        outside_token = await token_for(platform, actors["outside"])
        family_token = await token_for(platform, actors["family"])
        device_token = await token_for(platform, actors["device"])
        unbound_token = await token_for(
            platform,
            AuthContext(actor_id=f"{seed.doctor}_unbound", role="doctor", identity_mode="generic"),
        )
        operator_token = await token_for(
            platform,
            AuthContext(
                actor_id=f"{seed.staff}_operator", role="operator", identity_mode="generic"
            ),
        )
        change_ids: list[str] = []

        async with care_app(monkeypatch, sessions, platform, writes) as client:
            body = change_body(plan, 1, medication_label="教学用药B")
            change_id = (
                await client.post(CHANGES, headers=headers(staff_token, "perm-apply"), json=body)
            ).json()["data"]["change_id"]
            change_ids.append(change_id)
            review_path = f"{CHANGES}/{change_id}/review"
            review_body = {"decision": "approve", "note": "核对通过"}

            # 越权角色与未绑定医生：直接修改、审批、跨楼栋申请都没有写入。
            for token in (operator_token, family_token, device_token, unbound_token, staff_token):
                denied = await client.patch(
                    f"/api/v1/elders/{seed.elder}/medications/{plan.plan_id}",
                    headers=headers(token, "deny-update"),
                    json={"medication_label": "越权药名", "expected_version": 1},
                )
                assert denied.status_code == 403
            for token in (unbound_token, staff_token, family_token, operator_token):
                denied = await client.post(
                    review_path, headers=headers(token, "deny-review"), json=review_body
                )
                assert denied.status_code == 403
            cross = await client.post(
                CHANGES, headers=headers(outside_token, "cross-apply"), json=body
            )
            assert cross.status_code == 403
            row = await plan_row(sessions, plan.plan_id)
            assert (row.version, row.medication_label) == (1, "教学用药A")

            missing_key = await client.post(
                review_path, headers=headers(doctor_token), json=review_body
            )
            assert missing_key.status_code == 422
            assert missing_key.json()["error"]["code"] == "VALIDATION_ERROR"

            approved = await client.post(
                review_path, headers=headers(doctor_token, "perm-approve"), json=review_body
            )
            assert approved.status_code == 200, approved.text
            approved_data = approved.json()["data"]
            replay = await client.post(
                review_path, headers=headers(doctor_token, "perm-approve"), json=review_body
            )
            assert replay.status_code == 200
            assert replay.json()["data"] == approved_data
            changed_note = await client.post(
                review_path,
                headers=headers(doctor_token, "perm-approve"),
                json={"decision": "approve", "note": "换了备注"},
            )
            assert changed_note.status_code == 409
            assert changed_note.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

            # 审批成功后撤销医生绑定：同键重放重新校验权限，不返回历史回执。
            async with sessions.begin() as session:
                binding = await session.scalar(
                    select(models.AccessBinding).where(
                        models.AccessBinding.actor_id == seed.doctor,
                        models.AccessBinding.elder_id == seed.elder,
                    )
                )
                assert binding is not None
                await session.delete(binding)
            revoked = await client.post(
                review_path, headers=headers(doctor_token, "perm-approve"), json=review_body
            )
            assert revoked.status_code == 403
            assert revoked.json()["data"] is None

        await cleanup_changes(sessions, seed, change_ids)


async def test_e25_concurrent_review_and_competing_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with committed_sessions() as (sessions, prefix):
        seed = await seed_platform(sessions, prefix)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        plan = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药A")
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        change_ids: list[str] = []

        async with care_app(monkeypatch, sessions, platform, writes) as client:
            staff_token = await token_for(platform, actors["staff"])
            doctor_token = await token_for(platform, actors["doctor"])

            async def submit(key: str, version: int) -> str:
                response = await client.post(
                    CHANGES,
                    headers=headers(staff_token, key),
                    json=change_body(plan, version, medication_label="教学用药B"),
                )
                assert response.status_code == 200, response.text
                change_id = str(response.json()["data"]["change_id"])
                change_ids.append(change_id)
                return change_id

            async def review(change_id: str, decision: str, key: str) -> Response:
                return await client.post(
                    f"{CHANGES}/{change_id}/review",
                    headers=headers(doctor_token, key),
                    json={"decision": decision, "note": decision},
                )

            # 同一申请并发批准与驳回：仅一方成功，另一方收到状态冲突。
            decided = await submit("race-review", 1)
            approve, reject = await asyncio.gather(
                review(decided, "approve", "race-approve"),
                review(decided, "reject", "race-reject"),
            )
            assert sorted([approve.status_code, reject.status_code]) == [200, 409]
            winner = approve if approve.status_code == 200 else reject
            async with sessions() as session:
                row = await session.get(models.MedicationPlanChange, decided)
                assert row is not None and row.status == winner.json()["data"]["status"]
                receipts = await session.scalar(
                    select(func.count())
                    .select_from(models.CareIdempotencyReceipt)
                    .where(models.CareIdempotencyReceipt.target_id == decided)
                )
                assert receipts == 1
            base_after_race = (await plan_row(sessions, plan.plan_id)).version
            assert base_after_race == (2 if winner is approve else 1)

            # 两张相同基线的申请并发批准：只有一张生效，另一张保持待处理。
            first = await submit("race-a", base_after_race)
            second = await submit("race-b", base_after_race)
            racing = await asyncio.gather(
                review(first, "approve", "race-a"), review(second, "approve", "race-b")
            )
            assert sorted(response.status_code for response in racing) == [200, 409]
            failed = next(response for response in racing if response.status_code == 409)
            assert failed.json()["error"]["code"] == "STATE_CONFLICT"
            plan_after = await plan_row(sessions, plan.plan_id)
            assert plan_after.version == base_after_race + 1
            async with sessions() as session:
                for change_id, response in zip((first, second), racing, strict=True):
                    row = await session.get(models.MedicationPlanChange, change_id)
                    assert row is not None
                    expected = "approved" if response.status_code == 200 else "pending"
                    assert row.status == expected
                    receipts = await session.scalar(
                        select(func.count())
                        .select_from(models.CareIdempotencyReceipt)
                        .where(models.CareIdempotencyReceipt.target_id == change_id)
                    )
                    assert receipts == (1 if response.status_code == 200 else 0)

        await cleanup_changes(sessions, seed, change_ids)


async def test_e25_review_receipt_is_isolated_per_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        first = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药A")
        second = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药C")
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        doctor_token = await token_for(platform, actors["doctor"])
        staff_token = await token_for(platform, actors["staff"])
        change_ids: list[str] = []

        async with care_app(monkeypatch, sessions, platform, writes) as client:
            for index, plan in enumerate((first, second)):
                submitted = await client.post(
                    CHANGES,
                    headers=headers(staff_token, f"iso-{index}"),
                    json=change_body(plan, 1, medication_label="教学用药B"),
                )
                assert submitted.status_code == 200, submitted.text
                change_ids.append(submitted.json()["data"]["change_id"])

            # 同一医生、同一去重键、同内容，分别审批两张申请：回执按申请隔离。
            results: list[Response] = []
            for change_id in change_ids:
                results.append(
                    await client.post(
                        f"{CHANGES}/{change_id}/review",
                        headers=headers(doctor_token, "same-doctor-key"),
                        json={"decision": "approve", "note": "统一备注"},
                    )
                )
            assert [response.status_code for response in results] == [200, 200]
            assert results[0].json()["data"]["change_id"] != results[1].json()["data"]["change_id"]
            for plan in (first, second):
                row = await plan_row(sessions, plan.plan_id)
                assert (row.version, row.medication_label) == (2, "教学用药B")

        await cleanup_changes(sessions, seed, change_ids)


async def test_e25_approval_keeps_old_snapshot_and_new_slot_uses_new_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with committed_sessions() as (sessions, prefix):
        seed = await seed_platform(sessions, prefix)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        plan = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药A")
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        change_ids: list[str] = []
        clock = FakeClock(START)
        publisher = RecordingPublisher()
        publisher.fail = False
        reminder = await make_reminder(sessions, plan)

        async with care_app(monkeypatch, sessions, platform, writes) as client:
            staff_token = await token_for(platform, actors["staff"])
            doctor_token = await token_for(platform, actors["doctor"])
            change_id = (
                await client.post(
                    CHANGES,
                    headers=headers(staff_token, "snapshot-apply"),
                    json=change_body(plan, 1, medication_label="教学用药B"),
                )
            ).json()["data"]["change_id"]
            change_ids.append(change_id)
            approved = await client.post(
                f"{CHANGES}/{change_id}/review",
                headers=headers(doctor_token, "snapshot-approve"),
                json={"decision": "approve", "note": "生效"},
            )
            assert approved.status_code == 200, approved.text

        # 旧提醒的 T、T+5、T+10 重试仍用冻结快照 A / v1。
        await tick(sessions, platform, clock, plan.plan_id, publisher)
        for minute in (5, 10):
            clock.now = START + timedelta(minutes=minute)
            await tick(sessions, platform, clock, plan.plan_id, publisher)
        assert [call.payload.medication_label for call in publisher.calls] == ["教学用药A"] * 3
        assert len({call.payload.reference_id for call in publisher.calls}) == 1
        async with sessions() as session:
            stored = await session.get(models.ReminderInstance, reminder.reminder_id)
            assert stored is not None
            assert (stored.plan_version, stored.plan_snapshot["medication_label"]) == (
                1,
                "教学用药A",
            )

        # 变更生效后的下一个新时段：新提醒使用 B / v2。
        tomorrow = START + timedelta(days=1)
        scoped = ScopedReminderRepository(sessions, plan.plan_id)
        plans = await scoped.list_plans_for_date(tomorrow.date())
        assert len(plans) == 1
        (fresh,) = await ensure_due_reminders(
            plans[0], tomorrow.date(), now=tomorrow, repository=scoped
        )
        assert fresh.plan_version == 2
        assert fresh.plan_snapshot.medication_label == "教学用药B"
        clock.now = tomorrow
        await tick(sessions, platform, clock, plan.plan_id, publisher)
        latest = publisher.calls[-1]
        assert (latest.payload.medication_label, latest.payload.reference_id) == (
            "教学用药B",
            fresh.reminder_id,
        )

        await cleanup_changes(sessions, seed, change_ids)
