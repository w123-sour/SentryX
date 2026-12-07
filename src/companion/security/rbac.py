"""RBAC：AGENTS.md 第六章权限矩阵，按三种 token 身份实现。"""

from __future__ import annotations

from enum import Enum
from typing import Protocol

from companion.security.auth import IdentityType, TokenPayload


class Action(str, Enum):
    PERSONAL_DIALOGUE = "dialogue:personal"  # 带记忆的个性化对话
    VIEW_HEALTH = "health:read"  # 查看健康记录
    MODIFY_MEDICATION = "medication:write"  # 修改用药计划
    CREATE_WORK_ORDER = "workorder:create"  # 创建护工工单
    CONFIGURE_PERSONA = "persona:configure"  # 配置人设/形象
    DELETE_VOICEPRINT = "voiceprint:delete"  # 删除声纹/记忆
    READ_FAMILY_REPORT = "family_report:read"  # 仅家属日报摘要


# 默认角色权限。同房间另一人通过 privacy_constrained 收敛，不在此表体现。
ROLE_PERMISSIONS: dict[IdentityType, frozenset[Action]] = {
    IdentityType.DEVICE: frozenset(
        {
            Action.PERSONAL_DIALOGUE,
            Action.VIEW_HEALTH,  # 语音播报
            Action.CREATE_WORK_ORDER,
            Action.DELETE_VOICEPRINT,  # 申请
        }
    ),
    IdentityType.STAFF: frozenset(
        {
            Action.PERSONAL_DIALOGUE,  # 工作模式
            Action.VIEW_HEALTH,
            Action.MODIFY_MEDICATION,  # 还需 HITL 确认
            Action.CREATE_WORK_ORDER,
            Action.DELETE_VOICEPRINT,  # 退房流程
        }
    ),
    IdentityType.FAMILY: frozenset(
        {
            Action.READ_FAMILY_REPORT,  # 仅日报摘要，看不到完整健康记录
        }
    ),
}


class PermissionRepository(Protocol):
    """权限数据源抽象：运行时接数据库，测试时注入内存实现。"""

    def get_scopes(self, subject: str, identity_type: IdentityType) -> set[str]: ...


class InMemoryPermissionRepository:
    """骨架默认实现：直接返回角色默认 scope，底层数据可后续替换。"""

    def get_scopes(self, subject: str, identity_type: IdentityType) -> set[str]:
        return {action.value for action in ROLE_PERMISSIONS.get(identity_type, frozenset())}


def scopes_for(identity_type: IdentityType) -> set[str]:
    return {action.value for action in ROLE_PERMISSIONS.get(identity_type, frozenset())}


def has_permission(identity: TokenPayload, action: Action) -> bool:
    """token 里声明的 scope 与角色白名单必须同时满足。"""
    return action.value in identity.scopes and action in ROLE_PERMISSIONS.get(
        identity.typ, frozenset()
    )
