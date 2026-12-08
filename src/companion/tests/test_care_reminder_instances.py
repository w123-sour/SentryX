"""Verify reminder occurrence identity and immutable plan history."""

from datetime import UTC, date, datetime

import pytest

from companion.care.api import Plan
from companion.care.reminders import ReminderInstance, ensure_due_reminders

BUSINESS_DATE = date(2026, 12, 7)


class FakeReminderRepository:
    def __init__(self) -> None:
        self.instances: dict[tuple[str, datetime], ReminderInstance] = {}

    async def get_or_create(self, candidate: ReminderInstance) -> ReminderInstance:
        return self.instances.setdefault((candidate.plan_id, candidate.scheduled_at), candidate)


def make_plan() -> Plan:
    return Plan(
        plan_id="plan_demo_01",
        elder_id="elder_demo_a",
        version=1,
        medication_label="教学计划 A",
        schedule_times=["18:00", "00:05", "08:00"],
        starts_on=BUSINESS_DATE,
        ends_on=BUSINESS_DATE,
    )


async def test_due_slots_use_shanghai_day_and_are_returned_in_order() -> None:
    plan = make_plan()
    repository = FakeReminderRepository()
    before_midnight_slot = datetime(2026, 12, 6, 16, 4, 59, tzinfo=UTC)
    assert (
        await ensure_due_reminders(
            plan, BUSINESS_DATE, now=before_midnight_slot, repository=repository
        )
        == []
    )

    exact_morning_slot = datetime(2026, 12, 7, tzinfo=UTC)
    reminders = await ensure_due_reminders(
        plan, BUSINESS_DATE, now=exact_morning_slot, repository=repository
    )

    assert [reminder.scheduled_at for reminder in reminders] == [
        datetime(2026, 12, 6, 16, 5, tzinfo=UTC),
        exact_morning_slot,
    ]
    assert all(
        reminder.state == "waiting" and reminder.last_outcome is None for reminder in reminders
    )


async def test_duplicate_slot_keeps_original_id_and_plan_snapshot() -> None:
    plan = make_plan()
    repository = FakeReminderRepository()
    now = datetime(2026, 12, 7, tzinfo=UTC)
    original = await ensure_due_reminders(plan, BUSINESS_DATE, now=now, repository=repository)

    plan.schedule_times.append("12:00")
    updated_plan = Plan.model_validate(
        {**plan.model_dump(), "version": 2, "medication_label": "教学计划 B"}
    )
    repeated = await ensure_due_reminders(
        updated_plan, BUSINESS_DATE, now=now, repository=repository
    )
    later = await ensure_due_reminders(
        updated_plan,
        BUSINESS_DATE,
        now=datetime(2026, 12, 7, 4, tzinfo=UTC),
        repository=repository,
    )

    assert repeated == original == later[:2]
    assert len(repository.instances) == 3
    assert len({item.reminder_id for item in later}) == 3
    assert original[0].plan_version == 1
    assert original[0].plan_snapshot.medication_label == "教学计划 A"
    assert original[0].plan_snapshot.schedule_times == ("18:00", "00:05", "08:00")
    assert later[-1].plan_version == 2
    assert later[-1].plan_snapshot.medication_label == "教学计划 B"


@pytest.mark.parametrize("day", [date(2026, 12, 6), date(2026, 12, 8)])
async def test_reminders_are_skipped_outside_the_plan_dates(day: date) -> None:
    repository = FakeReminderRepository()
    assert (
        await ensure_due_reminders(
            make_plan(), day, now=datetime(2026, 12, 9, tzinfo=UTC), repository=repository
        )
        == []
    )
    assert repository.instances == {}


async def test_inactive_plan_cannot_create_reminders() -> None:
    plan = Plan.model_validate({**make_plan().model_dump(), "status": "inactive"})
    repository = FakeReminderRepository()
    assert (
        await ensure_due_reminders(
            plan,
            BUSINESS_DATE,
            now=datetime(2026, 12, 7, tzinfo=UTC),
            repository=repository,
        )
        == []
    )
    assert repository.instances == {}


async def test_naive_clock_value_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone"):
        await ensure_due_reminders(
            make_plan(),
            BUSINESS_DATE,
            now=datetime(2026, 12, 7),
            repository=FakeReminderRepository(),
        )
