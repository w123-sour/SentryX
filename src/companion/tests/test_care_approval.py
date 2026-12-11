"""Day02 E25 approval transport and resource authorization checks."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

import pytest
from httpx import ASGITransport, AsyncClient

from companion.care.api import Change, ChangeIn, ChangeReview
from companion.contracts.models import Role
from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut, PersonaRef
from companion.main import create_app

PLAN_CHANGES = "/api/v1/medication-plan-changes"
CHANGE_ID = "change_demo_01"
REVIEW_PATH = f"{PLAN_CHANGES}/{CHANGE_ID}/review"
STAFF = "staff_demo_a"
DOCTOR = "doctor_demo_a"
NOW = datetime(2026, 12, 7, tzinfo=UTC)


@dataclass(frozen=True)
class ApprovalExample:
    request: ChangeIn
    review: ChangeReview


@pytest.fixture
def approval() -> ApprovalExample:
    path = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "care.day01.json"
    case = json.loads(path.read_text(encoding="utf-8"))["plan_change"]
    return ApprovalExample(
        request=ChangeIn.model_validate(case["request"]),
        review=ChangeReview.model_validate(case["review"]),
    )


class FakeApprovalAuthorizer:
    roles: ClassVar[dict[str, Role]] = {
        STAFF: "staff",
        "staff_demo_b": "staff",
        DOCTOR: "doctor",
        "doctor_demo_b": "doctor",
        "operator_demo_a": "operator",
    }

    def __init__(self, authorized_request: ChangeIn) -> None:
        self.authorized_request = authorized_request

    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None

    async def authenticate(self, token: str) -> AuthContext | None:
        role = self.roles.get(token)
        if role is None:
            return None
        return AuthContext(actor_id=token, role=role, identity_mode="generic")

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        if operation == "request_plan_change":
            body = arguments["body"]
            assert isinstance(body, ChangeIn)
            return actor.actor_id == STAFF and (
                body.elder_id,
                body.plan_id,
            ) == (self.authorized_request.elder_id, self.authorized_request.plan_id)
        if operation == "review_plan_change":
            return actor.actor_id == DOCTOR and arguments["change_id"] == CHANGE_ID
        return False

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None


class RecordingApprovalPort:
    def __init__(self, approval: ApprovalExample) -> None:
        self.calls: list[tuple[str, AuthContext, dict[str, object]]] = []
        self.pending = Change(
            **approval.request.model_dump(exclude_unset=True),
            change_id=CHANGE_ID,
            requested_by=STAFF,
            requested_at=NOW,
            status="pending",
        )
        self.approved = Change.model_validate(
            {
                **self.pending.model_dump(exclude_unset=True),
                "status": "approved",
                "reviewed_by": DOCTOR,
                "reviewed_at": NOW,
                "review_note": approval.review.note,
            }
        )

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        # pop 掉平台层注入的运行时元字段（trace_id），不属于业务参数校验范畴；
        # 测试只关心业务参数（body/idempotency_key 等），trace_id 由 http.py endpoint 注入
        _clean_args = {k: v for k, v in arguments.items() if k != "trace_id"}
        self.calls.append((operation, actor, _clean_args))
        return {
            "request_plan_change": self.pending,
            "review_plan_change": self.approved,
        }[operation]


@pytest.fixture
def port(approval: ApprovalExample) -> RecordingApprovalPort:
    return RecordingApprovalPort(approval)


@pytest.fixture
async def client(
    approval: ApprovalExample, port: RecordingApprovalPort
) -> AsyncIterator[AsyncClient]:
    app = create_app(
        authorizer=FakeApprovalAuthorizer(approval.request), domain_ports={"care": port}
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        yield client


def headers(actor: str, key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {actor}", "Idempotency-Key": key}


async def test_request_and_review_pass_identity_and_validated_arguments(
    client: AsyncClient, approval: ApprovalExample, port: RecordingApprovalPort
) -> None:
    request = await client.post(
        PLAN_CHANGES,
        headers=headers(STAFF, "request-01"),
        json=approval.request.model_dump(mode="json", exclude_unset=True),
    )
    assert request.status_code == 200
    assert request.json()["data"] == port.pending.model_dump(mode="json")

    review = await client.post(
        REVIEW_PATH,
        headers=headers(DOCTOR, "review-01"),
        json=approval.review.model_dump(mode="json"),
    )
    assert review.status_code == 200
    assert review.json()["data"] == port.approved.model_dump(mode="json")

    assert port.calls == [
        (
            "request_plan_change",
            AuthContext(actor_id=STAFF, role="staff", identity_mode="generic"),
            {"body": approval.request, "idempotency_key": "request-01"},
        ),
        (
            "review_plan_change",
            AuthContext(actor_id=DOCTOR, role="doctor", identity_mode="generic"),
            {"change_id": CHANGE_ID, "body": approval.review, "idempotency_key": "review-01"},
        ),
    ]
    assert approval.request.base_plan_version == 1


@pytest.mark.parametrize(
    ("actor", "path", "override"),
    [
        ("staff_demo_b", PLAN_CHANGES, {}),
        (STAFF, PLAN_CHANGES, {"elder_id": "elder_demo_b"}),
        (STAFF, PLAN_CHANGES, {"plan_id": "plan_demo_02"}),
        ("operator_demo_a", PLAN_CHANGES, {}),
        (DOCTOR, PLAN_CHANGES, {}),
        ("doctor_demo_b", REVIEW_PATH, {}),
        (DOCTOR, f"{PLAN_CHANGES}/change_demo_02/review", {}),
        ("operator_demo_a", REVIEW_PATH, {}),
        (STAFF, REVIEW_PATH, {}),
    ],
)
async def test_denied_role_or_resource_does_not_reach_care(
    client: AsyncClient,
    approval: ApprovalExample,
    port: RecordingApprovalPort,
    actor: str,
    path: str,
    override: dict[str, str],
) -> None:
    body = approval.request if path == PLAN_CHANGES else approval.review
    response = await client.post(
        path,
        headers=headers(actor, "denied-01"),
        json={**body.model_dump(mode="json", exclude_unset=True), **override},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"
    assert not port.calls


async def test_approval_routes_require_idempotency_key_and_strict_version(
    client: AsyncClient, approval: ApprovalExample, port: RecordingApprovalPort
) -> None:
    for path, actor, body in (
        (PLAN_CHANGES, STAFF, approval.request),
        (REVIEW_PATH, DOCTOR, approval.review),
    ):
        result = await client.post(
            path,
            headers={"Authorization": f"Bearer {actor}"},
            json=body.model_dump(mode="json"),
        )
        assert result.status_code == 422
        assert result.json()["error"]["code"] == "VALIDATION_ERROR"

    result = await client.post(
        PLAN_CHANGES,
        headers=headers(STAFF, "invalid-01"),
        json={
            **approval.request.model_dump(mode="json", exclude_unset=True),
            "base_plan_version": "1",
        },
    )
    assert result.status_code == 422
    assert not port.calls


async def test_end_date_clear_reaches_care_as_explicit_null(
    client: AsyncClient, approval: ApprovalExample, port: RecordingApprovalPort
) -> None:
    body = approval.request.model_dump(mode="json", exclude_unset=True)
    body["changes"] = {"ends_on": None}
    response = await client.post(PLAN_CHANGES, headers=headers(STAFF, "clear-01"), json=body)

    assert response.status_code == 200
    assert len(port.calls) == 1
    request = port.calls[0][2]["body"]
    assert isinstance(request, ChangeIn)
    assert request.changes.model_dump(exclude_unset=True) == {"ends_on": None}
