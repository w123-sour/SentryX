"""E24 durable recovery receipts. Only an authenticated, verified turn can enqueue.

The existing Care receipt operation namespace is the durable idempotency boundary.
Never persist a bearer or a transcript. A receipt permits reconciliation after a
restart, but a new order additionally requires the live turn proof.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Protocol

from pydantic import TypeAdapter
from sqlalchemy import ColumnElement, DateTime, Select, cast, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import OrderIn, RecoveryStatus
from companion.care.sources import CareSpeech, verified_source
from companion.care.sql_port import VOICE_ORDER_DETAILS
from companion.care.sql_work_orders import lock_source, merge_order
from companion.care.work_order_recovery import (
    DEFAULT_MAX_ATTEMPTS,
    FailureNotice,
    RecoveryRejected,
    RecoveryTask,
    WorkOrderRecoveryService,
)
from companion.contracts.ports import AuthContext
from companion.domain.models import (
    CareIdempotencyReceipt as Receipt,
)
from companion.domain.models import (
    Device,
    DeviceBinding,
    Elder,
    PlatformSession,
    Room,
    WorkOrder,
)
from companion.platform.http import ContractError, fingerprint_for_hash, session_fingerprint

LOG = logging.getLogger(__name__)
_OPERATION = "voice_order_recovery_v1"
_CODEC = TypeAdapter(RecoveryTask)


class Failure(Protocol):
    @property
    def turn_id(self) -> str: ...
    @property
    def kind(self) -> str: ...
    @property
    def code(self) -> str: ...
    @property
    def mcp_call_id(self) -> str: ...
    @property
    def retries(self) -> int: ...


def _key(source: str) -> str:
    return hashlib.sha256(f"{_OPERATION}:{source}".encode()).hexdigest()


def _match(source: str) -> Select[Receipt]:
    return select(Receipt).where(
        Receipt.operation == _OPERATION, Receipt.receipt_id == _key(source)
    )


async def _identity(
    db: AsyncSession,
    task: RecoveryTask,
    fingerprint: str,
) -> AuthContext | None:
    # Lock the binding and the exact, still-active original session during the write.
    query = (
        select(PlatformSession)
        .join(DeviceBinding, PlatformSession.device_id == DeviceBinding.device_id)
        .join(Device, Device.device_id == DeviceBinding.device_id)
        .join(Room, Room.room_id == DeviceBinding.room_id)
        .join(Elder, Elder.elder_id == DeviceBinding.elder_id)
        .where(
            PlatformSession.device_id == task.device_id,
            PlatformSession.role == "device",
            PlatformSession.identity_mode == "verified",
            PlatformSession.elder_id == task.elder_id,
            PlatformSession.binding_version == task.binding_version,
            PlatformSession.room_id == DeviceBinding.room_id,
            PlatformSession.expires_at > datetime.now(UTC),
            DeviceBinding.elder_id == task.elder_id,
            DeviceBinding.binding_version == task.binding_version,
            Device.status == "active",
            Room.status == "active",
            Elder.status == "active",
        )
        .with_for_update(read=True)
    )
    for row in await db.scalars(query):
        if fingerprint_for_hash(row.token) == fingerprint:
            return AuthContext(
                actor_id=row.actor_id,
                role="device",
                identity_mode="verified",
                elder_id=row.elder_id,
                room_id=row.room_id,
                device_id=row.device_id,
                binding_version=row.binding_version,
            )
    return None


class RecoveryQueue:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], speech: CareSpeech | None):
        self.sessions = sessions
        self.speech = speech
        self.service = WorkOrderRecoveryService(
            self,
            resolve_actor=self.resolve,
            lookup_order=self.lookup,
            create_order=self.create,
        )

    async def handoff(self, event: Failure) -> None:
        raise RecoveryRejected("FORBIDDEN")

    async def handoff_verified(self, event: Failure, actor: AuthContext, detail: str) -> None:
        if (
            not self.speech
            or not actor.device_id
            or not event.turn_id.startswith("sess_")
            or not verified_source(self.speech, actor, event.turn_id, detail)
        ):
            raise RecoveryRejected("FORBIDDEN")
        voice_session = self.speech.session_for_text(
            actor.device_id, actor.binding_version, event.turn_id, detail
        )
        if not voice_session:
            raise RecoveryRejected("FORBIDDEN")
        await self.service.accept(
            FailureNotice(event.turn_id, event.kind, event.code, event.mcp_call_id, event.retries),
            actor,
            voice_session=voice_session,
        )

    async def add(self, task: RecoveryTask) -> bool:
        ref = session_fingerprint.get()
        if not ref or not task.voice_session:
            raise RecoveryRejected("FORBIDDEN")
        async with self.sessions.begin() as db:
            if not await _identity(db, task, ref):
                raise RecoveryRejected("FORBIDDEN")
            stmt = (
                insert(Receipt)
                .values(
                    receipt_id=_key(task.source_event_id),
                    operation=_OPERATION,
                    target_id=task.elder_id,
                    actor_id=task.device_id,
                    idempotency_key=task.source_event_id,
                    request_hash=ref,
                    response=_CODEC.dump_python(task, mode="json"),
                )
                .on_conflict_do_nothing()
                .returning(Receipt.receipt_id)
            )
            return await db.scalar(stmt) is not None

    async def find_by_source(self, source_event_id: str) -> RecoveryTask | None:
        async with self.sessions() as db:
            row = await db.scalar(_match(source_event_id))
            if row is None or row.request_hash != session_fingerprint.get():
                return None
            return _CODEC.validate_python(row.response)

    async def claim_due(
        self,
        now: datetime,
        worker_id: str,
        lease_until: datetime,
        *,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> RecoveryTask | None:
        state = Receipt.response["state"].astext

        def due(field: str) -> ColumnElement[bool]:
            return cast(Receipt.response[field].astext, DateTime(timezone=True)) <= now

        query = (
            select(Receipt)
            .where(
                Receipt.operation == _OPERATION,
                or_(
                    (state == "pending") & due("next_attempt_at"),
                    state.in_(("processing", "reconciling")) & due("lease_until"),
                ),
            )
            .order_by(Receipt.created_at, Receipt.receipt_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        async with self.sessions.begin() as db:
            row = await db.scalar(query)
            if row is None:
                return None
            task = _CODEC.validate_python(row.response).claim(now, lease_until, max_attempts)
            row.response = _CODEC.dump_python(task, mode="json")
            return task

    async def save(self, task: RecoveryTask, *, claimed: RecoveryTask) -> bool:
        async with self.sessions.begin() as db:
            row = await db.scalar(_match(task.source_event_id).with_for_update())
            if row is None or _CODEC.validate_python(row.response) != claimed:
                return False
            row.response = _CODEC.dump_python(task, mode="json")
            return True

    async def resolve(self, task: RecoveryTask) -> AuthContext | None:
        async with self.sessions.begin() as db:
            row = await db.scalar(_match(task.source_event_id))
            if row is None or _CODEC.validate_python(row.response) != task:
                return None
            return await _identity(db, task, row.request_hash)

    async def lookup(self, source: str, actor: AuthContext) -> str | None:
        async with self.sessions() as db:
            return await db.scalar(
                select(WorkOrder.order_id).where(
                    WorkOrder.source_event_id == source,
                    WorkOrder.device_id == actor.device_id,
                    WorkOrder.room_id == actor.room_id,
                    WorkOrder.elder_id == actor.elder_id,
                )
            )

    async def create(self, source: str, kind: str, actor: AuthContext) -> str:
        async with self.sessions.begin() as db:
            row = await db.scalar(_match(source).with_for_update())
            if not row:
                raise ContractError(403, "FORBIDDEN", "恢复记录不可用。")
            task = _CODEC.validate_python(row.response)
            if (
                task.state != "processing"
                or task.kind != kind
                or not task.lease_until
                or await _identity(db, task, row.request_hash) != actor
            ):
                raise ContractError(403, "FORBIDDEN", "设备授权已失效。")
            await lock_source(db, source)
            building = await db.scalar(
                select(Room.building_id).where(Room.room_id == actor.room_id)
            )
            now = datetime.now(UTC)
            if (
                not building
                or not actor.room_id
                or not task.voice_session
                or not self.speech
                or now >= min(task.expires_at, task.lease_until)
                or not self.speech.turn_verifier.verify(
                    task.device_id, source, task.voice_session
                ).writable
            ):
                raise ContractError(403, "PROOF_UNAVAILABLE", "无法复核原定稿事件。")
            body = OrderIn(
                source_event_id=source, kind=task.kind, detail=VOICE_ORDER_DETAILS[task.kind]
            )
            order = await merge_order(
                db, task.elder_id, building, body, now, task.device_id, actor.room_id
            )
            return order.order_id

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> RecoveryStatus:
        source = str(arguments["turn_id"])
        task = await self.find_by_source(source)
        if (
            not task
            or actor.device_id != task.device_id
            or actor.elder_id != task.elder_id
            or actor.binding_version != task.binding_version
        ):
            raise ContractError(404, "NOT_FOUND", "未找到恢复记录。")
        if (
            task.state == "done"
            and task.order_id
            and await self.lookup(source, actor) == task.order_id
        ):
            return RecoveryStatus(state="done")
        return RecoveryStatus(state="stopped" if task.state in ("done", "stopped") else "pending")

    async def _run(self) -> None:
        while True:
            try:
                async with asyncio.timeout(15):
                    result = await self.service.run_due()
                if result is not None:
                    continue
            except (SQLAlchemyError, TimeoutError, ContractError) as error:
                LOG.warning("care recovery pass failed: %s", type(error).__name__)
            await asyncio.sleep(1)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        worker = asyncio.create_task(self._run(), name="care-work-order-recovery")
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
