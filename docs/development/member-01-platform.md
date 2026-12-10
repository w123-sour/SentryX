# SentryX_颐养 · 成员 1 平台、账号与权限开发说明

版本 2.3 · 2026-12-08 · 代码基线 `origin/dev` @ `04369fd`（`#6`–`#16` 已合，Day01 基线 `f8b17b5`）

> 配合 [PRD](../PRD.md)（正文 v1.7，仓库版待同步）阅读。本域是平台、账号、权限、房间床位、设备与人设配置的唯一实现方，同时是共享注册、Alembic、CI 与契约快照的唯一写入者。本版按成员 4 v3 语音口径与成员 5 实体提案更新，原文保留、冲突处就地加注。

## 0. 修订记录

| 编号 | 依据 | 位置 | 动作 |
| --- | --- | --- | --- |
| R1 | 修订条目 1.1 | 3「按顺序实现」第 ④ 条 | 改写为"装配 + 独立语音服务 + 三段启动"，原"建教学库种子/空库升级校验"要求原样保留 |
| R2 | 修订条目 1.2 | 5.3 | 新增语音服务接入的授权边界：声纹不授权、会话所有权、通用模式三条约 |
| R3 | 成员 5 实体提案 | 5.4 | `Preference` / `SimulatedNotification` 提案登记与落地约定 |
| R4 | 修订条目 1.3 | 10 | 跨文件同步清单：PRD §11、§13、`AGENTS.md`、`contracts/events.json` |
| R5 | 成员 5 提案与回签 | 5.4 | 日报唯一键初判"放宽"，经回签 B-1 更正为两表分工：内容表二元、推送表四元 |
| R6 | 修订条目 1.1 | 2 启动基线 | 补 `scripts/dev.ps1` 为一键启动入口，单进程 `uvicorn` 降为调试方式 |
| R7 | Day03 真库前置 | 5.5 | 登记 `0004` 兼容迁移：放宽四条旧约束、同步 ORM、downgrade 守卫；**实际落地名为 `0004_platform_legacy_relax`，未扩长度、无 NULL 守卫，差异见 5.5 与 R11** |
| R8 | 仓库现场核对 | 1、5.4 | 更正仓库位置与 `origin/dev` 实际提交，迁移编号队列改为 `0004` 兼容迁移 / `0005` 成员 5 / `0006` 成员 3 |
| R9 | 本次整理 | 全文 | 章节统一编号、修正 PRD 链接、合并重复的过期注释；无实质内容删减 |
| R10 | 成员 5 定稿回执 | 5.4 | 采纳显式外键名与 `NO ACTION`（删除用例已验）；`daily_reports` 列名定稿，补 `created_at` 与 `report_version >= 1` 的成对 CHECK |
| R11 | 仓库复查（`420f945`） | 3、5.5、11 | 更正基线提交、平台域实现状态、迁移 head；`0004` 从"待写"改为"已合入 #10"，并记下与本节要求的差异 |
| R12 | 仓库复查 | 4、5.3、5.4.5、10 | `openapi.json` 全量已 48 个操作；`rtc_close` 与语音/来电事件已在契约内（签收 `playback` 后共 6 个）；`work_orders` 缺列清单补全 |
| R13 | 成员 4 回复（F8/F9） | 10、11 | 按其 v3 文档 §5.2 签收 `speech.playback.v1`：`src/companion/contracts/events.py` 增 `SpeechPlayback(Payload)`，重导出 `contracts/events.json`，事件总数 5→6，`--check` 通过 |
| R14 | 二次自查 + 成员 4 v3.3 | 1、2、3、5.3、5.4.2、5.4.5、5.5、11 | 清掉残留的 `420f945` 基线；`0001_initial` 说法改为"迁移链 head `0004`"；`candidate_id` 按 v3.3 改为 `candidate_token` 并注明映射不落库；补登 `voiceprints.embedding` 待裁决项及其对迁移编号的影响；修正 `reason` 集合符号、"三个迁移文件"、长度溢出报错措辞、`D:\Sentry颐养` 陈旧路径 |
| R15 | 项目负责人裁决 | 5.3、5.4.2、11 | `voiceprints.embedding` 定案选 A（向量留语音侧）：写入 `0005_voiceprint_embedding_optional` 一条 `alter_column(nullable=True)`，队列改为 `0005` 声纹列 / `0006` 三表 / `0007` 工单 |
| R16 | 仓库推进与文档同步 | 全文 | 基线更到 `04369fd`（`#13`–`#16` 已合）；5.4 标题、5.4.3、5.4.4、5.4.5、§11 里的 `0005` 全部改为 `0006`，`0005` 专指声纹列放宽；`AGENTS.md` 一项改"已完成 `#16`"；本次起同步进仓库 `docs/development/member-01-platform.md` |
| R17 | Day03 收尾（#21 / PR-2） | 5.6、9 | 登记 `0007` 补 `rooms.status` 与编号顺延（成员 3 改 `0008`/`0009`）、`env.py` 版本列扩宽 64、真库仓储接口化、种子脚本与 `platform_store` 默认 db、边界回归与共享替身、两库 0007 取证与回退守卫计数；Day03 通过标准达成 |

## 1. 本地基线与共同红线

**仓库与基线。** 仓库在本机 `C:\Users\13396\学习\2.语音陪伴工单智能体`（早前写的 `D:\Sentry颐养` 是旧约定，本机没有 D 盘、该路径不存在，一律以本条路径为准）；`origin/dev` 已到 **`04369fd`**（`#6`–`#16` 已合：平台契约、`0004` 兼容迁移、成员 4 v3 文档、语音 Day01 与 `speech.playback.v1`、对话 Day02、服务日报夹具、`AGENTS.md` 高风险清单），`f8b17b5` 只是 Day01 基线。本地 `feat/platform-contract`（`994306a`）已落后多个提交，开工前切到 `dev` 拉最新再切新分支，**不要把这条旧分支直接提 PR**，否则 diff 里会出现大片"删除"。

**入口与状态码。** 新正式入口 `src/companion/main.py` 通过 `create_app(authorizer=..., domain_ports=..., signaling_port=...)` 注入；不要把 `api/v1/`、`schemas/`、`rtc/` 里的历史接口重新挂载。模块级 `app` 已装配真实 `PlatformStore` + `PlatformAuthorizer` + `PlatformPort`，并挂上 `ops`、`platform`、`dialogue`、`care`、`voice`、`services` 六组路由；`create_app()` 不带参时保持 fail-closed（受保护路由缺凭证 401，角色或资源拒绝 403，已获授权但该域端口未注入 503）。真实测试从 `create_app` 注入独立 Fake，历史 `client` 夹具仅用于旧回归。

**契约与通用约束。** 共享 `Contract` 拒绝额外字段；`Id` 匹配 `^[A-Za-z0-9_-]{1,64}$`，`Version` 是严格整数 ≥1，`Score` 0–1、排除非有限数。时间必须带时区，瞬时值转 UTC，日历业务 `Asia/Shanghai`。成功 `data/error:null/trace_id`，失败 `data:null/error:{code,message}/trace_id`；`X-Trace-Id` 由服务端回传。列表 `limit=20`（1–100）、`offset=0`，响应 `items/limit/offset/total`，先按授权过滤再计数。PATCH 用 `model_fields_set` 或 `exclude_unset=True` 区分省略与显式 null。

**端口与幂等。** `DomainPort.execute(operation, actor, arguments)` 中的 `body`、`filters` 是验证后的模型，路径字段按原名键入。需要幂等的 `expose()` 路由由 HTTP 读取 `Idempotency-Key`（1–128 字符），在端口参数中键为 `idempotency_key`；真正的查重、锁和事务由业务端口实现。认证、角色、资源校验必须在访问旧回执之前。兼容重复返回原结果，冲突使用 `ContractError(409, "IDEMPOTENCY_CONFLICT", ...)`。不要依赖 ID 前缀、客户端头或模型输出来授予个人权限。

## 2. 并行开发与合并

**归属。** 本域自己实现服务、仓储、Mock 和专属测试，跨域只交换 Port、DTO 或固定 fixture，禁止直接写其他域的表。**成员 1 独占** `main.py`、`platform/http.py`、共享模型与端口、配置、CI、Alembic 和契约快照的最终合并；成员 4 负责提议音频事件字段，其他域消费已签收版本。各域自己的 `api.py` 可并行修改，但凡公开 Schema 变化先提独立合同 PR，由提供方与消费者签收，再更新快照。前端 Day04 起按文件短时认领，共建窗口先平板和护工看板，任何人都不持有固定页面。

**开分支与合并。** 开工先 `git switch dev && git pull`，确认基线与 `origin/dev` 一致（当前 `04369fd`）再切短分支；`f8b17b5` 已进 `dev`，不必再围绕它做临时分支。别把历史 `dev` 骨架混进功能提交。小 PR 至少一人评审和 CI 后 squash。公共改动先合兼容契约，域可用 Fake 先交付。测试放在 `src/companion/tests/` 下独属文件（现有 pytest `testpaths`），共享 fixture 变更单独审查。每次提交登记 FR/E 编号、实测或 Mock、设备/版本与候选提交。

