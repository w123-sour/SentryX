"""Ports injected by the composition root."""

from typing import Literal, Protocol

from pydantic import Field, model_validator

from companion.contracts.models import Contract, Id, IdentityMode, Instant, Label, Role, Version


class PersonaRef(Contract):
    """陪伴人设只读快照：/auth/me 在已识别身份时附带，前端据此切换数字人形象。"""

    persona_id: Id
    display_name: Label
    vrm_ref: Label | None = None
    voice_ref: Label | None = None


class AuthContext(Contract):
    actor_id: Id
    role: Role
    device_id: Id | None = None
    room_id: Id | None = None
    elder_id: Id | None = None
    binding_version: Version | None = None
    identity_mode: IdentityMode
    persona: PersonaRef | None = None

    @model_validator(mode="after")
    def check_identity(self) -> "AuthContext":
        if (self.elder_id is None) != (self.identity_mode == "generic"):
            raise ValueError("identity mode must match presence of a verified elder")
        if self.role == "device" and self.device_id is None:
            raise ValueError("a device context requires a device ID")
        return self


class LoginIn(Contract):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256, repr=False)


class DeviceLoginIn(Contract):
    device_id: Id
    registration_token: str = Field(min_length=1, max_length=512, repr=False)


class LoginOut(Contract):
    access_token: str = Field(min_length=1, repr=False)
    token_type: Literal["bearer"] = "bearer"
    expires_at: Instant


class Authorizer(Protocol):
    async def authenticate(self, token: str) -> AuthContext | None: ...

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool: ...

    async def login(self, payload: LoginIn) -> LoginOut | None: ...

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None: ...

    async def persona_for(self, actor: AuthContext) -> PersonaRef | None: ...


class DomainPort(Protocol):
    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object: ...
