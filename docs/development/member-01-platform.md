# SentryX_颐养 · 成员 1 平台、账号与权限开发说明

版本 2.0 · 2026-12-08 · 代码基线 `f8b17b5`

## 本地基线与共同红线

**只需配合 [PRD v1.6](../PRD.md) 阅读。** 本手册以 `D:\Sentry颐养` 的 `feat/day01-contract-scaffold`、`f8b17b5` 为源。新正式入口 `src/companion/main.py` 通过 `create_app(authorizer=..., domain_ports=..., signaling_port=...)` 注入；不要把 `api/v1/`、`schemas/`、`rtc/` 里的历史接口重新挂载。默认入口未装业务提供者，受保护路由缺凭证 401，角色或资源拒绝 403，已获授权但无实现 503。真实测试从 `create_app` 注入独立 Fake，历史 `client` 夹具仅用于旧回归。

共享 `Contract` 拒绝额外字段；`Id` 匹配 `^[A-Za-z0-9_-]{1,64}$`，`Version` 是严格整数 ≥1，`Score` 0–1、排除非有限数。时间必须带时区，瞬时值转 UTC，日历业务 `Asia/Shanghai`。成功 `data/error:null/trace_id`，失败 `data:null/error:{code,message}/trace_id`；`X-Trace-Id` 由服务端回传。列表 `limit=20`（1–100）、`offset=0`，响应 `items/limit/offset/total`，先按授权过滤再计数。PATCH 用 `model_fields_set` 或 `exclude_unset=True` 区分省略与显式 null。

`DomainPort.execute(operation, actor, arguments)` 中的 `body`、`filters` 是验证后的模型，路径字段按原名键入。需要幂等的 `expose()` 路由由 HTTP 读取 `Idempotency-Key`（1–128 字符），在端口参数中键为 `idempotency_key`；真正的查重、锁和事务由业务端口实现。认证、角色、资源校验必须在访问旧回执之前。兼容重复返回原结果，冲突使用 `ContractError(409, "IDEMPOTENCY_CONFLICT", ...)`。不要依赖 ID 前缀、客户端头或模型输出来授予个人权限。

## 并行开发与合并

本域自己实现服务、仓储、Mock 和专属测试，跨域只交换 Port、DTO 或固定 fixture，禁止直接写其他域的表。**成员 1 独占** `main.py`、`platform/http.py`、共享模型与端口、配置、CI、Alembic 和契约快照的最终合并；成员 4 负责提议音频事件字段，其他域消费已签收版本。各域自己的 `api.py` 可并行修改，但凡公开 Schema 变化先提独立合同 PR，由提供方与消费者签收，再更新快照。前端 Day04 起按文件短时认领，共建窗口先平板和护工看板，任何人都不持有固定页面。

开工先核对共享基线；若 `dev` 尚未包含 `f8b17b5`，先从这个已发布的功能基线切各自短分支，等基线进入 `dev` 后再合成员 PR。别把历史 `dev` 骨架混进功能提交。小 PR 至少一人评审和 CI 后 squash。公共改动先合兼容契约，域可用 Fake 先交付。测试放在 `src/companion/tests/` 下独属文件（现有 pytest `testpaths`），共享 fixture 变更单独审查。每次提交登记 FR/E 编号、实测或 Mock、设备/版本与候选提交。

Windows 启动基线：进入 `D:\Sentry颐养`，`uv sync --extra dev --locked`，`uv run uvicorn companion.main:app --reload --host 127.0.0.1`。运行 `uv run --extra dev python scripts/export_contracts.py --check`、`uv run --extra dev pytest --cov=companion --cov-fail-under=50`、Ruff 和 mypy。G1–G4 覆盖率 50%，G5 70%；真实库、设备和性能数据另取证。

## 本域代码现状及开工顺序