**启动基线。** 进入仓库，`uv sync --extra dev --locked`；`scripts/dev.ps1` 是 FunASR 容器 → 课堂语音进程 → companion 的三段一键启动入口。`uv run uvicorn companion.main:app --reload --host 127.0.0.1` 保留为只调试 companion 的方式，不能作为语音链路的启动说明。质量门禁：`uv run --extra dev python scripts/export_contracts.py --check`、`uv run --extra dev pytest --cov=companion --cov-fail-under=50`、Ruff、mypy。G1–G4 覆盖率 50%，G5 70%；真实库、设备和性能数据另取证。

## 3. 本域代码现状及开工顺序

**已有和缺口。** 截至 `04369fd`，本域主体已落地：`platform/api.py` 注册平台路由及五角色合同，设备登录只接受 `device_id` 与 `registration_token`，返回 `LoginOut` 时才设置 `Secure`、`HttpOnly`、`SameSite=Strict`、限定 `/ws` 的 Cookie（`api.py:161`）；`AuthContext` 校验通用模式无 `elder_id`、设备角色有 `device_id`；`platform/http.py` 做 Bearer、角色粗筛、`Authorizer.authorize()`、统一错误与 `X-Trace-Id`；`platform/authorizer.py`、`store.py`、`port.py` 已是真实实现（无 `NotImplementedError` 占位），`main.py` 默认装配它们。**剩余缺口**：资源级判定的边界用例（跨楼栋、旧绑定版本、未绑定家属、通用模式）、`store.py` 的真库事务与并发 CAS 验证、`0006` 三表及其 ORM（`0005` 声纹列放宽已提交待合）、语音侧 `SpeechPort` 装配。旧 `TokenIssueRequest` 及通过请求头决定身份的代码只供历史测试，不复用为真实授权入口。

**按顺序实现。**

① 在 `platform/` 建账号、登记、绑定、授权仓储及平台服务；`authenticate(token)` 校验会话有效性，`authorize(actor,operation,arguments)` 每次按当前关系判断。`login(LoginIn)`、`login_device(DeviceLoginIn)` 正确校验各自凭证。

② 对版本敏感的更新在事务内 compare-and-set，换绑后旧 RTC、对话和日报读取均重新鉴权。`BindingIn.elder_id` 必传但可空，床位严格正整数；三个配置 PATCH 和人设 PATCH 至少一个实际更新且不能清空非空字段。

③ `migrations/env.py` 目前装载 `companion.domain.models.Base.metadata`；`migrations/versions/` 已合 `0001_initial`、`0002_add_room_no`、`0003_platform_contract`、`0004_platform_legacy_relax`，本域另提交 `0005_voiceprint_embedding_optional`（分支 `feat/voiceprint-embedding-optional`，合入后 head 变 `0005`，未合前 head 仍是 `0004`；"本地仅 `0001_initial`"是 `f8b17b5` 时的状态，已过时）。保留已提交的 revision，各域交数据提案，由本人集中追加迁移及登记 metadata，**成员 5 与成员 3 的新迁移从 `0006` 起**。

④ 在自己的一个装配 PR 中接入各域服务和 `signaling_origins`，并接入**独立运行的语音服务**：`create_app()` 增加语音服务配置（服务地址、连接超时、重试次数、健康检查端点），全部经环境变量注入，不写死。装配 PR 需同时保证：`scripts/dev.ps1` 与 `docker-compose.yml` 按 **FunASR 容器 → 课堂语音进程 → companion** 三段顺序可一次起全链；新同学 `git clone` 后能按 README 一次跑通。建教学库种子；对比空库及旧版本升级，保留前后校验结果。

**给四域的最小可用件。** 先交固定 `Authorizer` 测试替身，用 `actor_id,role,device_id,room_id,elder_id,binding_version,identity_mode` 构造经核验与通用两种上下文；提供旧绑定版本、跨楼栋、未绑定家属、授权医生四类边界。对列表操作检查过滤后的 `total`；成员 4 读设备有效绑定与房间候选，成员 5 每次读取日报及音频重查绑定。本人与域 Owner 一起确定资源级判定，消费方无需等真实账号仓储。

**文件冲突防线。** 本人是 `main.py`、`platform/http.py`、共享 `contracts/` 源码与快照、配置、CI、Alembic 的唯一集成负责人。各域测试新建独立文件，避免几个 PR 重写历史 `tests/conftest.py`；本人登记所有变更但不接管业务实现。用 E12–E14、E20、E25 验证越权和撤销，离线 SQL 检查不能作为实库迁移通过的证据。

## 4. 代码生成的 HTTP 与模型清单

以下 **22 个 HTTP 操作**属本域，来自本地 `contracts/openapi.json`；该文件当前全量 **48 个操作**，其余属成员 2–5（对话、照护、语音、家教服务）。模型表呈现 JSON Schema；跨字段校验另见 5.1。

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

## 5. 本域业务规则与跨域合同

以下是实现任务合同。已注册的字段以第 4 节表和本节为准，Port 名、内部状态与暂缺实现按任务落地。

### 5.1 必须实现的字段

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

### 5.2 API 实现表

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

**本域红线与交付。** `AuthContext` 仅服务端创建。设备绑定和候选声纹只是服务器核验的一部分；前端 header、路径 ID、声纹相似度都不能自行授权。维护迁移链（`0001_initial` 起，`0004` 兼容迁移已合入，当前 head `0004`；`0005` 声纹列放宽已提交待合），与其他域锁定计划时刻、工单来源和日报业务日的唯一约束（"日报业务日唯一"指内容表 `daily_reports`，推送表另按四元组去重，见 5.4）。提供教学种子：至少两栋楼、一单人间和一双人间、三名虚构长者，以及医生、护工、运营、家属和对照身份。E12–E14、E20、E25 需证明跨人、跨楼栋、撤销和旧会话的拒绝结果。G1–G4 CI ≥50%，G5 ≥70%；负责 Compose、迁移、回滚及 `SECURITY.md`。

### 5.3 语音服务接入的授权边界

**语音服务不承担授权。** 声纹只返回 `{candidate_token, similarity, model_version, reason}`（按成员 4 v3.3 §5.3：请求侧传 `candidate_tokens`、返回单个 `candidate_token`，token 一次性生成、不含也不可推导 `elder_id`，语音侧日志只允许出现 token 与分数），`elder_id` 的确定权在本域授权层；语音服务不得自行决定"这是谁"，也不得返回任何可直接授权的凭证或 token。

**会话所有权以本域为唯一来源。** 平板仍连接 companion 的 `/rtc/offer`、`/rtc/ice`、`/ws/signaling/{device_id}`，由本域校验 `AuthContext` 后代理到语音服务。撤销绑定或换绑后，旧会话与旧语音会话必须同时失效（E13）。

**通用模式约束。** `identity_mode=generic` 时 `elder_id` 为空，语音服务不得据此加载任何个人上下文或记忆。

**本域补充约定。**

1. **授权只在 companion 内发生。** `SpeechPort` 由本域在 `create_app()` 装配时注入；语音服务不可达或健康检查失败时按"文字 + 固定提示"降级，降级只影响可用性，不改变授权结论。
2. **路径参数不作身份。** `/ws/signaling/{device_id}` 的 `device_id` 仅用于路由，实际设备一律取 `AuthContext.device_id`，二者不一致按 403 处理，与 PRD 6.3 三道隔离闸门同口径。
3. **鉴权不进入媒体面。** 只在握手与建连期校验一次，媒体流不逐包鉴权，避免挤占 ≤2s P95 预算；会话中途的授权变化由下一条的会话失效承接。
4. **撤销要能关掉语音侧会话。** 绑定撤销、换绑、设备停用提交后，本域调用语音服务的会话关闭接口；该接口已在契约内（`DELETE /rtc/session/{session_id}`，`rtc_close`，见下条第 6 点，不再等成员 4 新给），本域只负责在事务提交后触发，失败进重试队列，不回滚业务事务。
5. **相似度不是凭证。** 声纹分数只用于候选排序与置信度判断，命中后仍按 PRD 6.1 四层锚点走"设备—房间—声纹—主动确认"，任何单一环节都不能解锁个人上下文。
6. **"取消一轮"不等于"关闭会话"。** `contracts/events.json` 里已有的 `speech.cancel.v1` 载荷是 `{turn_id, reason ∈ {interrupted, stopped, timeout}}`，语义是打断当前这一轮播报，**不承担 E13 的会话失效**；真正关会话用已有的 `DELETE /rtc/session/{session_id}`（`operationId = rtc_close`，返回 `Closed`，Bearer 鉴权）。本域按"事务提交后调 `rtc_close`、失败进重试队列"接入，不得用 cancel 事件冒充撤销。
7. **`voiceprints.embedding` 已裁决：选 A，向量留语音侧，业务库只存元数据（2026-12-08）。** 冲突原委：`0001` 把该列建成 `Vector(192) NOT NULL`，等于要求真实向量落业务库；而 PRD §13 写明真实提取的向量默认只在本地验收环境临时使用、持久化须先确认授权与清理；语音服务也不该持业务库凭据。结论是按成员 4 v3.3 §5.3 的建议执行：`voiceprints` 只存 `elder_id / sample_url / created_at / expires_at` 等元数据，真实向量由语音服务存本地并按 72 小时清理，`embedding` 仅留给 CI 固定向量取证。落地为 `0005_voiceprint_embedding_optional`：一条 `alter_column(nullable=True)`，类型与 `ix_voiceprints_embedding` 索引不动，`downgrade` 直接恢复 `NOT NULL`（有 NULL 行时 PG 拒绝，不做静默回填）。**识别链路不受影响**：比对本来就发生在语音服务侧，companion 只发 `candidate_tokens`、收 `candidate_token` 再映射回 `elder_id`。因插入这条，成员 5 三表顺延为 `0006`、成员 3 顺延为 `0007`（拆表 `0008`）。

