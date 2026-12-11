# SentryX_颐养 · 成员 5 记忆、片库与家属服务开发说明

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

**已有和缺口。** `services/api.py` 已注册六个媒体操作、日报读取与偏好读写两条（Day06 增，合同已签收）。`DailyReport` 空态不可包含摘要、音频或版本，`ready` 必须有摘要和版本；`format=json` 为缺省，`audio` 返回二进制（Bearer API 通道）。`PlaybackGrant` 当前含 `playback_session_id`；`MediaProgress.sequence` 为非负严格整数、进度非负有限，**媒体时长约束、旧序号处理和现时授权仍待端口实现**。媒体 PATCH 允许清空 `genre/era`，其它值不能显式清空。历史 `MockMediaAdapter` 和 `MockNotificationAdapter` 不证明实际有可播内容或真实发送成功。

**按顺序实现。** ① 在 `services/` 接 `DomainPort.execute`，按公开 `operation_id` 分发；已发布且合法素材才能返回，资源引用不以任意 URL 返回客户端。② `format=audio` 与 JSON 同路由，返回二进制前再校验当前设备/家属绑定和资源状态；已解绑旧地址明确拒绝，通用模式不保存个人进度。③ 记忆只允许同人低敏偏好更正，保留来源和替代记录；日报生成消费成员 3 `DailyFact[]`，与日历日和长者关联，不读取对端 ORM。④ 模拟微信的事件键保存到实际本域仓储，同报告版本只记一次确实成功的模拟回执；成员 2 编排、本人维护回执。

**对接样例和权限。** 用成员 1 的 `family_demo_a` 绑定/取消绑定替身、成员 3 的 `source_id/kind/occurred_at/summary_fragment` 固定事实和可选固定音频先做读与生成。给成员 2 的 `MediaAction` 只传已授权 `media_id`，不给模型生成开放播放地址。给共建前端准备授权成功/空态/403/无音频四类响应；从未认证到解绑旧地址都要测。只改 `services/`、本域测试及授权素材清单；表字段、唯一 `(elder_id,business_date)` 和按版本的通知去重交成员 1 统一迁移。

## 代码生成的 HTTP 与模型清单

以下 8 个 HTTP 操作来自本地 `contracts/openapi.json`。模型表呈现 JSON Schema；跨字段校验另见本域说明。

| 方法和路径 | `operation_id` | 请求体；路径/查询/Header | 成功响应 |
| --- | --- | --- | --- |
| `GET /api/v1/family/reports/daily` | `get_daily_report` | —；query format?: json / audio, query elder_id: string, query business_date: date | Response_DailyReport_ |
| `POST /api/v1/media` | `create_media` | MediaCreate；— | Response_Media_ |
| `GET /api/v1/media/search` | `search_media` | —；query limit?: integer, query offset?: integer, query media_type?: opera / movie / null, query genre?: string / null, query era?: string / null, query q?: string / null | Response_Page_Media__ |
| `PATCH /api/v1/media/{media_id}` | `update_media` | MediaPatch；path media_id: string | Response_Media_ |
| `GET /api/v1/media/{media_id}/playback` | `get_playback` | —；path media_id: string, query format?: json / audio | Response_PlaybackGrant_ |
| `PUT /api/v1/media/{media_id}/progress` | `update_media_progress` | MediaProgress；path media_id: string | Response_MediaProgress_ |
| `GET /api/v1/elders/{elder_id}/preferences` | `get_preferences` | —；path elder_id: string, query limit?: integer, query offset?: integer | Response_Page_Preference__ |
| `POST /api/v1/elders/{elder_id}/preferences` | `remember_preference` | PreferenceWrite；path elder_id: string | Response_Preference_ |