**已有和缺口。** `platform/api.py` 已注册平台路由及五角色合同；设备登录只接受 `device_id` 与 `registration_token`，返回 `LoginOut` 时才设置 `Secure`、`HttpOnly`、`SameSite=Strict`、限定 `/ws` 的 Cookie。`AuthContext` 校验通用模式无 `elder_id`，设备角色有 `device_id`。`platform/http.py` 已做 Bearer、角色粗筛、`Authorizer.authorize()`、统一错误和 Trace。真实的 `Authorizer`、平台 `DomainPort` 和状态装配仍待本角色实现。旧 `TokenIssueRequest` 及通过请求头决定身份的代码只供历史测试，不复用为真实授权入口。

**按顺序实现。** ① 在 `platform/` 建账号、登记、绑定、授权仓储及平台服务；`authenticate(token)` 校验会话有效性，`authorize(actor,operation,arguments)` 每次按当前关系判断。`login(LoginIn)`、`login_device(DeviceLoginIn)` 正确校验各自凭证。② 对版本敏感的更新在事务内 compare-and-set，换绑后旧 RTC、对话和日报读取均重新鉴权。`BindingIn.elder_id` 必传但可空，床位严格正整数；三个配置 PATCH 和人设 PATCH 至少一个实际更新且不能清空非空字段。③ `migrations/env.py` 目前装载 `companion.domain.models.Base.metadata`，本地仅 `0001_initial`。保留已经提交的初始 revision，各域交数据提案，由本人集中追加迁移及登记 metadata。④ 在自己的一个装配 PR 中接入各域服务和 `signaling_origins`，建教学库种子；对比空库及旧版本升级，保留前后校验结果。

**给四域的最小可用件。** 先交固定 `Authorizer` 测试替身，用 `actor_id,role,device_id,room_id,elder_id,binding_version,identity_mode` 构造经核验与通用两种上下文；提供旧绑定版本、跨楼栋、未绑定家属、授权医生四类边界。对列表操作检查过滤后的 `total`；成员 4 读设备有效绑定与房间候选，成员 5 每次读取日报及音频重查绑定。本人与域 Owner 一起确定资源级判定，消费方无需等真实账号仓储。

**文件冲突防线。** 本人是 `main.py`、`platform/http.py`、共享 `contracts/` 源码与快照、配置、CI、Alembic 的唯一集成负责人。各域测试新建独立文件，避免几个 PR 重写历史 `tests/conftest.py`；本人登记所有变更但不接管业务实现。用 E12–E14、E20、E25 验证越权和撤销，离线 SQL 检查不能作为实库迁移通过的证据。

## 代码生成的 HTTP 与模型清单

以下 22 个 HTTP 操作来自本地 `contracts/openapi.json`。模型表呈现 JSON Schema；跨字段校验另见本域说明。