验收对应：E12 / E13 / E14 / E20。`speech.playback.v1` 已签收，但它只用于 M-02 分段与口型取证，属于"事实回传"，**不参与授权判断**；收到该事件也不代表会话仍有效。

### 5.4 跨域实体约束台账（`0006` 迁移输入）

本域是 Alembic、`metadata` 与迁移编号的唯一写入者，已提交的 `0001`–`0004` 不动。以下先照录成员 5 的 Day01 提案原文，再给落地约定与回签结论。

#### 5.4.1 提案原文

**`Preference`（低敏偏好）**

- 字段：`id` PK ·`elder_id`（索引）·`key` ·`value` ·`status ∈ {active, superseded}` ·`source_event_id` ·`superseded_by`（自引用 FK）·`created_at/updated_at`
- 唯一约束：partial unique `UNIQUE(elder_id, key) WHERE status='active'`
- 规则：更正时旧项 `superseded` + 回填 `superseded_by`，新项 `active`；来源与替代关系永久保留

**`SimulatedNotification`（模拟通知）**

- 字段：`id` PK ·`elder_id` ·`business_date` ·`report_version` ·`channel` ·`status ∈ {pending, simulated_sent, failed}` ·`error_code` ·`receipt_ref` ·`sent_at` ·`created_at/updated_at`
- 唯一约束：`UNIQUE(elder_id, business_date, report_version, channel)`
- 规则：无真实模拟回执不得置 `simulated_sent`；失败写 `error_code` 不冒充成功；同键重放幂等

> 原文中的 `pending` 已由 `queued` 取代（语义：已占位、未拿到回执），原文保留备查，DDL 与测试按 `queued` 写。

#### 5.4.2 落地约定

1. **主键与类型。** 全库统一 `<实体>_id: string(64)`，匹配 `^[A-Za-z0-9_-]{1,64}$`，由应用生成；成员 5 已接受改名为 `preference_id` / `notification_id`。
2. **外键。** `elder_id → elders.elder_id`，`ON DELETE RESTRICT`；`superseded_by → preferences.preference_id`，`ON DELETE NO ACTION`（理由见 5.4.4）。成员 5 已采纳，并在 pgserver 上补了"删除被引用的 superseded 行"用例，行为符合预期：删除被拒。
3. **时间。** 时间字段均为 `timestamptz`，UTC 落库；`business_date` 是日历口径，按 `Asia/Shanghai` 计算；`sent_at` 可空。
4. **枚举。** `status`、`channel`、`error_code` 用 CHECK 锁值域，取值与 Pydantic 字面量同源，避免 DB 与模型漂移。
5. **写入顺序。** 只能是"先改旧、再插新"：① 一条 UPDATE 同时写 `status='superseded'` 与 `superseded_by=<新行 id>`（新行尚未插入，靠延迟 FK 放行前向引用）；② 插入新行 `active`（旧行已让位，不撞唯一索引）；③ 提交时延迟 FK 校验通过。反过来"先插新"会立刻撞 partial unique 索引——索引没有延迟语义，延迟 FK 救不了这一步。前置条件是主键由应用生成，否则拿不到新行 id。并发更正同一 key 时，UPDATE 带 `WHERE status='active'` 守卫，抢不到的事务更新 0 行并返回冲突。
6. **索引。** `preferences(elder_id)` 显式索引保留，供全历史查询；partial unique 覆盖 `(elder_id, key)` 的 active 检索，不重复建复合索引。
7. **日报与通知的唯一键（两表分工）。** 日报**内容**表 `daily_reports` 按 `(elder_id, business_date)` 二元唯一，`report_version` 为行内字段、每次重新生成 +1；**推送事实**表 `simulated_notifications` 按 `(elder_id, business_date, report_version, channel)` 四元组唯一，每行代表"某版本日报 → 某渠道"的一次推送。原"日报按长者和业务日期唯一"因此原样成立，两处相关表述无需放宽。v1 推送失败、v2 重推成功各留一行，可审计。
8. **迁移编号。** 当前 head 是 `0004`（`#10` 已合），队列：`0005` 声纹列放宽（见 5.3 第 7 条，已提交待合）→ `0006` 成员 5 的三表 → `0007` 成员 3 的提醒与工单（拆表则顺延 `0008`）。各域提交"提案文档 + 期望表名"，不自建 revision 文件，否则会出现双 head；分支必须基于 `origin/dev` 的 `04369fd`。

#### 5.4.3 回签结论（2026-12-08）

| 点 | 结论 |
| --- | --- |
| A 写入顺序 | 选 ①：延迟 FK + **修正顺序**（先改旧 → 插新 → 提交校验）。成员 5 在 PG 16.2 上的实测推翻了初版"先插新"的写法，按修正版执行 |
| B 唯一键 | 选 B-1：`daily_reports` 二元、`simulated_notifications` 四元，两表各定各的键 |
| C 值域 | `report_version` 由日报生成方递增（首版 1；摘要重生成 +1；仅补音频不升版）；`channel ∈ {official_account, sms, app}`，MVP 只用 `official_account`；`error_code ∈ {channel_unavailable, recipient_unreachable, rate_limited, template_mismatch, unknown}`；`receipt_ref` 为渠道回执号（mock `mock_rcpt_<id>` / 微信 `msgid`）；通知 `status ∈ {queued, simulated_sent, failed}`，三态与 `receipt_ref`、`error_code` 成对 CHECK 锁死 |
| D 主键 | 已接受：`preference_id` / `notification_id`，`VARCHAR(64)`，应用侧生成 |
| E 细节 | 已闭环：显式外键名 `fk_preferences_superseded_by` 与 `ON DELETE NO ACTION` 均被采纳，删除用例已验；`daily_reports` 列名无异议，`0006` 补 `created_at`、成对 CHECK 加 `report_version >= 1`，其余按草图定稿 |

#### 5.4.4 Alembic 写法要点

- 延迟外键必须显式命名（成员 5 已采纳）：`sa.ForeignKeyConstraint(["superseded_by"], ["preferences.preference_id"], name="fk_preferences_superseded_by", deferrable=True, initially="DEFERRED", ondelete="NO ACTION")`。
- 自引用列用 `ON DELETE NO ACTION` 而非 `RESTRICT`：`RESTRICT` 本身不可延迟，与 `INITIALLY DEFERRED` 组合会让人误以为删除也能延迟；`elder_id` 与 `daily_reports` 的外键仍用 `RESTRICT`。
- partial unique 用索引而非约束：`op.create_index("uq_preferences_active", "preferences", ["elder_id", "key"], unique=True, postgresql_where=sa.text("status = 'active'"))`；写法照抄 `0003` 的 `uq_access_bindings_active`。
- 成对 CHECK 写进 `create_table`：`CHECK (status <> 'superseded' OR superseded_by IS NOT NULL)`；通知表把三态与回执、错误码合并成一条。
- 三张表统一带 `created_at` / `updated_at`，均为 `TIMESTAMPTZ NOT NULL DEFAULT now()`，在 `0006` 里显式建列，不依赖 ORM 默认（成员 5 定稿要求）。
- `downgrade` 顺序：先删通知表 → 日报表 → 偏好索引与偏好表；`0003` 的 downgrade 也是"先 drop_index 再 drop_table"，风格保持一致。

#### 5.4.5 仓库核对与 `daily_reports` 草案

已读 `migrations/versions/` 四个已合文件（`0001`–`0004`；`0005_voiceprint_embedding_optional` 为本域新增，见 5.3 第 7 条），结论如下。

