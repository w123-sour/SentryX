"""真实授权器：认证、资源级授权、人员/设备登录。

AuthContext 只在本模块由服务端构造；绝不采信客户端 header、路径 ID 或声纹分数。
只依赖 PlatformRepository 合同，内存/真库实现可替换而本模块零改动。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

from typing import cast

from companion.contracts.ports import (
    AuthContext,
    DeviceLoginIn,
    LoginIn,
    LoginOut,
)
from companion.platform.repository import PlatformRepository

# ★ 除 get_elder / metrics 外，platform 域的 16 个 operation 全是运营配置类
_OPERATOR_OPS = frozenset(
    {
        "list_elders",
        "create_elder",
        "update_elder",
        "list_rooms",
        "create_room",
        "update_room",
        "list_devices",
        "create_device",
        "update_device",
        "bind_device",
        "list_personas",
        "create_persona",
        "update_persona",
        "list_access_bindings",
        "create_access_binding",
        "revoke_access_binding",
    }
)

# ★ Day01/02 care 域：工单 / 用药 / 健康 —— 角色在 expose() 已做白名单，
#   这里放行让资源级判定不额外拦截；真正的 elder_id 级隔离在 _can_read_elder 完成。
_CARE_OPS = frozenset(
    {
        "list_plans",
        "create_plan",
        "update_plan",
        "confirm_reminder",
        "list_plan_changes",
        "request_plan_change",
        "review_plan_change",
        "record_health",
        "list_health_records",
        "review_health",
        "list_work_orders",
        "create_work_order",
        "get_work_order",
        "claim_work_order",
        "close_work_order",
    }
)
_DIALOGUE_OPS = frozenset({"create_dialogue"})
_VOICE_OPS = frozenset({"rtc_offer", "rtc_ice", "rtc_close", "upload_audio"})
_SERVICES_OPS = frozenset(
    {
        "search_media",
        "get_playback",
        "update_media_progress",
        "create_media",
        "update_media",
        "get_daily_report",
        "get_preferences",
        "remember_preference",
    }
)


class PlatformAuthorizer:
    """实现 contracts.ports.Authorizer 协议。"""

    def __init__(self, repo: PlatformRepository) -> None:
        self._repo = repo

    async def login(self, payload: LoginIn) -> LoginOut | None:
        """人员登录：账号 + 密码通过教学配置校验，返回短期凭证。"""
        account = await self._repo.verify_password(payload.username, payload.password)
        if account is None:
            # ★ 凭证错误返回 None，api.py 的 login() 会转成 401
            return None
        # ★ 从 access_binding 查角色关联的 elder_id，注入 AuthContext。
        # 必须直接调用协议方法：早前用 hasattr 探测，而真库仓储没实现该方法，
        # 探测为假 → 家属/医生登录拿不到 elder_id、identity_mode 退化成 generic，
        # 且不报错、只在真库形态静默失效（PR #60 家属日报 500 的另一半根因）。
        binding = await self._repo.get_active_binding_for(account["actor_id"])
        elder_id = binding.get("elder_id") if binding is not None else None
        context = AuthContext(
            actor_id=account["actor_id"],
            role=account["role"],
            elder_id=elder_id,
            identity_mode="verified" if elder_id else "generic",
        )
        token, expires_at = await self._repo.create_session(context)
        return LoginOut(access_token=token, expires_at=expires_at)

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        """设备登录：只核验 device_id + registration_token，房间与身份一律服务端推导。"""
        expected = await self._repo.get_registration(payload.device_id)
        if expected is None or expected != payload.registration_token:
            return None
        device = await self._repo.get_device(payload.device_id)
        if device is None or device["status"] != "active":
            return None

        binding = device.get("binding")
        room_id = binding["room_id"] if binding is not None else None
        elder_id = binding["elder_id"] if binding is not None else None
        binding_version = binding["binding_version"] if binding is not None else None

        # ★ 单人间直接锁定本人；双人间即使绑定了某个人也要等声纹候选核验才给 verified
        verified = False
        if binding is not None and elder_id is not None:
            room = await self._repo.get_room(cast(str, room_id))
            if room is not None and room["bed_count"] == 1:
                verified = True

        context = AuthContext(
            actor_id=payload.device_id,
            role="device",
            device_id=payload.device_id,
            room_id=room_id,
            elder_id=elder_id if verified else None,
            binding_version=binding_version,
            identity_mode="verified" if verified else "generic",
        )
        token, expires_at = await self._repo.create_session(context)
        return LoginOut(access_token=token, expires_at=expires_at)

    async def authenticate(self, token: str) -> AuthContext | None:
        """Bearer 凭证 → 已核验上下文；过期或换绑失效应返回 None（401）。"""
        session = await self._repo.get_session(token)
        if session is None:
            return None
        actor = session.context
        if actor.role == "device" and actor.device_id is not None:
            # ★ 换绑后 bind_version 递增；旧会话即使还在线也必须立即失效
            current = await self._repo.current_binding_version(actor.device_id)
            if current != actor.binding_version:
                await self._repo.delete_session(token)
                return None
        return actor

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        """资源级判定：每次按服务端当前关系重算，不复用登录时的结论。"""
        if operation in _OPERATOR_OPS or operation == "metrics":
            return actor.role == "operator"
        if operation == "get_elder":
            return await self._can_read_elder(actor, arguments.get("elder_id"))
        if operation in _CARE_OPS:
            # ✅ care 域：角色白名单在 expose() 已校验，这里放行让资源级不额外拦截
            return actor.role in ("staff", "doctor", "device")
        if operation in _DIALOGUE_OPS:
            return actor.role in ("device", "staff")
        if operation == "signaling":
            # 语音信令只允许设备本人：device_id 取自服务端会话，不采信路径参数
            return actor.role == "device" and arguments.get("device_id") == actor.device_id
        if operation in _VOICE_OPS:
            return actor.role == "device"
        if operation in _SERVICES_OPS:
            if operation == "get_daily_report":
                # 家属日报：elder_id 可能在 path、query filters、或 actor 绑定里
                elder_id = arguments.get("elder_id")
                if not isinstance(elder_id, str):
                    filt = arguments.get("filters")
                    if hasattr(filt, "elder_id"):
                        elder_id = filt.elder_id
                    else:
                        elder_id = getattr(actor, "elder_id", None)
                return await self._can_read_elder(actor, elder_id)
            if operation in ("get_preferences", "remember_preference"):
                # 偏好是 elder 级数据：路径 elder_id 必须与本设备绑定一致，跨人 403。
                # 复用 _can_read_elder：device 必须 verified，
                # 且 actor.elder_id 等于路径 elder_id。
                return await self._can_read_elder(actor, arguments.get("elder_id"))
            return actor.role in ("device", "staff", "operator")
        # ★ 白名单外一律拒绝：新增 operation 默认 fail-closed
        return False

    async def _can_read_elder(self, actor: AuthContext, elder_id: object) -> bool:
        """谁能看某个长者档案；路径 ID 只作为被检查对象，不作为授权依据。"""
        if not isinstance(elder_id, str):
            return False
        if actor.role == "operator":
            return True
        if actor.role == "device":
            # ★ 关键是 actor.elder_id（服务端上下文），不是 arguments["elder_id"]
            return actor.identity_mode == "verified" and actor.elder_id == elder_id
        if actor.role == "staff":
            building = await self._repo.building_of_elder(elder_id)
            return building is not None and await self._repo.has_building_access(
                actor.actor_id, building
            )
        if actor.role in ("doctor", "family"):
            return await self._repo.has_access(actor.actor_id, elder_id)
        return False

    async def promote_device_identity(self, token: str, elder_id: str) -> bool:
        """给成员 4：声纹核验通过后把设备会话提升为本人上下文。

        声纹相似度本身不授权；只接受服务端已确认属于本房间候选的 elder_id。
        """
        session = await self._repo.get_session(token)
        if session is None or session.context.role != "device":
            return False
        device_id = session.context.device_id
        if device_id is None or elder_id not in await self._repo.room_candidates(device_id):
            return False
        # ★ model_copy(update=...) 生成新模型，再整体替换会话上下文
        promoted = session.context.model_copy(
            update={"elder_id": elder_id, "identity_mode": "verified"}
        )
        return await self._repo.replace_session_context(token, promoted)
