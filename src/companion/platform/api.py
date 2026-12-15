"""Platform-owned public endpoints and typed configuration records."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import Field, model_validator

from companion.contracts.models import Contract, Id, Label, Page, Patch, Role, Status, Version
from companion.contracts.models import Response as Result
from companion.contracts.ports import AuthContext, Authorizer, DeviceLoginIn, LoginIn, LoginOut
from companion.platform.http import ERROR_RESPONSES, Actor, bearer, envelope, expose, unavailable

router = APIRouter(prefix="/api/v1", tags=["platform"])
OP = ("operator",)


class Listing(Contract):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class StatusList(Listing):
    status: Status | None = None


class RoomList(StatusList):
    building_id: Id | None = None


class ElderCreate(Contract):
    display_name: Label
    status: Status = "active"


class ElderPatch(Patch):
    display_name: Label | None = None
    status: Status | None = None


class Elder(ElderCreate):
    elder_id: Id
    version: Version


class RoomCreate(Contract):
    building_id: Id
    room_label: Label
    bed_count: int = Field(strict=True, gt=0)
    status: Status = "active"


class RoomPatch(Patch):
    building_id: Id | None = None
    room_label: Label | None = None
    bed_count: int | None = Field(default=None, strict=True, gt=0)
    status: Status | None = None


class Room(RoomCreate):
    room_id: Id
    version: Version


class DeviceCreate(Contract):
    label: Label
    status: Status = "active"


class DevicePatch(Patch):
    label: Label | None = None
    status: Status | None = None


class Binding(Contract):
    device_id: Id
    room_id: Id
    bed_no: int = Field(strict=True, gt=0)
    elder_id: Id | None
    binding_version: Version


class Device(DeviceCreate):
    device_id: Id
    version: Version
    binding: Binding | None = None


class BindingIn(Contract):
    room_id: Id
    bed_no: int = Field(strict=True, gt=0)
    elder_id: Id | None
    expected_version: Version


class CredentialIn(Contract):
    registration_token: Label


class CredentialOut(Contract):
    device_id: Id
    reset: bool


class PersonaCreate(ElderCreate):
    vrm_ref: Label
    voice_ref: Label


class PersonaPatch(ElderPatch):
    vrm_ref: Label | None = None
    voice_ref: Label | None = None


class Persona(PersonaCreate):
    persona_id: Id
    version: Version


class AccessBindingCreate(Contract):
    actor_id: Id
    role: Literal["staff", "doctor", "family"]
    building_id: Id | None
    elder_id: Id | None

    @model_validator(mode="after")
    def check_scope(self) -> "AccessBindingCreate":
        if self.role == "staff":
            valid = self.building_id is not None and self.elder_id is None
        else:
            valid = self.elder_id is not None and self.building_id is None
        if not valid:
            raise ValueError("binding scope does not match role")
        return self


class AccessBinding(AccessBindingCreate):
    binding_id: Id
    status: Literal["active", "revoked"]
    version: Version


class AccessList(Listing):
    actor_id: Id | None = None
    role: Role | None = None
    status: Literal["active", "revoked"] | None = None


# ---------- 声纹注册 / 撤销（成员 4 定稿的接口口径） ----------


class VoiceprintConsentIn(Contract):
    """同意事实：方式二选一，工单号写 note，不收录音也不收 evidence_ref。"""

    method: Literal["voice", "staff_token"]
    note: str | None = Field(default=None, max_length=200)


class VoiceprintEnrollIn(Contract):
    # 护工必填；设备本人可省略，由 AuthContext 注入（传了也与上下文不一致时忽略）
    elder_id: Id | None = None
    pcm_b64: str = Field(min_length=1, max_length=24_000_000)  # 16 MiB → base64 约 21.3 MB
    sample_ms: int = Field(default=6000, ge=1000, le=30000)
    consent: VoiceprintConsentIn


class VoiceprintEnrollOut(Contract):
    elder_id: Id
    voiceprint_ref: str
    revoked_previous: bool
    model_version: str
    consent_id: str
    created_at: datetime


class VoiceprintRevokeIn(Contract):
    consent: VoiceprintConsentIn


class VoiceprintRevokeOut(Contract):
    revoked_at: datetime
    vector_deleted: bool


def authorizer(request: Request) -> Authorizer:
    provider: Authorizer | None = request.app.state.authorizer
    if provider is None:
        raise unavailable()
    return provider


@router.post("/auth/login", response_model=Result[LoginOut], responses=ERROR_RESPONSES)
async def login(request: Request, body: LoginIn) -> dict[str, object]:
    result = await authorizer(request).login(body)
    if result is None:
        raise HTTPException(401, "登录凭证无效。")
    return envelope(request, result)


@router.post("/auth/device", response_model=Result[LoginOut], responses=ERROR_RESPONSES)
async def login_device(
    request: Request, body: DeviceLoginIn, response: Response
) -> dict[str, object]:
    result = await authorizer(request).login_device(body)
    if result is None:
        raise HTTPException(401, "设备登记凭证无效。")
    response.set_cookie(
        "device_session",
        result.access_token,
        expires=result.expires_at,
        secure=True,
        httponly=True,
        samesite="strict",
        path="/ws",
    )
    return envelope(request, result)


@router.get("/auth/me", response_model=Result[AuthContext], responses=ERROR_RESPONSES)
async def me(request: Request, actor: Actor) -> dict[str, object]:
    # 已识别身份实时附带陪伴人设（数字人形象/音色），未绑定则为 None
    persona = await authorizer(request).persona_for(actor)
    if persona is not None:
        actor = actor.model_copy(update={"persona": persona})
    return envelope(request, actor)


class ClaimIn(Contract):
    elder_id: Id


class ClaimOption(Contract):
    elder_id: Id
    display_name: Label


class ClaimOptions(Contract):
    items: list[ClaimOption]


@router.get("/auth/claim-options", response_model=Result[ClaimOptions], responses=ERROR_RESPONSES)
async def claim_options(request: Request, actor: Actor) -> dict[str, object]:
    """手动认领候选：本房间在住长者名单（设备端专用）。"""
    if actor.role != "device":
        raise HTTPException(403, "只有设备端可以认领身份。")
    lister = getattr(authorizer(request), "claim_options", None)
    if lister is None:
        raise unavailable()
    return envelope(request, {"items": await lister(actor)})


@router.post("/auth/claim", response_model=Result[AuthContext], responses=ERROR_RESPONSES)
async def claim(
    request: Request,
    actor: Actor,
    body: ClaimIn,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> dict[str, object]:
    """手动认领：把本会话锁定到本房间某位长者（与声纹提升同一条校验路径）。

    返回提升后的 AuthContext（含 persona），形状与 /auth/me 一致，前端可直接套用。
    """
    if actor.role != "device":
        raise HTTPException(403, "只有设备端可以认领身份。")
    promoter = getattr(authorizer(request), "promote_device_identity", None)
    if promoter is None or credentials is None:
        raise unavailable()
    if not await promoter(credentials.credentials, body.elder_id):
        raise HTTPException(403, "只能认领本房间的在住长者。")
    refreshed = await authorizer(request).authenticate(credentials.credentials)
    if refreshed is None:
        raise HTTPException(401, "凭证无效或已过期。")
    persona = await authorizer(request).persona_for(refreshed)
    if persona is not None:
        refreshed = refreshed.model_copy(update={"persona": persona})
    return envelope(request, refreshed)


def resource(
    collection: str,
    singular: str,
    result: type[Contract],
    create: type[Contract],
    patch: type[Contract],
    filters: type[Contract] = StatusList,
) -> None:
    expose(
        router,
        "platform",
        "GET",
        f"/{collection}",
        f"list_{collection}",
        Page.__class_getitem__(result),
        filters=filters,
        roles=OP,
    )
    expose(
        router,
        "platform",
        "POST",
        f"/{collection}",
        f"create_{singular}",
        result,
        body=create,
        roles=OP,
    )
    expose(
        router,
        "platform",
        "PATCH",
        f"/{collection}/{{{singular}_id}}",
        f"update_{singular}",
        result,
        body=patch,
        roles=OP,
    )


resource("elders", "elder", Elder, ElderCreate, ElderPatch)
resource("rooms", "room", Room, RoomCreate, RoomPatch, RoomList)
resource("devices", "device", Device, DeviceCreate, DevicePatch)
resource("personas", "persona", Persona, PersonaCreate, PersonaPatch)
expose(
    router,
    "platform",
    "GET",
    "/elders/{elder_id}",
    "get_elder",
    Elder,
    roles=("device", "staff", "doctor", "operator"),
)
expose(
    router,
    "platform",
    "PUT",
    "/devices/{device_id}/binding",
    "bind_device",
    Binding,
    body=BindingIn,
    roles=OP,
)
expose(
    router,
    "platform",
    "POST",
    "/devices/{device_id}/credential",
    "reset_device_credential",
    CredentialOut,
    body=CredentialIn,
    roles=OP,
)
expose(
    router,
    "platform",
    "GET",
    "/access-bindings",
    "list_access_bindings",
    Page[AccessBinding],
    filters=AccessList,
    roles=OP,
)
expose(
    router,
    "platform",
    "POST",
    "/access-bindings",
    "create_access_binding",
    AccessBinding,
    body=AccessBindingCreate,
    roles=OP,
)
expose(
    router,
    "platform",
    "DELETE",
    "/access-bindings/{binding_id}",
    "revoke_access_binding",
    AccessBinding,
    roles=OP,
)

# 声纹：设备本人与护工/运营都能操作；设备端 elder_id 由 AuthContext 注入，路径参数只作被检查对象
# 护工按楼栋隔离（authorizer 资源级判定），运营全局
expose(
    router,
    "platform",
    "POST",
    "/voiceprints",
    "enroll_voiceprint",
    VoiceprintEnrollOut,
    body=VoiceprintEnrollIn,
    roles=("device", "staff", "operator"),
    idempotent=True,
)
expose(
    router,
    "platform",
    "DELETE",
    "/voiceprints/{elder_id}",
    "revoke_voiceprint",
    VoiceprintRevokeOut,
    body=VoiceprintRevokeIn,
    roles=("device", "staff", "operator"),
)