- `0001_initial` 建 14 表：`rooms`、`personas`、`elders`、`devices`、`voiceprints`、`medication_plans`、`health_records`、`conversation_threads`、`memory_chunks`、`work_orders`、`decision_logs`、`media_library`、`media_history`、`staff_tokens`。`voiceprints.id` 为 `Integer` 自增，属存量事实，本次不动。
- `0002_add_room_no` 只给 `rooms` 加 `room_no` 及索引。
- `0003_platform_contract` 给旧表加列，新增 `device_bindings`、`access_bindings`、`platform_accounts`、`device_registrations`、`platform_sessions`。
- **`daily_reports`、`preferences`、`simulated_notifications` 三张表都不存在**，因此 `0006` 是**建三张表**，不是"建两张 + 补字段"。
- **`work_orders` 缺的不是一列。** 现状只有 `order_id / elder_id / type / status / assignee_id / created_at` 六列，`0003` 没动过它。成员 3 的 `WorkOrder`（其说明 5.1 节）要 `source_event_id`、`building_id`、`kind`、`detail`、可空 `assignee_id / closed_at / resolution`、`created_at`、`version`，且 `kind` 值域是 `missed_dose / sensitive_event / health_alert / help_request / identity_verify`，与现有 `type String(32)` 不一致；其 5.2 节还要求 `GET /work-orders` 支持 `kind?`、`date_from/date_to` 过滤，`claim/close` 带 `expected_version`。因此 `0006` 实际是**补 6 列（`source_event_id`、`building_id`、`detail`、`resolution`、`closed_at`、`version`）+ 统一值域 + 加"同一来源事件一张工单"唯一约束 + 补 `(building_id, status)` 索引**，不是"补一个去重列"。E07 的数据库兜底全押在这一步。

| `daily_reports` 列 | 类型与约束 |
| --- | --- |
| `report_id` | `VARCHAR(64)` 主键，应用侧生成 |
| `elder_id` | `VARCHAR(64)` `REFERENCES elders(elder_id) ON DELETE RESTRICT`，非空 |
| `business_date` | `DATE` 非空 |
| `status` | `VARCHAR(16)` `CHECK IN ('ready','empty')` |
| `summary` | `TEXT`，可空 |
| `audio_url` | `VARCHAR(512)`，可空 |
| `report_version` | `INTEGER`，可空；`ready` 时必填且 `>= 1` |
| `created_at` / `updated_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` |
| 唯一键 | `UNIQUE (elder_id, business_date)` |
| 状态 CHECK | `(status='empty' AND summary IS NULL AND audio_url IS NULL AND report_version IS NULL) OR (status='ready' AND summary IS NOT NULL AND report_version >= 1)` |

该表 CHECK 与 `src/companion/services/api.py::DailyReport.check_status` 一一对应：空态不许带内容或版本，`ready` 必须有摘要且版本 `>= 1`，测试直接引用同一规则。列名与 `created_at` 已由成员 5 确认，`0006` 按此定稿，不再改动。

`companion/domain/models.py` 原先没有这三张表的 ORM 类，`0006` 已同时补 `Preference`、`DailyReport`、`SimulatedNotification` 三个模型（字段由成员 5 给，映射由本域写）；离线 DDL 与 ORM 约束两条断言互相对照，避免 `Base.metadata` 与迁移文件漂移。

### 5.5 `0004` 兼容迁移：放宽旧表约束（**已落地**，`#10` / `420f945`）

**为什么还要一个迁移。** `0001` 的 14 张旧表按旧方案设计，`0003` 只做"加列、加表、不改旧列"。新契约在**真库**写入时会被旧约束挡住，而 `0001` 已在 `dev` 上执行过，不能回头改，只能在前端再加一个 revision 放宽。

| 列 | 现状 | 与新契约的冲突 | `0004` 实际处理 |
| --- | --- | --- | --- |
| `devices.room_id` | `NOT NULL` + FK | `DeviceCreate` 只有 `label`/`status`，设备先建、后经 `device_bindings` 绑定；无绑定设备（种子 `pad_demo_03`）插不进去 | 已改可空，FK 与索引保留 |
| `devices.device_jwt` | `NOT NULL` | 设备登录已走 `device_registrations.registration_token`；为过约束塞占位串等于写伪造凭证 | 已改可空，标注"历史列，不再写入" |
| `elders.name` | `NOT NULL`、`varchar(64)` | 契约用 `display_name`（≤128），`name` 只作旧列 | **只改可空，长度仍 64**；`store.py` 不写此列，仅写 `display_name`，不扩长不会溢出 |
| `personas.name` | `NOT NULL`、`varchar(64)` | 同上 | 同上，保持 64 |

**命名与实现（实况）。** 文件 `migrations/versions/0004_platform_legacy_relax.py`，`revision = "0004_platform_legacy_relax"`，`down_revision = "0003_platform_contract"`；`upgrade()` 只有四条 `alter_column(nullable=True)`（**不含改长度**），`downgrade()` 逆序恢复 `NOT NULL`，无其他 DDL。本节早前写的名字 `0004_relax_legacy_constraints` 与"改 `varchar(128)`"均未采用，以仓库文件为准。

**与本节要求的两处差异（记账，不回改 `0004`）。**

1. `elders.name` / `personas.name` **没有**扩到 128。经复核 `store.py` 对旧列一个都不写，`display_name` 已是 128，故不扩也成立；若将来有人把 `display_name` 镜像写回 `name`，超过 64 字符就会按 `value too long for type character varying(64)` 直接报错，届时再开新 revision。
2. `downgrade()` **没有** NULL 计数守卫，直接 `nullable=False`。库里只要有 NULL 行，回退就会硬失败。列入 Day09 回滚演练的已知风险：回退前先 `SELECT count(*)` 查四列 NULL，非零则人工清理，不做静默回填。

**已同步的 ORM。** `Device.room_id`、`Device.device_jwt` 已是 `Mapped[str | None]`，`Elder.name`、`Persona.name` 是 `String(64) | None`，与迁移一致，`alembic check` 不会再提这四列。

**不做的。** `rooms.occupant_ids`（`JSON NOT NULL` 无服务端默认）不动：ORM 已有 Python 侧 `default=list`，插入时显式给 `[]` 即满足，放开收益为零。若后续绕过 ORM 裸 SQL 插入房间，再单独评估。

**副作用与规避。** `devices.room_id` 可空后，"按房间查设备"的旧查询会多出 NULL 分支。口径定死：**房间归属以 `device_bindings` 为准**（那里 `room_id` 仍非空），`devices.room_id` 只作历史参考，新代码不据此判权限。测试补一条"未绑定的新设备"用例。

**`device_jwt` 变死列后禁止回读。** 鉴权走 `platform_sessions` 与 `device_registrations`，`SECURITY.md` 记一条"旧列已废弃"。

### 5.6 Day03 收尾台账（PR #21 已合 / PR-2 本分支）

- **`0007_platform_room_status`。** 补 `rooms.status`（契约 Room DTO 要求、0003 漏加，已应用不可回改故向前补列），NOT NULL、默认 active。**编号记账**：5.4 第 8 条原预留 `0007` 给成员 3，现被本域用掉；成员 3 的提醒/工单迁移顺延 `0008`（拆表 `0009`），需团队同步。
- **`env.py` 版本列扩宽。** alembic 默认 `version_num` 为 VARCHAR(32)，`0005` 的 34 字符 ID 盖不进去（CI 只跑离线 SQL 故从未暴露）。在线跑迁移前幂等 `CREATE TABLE IF NOT EXISTS` + `ALTER … TYPE VARCHAR(64)`，只碰 alembic 记账表、不碰业务 schema、不回改任何已应用迁移。回归断言：所有 revision ID 长度 ≤ 64。
- **真库仓储与接口化（#21）。** `PlatformRepository` Protocol + 内存/真库双实现；port/authorizer 只依赖合同、全 await。真库：会话 token 落 SHA-256、密码 PBKDF2、CAS 与换绑单事务 + `FOR UPDATE`、撞唯一约束转 409、库不可达转 503。
- **种子与开关（PR-2）。** `scripts/seed_teaching.py` 幂等灌真库、只打印行数；`Settings.platform_store` 默认 `db`；`main.py` lifespan 仅当用的是导入期内存默认装配（身份判定）才换 `SqlPlatformRepository`，保护测试注入的 Fake；`.env.example` 加 `PLATFORM_STORE`。运行顺序：compose 起 db → 种子脚本 → companion。
- **边界回归与共享替身（PR-2）。** `test_platform_boundaries.py` 双夹具：设备停用 401、缩容影响占用 409、撤销护工楼栋 403、过期会话 401、重复 active 授权 409/撤销后可重建、bind 版本不符 409。`tests/platform_fakes.py` 提供 `FakeAuth` + `memory_platform()` 供后续跨域测试复用，不改写各域现有测试。
- **取证（两库均 0007）。** `companion` 0003→0007、`companion_mig_test` 0004→0007；两库 `alembic check` 无漂移；0007→0006→0007 回退再升级成功。`scripts/check_downgrade_guards.py` 只读留证：0004 四列 NULL 计数 = 3/3/3/2（非零 → 0004 不可真降，须先人工清理）；0007 inactive 房间 companion=0、mig_test=1（边界用例残留，回退会丢停用状态，记证不降）。
- **Day03 通过标准对照。** 种子真库落库 ✔（rooms2/elders3/devices3/bindings2/personas2/accounts6/registrations3/access5）；`alembic check` 无漂移 ✔；回退前 NULL 检查有记录 ✔；停用/换房/解绑/过期回归 ✔。冒烟：默认 db 形态下人员登录、设备 verified、本人读 200、跨人 403。
- **不做（Day04/05）。** 四域 authorize 资源规则扩展、`SpeechPort` 装配、三段启动、`rtc_close` 撤销联动。

