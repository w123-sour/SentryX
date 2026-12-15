"""真实授权器：认证、资源级授权、人员/设备登录。

AuthContext 只在本模块由服务端构造；绝不采信客户端 header、路径 ID 或声纹分数。
只依赖 PlatformRepository 合同，内存/真库实现可替换而本模块零改动。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import logging
from typing import cast

from companion.contracts.ports import (
    AuthContext,
    DeviceLoginIn,
    LoginIn,
    LoginOut,
    PersonaRef,
)
from companion.platform.repository import PlatformRepository
from companion.platform.speaker_state import CandidateBook, PendingPromotionStore
from companion.voice.speaker import (
    IdentityDecision,
    SpeakerMatch,
    decide_identity,
    derive_voiceprint_ref,
)

LOG = logging.getLogger(__name__)

# 单人间 / 已锁定本人时不比对；双人间的两个候选才值得跑声纹
_MIN_CANDIDATES_FOR_VOICEPRINT = 2


def _mask(value: str) -> str:
    """日志掩码：device_id 只留前 6 位。"""
    return value[:6] + "…" if len(value) > 6 else value


def _care_elder_id(operation: str, arguments: dict[str, object], actor: AuthContext) -> object:
    """★ 从 care 操作的入参里取出被操作的 elder_id，交给 _can_read_elder 判定。

    来源按 operation 分三种：
    - path 参数（list_plans/create_plan/update_plan/confirm_reminder/list_health_records）；
    - filters（list_plan_changes 的 ChangeList.elder_id，可空 → 退回角色判定）；
    - body（request_plan_change 的 ChangeIn.elder_id；record_health 的 body 无 elder_id，
      用 actor.elder_id —— 设备侧服务端注入，不采信客户端）。
    取不到一律返回 None 让上层退回角色判定，不在这里放行。
    """
    direct = arguments.get("elder_id")
    if isinstance(direct, str):
        return direct
    if operation == "list_plan_changes":
        filters = arguments.get("filters")
        return getattr(filters, "elder_id", None)
    if operation == "request_plan_change":
        body = arguments.get("body")
        return getattr(body, "elder_id", None)
    if operation in ("start_health_session", "record_health"):
        # ★ HealthIn 只有 thread_id，没有 elder_id；device 的 elder_id 是服务端注入的
        return actor.elder_id
    return None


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
        "reset_device_credential",
    }
)

# ★ care 域分两组：能取到 elder_id 的操作走资源级判定，复用 _can_read_elder；
#   工单类 authorizer 只做角色白名单——它只持有 PlatformRepository，拿不到工单资源，
#   行级楼栋过滤在 care/WorkOrderClaimPort(authorize_building) 与成员3的 SQL 仓储完成。
_CARE_ELDER_OPS = frozenset(
    {
        "list_plans",
        "create_plan",
        "update_plan",
        "confirm_reminder",
        "list_plan_changes",
        "request_plan_change",
        "review_plan_change",
        "record_health",
        "start_health_session",
        "list_health_records",
        "review_health",
    }
)
_CARE_ORDER_OPS = frozenset(
    {
        "list_work_orders",
        "create_work_order",
        "get_work_order",
        "claim_work_order",
        "close_work_order",
    }
)
# ★ E11 护工黄色复核待办清单：只放行 staff，且只看处理所需字段。
#   与 list_health_records（医生全历史）分开：不放宽医生健康历史权限，
#   行级楼栋收窄由成员3的仓储用 active_elder_scope 完成，authorizer 不做重复判定。
_CARE_STAFF_REVIEW_OPS = frozenset({"list_pending_health_reviews"})
# ★ 这几个 op 本身不带 elder_id（只有业务 id 或可空 filter），定位不到 elder 时
#   退回角色白名单（"查全部"是合法用法）；其余 care 资源 op 定位不到必须 fail-closed。
_CARE_ELDER_OPTIONAL_OPS = frozenset({"list_plan_changes", "review_plan_change", "review_health"})
_DIALOGUE_OPS = frozenset({"create_dialogue"})
_VOICE_OPS = frozenset({"rtc_offer", "rtc_ice", "rtc_close", "upload_audio"})
# 声纹注册/撤销：设备只动本人（verified），护工按楼栋关系判定，医生/家属一律不行
_VOICEPRINT_OPS = frozenset({"enroll_voiceprint", "revoke_voiceprint"})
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
        "add_memory",
        "search_memory",
        "notify_family",
    }
)


class PlatformAuthorizer:
    """实现 contracts.ports.Authorizer 协议。"""

    def __init__(
        self,
        repo: PlatformRepository,
        *,
        voiceprint_ref_secret: str = "",
        candidates: CandidateBook | None = None,
        pending: PendingPromotionStore | None = None,
    ) -> None:
        self._repo = repo
        # 空密钥 = 声纹候选整体关闭（不派生 ref、不下发 token），fail-closed
        self._ref_secret = voiceprint_ref_secret
        self._candidates = candidates if candidates is not None else CandidateBook()
        self._pending = pending if pending is not None else PendingPromotionStore()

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
                # 绑定变了，旧候选 token 与待提升结论一起作废
                self.clear_device_identity(actor.device_id)
                return None
            # ★ 上次声纹判定的兑现点：这里一定握着原始 session token，
            #   而 WS 侧推 speaker_match 时没有「已鉴权 HTTP 请求」，所以只能在下一个请求上提升
            actor = await self._promote_pending(token, actor)
        return actor

    async def _promote_pending(self, token: str, actor: AuthContext) -> AuthContext:
        """兑现待提升结论；失败一律留 generic，绝不因声纹判定阻断正常请求。"""
        device_id = actor.device_id
        assert device_id is not None
        pending = self._pending.take(device_id, actor.binding_version)
        if pending is None:
            return actor
        if not await self.promote_device_identity(token, pending.elder_id):
            # 只留设备掩码，日志不出现 elder_id、姓名或房间号
            LOG.warning(
                "声纹提升被拒 device=%s mode=%s score=%.4f",
                _mask(device_id),
                pending.mode,
                pending.confidence,
            )
            return actor
        refreshed = await self._repo.get_session(token)
        return refreshed.context if refreshed is not None else actor

    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        """已识别身份的陪伴人设快照；未绑定/停用人设返回 None，绝不阻断主链路。

        在 /auth/me 读取时实时附带（而非冻结进会话），运营改绑人设后即刻生效。
        """
        if actor.elder_id is None:
            return None
        persona = await self._repo.persona_of_elder(actor.elder_id)
        if persona is None:
            return None
        return PersonaRef(
            persona_id=persona["persona_id"],
            display_name=persona["display_name"],
            vrm_ref=persona.get("vrm_ref"),
            voice_ref=persona.get("voice_ref"),
        )

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        """资源级判定：每次按服务端当前关系重算，不复用登录时的结论。"""
        if operation in _OPERATOR_OPS or operation == "metrics":
            return actor.role == "operator"
        if operation == "get_elder":
            return await self._can_read_elder(actor, arguments.get("elder_id"))
        if operation in _CARE_ELDER_OPS:
            # ★ care 资源级隔离：能定位到 elder 的操作一律查服务端当前关系，
            #   不再只凭角色放行（护工跨楼栋读健康记录、医生读任意长者都要 403）。
            elder_id = _care_elder_id(operation, arguments, actor)
            if elder_id is not None:
                return await self._can_read_elder(actor, elder_id)
            if operation in _CARE_ELDER_OPTIONAL_OPS:
                # 查全部 / 只有业务 id 的 op：退回角色白名单，
                # 由 care 仓储在查询侧按授权范围收窄，避免误伤合法用法。
                return actor.role in ("staff", "doctor", "device")
            # ★ 写操作（record_health/request_plan_change 等）定位不到 elder 一律拒绝，
            #   generic 设备无 actor.elder_id 时不能靠角色白名单蒙混过关。
            return False
        if operation == "get_work_order_recovery":
            return actor.role == "device" and actor.identity_mode == "verified"
        if operation in _CARE_ORDER_OPS:
            # ★ 工单类：authorizer 拿不到工单对象，行级楼栋过滤在 care 领域层完成
            return actor.role in ("staff", "doctor", "device")
        if operation in _CARE_STAFF_REVIEW_OPS:
            # ★ E11 待复核清单：仅 staff 可进；楼栋范围由 care 仓储收窄，
            #   不复用 list_health_records 的医生历史权限，字段裁剪也在仓储完成。
            return actor.role == "staff"
        if operation in _DIALOGUE_OPS:
            return actor.role in ("device", "staff")
        if operation in ("bridge_offer", "bridge_ice", "bridge_close"):
            # 真人通话 SDP 协商：角色已在 expose 层限定 device/staff；
            # 房间归属在 SpeechRuntime 按 (role, actor_id, room_id) 校验，这里只卡角色。
            return actor.role in ("device", "staff")
        if operation == "start_human_call":
            # 只有长者本人设备可发起；elder_id 归属在 care 域 _start 里按 actor.elder_id 校验
            return actor.role == "device"
        if operation == "finish_human_call":
            # 接听回执 staff、挂断 device 都可；call_id 归属在 care 域按 staff_id/elder_id 校验
            return actor.role in ("device", "staff")
        if operation == "list_human_calls":
            return actor.role in ("staff", "doctor", "operator")
        if operation == "signaling":
            # 设备语音信令：只允许设备本人，device_id 取自服务端会话，不采信路径参数
            if actor.role == "device":
                return arguments.get("device_id") == actor.device_id
            # 真人通话：护工只接自己的来电通知 WS，staff_id 必须等于 JWT 主体
            if actor.role == "staff":
                return arguments.get("staff_id") == actor.actor_id
            return False
        if operation in _VOICE_OPS:
            return actor.role == "device"
        if operation in _VOICEPRINT_OPS:
            if actor.role == "device":
                # 设备只动本人：必须已识别，且不用 path/body 里的 elder_id 做依据
                return actor.identity_mode == "verified" and actor.elder_id is not None
            if actor.role not in ("staff", "operator"):
                return False
            body = arguments.get("body")
            elder_id = arguments.get("elder_id")
            if not isinstance(elder_id, str):
                elder_id = getattr(body, "elder_id", None)
            # operator 走 _can_read_elder 恒 True（全局）；staff 按楼栋关系判定
            return await self._can_read_elder(actor, elder_id)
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
            if operation in ("add_memory", "search_memory"):
                # ★ 长期记忆（2026-12-13 成员1裁决 A 严格模式）：只放行本人 device。
                # 有意不复用 _can_read_elder——它会放行 operator（恒 True）与有绑定的
                # 家属/医生（has_access），而 memory_chunks 含病史/家庭/主诉类高敏内容，
                # 权限矩阵 6.2「个性化对话（带记忆）」对家属/管理员均为 ❌。
                # elder_id 取路径参数（expose 注入），不信 body/模型值。
                return (
                    actor.role == "device"
                    and actor.identity_mode == "verified"
                    and actor.elder_id == arguments.get("elder_id")
                )
            if operation == "notify_family":
                # ★ 家属日报通知（Day09 MCP 供出面，成员5 PR#176 口径③）：严格本人，
                #   Day02 工具合同逐字——verified 且 elder_id 匹配才放行，
                #   generic/跨人/operator 一律 403。与 ServicesPort._notify_family
                #   业务层二次校验同构（双闸第二道）；有意不复用 _can_read_elder——
                #   它会放行 operator（恒 True）与有楼栋关系的 staff。
                #   对齐 add_memory A 严格模式先例：elder_id 取供出面服务端注入，
                #   不信客户端/模型值；与记忆不同不限 device 角色——verified 家属
                #   本人是合法调用方（供出面守护对照组），operator 无 elder 绑定恒 generic。
                return (
                    actor.identity_mode == "verified"
                    and actor.elder_id is not None
                    and actor.elder_id == arguments.get("elder_id")
                )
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

    # ---------- U4 声纹：候选下发与判定兑现（成员 1 装配面） ----------

    async def candidates_for(self, actor: AuthContext) -> list[str]:
        """本设备房间候选长者；只认服务端 device_id，不采信任何调用方入参。"""
        if actor.role != "device" or actor.device_id is None:
            return []
        return await self._repo.room_candidates(actor.device_id)

    async def claim_options(self, actor: AuthContext) -> list[dict[str, str]]:
        """手动认领候选：本设备房间的在住长者；非设备返回空。

        声纹的兜底：声纹未启用/未录入/识别不了时，长者可以明确告诉平板「我是谁」。
        """
        if actor.role != "device" or actor.device_id is None:
            return []
        options: list[dict[str, str]] = []
        for elder_id in await self._repo.room_candidates(actor.device_id):
            elder = await self._repo.get_entity("elders", elder_id)
            if elder is None or elder.get("status") != "active":
                continue
            options.append({"elder_id": elder_id, "display_name": str(elder["display_name"])})
        return options

    async def voiceprint_candidates(self, actor: AuthContext) -> list[dict[str, str]]:
        """给 voice 域下发候选：companion 留 token，8765/8766 只见 token 与伪名 ref。

        三种情况返回空：非设备、已锁定本人（单人间）、候选不足两人或密钥未配。
        """
        if actor.role != "device" or actor.device_id is None:
            return []
        if actor.identity_mode == "verified":
            return []
        if not self._ref_secret:
            LOG.warning("VOICEPRINT_REF_SECRET 未配置：声纹候选关闭，保持 generic")
            return []
        elder_ids = await self._repo.room_candidates(actor.device_id)
        if len(elder_ids) < _MIN_CANDIDATES_FOR_VOICEPRINT:
            return []
        issued = self._candidates.issue(actor.device_id, actor.binding_version, elder_ids)
        return [
            {"token": token, "voiceprint_ref": derive_voiceprint_ref(self._ref_secret, elder_id)}
            for token, elder_id in issued.items()
        ]

    async def on_speaker_match(
        self, device_id: str, candidate_token: str, similarity: float
    ) -> IdentityDecision:
        """收 8765 回传的比对结果：四档判定，只有 verified/confirm 才留下待提升结论。

        相似度本身不授权：token 解析不出 elder_id、或分数不够，一律 generic。
        """
        tokens = self._candidates.mapping(device_id)
        decision = decide_identity(
            SpeakerMatch(candidate_token=candidate_token, similarity=similarity),
            tokens,
        )
        if decision.mode in ("verified", "confirm") and decision.elder_id is not None:
            self._pending.put(
                device_id,
                elder_id=decision.elder_id,
                mode=decision.mode,
                confidence=decision.confidence,
                binding_version=await self._repo.current_binding_version(device_id),
            )
        return decision

    def clear_device_identity(self, device_id: str) -> None:
        """换绑/撤销/关闭会话时清掉该设备的候选 token 与待提升结论（向量不删）。"""
        self._candidates.clear(device_id)
        self._pending.clear(device_id)