| 方法和路径 | `operation_id` | 请求体；路径/查询/Header | 成功响应 |
| --- | --- | --- | --- |
| `GET /api/v1/access-bindings` | `list_access_bindings` | —；query limit?: integer, query offset?: integer, query actor_id?: string / null, query role?: device / staff / doctor / family / operator / null, query status?: active / revoked / null | Response_Page_AccessBinding__ |
| `POST /api/v1/access-bindings` | `create_access_binding` | AccessBindingCreate；— | Response_AccessBinding_ |
| `DELETE /api/v1/access-bindings/{binding_id}` | `revoke_access_binding` | —；path binding_id: string | Response_AccessBinding_ |
| `POST /api/v1/auth/device` | `login_device_api_v1_auth_device_post` | DeviceLoginIn；— | Response_LoginOut_ |
| `POST /api/v1/auth/login` | `login_api_v1_auth_login_post` | LoginIn；— | Response_LoginOut_ |
| `GET /api/v1/auth/me` | `me_api_v1_auth_me_get` | —；— | Response_AuthContext_ |
| `GET /api/v1/devices` | `list_devices` | —；query limit?: integer, query offset?: integer, query status?: active / inactive / null | Response_Page_Device__ |
| `POST /api/v1/devices` | `create_device` | DeviceCreate；— | Response_Device_ |
| `PATCH /api/v1/devices/{device_id}` | `update_device` | DevicePatch；path device_id: string | Response_Device_ |
| `PUT /api/v1/devices/{device_id}/binding` | `bind_device` | BindingIn；path device_id: string | Response_Binding_ |
| `GET /api/v1/elders` | `list_elders` | —；query limit?: integer, query offset?: integer, query status?: active / inactive / null | Response_Page_Elder__ |
| `POST /api/v1/elders` | `create_elder` | ElderCreate；— | Response_Elder_ |
| `GET /api/v1/elders/{elder_id}` | `get_elder` | —；path elder_id: string | Response_Elder_ |
| `PATCH /api/v1/elders/{elder_id}` | `update_elder` | ElderPatch；path elder_id: string | Response_Elder_ |
| `GET /api/v1/personas` | `list_personas` | —；query limit?: integer, query offset?: integer, query status?: active / inactive / null | Response_Page_Persona__ |
| `POST /api/v1/personas` | `create_persona` | PersonaCreate；— | Response_Persona_ |
| `PATCH /api/v1/personas/{persona_id}` | `update_persona` | PersonaPatch；path persona_id: string | Response_Persona_ |
| `GET /api/v1/rooms` | `list_rooms` | —；query limit?: integer, query offset?: integer, query status?: active / inactive / null, query building_id?: string / null | Response_Page_Room__ |
| `POST /api/v1/rooms` | `create_room` | RoomCreate；— | Response_Room_ |
| `PATCH /api/v1/rooms/{room_id}` | `update_room` | RoomPatch；path room_id: string | Response_Room_ |
| `GET /healthz` | `healthz_healthz_get` | —；— | object |
| `GET /metrics` | `metrics_metrics_get` | —；— | 纯文本 |