## 6. 交付目标和负责范围

让五条开发线从同一 `dev` 基线并行，用相同的身份上下文、模拟账号、数据库和 CI 独立验证。本人主责 FR-06 的账号、资源授权、房间床位、设备和人设配置；为 FR-03、FR-04、FR-05、FR-07、FR-10 提供服务端授权与应用装配。G1–G5 的 CI 门禁、迁移、回滚和发布证据由本人汇总。

负责 `src/companion/platform/`、应用入口和共享注册、迁移、Compose、启动脚本及 CI。各域的业务规则与测试由相应成员实现；成员 1 统一合入迁移和装配，各域用提案提供实体字段、约束与回归条件。前端从 Day04 由全员共建，按当次页面或组件的文件范围认领。

## 7. Day01 对外合同

| 合同 | 本人交付 | 对接方式 |
| --- | --- | --- |
| `AuthContext` | `actor_id`、`role`、可空的 `device_id`、`room_id`、`elder_id`、`binding_version`、`identity_mode`。`identity_mode` 为 `verified` 或 `generic`，通用模式的 `elder_id` 为空，均由服务端构造 | 成员 2–5 先使用两种身份的固定夹具。成员 4 返回受限候选及声纹结果，本人负责最终授权，不接受客户端自行声明角色或长者 |
| 平台 API | `/api/v1/auth/login`、`/auth/me`、`/auth/device` 及 PRD 附录 C 的房间、长者、设备、人设、绑定管理端点；根路径 `/healthz`、`/metrics` | 发布有效、过期、无权和版本冲突样例。前端及接口测试从同一份 OpenAPI 读取路径和响应 |
| `SpeechPort` 与语音服务装配 | `create_app()` 内的语音服务配置（地址、连接超时、重试次数、健康检查端点，全部环境变量注入）、`SpeechPort` 注入、`scripts/dev.ps1` 三段启动 | 端口签名由成员 4 提供，本人装配与注入。语音服务不返回可直接授权的凭证，`elder_id` 只由本域授权层确定；`partial` 结果不触发任何写操作 |
| 共享响应与持久化 | `{data, error, trace_id}`；身份失效 401、无权 403、状态冲突 409、输入无效 422；瞬时事件含时区，业务日期按 `Asia/Shanghai` | `contracts/` 锁定示例与版本。成员 3、5 各自提供业务数据约束和归属口径，由本人合入迁移 |
| 可复用种子 | 两栋楼、单人间、双人间、至少三名模拟长者、各角色账号及互不授权的对照账号；有当前绑定和旧绑定样例 | 下发夹具及使用方式，保持 ID 和时间稳定；登录凭证通过本地教学配置注入，不写入共享日志和报告 |

## 8. 实现要求

1. **三道隔离一起落地。** 首先认证设备、人员和会话，随后在资源查询中强制使用负责楼栋或长者绑定过滤，最后工具和输出重新校验对象权限。将相同规则接入 HTTP 查询、WebRTC/WS 鉴权、医生复核、日报及音频地址读取。列表和详情必须得出相同的授权结论。
2. **授权以当前关系为准。** 设备换房、停用和家属解绑更新绑定版本或撤销关系。会话仍在线也需重新检查，旧上下文不继续读私人数据。个人档案、记忆、用药、媒体进度和日报不可凭 URL 中的长者 ID 直接读取。共享上下文只在服务端生成。
3. **区分配置权与业务审批权。** 运营可管房间、设备、人设和绑定；护工可在负责范围发起模拟用药变更；授权医生才可批准或直接修改。成员 3 实现审批状态和版本校验，成员 1 提供角色及资源授权。黄色事项走护工权限，红色事项走授权医生权限。
4. **建立可回滚的新基线。** `0001_initial` 起步，各模块交字段与约束说明才纳入迁移。提醒实例的计划与执行时间唯一、工单按来源事件去重、日报按长者和业务日期唯一（指 `daily_reports`；推送事实另按 `(elder_id, business_date, report_version, channel)` 去重，见 5.4）。此后优先兼容迁移。应用装配通过接口注入 Mock 或真实实现，公共注册保持单一写入者。
5. **可见性与数据边界。** Trace 只保留必要状态及脱敏标识；健康检查不暴露敏感信息，指标不带账号、长者或会话 ID 作标签。Day01 和成员 4 明确声纹录音授权及临时保留方式，真实提取的测试向量默认仅本地临时使用。

## 9. Day01–Day10 开发安排

| 日期 | 动手做什么 | 当天交付与通过标准 |
| --- | --- | --- |
| **Day01** | 开基线 PR，建立模块目录、`contracts/`、Mock 夹具与测试入口；主持签收认证、授权、状态码、事件和时间规则；确认语音测试数据许可与留存 | 五人可基于同一提交开分支，手册固定样例有明确所有者，账号及绑定夹具能被消费。提交 Compose 与 CI 起点 |
| **Day02 · G1** | 初始迁移、模拟账号、房间床位和设备绑定；实现应用启动与认证最小链路，接覆盖率门禁 | 空库可迁移并重复验证装配，健康检查可用；正确/错误凭证、通用上下文、首次绑定各有测试，CI ≥ 50% |
| **Day03** | 补人员、设备与长者的资源过滤；写停用、换房、家属解绑及过期会话回归。**验证**已合入的 `0004_platform_legacy_relax`（`#10`）与本域 `0005_voiceprint_embedding_optional`（若已合）：真库能写入无绑定设备、只带元数据不带向量的声纹行与新契约数据，并补测 `downgrade` 的 NULL 缺口 | 同一对照对象在允许和不允许角色下结果一致；旧会话的受保护请求失败且不返回个人数据。对应 E12–E14、E20。**通过标准**：种子可在真库落库，`alembic check` 无漂移，回退前的 NULL 检查有记录 |
| **Day04** | 接各域实际路由或 Mock 到统一入口，提供固定账号、房间与页面所需样例；参加共建窗口。**加做**：接入独立语音服务配置与 `SpeechPort`，把第 ④ 条的三段启动落进 `dev.ps1` 与 `docker-compose.yml` | 同一进程可同时跑五域路由，无须前端临时自行构造角色。记录实际接入与仍用 Mock 的模块。**通过标准**：新环境按 README 一条命令起全链（FunASR 容器 → 课堂语音进程 → companion），`identity_mode=generic` 下语音服务不加载任何个人上下文 |
| **Day05 · G2** | 和成员 4 对齐 RTC/HTTP 授权及测试 HTTPS；复核成员 2 的权限和敏感标签样本；**加做**：联调撤销绑定后语音侧会话同时关闭（E13 的语音半边） | 指定设备能建立已授权会话并取得 E01 类证据；跨设备或过期会话被拒。确认 200 条集权限标注与演示环境配置。**通过标准**：撤销或换绑后，旧业务会话与旧语音会话都在一次重连周期内失效 |
| **Day06** | 固定日志、指标端点、`trace_id` 贯穿与接口回归；核对迁移和索引 | 能从一条 Trace 对照角色、业务路径和运行模式，证据不包含凭证、原始录音或完整私密内容 |
| **Day07 · G3** | 核对按楼栋查工单与认领权限，审查成员 3 的迁移及工单链；固定可演示 `dev` 提交 | 在真实业务运行模式下，授权护工能查看、认领、关闭，越权护工失败。留提交号、门禁结果和两条主线证据 |
| **Day08** | 回归计划审批的角色与版本、护工黄色复核、医生红色复核、家属 H5 绑定撤销；与成员 4 核对声纹数据清理 | E11、E13、E14、E20、E25 可重复验证；记录拒绝结果及数据库无越权写入证据 |
| **Day09 · G4** | 演练 Compose、空库迁移、运维恢复和应用回滚；汇总 `SECURITY.md`；固定候选功能 | 提交威胁模型、降级矩阵、保留规则和人工确认点；记录备份或回滚前后状态，CI ≥ 50% |
| **Day10 · G5** | 以冻结候选执行最终 CI，将覆盖率门禁升至 70%；复核 E01–E27 结果与各域交付 | CI ≥ 70%，核心权限和主流程通过，候选提交与可回滚版本可定位。存在硬门槛失败时提交证据与影响供项目负责人决定 |

