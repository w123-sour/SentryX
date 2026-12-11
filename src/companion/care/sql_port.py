"""Build the persistent Care write port with platform-owned authorization callbacks."""

from collections.abc import Awaitable, Callable
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.confirmation import ReminderConfirmationPort
from companion.care.plan_changes import PlanChangeRequestPort
from companion.care.sql_plan_changes import PostgresPlanChangeRepository, PostgresPlanReviewPort
from companion.care.sql_reminders import PostgresReminderRepository
from companion.contracts.ports import AuthContext, DomainPort
from companion.platform.http import unavailable


class PostgresCareWrites:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime],
        resolve_building: Callable[[str], Awaitable[str | None]],
        authorize_thread: Callable[[str, AuthContext], Awaitable[bool]],
        authorize_elder: Callable[[AuthContext, str], Awaitable[bool]],
    ) -> None:
        self.reminders = PostgresReminderRepository(sessions)
        self._ports: dict[str, DomainPort] = {
            "confirm_reminder": ReminderConfirmationPort(
                self.reminders,
                clock,
                resolve_building,
                authorize_thread,
            ),
            "request_plan_change": PlanChangeRequestPort(
                PostgresPlanChangeRepository(sessions),
                authorize_elder,
                clock,
            ),
            "review_plan_change": PostgresPlanReviewPort(sessions, authorize_elder, clock),
        }

    async def execute(
        self,
        operation: str,
        actor: AuthContext,
        arguments: dict[str, object],
    ) -> object:
        port = self._ports.get(operation)
        if port is None:
            raise unavailable()
        return await port.execute(operation, actor, arguments)
