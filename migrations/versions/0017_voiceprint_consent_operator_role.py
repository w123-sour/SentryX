"""声纹同意审计放开 operator 角色（运营端可注册/撤销声纹）

Revision ID: 0017_voiceprint_consent_operator_role
Revises: 0016_health_records_source_event
Create Date: 2026-12-15

背景：b139183（方案 B：运营可管理声纹）只在 Python 层把 operator 放进了
`voiceprint_registry._ALLOWED_ROLES` / 接口 roles / 鉴权，漏了同步 0010 建的
`ck_voiceprint_consents_actor_role`——库里仍是 `('device','staff')`。

后果：运营账号（role=operator）注册/撤销时，同一事务里写 `voiceprint_consents`
撞 CHECK（23514）→ 整个事务回滚（`voiceprints` 也不落库）；`enroll()` 的
`except IntegrityError` 又把所有约束错误一刀切转 409「该长者已有有效声纹」，
撤销时库里无行回 404「该长者没有有效声纹」——运营端永远注册不上（死循环）。

本迁移只重建该 CHECK 为 `('device','staff','operator')`，与
`models.VoiceprintConsent` 同步；action / method 两条 CHECK 与数据均不动。

downgrade 会重建旧的 `('device','staff')` 约束：若库里已存在 operator 审计行，
ADD CONSTRAINT 校验存量会失败，降级前须先人工处置这些行（本迁移不删审计）。
"""

from __future__ import annotations

from alembic import op

revision = "0017_voiceprint_consent_operator_role"
down_revision = "0016_health_records_source_event"
branch_labels = None
depends_on = None

_TABLE = "voiceprint_consents"
_CHECK = "ck_voiceprint_consents_actor_role"
_NEW = "actor_role IN ('device', 'staff', 'operator')"
_OLD = "actor_role IN ('device', 'staff')"


def upgrade() -> None:
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.create_check_constraint(_CHECK, _TABLE, _NEW)


def downgrade() -> None:
    op.drop_constraint(_CHECK, _TABLE, type_="check")
    op.create_check_constraint(_CHECK, _TABLE, _OLD)
