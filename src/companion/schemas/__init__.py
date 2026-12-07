"""Pydantic 契约层。"""

from companion.schemas.common import ApiResponse, ErrorResponse
from companion.schemas.dialogue import DialogueRequest, DialogueResponse
from companion.schemas.health import HealthRecordCreate, HealthRecordResponse
from companion.schemas.identity import TokenIssueRequest, TokenIssueResponse
from companion.schemas.media import MediaItemResponse, MediaSearchRequest
from companion.schemas.medication import (
    MedicationConfirmRequest,
    MedicationPlanCreate,
    MedicationPlanResponse,
)
from companion.schemas.work_order import WorkOrderCreate

__all__ = [
    "ApiResponse",
    "DialogueRequest",
    "DialogueResponse",
    "ErrorResponse",
    "HealthRecordCreate",
    "HealthRecordResponse",
    "MediaItemResponse",
    "MediaSearchRequest",
    "MedicationConfirmRequest",
    "MedicationPlanCreate",
    "MedicationPlanResponse",
    "TokenIssueRequest",
    "TokenIssueResponse",
    "WorkOrderCreate",
]
