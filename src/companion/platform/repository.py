"""平台仓储合同：内存与真库双实现的唯一接口。

成员 1 独占。port / authorizer 只依赖本 Protocol，不摸任何实现的内部结构；
Fake→Real 替换时消费方零改动。业务规则（CAS、床位容量、重复授权）在两个实现里
同合同落地，由双夹具回归保证不漂移。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from companion.contracts.ports import AuthContext

# ★ 五类配置实体；kind 字符串与 port 的分派键一致
ENTITY_KINDS = ("elders", "rooms", "devices", "personas", "access_bindings")

# ★ 每类实体的主键字段名，分页排序按它升序
ID_FIELD = {
    "elders": "elder_id",
    "rooms": "room_id",
    "devices": "device_id",
    "personas": "persona_id",
    "access_bindings": "binding_id",
}


@dataclass
class Session:
    """一条已签发的会话：上下文 + 服务端有效期。"""

    context: AuthContext
    expires_at: datetime


class PlatformRepository(Protocol):
    """平台数据的唯一写入面。所有方法异步，真库实现内部保证事务边界。"""

    async def verify_password(self, username: str, password: str) -> dict[str, Any] | None:
        """校验人员凭证；通过返回 {actor_id, role}，失败返回 None（调用方转 401）。"""
        ...

    async def get_registration(self, device_id: str) -> str | None:
        """设备登记凭证；不存在返回 None。"""
        ...

    async def upsert_registration(self, device_id: str, token: str) -> bool:
        """签发/轮换设备登记凭证（运营后台调用）。

        返回 False 表示设备不存在（由 port 转 404），不凭空创建凭证记录。
        写入后旧 token 立即失效——login_device 每次都拿 DB 当前值比对。
        """
        ...

    async def create_session(self, context: AuthContext) -> tuple[str, datetime]:
        """签发会话，返回 (明文 token, expires_at)；落库只存 token 哈希。"""
        ...

    async def get_session(self, token: str) -> Session | None:
        """查会话；过期即删除并返回 None，调用方据此回 401。"""
        ...

    async def delete_session(self, token: str) -> None:
        """主动失效一条会话（换绑踢旧会话用）。"""
        ...

    async def replace_session_context(self, token: str, context: AuthContext) -> bool:
        """声纹核验通过后提升设备会话上下文；会话不存在返回 False。"""
        ...

    async def get_device(self, device_id: str) -> dict[str, Any] | None:
        """设备 DTO（含当前 binding，无绑定为 None）。"""
        ...

    async def get_room(self, room_id: str) -> dict[str, Any] | None:
        """房间 DTO。"""
        ...

    async def list_entities(self, kind: str) -> list[dict[str, Any]]:
        """整表读取（教学规模）；过滤/分页由 port 在授权后完成。"""
        ...

    async def get_entity(self, kind: str, entity_id: str) -> dict[str, Any] | None:
        """单条读取；不存在返回 None，由 port 转 404。"""
        ...

    async def create_entity(self, kind: str, prefix: str, entity: dict[str, Any]) -> dict[str, Any]:
        """生成主键并写入，version 置 1；返回落库后的 DTO。"""
        ...

    async def update_entity(
        self, kind: str, entity_id: str, changes: dict[str, Any], expected_version: int
    ) -> dict[str, Any]:
        """事务内 compare-and-set：版本不符 409；房间缩容影响占用 409；不存在 404。"""
        ...

    async def bind_device(
        self,
        device_id: str,
        room_id: str,
        bed_no: int,
        elder_id: str | None,
        expected_version: int,
    ) -> dict[str, Any]:
        """单事务绑定：存在/容量/床位冲突检查 + 设备与绑定版本递增；返回 Binding DTO。"""
        ...

    async def create_access_binding(self, entity: dict[str, Any]) -> dict[str, Any]:
        """新建授权关系；重复 active 关系 409；status=active、version=1。"""
        ...

    async def revoke_access_binding(self, binding_id: str) -> dict[str, Any]:
        """撤销即时生效：status=revoked、version+1；不存在 404。"""
        ...

    async def current_binding_version(self, device_id: str) -> int | None:
        """当前绑定版本；无绑定返回 None（旧会话据此失效）。"""
        ...

    async def room_candidates(self, device_id: str) -> list[str]:
        """本房间已绑定个人的长者候选（声纹适配器用）。"""
        ...

    async def building_of_elder(self, elder_id: str) -> str | None:
        """长者所属楼栋：从设备绑定反查，不在 Elder DTO 冗余存。"""
        ...

    async def persona_of_elder(self, elder_id: str) -> dict[str, Any] | None:
        """长者绑定的生效人设 DTO；未绑定、人设不存在或停用时返回 None。"""
        ...

    async def device_of_elder(self, elder_id: str) -> str | None:
        """长者当前可派单的平板（care 提醒调度用）。

        只认 status=active 的设备；多台绑定属数据异常，返回 None 交给调度转人工，
        不按版本号猜一台——猜错会把提醒推到已收起来的旧平板上。
        """
        ...

    async def building_of_room(self, room_id: str) -> str | None:
        """房间所属楼栋；设备侧建工单要补 building_id，否则看板按楼栋过滤看不到单。"""
        ...

    async def has_access(self, actor_id: str, elder_id: str) -> bool:
        """医生/家属的当前长者绑定；撤销后立即 False。"""
        ...

    async def get_active_binding_for(self, actor_id: str) -> dict[str, Any] | None:
        """actor 当前有效的授权关系；登录时据此注入 elder_id，无则 None。

        必须两侧都实现：登录上下文只认它，缺失不应静默降级成"无个人上下文"。
        """
        ...

    async def has_building_access(self, actor_id: str, building_id: str) -> bool:
        """护工的当前楼栋绑定。"""
        ...