## 10. 跨文件同步清单

以下四项属本域唯一写入或签收的文件，逐项销账。

| 文件 | 位置 | 要改什么 | 状态 |
| --- | --- | --- | --- |
| `docs/PRD.md`（桌面评审版 `SentryX_颐养_PRD v1.6.md`，正文 v1.7） | §11 安全与合规 | 合成环节的文本出网范围与脱敏要求 | **已完成（仅桌面版）**：新增"合成文本的出网范围"一整条，含定性表述替代规则与两处登记要求；仓库 `docs/PRD.md` 仍为 v1.6 口径，见本节末注 |
| `docs/PRD.md`（同上） | §13 依赖与假设 | 「默认本地语音」改为课堂 Provider 工程；「云语音备选」改为"默认云端 TTS，本地合成作隐私模式备选" | **已完成（仅桌面版）**：两行重写、§13 尾段改述，同步改了 §7 非目标行、§15 风险行与 §0 修订记录；仓库版待同步 |
| `AGENTS.md` | 高风险文件清单 | 增加"语音进程边界""`partial` 不得触发写操作""语音服务不授权"三条 | **已完成（2026-12-08，`#16` 已合入 `04369fd`）**：新增第九节「高风险文件清单与硬规则」，含 7 类高风险对象表、三条硬规则与迁移门禁（新 revision 基于当时 `origin/dev`，双头阻断） |
| `contracts/events.json` | 事件定义 | 签收成员 4 提出的 `speech.playback.v1` | **已完成（2026-12-08）**：按成员 4 v3 文档 §5.2 与 §12.3 签收，`events.py` 增 `SpeechPlayback`，重导出后共 6 个事件（`call.requested/response/delivery`、`speech.transcript/cancel/playback`），`--check` 通过 |

**待同步项（本表唯一挂着的事）。** 仓库 `docs/PRD.md` 目前仍是 v1.6 口径：§13 还写着 `sherpa-onnx` 本地语音、§11 没有"合成文本的出网范围"、§15 风险行仍是旧表述。上面两条"已完成"只对桌面评审版成立。PRD 是项目级文档，同步进仓库要负责人点头，另开一个 PR 做，不并进本域的文档 PR。

## 11. 已决事项与待对方提供

**已决（2026-12-08）。**

1. PRD §13 允许删改（选 A）：桌面版正文升 v1.7、文件名不变；仓库 `docs/PRD.md` 待单独 PR 同步（见第 10 节末注）。
2. 迁移编号：`0004` 兼容迁移（**已合入 `#10` / `420f945`**）→ `0005` 声纹列放宽（已裁决，分支 `feat/voiceprint-embedding-optional`）→ `0006` 成员 5 三表 → `0007` 房间状态补列 → `0008_care_persistence`（成员一从 `0007` 统一追加，Care 的 E07/E25 持久化表；原"0007 提醒与工单拆 0008"编号按此定稿）。
3. 语音链路四点回签：A 选 ①（延迟 FK + 修正顺序）、B 选 B-1（两表分键）、C 照暂定值冻结、D 接受主键改名。
4. 成员 5 细节闭环（E 点）：显式外键名、`ON DELETE NO ACTION`、`daily_reports` 列名与 `created_at`、`report_version >= 1` 全部确认，`0006` 可定稿开写。

**成员 4 侧（2026-12-08 回复：无待补项）。** 原先列的七问不再等他回，按契约现状与最保守假设执行，实测后校准；若与他的实现不符，回改本节而非回改业务代码。

| 原问题 | 现按这样执行 | 依据 |
| --- | --- | --- |
| 配置项（地址、端口、超时、重试、健康检查路径） | 六个环境变量注入 `create_app()`，默认值写进 `.env.example`，不写死 | 契约无定义，取最小可配集 |
| 三段启动与就绪判据 | `dev.ps1` 顺序拉起，逐段轮询 `/health` 与端口，日志关键字只作辅助 | 现有 `healthz` 约定 |
| RTC 终结位置 | 按**companion 透传 SDP/ICE、语音服务为媒体端点**实现，`/rtc/offer`、`/rtc/ice` 不改写 SDP | 契约里 `rtc_*` 归 voice 标签，本域只做鉴权代理 |
| 会话关闭 | 直接用已有 `DELETE /rtc/session/{session_id}`（`rtc_close`），事务提交后调用，失败进重试队列 | 契约已定义，见 5.3 第 6 条 |
| `speech.playback.v1` | **已签收**：载荷 `{turn_id, session_id, audio_ref, started_at, played_ms, completed}`；`audio_ref` 为不透明引用（1–512 字符，不得是可下载原音频的 URL），`played_ms` 为非负整数，`completed=false` 表示被中断 | 成员 4 v3 文档 §5.2 给字段与样例、§12.3 注明"成员 1 直接合入 `contracts/events.json`" |
| `candidate_token` ↔ `voiceprints` | 映射表 `candidate_token → elder_id` 只存在于 companion 本次会话内存与审计日志，**不落库**；`voiceprints` 只留元数据，`embedding` 已按 5.3 第 7 条落地为可空、只供 CI 取证；注册/注销由本域发起，审计入 `decision_logs` | 成员 4 v3.3 §5.3（token 不落库、语音侧日志不含 elder_id） |
| 成员 4 说明版本 | 仓库 `docs/development/member-04-voice.md` 已是 **v3.3**（`#11` 合入），签收、字段与装配一律以它为准，不再引用 v2.0 | `git log` 与文档内 §5.3「v3.3 重写」标注 |

**待成员 5。** 暂无，`0006` 三表约束已全部定稿；后续若字段要动，走新的迁移提案（`0006` 合入后不可改）。

**待项目负责人。** `elders.name` / `personas.name` 是否扩到 128 已定：**不扩**，按 5.5 处理。`voiceprints.embedding` 去留也已定（5.3 第 7 条，选 A），无待裁决项。

## 12. 联调、提交与最后交接

- 已有合同优先使用固定夹具。需要新增可选字段时由合同所有者提交兼容 PR；可能破坏消费者时提供旧、新样例并请相关消费方评审。各域不等待整套平台完工即可跑 Mock，联调时替换注入实现。
- 建议分支按能力拆为 `feat/platform-baseline`、`feat/platform-auth-context`、`feat/platform-resource-access`、`feat/platform-db-store` 等。公共注册和迁移 PR 先合，相互独立的模块及时合入；每个 PR 按手册经同伴评审与 CI 后 squash 到 `dev`，不集中等到收工合并。
- 最终交给团队的材料包括开工与启动步骤、OpenAPI/权限样例、初始迁移与验证记录、权限矩阵、候选提交与 CI 链接、回滚记录、`SECURITY.md`。标明尚未通过的用例、运行模式和需要负责人裁决的事项。

---

## 13. 合并记录与当前基线（2026-12-09）

> 本节据实登记 Day03 结束后（`04369fd` 之后）成员 1 已合入的全部 PR 与代码范围，以及仍未完成的事项。其他成员读本节即可判断当前 dev 基线能消费什么、哪些还在 Mock。
>
> 注：Day01–Day10 为预先排好的开发日程（见第 9 节），本节标题不对应任何"DayN 完成了"——只是在 dev 合入若干 PR 后，统一收口一次方便查账。Day04 日程的核心项（SpeechPort 装配、三段启动）**已完成**，见 13.3；E13 语音半边的钩子与进程内失败重试队列**已补**（Day05，本地提交 `8156365`），跨进程/重启失效仍缺。

### 13.1 dev 当前基线

- 迁移链 head：`0009_care_idem_partial_unique`（`alembic heads` 单头；0008 已随 #67 合入 dev，0009 为成员三复核后的修订）
- revision 链：`0001_initial → 0002_add_room_no → 0003_platform_contract → 0004_platform_legacy_relax → 0005_voiceprint_embedding_optional → 0006_services_ledger_tables → 0007_platform_room_status → 0008_care_persistence → 0009_care_idem_partial_unique`
- ORM 表：`27 张`（`domain/models.py`），含成员 5 提案的 `preferences / daily_reports / simulated_notifications`（`0006` 建），成员 1 补的 `rooms.status`（`0007` 补），以及 `0008` 落库的 5 张 Care 表（`reminder_instances / reminder_call_attempts / care_call_outbox / medication_plan_changes / care_idempotency_receipts`）和旧表新列
- CI：`.github/workflows/ci.yml` 4 job（lint / typecheck / test / migrations），PR 合入前必须全绿

### 13.2 已合 PR 清单（成员 1 主责或关键合入）