| Pydantic 模型 | 当前字段（`?` 表示可省略，`null` 表示允许显式空值） |
| --- | --- |
| `DailyReport` | `audio_url?` string / null；`business_date` date；`elder_id` string（有格式校验）；`report_version?` integer / null（≥1.0）；`status` ready / empty；`summary?` string / null（最短 1，最长 1000）；`updated_at?` date-time / null |
| `Media` | `duration_seconds` integer（>0.0）；`era?` string / null（最短 1，最长 128）；`genre?` string / null（最短 1，最长 128）；`license_ref` string（最短 1，最长 128）；`media_id` string（有格式校验）；`media_type` opera / movie；`status?` draft / published / disabled（默认 "draft"）；`title` string（最短 1，最长 128）；`version` integer（≥1.0） |
| `MediaCreate` | `asset_ref` string（最短 1，最长 128）；`duration_seconds` integer（>0.0）；`era?` string / null（最短 1，最长 128）；`genre?` string / null（最短 1，最长 128）；`license_ref` string（最短 1，最长 128）；`media_type` opera / movie；`status?` draft / published / disabled（默认 "draft"）；`title` string（最短 1，最长 128） |
| `MediaPatch` | `asset_ref?` string / null（最短 1，最长 128）；`duration_seconds?` integer / null（>0.0）；`era?` string / null（最短 1，最长 128）；`expected_version` integer（≥1.0）；`genre?` string / null（最短 1，最长 128）；`license_ref?` string / null（最短 1，最长 128）；`media_type?` opera / movie / null；`status?` draft / published / disabled / null；`title?` string / null（最短 1，最长 128） |
| `MediaProgress` | `playback_session_id` string（有格式校验）；`position_seconds` number（≥0.0）；`sequence` integer（≥0.0） |
| `Page_Media_` | `items` Media[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `PlaybackGrant` | `content_type` string；`expires_at` date-time；`media_id` string（有格式校验）；`playback_session_id` string（有格式校验）；`playback_url` string |
| `Response_DailyReport_` | `data` DailyReport；`error?` null；`trace_id` string（有格式校验） |
| `Response_MediaProgress_` | `data` MediaProgress；`error?` null；`trace_id` string（有格式校验） |
| `Response_Media_` | `data` Media；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Media__` | `data` Page_Media_；`error?` null；`trace_id` string（有格式校验） |
| `Response_PlaybackGrant_` | `data` PlaybackGrant；`error?` null；`trace_id` string（有格式校验） |
| `Preference` | `elder_id` string（有格式校验）；`key` string（有格式校验）；`value` string（最短 1）；`status` active / superseded；`source_event_id` string（有格式校验）。五键封闭，内部键（preference_id/superseded_by）不外露 |
| `PreferenceWrite` | `key` string（有格式校验）；`source_event_id` string（有格式校验）；`value` string（最短 1）。不接受客户端传 elder_id |
| `Response_Preference_` | `data` Preference；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Preference__` | `data` Page_Preference_（items/limit/offset/total）；`error?` null；`trace_id` string（有格式校验） |

## 本域业务规则与跨域合同

以下是实现任务合同。已注册的字段以上表和本域说明为准，Port 名、内部状态与暂缺实现按任务落地。

### 7.1 DTO、资源状态与端点

| DTO / 实体 | 本版字段建议和约束 |
| --- | --- |
| `Preference` | `preference_id,elder_id:Id`、`key:preferred_name 或 favorite_genre 或 favorite_media`、`value:string`、`source_event_id:Id`、`status:active 或 superseded`、`updated_at:Instant`。同一个本人和 key 只保留一条 active，写入基于已核验本人及明确确认 |
| `Media` | `media_id:Id`、`media_type:opera 或 movie`、`title:string`、可空 `genre,era`、`duration_seconds:int>0`、`license_ref:string`、`status:draft 或 published 或 disabled`、`version:Version`。运营写入另有 `asset_ref:string`；公开 DTO 不返回服务器文件路径 |
| `PlaybackGrant` | `{media_id,playback_url,expires_at,content_type}`；URL 指向本站同一受保护播放路由的二进制模式，仍须带有可访问的会话凭证。媒体停用或授权撤销后不能访问旧 URL |
| `MediaProgress` | `{playback_session_id:Id,position_seconds:number,sequence:int}`，进度 0 至该媒体时长；按 `(playback_session_id,media_id)` 保持最新序号，同序号同载荷返回原结果，逆序忽略并返回已存进度，同序号不同载荷 409 |
| `DailyReport` | `elder_id:Id`、`business_date:Date`、`status:ready 或 empty`、可空 `summary,updated_at,audio_url,report_version`（`report_version` 为 Version）。空日不伪造日报：`status=empty`、摘要、音频和版本为空；摘要已生成但音频失败时文本仍 `ready` |
| `SimulatedNotification` | `notification_id,elder_id:Id`、`business_date:Date`、`report_version:Version`、`status:queued 或 simulated_sent 或 failed`（3.4 原文 pending 一律以 queued 为准，2026-12-08 迁移回签）、可空 `receipt_ref,error_code`。同一报告版本与渠道去重，未得模拟回执不能标 `simulated_sent` |

| 方法、路径 | 输入 → 输出 | 权限与状态约束 |
| --- | --- | --- |
| `GET /media/search` | `media_type?,genre?,era?,q?` 和分页 → `Page<Media>` | 仅有效发布与授权内容；通用模式可浏览公共教学内容，不读取私人喜好 |
| `GET /media/{media_id}/playback` | `format?:json 或 audio`，缺省 `json` → `PlaybackGrant`；`audio` → 受控媒体二进制 | 两种模式均重查权限和授权状态。只允许已发布素材；二进制按实际 `content_type` 输出，禁止外部任意跳转与公共缓存 |
| `PUT /media/{media_id}/progress` | `MediaProgress` 输入 → 已接受序号和位置 | 只为已确认且与当前本人一致的会话保存。通用模式可播但不保存个人进度。进度不得沿旧会话写到新人 |
| `POST /media`、`PATCH /media/{media_id}` | `media_type,title,genre?,era?,duration_seconds,license_ref,asset_ref,status?`；PATCH 送 `expected_version` → `Media` | 运营维护。授权来源、内容引用和发布状态先校验，未知素材不能发布；重试和并发不能覆盖新版本 |
| `GET /family/reports/daily` | `elder_id:Id,business_date:Date,format?:json 或 audio` → `DailyReport` 或音频二进制 | 只允许实时绑定家属；解绑后 JSON 和音频都 403。没有可用摘要返回空态；已授权但不存在该音频的 `audio` 请求 404。`audio_url` 指向 platform 公开验签端点 `/report-audio/{elder_id}?business_date=..&token={短寿命JWT}`（**F6 裁决 A，2026-12-11**；`format=audio` 保留为 Bearer API 二进制通道，验签端点经 `audio_bytes(elder_id, business_date)` 直调合同取字节） |

上表业务路径均加 `/api/v1`。`format=audio` 是为补齐受控播放选定的建议合同，与现有方法路径兼容。播放授权对象中的 `playback_session_id:Id` 必须随 `PlaybackGrant` 一并返回，绑定有效设备/会话；通用会话同样受素材发布及会话检查。

### 7.2 内部接口和红线

- `SupportGateway` 直调合同（2026-12-08 冻结，与成员 2 对齐，Day02 `services/memory.py` 按此实现）：进程内直调返回裸值，不包 `{data,error,trace_id}` 信封（信封仅限 HTTP 层）。两条方法均为 `async def`：`get_preferences(auth_context) -> list[dict]` 仅核验本人、只返回 `status=active` 偏好，空态返回 `[]` 不报错；`remember_preference(key, value, source_event_id, auth_context) -> dict` 保留来源、更新和替代关系，返回写入后的 active 记录。记录 dict 键封闭五个：`elder_id/key/value/status/source_event_id`。拒绝授权抛 `PreferenceDenied`（`code="FORBIDDEN"`）而不是返回 error 对象；触发条件为 `identity_mode="generic"` 或无 `elder_id`（读写都拒），通用场景按产品流程跳过个人工具调用。`source_event_id` 由调用方（成员 2 工具链路）传入，Gateway 不自造；同一来源重试幂等，不重复插入并返回首次记录。更正时旧项 `superseded`（`superseded_by` 指向新项）、新项 `active`，同一本人和 key 仅一条 active。前端或模型不允许指定其它长者存储。
- `find_media(filters,auth_context)` 和 `get_playback(media_id,auth_context)` 同时执行发布及授权过滤；成员 2 的播放指令只指已核验的 `media_id`，前端再调用受控地址。运营素材授权失效后播放二进制也必须拒绝。
- `generate_report(elder_id,business_date)` 用受信任内部任务和 `CareGateway.daily_facts()` 读取获准事实，不读 Care 的数据库表。按 `(elder_id,business_date)` 保留当前有效日报，事实未变化的重跑不升版本、不发第二次通知；事实变化才递增报告版本并收敛受控音频。家属读取时再次校验绑定。摘要不包含完整健康记录、用药明细或原始录音。
- `notify_family(elder_id,business_date,report_version)` 先做服务端授权和业务去重，再经模拟微信适配器；没有实际模拟回执不写已送达。成员 2 只负责编排与审计。

**成员 5 验收。** 准备戏曲和影片各至少两条获准教学素材，E16–E20 验证跨会话正确本人、换人隔离、失效播放、日报空态和解绑后旧地址拒绝；参加 E26 模拟微信 MCP。素材来源、授权及 API 状态附在验收记录。

## 个人执行计划与交付

## 交付目标和负责范围

负责 `src/companion/services/`，主责 FR-08 的低敏偏好、FR-09 教学片库与播放记录、FR-10 家属日报和模拟通知。人设配置由成员 1 维护，本人消费人设信息并处理低敏记忆。Day07 交付可播放片库、跨会话偏好、日报数据，Day08 验证家属授权和空态，Day09 完成模拟微信 MCP 业务实现与证据。

## Day01 对外合同

| 合同 | 本人交付 | 依赖与替代 |
| --- | --- | --- |
| `SupportGateway` 记忆 | 输入服务端授权上下文、经确认的低敏偏好及来源，返回本人有效偏好或空结果 | 成员 1 提供 `verified/generic`；成员 2 调用，前期用记忆 Fake。通用模式不读写个人偏好 |
| 媒体接口 | `GET /api/v1/media/search`、`GET /api/v1/media/{media_id}/playback`、`PUT /api/v1/media/{media_id}/progress`；运营维护走 `POST /api/v1/media`、`PATCH /api/v1/media/{media_id}` | 共同前端消费媒体 ID、标题、授权及播放信息；成员 2 以相同合同调用点播工具。维护权限由成员 1 提供 |
| 家属日报与事实读取 | `GET /api/v1/family/reports/daily` 按已绑定长者和业务日期返回 `status`、`summary`、`updated_at` 和可选的受控音频地址 | 成员 3 提供经授权最小事实读取；先用固定日报事实及空态夹具。日报语音摘要默认走 Edge-TTS 云端合成（演示为云端合成，离线合成为隐私模式备选），送入 TTS 的文本只允许脱敏摘要；文字交付可独立运行 |
| 模拟微信 MCP | 沿成员 2 的工具合同接受已授权对象、业务日期、版本及去重键，返回真实的模拟回执或失败 | 成员 2 负责编排与调用审计；本域维护实际处理结果。模拟通知不可当成真实触达 |

## 实现要求

### 记忆与人设

- 只记录已确认本人的称呼、剧种和娱乐偏好等低敏项，关联来源及状态。明确更正时保留一条有效值，旧项标记已替代。模型或仓储失败时可用默认人设，成功写入前不向用户说「记下了」。
- 用户切换、绑定撤销或通用模式不得召回另一名长者的偏好。退房或授权撤销按 PRD 清理相应记忆，本域提供清理结果给成员 1。记忆与召回不扩展到病历、药量、身份证明或声音事件。

### 教学片库与播放记录

- 戏曲和老电影至少各准备两条可播教学素材。每条记录标题、类别、剧种或年代、来源、授权状态和可控媒体引用。只检索可发布、授权有效且满足条件的条目，失效素材明确标记并提供换片或重试。
- 本人偏好只能在身份明确且授权有效时调整排序。支持从共同前端或成员 2 的工具完成暂停、继续、换片与音量控制；播放事件和进度以已确认会话与条目关联。退出或换人不串接旧进度。
- 最终由播放会话核验资源及访问范围，独立检查列表、播放和进度的授权一致性。Mock 与真实材料用同一字段，便于共同前端直接切换。

### 家属日报和模拟通知

- 日报以已绑定长者与 `Asia/Shanghai` 业务日维护一个有效版本。服务端从成员 3 的最小事实生成脱敏摘要，保留来源、自报、待复核或缺项等必要状态，避免展示具体用药计划、完整健康记录、原始音频或其它长者信息。
- 语音摘要默认走 Edge-TTS 云端合成，交付文档须标注「演示为云端合成，离线合成作隐私模式备选」；送入 TTS 的文本范围只允许已生成的脱敏摘要，禁止原话、禁止完整健康数值。
- 无记录返回 `status=empty`、`summary=null`、音频地址为空。音频缺失时提供文字，不影响真实摘要；家属解绑后日报与旧音频地址均不得继续访问。重复生成保持版本一致并防重，模拟触达单独记录，不声称真实送达。
- 写工具的权限由业务服务再次检查，变更对象与调用者通过服务端确认。确认、删除或模拟通知产生的日志只保留脱敏关联 ID 与实际结果。重放同一业务操作不重复发送。

## Day01–Day10 开发安排

| 日期 | 动手做什么 | 当天交付与通过标准 |
| --- | --- | --- |
| **Day01** | 冻结媒体字段、受控播放、记忆状态、日报与模拟通知样例；清点授权素材，向成员 1 提供实体与约束 | `SupportGateway`、普通/空态/无权样例给成员 2 和共建前端；固定日报事实有稳定长者 ID、日期和状态 |
| **Day02 · G1** | 实现教学目录、低敏偏好仓储和日报事实 Fake；移交迁移提案 | 能本地检索和更正偏好，Fake 能提供有数据与空态；独立模块测试不依赖成员 3 的实时服务 |
| **Day03** | 接检索、播放地址和进度，加入按授权和已发布状态过滤 | E17 的后端及 E18 的无匹配、失效样例可复跑；通用模式只保留公共点播能力 |
| **Day04** | 实现跨会话偏好、摘要生成和空态，提供前端 Mock 并参加共建 | 成员 2 用 Tool Fake 读取有效偏好，共建端按固定样例拉取媒体和日报。空态没有虚假数据 |
| **Day05 · G2** | 完成家属绑定过滤、模拟通知、媒体异常与地址检查；联调成员 1 的有效/撤销会话 | 已授权家属有最小摘要，未授权、解绑和旧地址均失败；模拟通知有独立状态 |
| **Day06** | 让对话工具接真实记忆与片库，验证日报版本及重复生成 | 同人可召回有效偏好；内容调用有 Trace；按同一长者和日期可重放生成不重复触达 |
| **Day07 · G3** | 接实际点播、偏好及日报事实；以验证账号对照同人与异人、重复生成和坏片源 | E16–E19 的最小链路可演示；无素材或播放失败能重试或换片。实际数据来源及运行模式明确 |
| **Day08** | 联调家属 H5 的真实脱敏摘要和可用语音，补空态、授权撤销和素材异常；准备模拟微信工具 | E19/E20 实际接口证据完整，音频失败仍可读文字，旧链接越权被拒；共建端可处理空态；交付文档标注云端合成与离线隐私模式备选，并登记送入 TTS 的文本范围 |
| **Day09 · G4** | 与成员 2 接真实 MCP 的模拟微信业务实现，回归成功、失败、无权与去重；核对素材来源 | E16–E20、E26 的本域报告包括样例、模拟回执、内容授权和访问范围，失败不冒充成功 |
| **Day10 · G5** | 核对 H5、媒体、授权材料与演示顺序；交最终档，核对同一候选提交号 | 可用本人偏好、媒体换片、日报文字以及可用时的摘要音频逐条复看；异常和剩余限制有记录 |

## 联调、提交与最后交接

- 建议分支 `feat/services-memory`、`feat/services-media`、`feat/services-daily-report`、`feat/services-mcp-notify`。成员 3 事实实体未就绪时持续使用合同 Fake，正式替换后对同一套样例复跑。变更字段先改共享契约，避免前端自行对接内部数据库形状。
- 前端从 Day04 由全员共建，本人提供素材、API 样例和空态。任何页面任务只在当次共建按文件范围认领，不设固定归属。
- 最终材料包括低敏记忆更正及会话隔离证据、教学素材和许可清单、播放权限及进度用例、日报版本和解绑测试、微信 MCP 模拟回执。材料只保留脱敏摘要，不带长期访问凭证或可直接使用的临时音频地址。
