"""鉴权与隔离：JWT 三身份、RBAC、三道隔离闸门。"""

from companion.security.auth import IdentityType, TokenManager, TokenPayload
from companion.security.guards import GuardViolation, RuntimeContext
from companion.security.rbac import Action, PermissionRepository

__all__ = [
    "Action",
    "GuardViolation",
    "IdentityType",
    "PermissionRepository",
    "RuntimeContext",
    "TokenManager",
    "TokenPayload",
]