| PR | merge commit | 主题 | 改动要点 |
| --- | --- | --- | --- |
| **#10** | `420f945` | `feat(platform): 0004 兼容迁移放宽旧表 NOT NULL` | `devices.room_id`、`devices.device_jwt`、`elders.name`、`personas.name` 四列放宽可空；解决"设备先建后绑"、"旧列不写新凭证"两条路径 |
| **#16** | `00f2362` | `docs: 补 AGENTS.md 高风险文件清单与三条硬规则` | 第九节新增：7 类高风险对象（含应用装配、鉴权、迁移、契约、夹具、构建、安全说明）+ 三条硬规则（语音进程边界、`partial` 不触发写操作、语音服务不授权）+ 迁移硬门禁 |
| **#17** | `59f693a` | `feat(platform): 0005 声纹向量列放宽为可空` | `voiceprints.embedding` 从非空 → `Mapped[bytes | None]`；真实向量留语音侧不落业务库；解决 CI 无本地 ASR 导致迁移失败 |
| **#19** | `4b3987d` | `feat: 0006 偏好/日报/模拟推送三表与 ORM 落库` | 建 `preferences`（长者偏好）、`daily_reports`（家属日报，含 `CHECK` 约束：`status='ready'` 必须有 `summary + report_version>=1`，`status='empty'` 不许带内容）、`simulated_notifications`（模拟推送事实）；补 `domain/models.py` 三个 ORM；版本列扩宽 VARCHAR(64) 以防 revision ID 超 32 字符 |
| **#21** | `3b816c9` | `feat(platform): 真库仓储与接口化 + 0007` | `PlatformRepository` Protocol + 内存/真库双实现；`rooms.status` 补列（`0003` 漏加的契约字段）；真库路径：会话 token SHA-256、密码 PBKDF2、CAS + 换绑单事务 `FOR UPDATE`、撞唯一约束转 409、库不可达转 503；`Settings.platform_store` 默认 `db` |
| **#23** | `1494726` | `feat(platform): Day03 收尾——种子入库、默认切真库、边界回归` | `scripts/seed_teaching.py` 幂等灌真库；`main.py` lifespan 换仓库（只在导入期内存默认时换，保护测试注入的 Fake）；边界回归：设备停用 401、缩容影响占用 409、撤销护工楼栋 403、过期会话 401；`tests/platform_fakes.py` 供跨域复用；回退取证（`0006→0007→0006→0007` 成功） |
| **#25** | `73412f9` | `Feat/platform day03 seeds boundaries` | 把 `04369fd` 之后 Day03 遗留的 seeds/boundaries 整包合入（与 #23 同主题，分两次合入以满足 CI 通过） |
| **#26** | `c17a1a5` | `fix(care): MockPort seed dict 对齐 Pydantic Contract schema` | `main.py` `_MockCarePort` 的 seed 与 execute dict 严格对齐 `care/api.py` Contract schema；根因：Contract 基类 `extra="forbid"`，dict 多一个 schema 没有的字段就 `ResponseValidationError 500` |
| **#27** | `14d857b` | `feat(web): 运营后台 + 工单看板全面接真 API` | 前端 SPA 四个运营后台页面 elders/rooms/devices/personas、护工工单看板、医生健康趋势页全部从 prompt 弹窗 / mock 文本替换为真 API 调用；去掉 `catch{} 静默吞错` 模式，改为 API 优先 + `console.warn` + 显式 fallback；医生健康趋势加血压 SVG 图；后端 `_MockCarePort._healths/_changes` seed 补全 `version` 字段 |

**成员 1 改动范围小结。** 合入 PR 10 / 16 / 17 / 19 / 21 / 23 / 25 / 26 / 27 共 9 个；其中 10/17/19/21 四条迁移链（`0004`–`0007`）全部落地，真库仓储 + 种子 + 边界回归 + 前端 SPA 接真 API 全部完成。

### 13.3 仍未完成（按 Day01–Day10 原计划对照）

| Day04–Day07 原计划 | 当前状态 | 阻塞原因 / 下一步 |
| --- | --- | --- |
| **SpeechPort 装配**（Day04 第 ④ 条） | ✅ **已装配**：`main.py` L710-742 注入式，`SPEECH_INTERNAL_TOKEN` 非空即自动挂 `VoiceDomainPort` + `SignalingPort` + domain_ports["voice"]；空则 `_speech=None`、`signaling_port=None`，fail-closed | 无阻塞；config.py 已读全字段；成员 4 的信令服务用 Bearer `internal_token` 校验，companion 侧 token 自动从 `.env` 读 |
| **三段启动**（Day04） | ✅ **已落地**：`scripts/dev.ps1` 段② 启动自建信令（voice_signaling_service.py，成员 4 Day03 交付），段① L3 门禁通过后段② 起 8765 并轮询端口就绪 30s，段③ Alembic 迁移后起 companion | 无阻塞；`docker-compose.yml` 已加 `voice-signaling` 服务（depends_on funasr healthy，映射 8765）；一键 `.\scripts\dev.ps1` 即可起全链 |
| **Day05 HTTPS 启动 + cookie/Origin 收敛** | ✅ **本地闭合**（Day05，本地提交 `8156365`）：`config.py` 的 `signaling_origins` 含 https 回环源、新增成对的 `tls_certfile`/`tls_keyfile`；`main.py::run()` 证书成对即以 TLS 启动；`dev.sh`/`dev.ps1` 改走 `companion` 入口使 TLS 生效；`scripts/make_dev_cert.py` 由 #83 生成本地 CA 签发的服务器证书（`ca.pem` 根 CA + `cert.pem` 叶子证书，`issuer≠subject`，gitignore）。实测 `https` 200、`wss` + secure cookie 握手 101、恶意 Origin 403 | 本地 HTTPS 已通；**真机平板 HTTPS 未实测**（成员 4 侧 L2），待 G2 取证；平板装一次 `ca.pem` 即可信任全部签发证书；本地 `.env` 已配证书路径，未入库 |
| **SECURITY.md**（Day09） | ✅ **已入库**（`0bb8721`）：四块结构（威胁模型、三道隔离闸门、三条硬规则、未闭合项）；Day05 已回写未闭合项——`close_device` 重试已补、HTTPS 本地已闭合 | 仍登记的缺口：E13 跨进程/重启、`0004` downgrade 守卫、72h 音频清理、真机平板 HTTPS |
| **真库 CAS / 换绑 / 撤销边界（E12/E13/E14/E20/E25）** | `store.py` 有 CAS 事务；E13 语音半边**进程内已闭合**：钩子 `main.py:595/736` 注入 `close_device`；Day05 补**失败重试队列**（`voice/runtime.py:405`，同步摘表 + 后台指数退避重试，上限 3 次、落日志），`port.py` 回调兜底；**缺口**仅剩跨进程/重启失效 | 与成员 4 联调跨进程/重启场景（T3②，本次未做）；跨进程失效可复用 `_ensure_channel` 的 `binding_version` 比对，不另造会话 ID |
| **迁移回滚演练（Day09）** | 已做 `0006↔0007` 回退升级取证；`0004` 四列 NULL 计数非零不可真降 | 列入 Day09 演练清单；记录现状即可，不回改已应用的迁移 |
| **coverage 门禁升到 70%（Day10）** | ✅ **已抬**（`56c228d`）：`ci.yml:105` 由 `--cov-fail-under=50` 改为 `70`；实测 **294 passed / 33 skipped、覆盖率 88.63%**，门禁命令验证通过 | 只剩 Day10 取证留痕，阈值已提前落地 |
| **`rtc_close` 撤销联动**（Day04） | 进程内已接（`close_device` 关本进程 channel），失败重试**已实现**（Day05，指数退避上限 3 次）；跨进程失效**仍未实现** | 与成员 4 联调验证跨进程/重启后旧会话失效（T3②） |
| **Care 持久化 `0008`**（Day04/Day07 交接） | ✅ **已合入 dev**（PR #67 / `a1d57e1`）：从 `0007` 追加 `0008_care_persistence`，5 张 Care 表 + 旧表新列 + ORM 同口径；离线 DDL / ruff / mypy / 全量测试全绿 | ✅ **迁移真库已验收**（成员三 12-10 回签，正式提交 `b0d11b1`、独立 PG 库 0007→0009）；E07 重启恢复 / E25 审批事务的**业务取证**待 Care 仓储接好后由成员三做 |
| **`0009` 幂等部分索引 + 0008 CHECK 顺序修订**（成员三复核） | ✅ **已合入 dev**（PR #69 `3a8fda2` + 顺序修复 PR #70 `b0d11b1`）：0008 就地修 `ck_work_orders_kind` 为 `NOT VALID` 且**建 CHECK 晚于楼栋回填**；新增 `0009_care_idem_partial_unique` 把两条唯一键改为按 `target_id` 空否切分的部分唯一索引 | ✅ 成员三真库验收通过：野值 + 唯一楼栋工单可升级、旧类型保留、`building_id` 正确回填、无绑定工单保持 NULL；新写入未知 type 仍返回 23514；跨申请复用 key 可行、同申请内重复键仍拦截；已升旧版 0008 的库可续升 0009 |

