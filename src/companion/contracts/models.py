"""Day01 types shared by independently developed domains."""

from datetime import UTC, date, datetime
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Version = Annotated[int, Field(strict=True, ge=1)]
Score = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
BusinessDate = date
Role = Literal["device", "staff", "doctor", "family", "operator"]
Status = Literal["active", "inactive"]
IdentityMode = Literal["verified", "generic"]
T = TypeVar("T")


def in_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


Instant = Annotated[AwareDatetime, AfterValidator(in_utc)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Patch(Contract):
    expected_version: Version

    @model_validator(mode="after")
    def check_changes(self) -> "Patch":
        changes = self.model_dump(exclude_unset=True, exclude={"expected_version"})
        if not changes or any(value is None for value in changes.values()):
            raise ValueError("provide at least one non-null change")
        return self


class Error(Contract):
    code: str
    message: str


class Response(Contract, Generic[T]):
    data: T
    error: None = None
    trace_id: Id


class ErrorResponse(Contract):
    data: None = None
    error: Error
    trace_id: Id


class Page(Contract, Generic[T]):
    items: list[T]
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)
    total: int = Field(ge=0)