| Pydantic 模型 | 当前字段（`?` 表示可省略，`null` 表示允许显式空值） |
| --- | --- |
| `AccessBinding` | `actor_id` string（有格式校验）；`binding_id` string（有格式校验）；`building_id` string / null（有格式校验）；`elder_id` string / null（有格式校验）；`role` staff / doctor / family；`status` active / revoked；`version` integer（≥1.0） |
| `AccessBindingCreate` | `actor_id` string（有格式校验）；`building_id` string / null（有格式校验）；`elder_id` string / null（有格式校验）；`role` staff / doctor / family |
| `AuthContext` | `actor_id` string（有格式校验）；`binding_version?` integer / null（≥1.0）；`device_id?` string / null（有格式校验）；`elder_id?` string / null（有格式校验）；`identity_mode` verified / generic；`role` device / staff / doctor / family / operator；`room_id?` string / null（有格式校验） |
| `Binding` | `bed_no` integer（>0.0）；`binding_version` integer（≥1.0）；`device_id` string（有格式校验）；`elder_id` string / null（有格式校验）；`room_id` string（有格式校验） |
| `BindingIn` | `bed_no` integer（>0.0）；`elder_id` string / null（有格式校验）；`expected_version` integer（≥1.0）；`room_id` string（有格式校验） |
| `Device` | `binding?` Binding / null；`device_id` string（有格式校验）；`label` string（最短 1，最长 128）；`status?` active / inactive（默认 "active"）；`version` integer（≥1.0） |
| `DeviceCreate` | `label` string（最短 1，最长 128）；`status?` active / inactive（默认 "active"） |
| `DeviceLoginIn` | `device_id` string（有格式校验）；`registration_token` string（最短 1，最长 512） |
| `DevicePatch` | `expected_version` integer（≥1.0）；`label?` string / null（最短 1，最长 128）；`status?` active / inactive / null |
| `Elder` | `display_name` string（最短 1，最长 128）；`elder_id` string（有格式校验）；`status?` active / inactive（默认 "active"）；`version` integer（≥1.0） |
| `ElderCreate` | `display_name` string（最短 1，最长 128）；`status?` active / inactive（默认 "active"） |
| `ElderPatch` | `display_name?` string / null（最短 1，最长 128）；`expected_version` integer（≥1.0）；`status?` active / inactive / null |
| `LoginIn` | `password` string（最短 1，最长 256）；`username` string（最短 1，最长 128） |
| `LoginOut` | `access_token` string（最短 1）；`expires_at` date-time；`token_type?` bearer（默认 "bearer"） |
| `Page_AccessBinding_` | `items` AccessBinding[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Page_Device_` | `items` Device[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Page_Elder_` | `items` Elder[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Page_Persona_` | `items` Persona[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Page_Room_` | `items` Room[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Persona` | `display_name` string（最短 1，最长 128）；`persona_id` string（有格式校验）；`status?` active / inactive（默认 "active"）；`version` integer（≥1.0）；`voice_ref` string（最短 1，最长 128）；`vrm_ref` string（最短 1，最长 128） |
| `PersonaCreate` | `display_name` string（最短 1，最长 128）；`status?` active / inactive（默认 "active"）；`voice_ref` string（最短 1，最长 128）；`vrm_ref` string（最短 1，最长 128） |
| `PersonaPatch` | `display_name?` string / null（最短 1，最长 128）；`expected_version` integer（≥1.0）；`status?` active / inactive / null；`voice_ref?` string / null（最短 1，最长 128）；`vrm_ref?` string / null（最短 1，最长 128） |
| `Response_AccessBinding_` | `data` AccessBinding；`error?` null；`trace_id` string（有格式校验） |
| `Response_AuthContext_` | `data` AuthContext；`error?` null；`trace_id` string（有格式校验） |
| `Response_Binding_` | `data` Binding；`error?` null；`trace_id` string（有格式校验） |
| `Response_Device_` | `data` Device；`error?` null；`trace_id` string（有格式校验） |
| `Response_Elder_` | `data` Elder；`error?` null；`trace_id` string（有格式校验） |
| `Response_LoginOut_` | `data` LoginOut；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_AccessBinding__` | `data` Page_AccessBinding_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Device__` | `data` Page_Device_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Elder__` | `data` Page_Elder_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Persona__` | `data` Page_Persona_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Room__` | `data` Page_Room_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Persona_` | `data` Persona；`error?` null；`trace_id` string（有格式校验） |
| `Response_Room_` | `data` Room；`error?` null；`trace_id` string（有格式校验） |
| `Room` | `bed_count` integer（>0.0）；`building_id` string（有格式校验）；`room_id` string（有格式校验）；`room_label` string（最短 1，最长 128）；`status?` active / inactive（默认 "active"）；`version` integer（≥1.0） |
| `RoomCreate` | `bed_count` integer（>0.0）；`building_id` string（有格式校验）；`room_label` string（最短 1，最长 128）；`status?` active / inactive（默认 "active"） |
| `RoomPatch` | `bed_count?` integer / null（>0.0）；`building_id?` string / null（有格式校验）；`expected_version` integer（≥1.0）；`room_label?` string / null（最短 1，最长 128）；`status?` active / inactive / null |

## 本域业务规则与跨域合同

以下是实现任务合同。已注册的字段以上表和本域说明为准，Port 名、内部状态与暂缺实现按任务落地。

### 3.1 必须实现的字段

| DTO / 实体 | 字段与约束 |
| --- | --- |
| `LoginIn` | `username:string`、`password:string`。仅用在 TLS 登录，不进 Trace |
| `DeviceLoginIn` | `device_id:Id`、`registration_token:string`。服务端核验登记凭证及启停，不由请求体给出房间、身份或权限 |
| `LoginOut` | `access_token:string`、`token_type:bearer`、`expires_at:Instant`。设备成功登录另设 WS 会话 Cookie；Cookie 只用于约定的同源信令，REST 不回退信任普通 Cookie |
| `AuthContext`（内部） | `actor_id:Id`、`role:Role`、`device_id`、`room_id`、`elder_id` 均为可空 Id、`binding_version` 为可空 Version、`identity_mode:verified 或 generic`。`generic` 的 `elder_id=null`；后台角色对某对象的权限由楼栋/绑定另查，不因能登录即获得个人语音身份 |
| `Elder` | `elder_id:Id`、`display_name:string`、`status:active 或 inactive`、`version:Version`。教学档案不要求实名与证件号码 |
| `Room` | `room_id:Id`、`building_id:Id`、`room_label:string`、`bed_count:int>0`、`status`、`version`。房间和床位的当前绑定由服务层唯一管理 |
| `Device` / `Binding` | `device_id:Id`、`label:string`、`status`、`version`；绑定返回 `device_id:Id`、`room_id:Id`、`bed_no:int`、可空 `elder_id`、`binding_version:Version`。双人间允许未锁个人，只有通过候选核验才给本人上下文 |
| `Persona` | `persona_id:Id`、`display_name:string`、`vrm_ref:string`、`voice_ref:string`、`status`、`version`。只引用合法目录资源 |
| `AccessBinding` | `binding_id:Id`、`actor_id:Id`、`role`、可空 `building_id`、可空 `elder_id`、`status:active 或 revoked`、`version`。护工用楼栋；医生/家属用长者绑定，双方都以服务端当前关系为准 |

角色枚举固定为 `device`、`staff`、`doctor`、`family`、`operator`。`/auth/me` 返回 `actor_id`、`role`、`identity_mode` 以及对应的可空设备、房间、长者、绑定版本；输出只含授权后可见的信息，不含密码、登记凭证、令牌材料或可复用的会话秘密。

### 3.2 API 实现表

下列业务路径统一加 `/api/v1`；`/healthz` 与 `/metrics` 保持根路径。

| 方法和路径 | 输入 → 输出 | 权限与失败分支 |
| --- | --- | --- |
| `POST /auth/login`、`POST /auth/device`、`GET /auth/me` | 前两者分别用 `LoginIn`、`DeviceLoginIn` 返回 `LoginOut`；`me` 返回当前上下文摘要 | 凭证或会话异常 401；角色、权限和有效期由服务端决定 |
| `GET /elders`、`POST /elders`、`GET /elders/{elder_id}`、`PATCH /elders/{elder_id}` | 列表 `status?` + 分页；创建 `display_name,status?`；修改 `expected_version` + 可选更新字段；返回 `Elder` 或分页 | 写入限运营。详情和查询按角色资源范围公开必要字段，家属从日报取摘要 |
| `GET /rooms`、`POST /rooms`、`PATCH /rooms/{room_id}` | 列表 `building_id?,status?`；创建 `building_id,room_label,bed_count,status?`；修改带 `expected_version`；返回 `Room` 或分页 | 运营使用；现有占用受影响时拒绝无效容量修改 |
| `GET /devices`、`POST /devices`、`PATCH /devices/{device_id}`、`PUT /devices/{device_id}/binding` | 列表 `status?`，创建 `label,status?`，修改带 `expected_version`；绑定 `room_id,bed_no,elder_id,expected_version`，其中 `elder_id` 可空，`expected_version` 从 Device 读取；返回 `Device` 或 `Binding` | 运营使用；绑定事务内检查存在、容量和冲突；变更递增设备及绑定版本，旧会话不能继续读个人数据 |
| `GET /personas`、`POST /personas`、`PATCH /personas/{persona_id}` | 列表 `status?`；创建 `display_name,vrm_ref,voice_ref,status?`；修改带 `expected_version`；返回 `Persona` 或分页 | 维护限运营，人设的实际对话派生配置走受控内部接口 |
| `GET /access-bindings`、`POST /access-bindings`、`DELETE /access-bindings/{binding_id}` | 列表 `actor_id?,role?,status?`；创建 `actor_id,role,building_id,elder_id`，对象列可空但按角色校验；删除是撤销，返回最新 `AccessBinding` | 维护限运营，重复有效关系冲突；撤销即时影响 RTC、日报及工具 |
| `GET /healthz`、`GET /metrics` | `healthz` 仅服务状态；`metrics` 为运维指标输出 | 指标只对受控环境与授予的访问方开放，不使用长者、账号或会话 ID 作为指标标签 |

**成员 1 红线与交付。** `AuthContext` 仅服务端创建。设备绑定和候选声纹只是服务器核验的一部分；前端 header、路径 ID、声纹相似度都不能自行授权。创建初始迁移 `0001_initial`，与其他域锁定计划时刻、工单来源和日报业务日的唯一约束。提供教学种子：至少两栋楼、一单人间和一双人间、三名虚构长者，以及医生、护工、运营、家属和对照身份。E12–E14、E20、E25 需证明跨人、跨楼栋、撤销和旧会话的拒绝结果。G1–G4 CI ≥50%，G5 ≥70%；负责 Compose、迁移、回滚及 `SECURITY.md`。

## 个人执行计划与交付

## 交付目标和负责范围

让五条开发线从同一 `dev` 基线并行，用相同的身份上下文、模拟账号、数据库和 CI 独立验证。本人主责 FR-06 的账号、资源授权、房间床位、设备和人设配置；为 FR-03、FR-04、FR-05、FR-07、FR-10 提供服务端授权与应用装配。G1–G5 的 CI 门禁、迁移、回滚和发布证据由本人汇总。

负责 `src/companion/platform/`、应用入口和共享注册、迁移、Compose、启动脚本及 CI。各域的业务规则与测试由相应成员实现；成员 1 统一合入迁移和装配，各域用提案提供实体字段、约束与回归条件。前端从 Day04 由全员共建，按当次页面或组件的文件范围认领。

## Day01 对外合同

| 合同 | 本人交付 | 对接方式 |
| --- | --- | --- |
| `AuthContext` | `actor_id`、`role`、可空的 `device_id`、`room_id`、`elder_id`、`binding_version`、`identity_mode`。`identity_mode` 为 `verified` 或 `generic`，通用模式的 `elder_id` 为空，均由服务端构造 | 成员 2–5 先使用两种身份的固定夹具。成员 4 返回受限候选及声纹结果，本人负责最终授权，不接受客户端自行声明角色或长者 |
| 平台 API | `/api/v1/auth/login`、`/auth/me`、`/auth/device` 及 PRD 附录 C 的房间、长者、设备、人设、绑定管理端点；根路径 `/healthz`、`/metrics` | 发布有效、过期、无权和版本冲突样例。前端及接口测试从同一份 OpenAPI 读取路径和响应 |
| 共享响应与持久化 | `{data, error, trace_id}`；身份失效 401、无权 403、状态冲突 409、输入无效 422；瞬时事件含时区，业务日期按 `Asia/Shanghai` | `contracts/` 锁定示例与版本。成员 3、5 各自提供业务数据约束和归属口径，由本人合入迁移 |
| 可复用种子 | 两栋楼、单人间、双人间、至少三名模拟长者、各角色账号及互不授权的对照账号；有当前绑定和旧绑定样例 | 下发夹具及使用方式，保持 ID 和时间稳定；登录凭证通过本地教学配置注入，不写入共享日志和报告 |

## 实现要求

1. **三道隔离一起落地。** 首先认证设备、人员和会话，随后在资源查询中强制使用负责楼栋或长者绑定过滤，最后工具和输出重新校验对象权限。将相同规则接入 HTTP 查询、WebRTC/WS 鉴权、医生复核、日报及音频地址读取。列表和详情必须得出相同的授权结论。
2. **授权以当前关系为准。** 设备换房、停用和家属解绑更新绑定版本或撤销关系。会话仍在线也需重新检查，旧上下文不继续读私人数据。个人档案、记忆、用药、媒体进度和日报不可凭 URL 中的长者 ID 直接读取。共享上下文只在服务端生成。
3. **区分配置权与业务审批权。** 运营可管房间、设备、人设和绑定；护工可在负责范围发起模拟用药变更；授权医生才可批准或直接修改。成员 3 实现审批状态和版本校验，成员 1 提供角色及资源授权。黄色事项走护工权限，红色事项走授权医生权限。
4. **建立可回滚的新基线。** `0001_initial` 起步，各模块交字段与约束说明才纳入迁移。提醒实例的计划与执行时间唯一、工单按来源事件去重、日报按长者和业务日期唯一。此后优先兼容迁移。应用装配通过接口注入 Mock 或真实实现，公共注册保持单一写入者。
5. **可见性与数据边界。** Trace 只保留必要状态及脱敏标识；健康检查不暴露敏感信息，指标不带账号、长者或会话 ID 作标签。Day01 和成员 4 明确声纹录音授权及临时保留方式，真实提取的测试向量默认仅本地临时使用。

## Day01–Day10 开发安排

| 日期 | 动手做什么 | 当天交付与通过标准 |
| --- | --- | --- |
| **Day01** | 开基线 PR，建立模块目录、`contracts/`、Mock 夹具与测试入口；主持签收认证、授权、状态码、事件和时间规则；确认语音测试数据许可与留存 | 五人可基于同一提交开分支，手册固定样例有明确所有者，账号及绑定夹具能被消费。提交 Compose 与 CI 起点 |
| **Day02 · G1** | 初始迁移、模拟账号、房间床位和设备绑定；实现应用启动与认证最小链路，接覆盖率门禁 | 空库可迁移并重复验证装配，健康检查可用；正确/错误凭证、通用上下文、首次绑定各有测试，CI ≥ 50% |
| **Day03** | 补人员、设备与长者的资源过滤；写停用、换房、家属解绑及过期会话回归 | 同一对照对象在允许和不允许角色下结果一致；旧会话的受保护请求失败且不返回个人数据。对应 E12–E14、E20 |
| **Day04** | 接各域实际路由或 Mock 到统一入口，提供固定账号、房间与页面所需样例；参加共建窗口 | 同一进程可同时跑五域路由，无须前端临时自行构造角色。记录实际接入与仍用 Mock 的模块 |
| **Day05 · G2** | 和成员 4 对齐 RTC/HTTP 授权及测试 HTTPS；复核成员 2 的权限和敏感标签样本 | 指定设备能建立已授权会话并取得 E01 类证据；跨设备或过期会话被拒。确认 200 条集权限标注与演示环境配置 |
| **Day06** | 固定日志、指标端点、`trace_id` 贯穿与接口回归；核对迁移和索引 | 能从一条 Trace 对照角色、业务路径和运行模式，证据不包含凭证、原始录音或完整私密内容 |
| **Day07 · G3** | 核对按楼栋查工单与认领权限，审查成员 3 的迁移及工单链；固定可演示 `dev` 提交 | 在真实业务运行模式下，授权护工能查看、认领、关闭，越权护工失败。留提交号、门禁结果和两条主线证据 |
| **Day08** | 回归计划审批的角色与版本、护工黄色复核、医生红色复核、家属 H5 绑定撤销；与成员 4 核对声纹数据清理 | E11、E13、E14、E20、E25 可重复验证；记录拒绝结果及数据库无越权写入证据 |
| **Day09 · G4** | 演练 Compose、空库迁移、运维恢复和应用回滚；汇总 `SECURITY.md`；固定候选功能 | 提交威胁模型、降级矩阵、保留规则和人工确认点；记录备份或回滚前后状态，CI ≥ 50% |
| **Day10 · G5** | 以冻结候选执行最终 CI，将覆盖率门禁升至 70%；复核 E01–E27 结果与各域交付 | CI ≥ 70%，核心权限和主流程通过，候选提交与可回滚版本可定位。存在硬门槛失败时提交证据与影响供项目负责人决定 |

## 联调、提交与最后交接

- 已有合同优先使用固定夹具。需要新增可选字段时由合同所有者提交兼容 PR；可能破坏消费者时提供旧、新样例并请相关消费方评审。各域不等待整套平台完工即可跑 Mock，联调时替换注入实现。
- 建议分支按能力拆为 `feat/platform-baseline`、`feat/platform-auth-context`、`feat/platform-resource-access` 等。公共注册和迁移 PR 先合，相互独立的模块及时合入；每个 PR 按手册经同伴评审与 CI 后 squash 到 `dev`，不集中等到收工合并。
- 最终交给团队的材料包括开工与启动步骤、OpenAPI/权限样例、初始迁移与验证记录、权限矩阵、候选提交与 CI 链接、回滚记录、`SECURITY.md`。标明尚未通过的用例、运行模式和需要负责人裁决的事项。