#### 13.3.1 `0008` 两处口径（成员一确认，回成员三）

| 事项 | 定稿口径 |
| --- | --- |
| 旧工单缺可信来源 | `source_event_id` 新列**可空**，历史行留 NULL 不臆造；仅对非空建唯一索引（`uq_work_orders_source`），新写入由 `OrderIn` 必填。 |
| 旧工单缺楼栋 | `building_id` 新列**可空**；按 `device_bindings.elder_id → rooms.building_id` 回填"该长者仅落一个楼栋"的行，歧义/无绑定留 NULL，由查询权限收敛。 |
| `kind` / 旧 `type` 兼容 | **不新建 kind 列**：复用 `type` 承载契约 kind，`missed_medication → missed_dose`、`sensitive_alert → sensitive_event`，其余原样；CHECK 约束五个枚举值。 |
| `elder_id` 非空 | **保持 NOT NULL**：旧工单均有长者；身份未确认 help_request 用可信占位长者 + `source_event_id=turn_id`，不放宽外键，避免无主工单。 |
| 旧计划 → Care 映射 | `medication_label ← drug_name`、`schedule_times ← schedule->'times'`、`starts_on/ends_on ← start_date/end_date`；旧列全部保留；`dose` 契约未收纳故不映射。 |
| 存量版本 | **一律初始化为 1**（`server_default='1'` + `CHECK >= 1`），与 E25 `base_plan_version` 从 1 起、夹具 `plan_version=1` 一致。 |
| 幂等回执 | 平台无通用表，新建 `care_idempotency_receipts`：申请按 `(operation, actor_id, key)`，认领/审批按 `(operation, target_id, actor_id, key)` 两类唯一；**审批按 `change_id` 去重口径不变**——成员三已确认，审批回执的 `target_id` 即 `change_id`，走 target 口径。 |
| 幂等约束形态（0009 修订） | 0008 的两条唯一原本作用于全表，同一 actor 用同一 key 先申请再认领/审批会被 actor_key 误判重复；0009 drop 两条全表约束，改为**部分唯一索引**：`uq_care_idem_actor_key WHERE target_id IS NULL`、`uq_care_idem_target_key WHERE target_id IS NOT NULL`。两类各走各的去重空间，成员三补"跨申请复用同一 key"回归用例。 |
| 未知 type 库升级（0008 就地修） | 0008 的 `ck_work_orders_kind` 原为立即验证 CHECK，存量含未知 `type` 的库升级会在建约束时失败；改为 **`NOT VALID`**（不校验存量、新写入仍受枚举约束），兑现 0008 docstring "未知旧值仍可读"承诺。**顺序硬约束**：NOT VALID 只跳过建约束瞬间校验，之后任何 UPDATE 触及野值行仍报 23514——故建 CHECK 必须晚于楼栋回填 UPDATE，否则"未知旧类型 + 唯一楼栋绑定"的库仍回滚到 0007；成员三真库验证后按此调序，并补 `test_0008_kind_check_built_after_building_backfill` 回归（CI 必跑）。**已卡在 0008 的库**：Alembic DDL 事务回滚后仍停在 0007，无需手工修数据，拉新代码重跑 `alembic upgrade head` 即可通过。 |
| 幂等 target_id 语义（成员三对齐） | 同一张 `care_idempotency_receipts` 表按 `operation` 区分：**审批回执 `target_id = change_id`，认领回执 `target_id = order_id`**；两者都落在 `uq_care_idem_target_key`（`target_id IS NOT NULL`）口径，申请回执 `target_id` 留 NULL 走 actor 口径。 |

**各域 Mock / 真实现对照。**

| 域 | 状态 | 证据 |
| --- | --- | --- |
| **platform** | ✅ 真实现 | `SqlPlatformRepository` + 种子脚本 + 边界回归测试 |
| **care**（工单、审批、健康采集） | 🔶 MockPort（表结构已就绪） | `_MockCarePort` 提供 seed 数据 + 对齐 `care/api.py` Contract schema，前后端能跑，但数据不落库；`0008` 已落库 5 张 Care 表，真库仓储由成员三接手 |
| **services**（SupportGateway、日报） | 🔶 骨架 | `SupportGateway` 事件分发 + 内存仓储；成员 5 接 |
| **dialogue** | 🔶 Mock + 冻结断言 | Day01 样例冻结；成员 2 接 |
| **voice** | ✅ **已接**（条件） | `SPEECH_INTERNAL_TOKEN` 非空 → main.py 自动挂 voice 域 + SignalingPort；直连信令 → FunASR 全链路验收 PASS（`verify_voice_chain_real.py`）。空 token 则 fail-closed，全部 `/rtc/*` 503、WS close 1013 |

### 13.4 启动方式

**一键全链（推荐）：**

```powershell
# 前置：docker compose 起 db + redis + FunASR
docker compose up -d db redis funasr

# 一键启动：FunASR L3 → 自建信令 8765 → Alembic 迁移 → companion
.\scripts\dev.ps1
```

**docker-compose 方式（可选，voice-signaling 已合入 Compose）：**

```powershell
# 起 voice-signaling 容器
docker compose up -d voice-signaling

# 验证
uv run python scripts/verify_voice_signaling_service.py --url ws://127.0.0.1:8765
```

> ⚠️ `.env.example` 已写好语音默认值（`SPEECH_SIGNALING_URL=ws://127.0.0.1:8765`、`SPEECH_INTERNAL_TOKEN=dev-token`），队友 clone 后**只需改 SECRET_KEY**。如果手动把 token 改空，voice 域 fail-closed，全部 `/rtc/*` 503、WS close 1013（应用其他功能不受影响）。

### 13.5 固定种子账号

| 账号 | 密码 | 角色 | 备注 |
| --- | --- | --- | --- |
| `operator_demo_a` | `teach-operator` | operator | 运营后台全部页面 |
| `staff_demo_a` | `teach-staff-a` | staff | 工单看板、认领、关闭、发起用药变更 |
| `doctor_demo_a` | `teach-doctor` | doctor | 健康趋势、审批用药变更 |
| `family_demo_a` | `teach-family` | family | 家属 H5（日报） |
| `pad_demo_01` | `reg-pad-01` | device | 平板设备登录（种子未绑定房间，模拟未绑定设备路径） |

### 13.6 Day05 进度补记（2026-12-10，dev `331687b`）

> 本节按当日实读代码/测试与 git 状态补记，不照抄分工表。此前 13.x 中的"仍未完成"以本节为准。

**已闭合（成员 1 主责）：**

| 项 | 状态 | 证据 |
| --- | --- | --- |
| T1 HTTPS + cookie/Origin 收敛 | ✅ 合入 dev | `config.py` 成对 TLS 字段 + `main.py:806-816` 条件启动；本地 `https://127.0.0.1:8000` 200、wss 握手 101、恶意 Origin 403。注意 HTTPS 是**条件启用**：配齐 `TLS_CERTFILE`/`TLS_KEYFILE` 才以 TLS 起，未配则明文；真机平板 HTTPS 仍未实测（`SECURITY.md` 未闭合项） |
| T3① `close_device` 失败重试 | ✅ 合入 dev | `voice/runtime.py` 同步摘表 + 指数退避重试；`test_day05_https_e13.py` 8 用例；跨进程/重启仍缺（T3②） |
| T4 复核 200 条评测集 | ✅ 已签字 | 分布 140/20/40、ID 唯一、敏感 40 条 handoff 且不触个人数据，校验器 + 11 单测通过；结论见 `day05-t4-eval-signoff.md` |
| T2 权限语义核对 + 跨设备实测 | ✅ 已闭合 | WS 与 HTTP `/rtc/*` 均以 `actor.device_id` 为锚；`scripts/verify_t2_auth_semantics.py` 9/9 拒绝用例通过；见 `day05-t2-auth-semantics.md` |
| 0008 Care 迁移 + 0009 部分索引 + CHECK 顺序修复 | ✅ 合入 dev 且真库验收 | #67/#69/#70，成员三回签通过；E07/E25 的业务层取证仍由成员三做 |

**仍未闭合（非成员 1 独立可做）：**

- T3②：`close_device` 跨进程/重启失效，需与成员 4 约共建窗口。
- T2 直连签收：`member-04-voice.md:602` 的直连 vs 代理耗时对比，成员 4 无 P50/P95 数据，不预签。
- 声纹阈值口径已随实战重标定为 `0.75/0.70/0.65`（`voice/speaker.py:18-20`），原 `0.90/0.85/0.80` 为规格假设值；四档判定与待提升兑现归平台侧（#72/#73/#75）。
- 本基线之后，dev 又合入 #75/#76/#78/#79/#80（U4 传输层、联调取证、台账、唤醒词、前端美化），当前 dev `331687b`。