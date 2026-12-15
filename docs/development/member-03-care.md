# SentryX_颐养 · 成员 3 提醒、健康与工单开发说明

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

**已有和缺口。** `care/api.py` 已注册新确认枚举、计划变更、健康复核和工单 DTO。Day 04 候选提交 `99d271f` 已实现单次调度、来电回执消费、T+15 转单和看板 HTTP 样例，使用内存 Fake 验收。Care 的 PostgreSQL 仓储、应用定时触发和真实语音装配待接入，数据库基线见下节。旧 `MedicationConfirmRequest.confirmed: bool`、`bp` 文本、路由中的 `MOCK-WO-*` 及计划 JSON 只作为迁移核对，不能用作当前输出。`PlanIn` 拒绝重复或非法 `HH:mm`、反向日期；计划 PATCH 只允许显式清空 `ends_on`，与原计划合并后再验完整起止。健康收缩压、舒张压为可空严格正整数，睡眠可空 0–24。表单接收 `HealthIn`，服务端生成分级、来源和审核状态。`DateList` 拒绝反向日期。

**按顺序实现。** ① 用 FakeClock 和 FakeCallPublisher 建提醒实例、投递记录、状态和 Outbox，在同一数据库事务锁定实例与去重记录；从原计划时刻重放，不重复补拨过期来电。② 对有 `idempotent=True` 的确认、审批、复核和工单操作，读取 `arguments["idempotency_key"]`，先查当前授权再读原回执。③ 实现角色状态机：护工黄、授权医生红、通用求助只进护工，医生确认红色后才发模拟医院；避免把同一对话的多个健康记录误映射到一个待复核 `thread_id`。④ 写正常时间的 M-08、冲突和重启测试，Day07 用实际工单 API 给看板，医院接口继续模拟。

**并行的消费者合同。** 给成员 2 `confirm_reminder` 与受信任工单事件样例，不允许模型自设权限；给成员 4 `call.requested.v1` 的 `call_id/device_id/purpose/reference_id/expires_at` 及用药计划快照（见下文 G1），只消费 `call.delivery.v1` 的状态而不把拒接作拒服；给成员 5 已过滤 `DailyFact`（`source_id/kind/occurred_at/summary_fragment`），不开放 Care 表给日报。本人只改 `care/` 和自己的 `test_care*.py`，迁移提案包括计划时刻、工单来源、审批版本和 Outbox 唯一性，由成员 1 合入。

### Care 数据库基线与真库验收

Day 05 的 Care 仓储从包含 #70 合并提交 `b0d11b1` 的 `dev` 接入。迁移链为 `0007_platform_room_status → 0008_care_persistence → 0009_care_idem_partial_unique`。`c4bd077` 是 #67 的 `0008` 初始提交，`fee5498` 是 #69 的部分唯一索引修订。顺序修复在 #70 的 `8727c9e`，正式合并基线用 `b0d11b1`。 [#67](https://github.com/w123-sour/SentryX/pull/67) · [#69](https://github.com/w123-sour/SentryX/pull/69) · [#70](https://github.com/w123-sour/SentryX/pull/70)

- **提醒、尝试与 Outbox。** `reminder_instances` 唯一键为 `(plan_id, scheduled_at)`。`reminder_call_attempts` 按 `(reminder_id, attempt_no)` 和 `call_id` 分别唯一，回执更新同一次尝试。`care_call_outbox` 按 `event_id` 唯一，每个 `call_id` 对应一条完整的发布事件。预留尝试和写 Outbox 同事务；发布重放复用原事件和 `call_id`。T+15 从原 `scheduled_at` 计算。
- **工单。** 契约 `kind` 映射到物理列 `type`。`source_event_id` 仅非空值唯一，旧记录缺可信来源时留 `NULL`。楼栋按 `device_bindings → rooms` 回填唯一可信结果，无法归属或有歧义时留 `NULL`，护工列表按授权楼栋过滤。`elder_id` 保持数据库非空，身份未确认的通用求助需用服务端可信占位长者，来源用可信 `turn_id`。`ck_work_orders_kind` 在楼栋回填完成后以 `NOT VALID` 创建，保留未知旧类型并约束之后的写入。
- **用药计划。** `medication_label ← drug_name`、`schedule_times ← schedule->'times'`、`starts_on/ends_on ← start_date/end_date`。原列保留，`dose` 留在旧列。存量计划默认 `status=active`、`version=1`；申请保存 `base_plan_version`，批准时锁定申请和计划，校验版本后在同一事务更新计划、审批结果及回执。

| 操作 | `care_idempotency_receipts.target_id` | 部分唯一索引 |
| --- | --- | --- |
| 提交用药变更申请 | `NULL` | `uq_care_idem_actor_key`，按 `(operation, actor_id, idempotency_key)` |
| 审批用药变更 | `change_id` | `uq_care_idem_target_key`，按 `(operation, target_id, actor_id, idempotency_key)` |
| 认领工单 | `order_id` | `uq_care_idem_target_key`，按 `(operation, target_id, actor_id, idempotency_key)` |

先验证当前授权，再读取回执。同一去重范围内，同键同载荷返回原结果，同键改载荷返回 `409 IDEMPOTENCY_CONFLICT`。同一医生可在不同申请中复用同一个键。

**已在 PostgreSQL 取证。** 在正式提交 `b0d11b1` 上验证 `0007 → 0009`。未知旧 `type` 且有唯一楼栋绑定的工单保留原类型并填入楼栋，未绑定的保留 `building_id=NULL`。新写入未知类型返回 `23514`。旧版 `0008` 因未知旧类型失败时事务回滚到 `0007`，新版可重新执行；曾成功升过旧版 `0008` 的库可继续升到 `0009`。两类部分唯一索引互不干扰，同一医生跨申请复用同键可插入，同一范围内重复被拒绝。`test_0008_kind_check_built_after_building_backfill` 用离线 DDL 持续检查操作顺序。

**业务真库验收待完成。** E07 用新进程或新仓储会话验证 `T+5` 续跑、`T+15` 后恢复就直接转单，以及按同一 `source_event_id` 重跑只留一张工单。E25 验证审批前发生计划版本冲突、批准只更新一次、同一申请同键重放和跨申请同键成功。上述数据库取证覆盖迁移和唯一索引，E07/E25 业务结果以 Care 仓储接入后的测试为准。

## 代码生成的 HTTP 与模型清单

以下 15 个 HTTP 操作来自本地 `contracts/openapi.json`。模型表呈现 JSON Schema；跨字段校验另见本域说明。

| 方法和路径 | `operation_id` | 请求体；路径/查询/Header | 成功响应 |
| --- | --- | --- | --- |
| `GET /api/v1/elders/{elder_id}/health-records` | `list_health_records` | —；path elder_id: string, query limit?: integer, query offset?: integer, query date_from?: date / null, query date_to?: date / null, query grade?: green / yellow / red / undetermined / null | Response_Page_HealthRecord__ |
| `GET /api/v1/elders/{elder_id}/medications` | `list_plans` | —；path elder_id: string, query limit?: integer, query offset?: integer, query status?: active / inactive / null | Response_Page_Plan__ |
| `POST /api/v1/elders/{elder_id}/medications` | `create_plan` | PlanIn；path elder_id: string | Response_Plan_ |
| `PATCH /api/v1/elders/{elder_id}/medications/{plan_id}` | `update_plan` | PlanPatch；path elder_id: string, path plan_id: string | Response_Plan_ |
| `POST /api/v1/elders/{elder_id}/medications/{plan_id}/confirm` | `confirm_reminder` | ConfirmIn；path elder_id: string, path plan_id: string, header Idempotency-Key: string | Response_Reminder_ |
| `POST /api/v1/health-records` | `record_health` | HealthIn；— | Response_HealthRecord_ |
| `POST /api/v1/health/hitl/resume` | `review_health` | HealthReview；header Idempotency-Key: string | Response_HealthRecord_ |
| `GET /api/v1/medication-plan-changes` | `list_plan_changes` | —；query limit?: integer, query offset?: integer, query status?: pending / approved / rejected / null, query elder_id?: string / null | Response_Page_Change__ |
| `POST /api/v1/medication-plan-changes` | `request_plan_change` | ChangeIn；header Idempotency-Key: string | Response_Change_ |
| `POST /api/v1/medication-plan-changes/{change_id}/review` | `review_plan_change` | ChangeReview；path change_id: string, header Idempotency-Key: string | Response_Change_ |
| `GET /api/v1/work-orders` | `list_work_orders` | —；query limit?: integer, query offset?: integer, query date_from?: date / null, query date_to?: date / null, query status?: open / in_progress / closed / null, query kind?: missed_dose / sensitive_event / health_alert / help_request / identity_verify / null | Response_Page_Order__ |
| `POST /api/v1/work-orders` | `create_work_order` | OrderIn；header Idempotency-Key: string | Response_Order_ |
| `GET /api/v1/work-orders/{order_id}` | `get_work_order` | —；path order_id: string | Response_Order_ |
| `POST /api/v1/work-orders/{order_id}/claim` | `claim_work_order` | Claim；path order_id: string, header Idempotency-Key: string | Response_Order_ |
| `POST /api/v1/work-orders/{order_id}/close` | `close_work_order` | Close；path order_id: string, header Idempotency-Key: string | Response_Order_ |

| Pydantic 模型 | 当前字段（`?` 表示可省略，`null` 表示允许显式空值） |
| --- | --- |
| `Change` | `base_plan_version` integer（≥1.0）；`change_id` string（有格式校验）；`changes` PlanChanges；`elder_id` string（有格式校验）；`plan_id` string（有格式校验）；`reason` string（最短 1，最长 1000）；`requested_at` date-time；`requested_by` string（有格式校验）；`review_note?` string / null（最短 1，最长 1000）；`reviewed_at?` date-time / null；`reviewed_by?` string / null（有格式校验）；`status` pending / approved / rejected |
| `ChangeIn` | `base_plan_version` integer（≥1.0）；`changes` PlanChanges；`elder_id` string（有格式校验）；`plan_id` string（有格式校验）；`reason` string（最短 1，最长 1000） |
| `ChangeReview` | `decision` approve / reject；`note` string（最短 1，最长 1000） |
| `Claim` | `expected_version` integer（≥1.0） |
| `Close` | `expected_version` integer（≥1.0）；`resolution` string（最短 1，最长 1000） |
| `ConfirmIn` | `reminder_id` string（有格式校验）；`result` confirmed / not_taken / refused / unclear；`thread_id` string（有格式校验） |
| `HealthIn` | `chief_complaint?` string / null（最短 1，最长 1000）；`diastolic?` integer / null（>0.0）；`mood?` string / null（最短 1，最长 128）；`sleep_hours?` number / null（≥0.0，≤24.0）；`systolic?` integer / null（>0.0）；`thread_id` string（有格式校验） |
| `HealthRecord` | `chief_complaint?` string / null（最短 1，最长 1000）；`diastolic?` integer / null（>0.0）；`elder_id` string（有格式校验）；`grade` green / yellow / red / undetermined；`matched_rules` string[]；`missing_fields` string[]；`mood?` string / null（最短 1，最长 128）；`record_id` string（有格式校验）；`recorded_at` date-time；`review_state` none / pending_staff / pending_doctor / resolved；`sleep_hours?` number / null（≥0.0，≤24.0）；`source?` self_report（默认 "self_report"）；`systolic?` integer / null（>0.0）；`thread_id` string（有格式校验） |
| `HealthReview` | `decision` confirm / dismiss / follow_up / escalate；`note` string（最短 1，最长 1000）；`thread_id` string（有格式校验） |
| `Order` | `assignee_id?` string / null（有格式校验）；`building_id` string（有格式校验）；`closed_at?` date-time / null；`created_at` date-time；`detail` string（最短 1，最长 1000）；`elder_id` string / null（有格式校验）；`kind` missed_dose / sensitive_event / health_alert / help_request / identity_verify；`order_id` string（有格式校验）；`resolution?` string / null（最短 1，最长 1000）；`source_event_id` string（有格式校验）；`status` open / in_progress / closed；`version` integer（≥1.0） |
| `OrderIn` | `detail` string（最短 1，最长 1000）；`kind` missed_dose / sensitive_event / health_alert / help_request / identity_verify；`source_event_id` string（有格式校验） |
| `Page_Change_` | `items` Change[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Page_HealthRecord_` | `items` HealthRecord[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Page_Order_` | `items` Order[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Page_Plan_` | `items` Plan[]；`limit` integer（≥1.0，≤100.0）；`offset` integer（≥0.0）；`total` integer（≥0.0） |
| `Plan` | `elder_id` string（有格式校验）；`ends_on?` date / null；`medication_label` string（最短 1，最长 128）；`plan_id` string（有格式校验）；`schedule_times` string[]（至少 1）；`starts_on` date；`status?` active / inactive（默认 "active"）；`version` integer（≥1.0） |
| `PlanChanges` | `ends_on?` date / null；`medication_label?` string / null（最短 1，最长 128）；`schedule_times?` string[] / null（至少 1）；`starts_on?` date / null；`status?` active / inactive / null |
| `PlanIn` | `ends_on?` date / null；`medication_label` string（最短 1，最长 128）；`schedule_times` string[]（至少 1）；`starts_on` date；`status?` active / inactive（默认 "active"） |
| `PlanPatch` | `ends_on?` date / null；`expected_version` integer（≥1.0）；`medication_label?` string / null（最短 1，最长 128）；`schedule_times?` string[] / null（至少 1）；`starts_on?` date / null；`status?` active / inactive / null |
| `Reminder` | `elder_id` string（有格式校验）；`last_outcome` confirmed / not_taken / refused / unclear / null；`plan_id` string（有格式校验）；`plan_version` integer（≥1.0）；`reminder_id` string（有格式校验）；`scheduled_at` date-time；`state` waiting / confirmed / escalated；`updated_at` date-time |
| `Response_Change_` | `data` Change；`error?` null；`trace_id` string（有格式校验） |
| `Response_HealthRecord_` | `data` HealthRecord；`error?` null；`trace_id` string（有格式校验） |
| `Response_Order_` | `data` Order；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Change__` | `data` Page_Change_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_HealthRecord__` | `data` Page_HealthRecord_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Order__` | `data` Page_Order_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Page_Plan__` | `data` Page_Plan_；`error?` null；`trace_id` string（有格式校验） |
| `Response_Plan_` | `data` Plan；`error?` null；`trace_id` string（有格式校验） |
| `Response_Reminder_` | `data` Reminder；`error?` null；`trace_id` string（有格式校验） |

## 本域业务规则与跨域合同

以下是实现任务合同。已注册的字段以上表和本域说明为准，Port 名、内部状态与暂缺实现按任务落地。

### 5.1 DTO 与持久化状态

| 对象 | 本版字段建议与约束 |
| --- | --- |
| `MedicationPlan` | `plan_id,elder_id:Id`、`medication_label:string`（教学用标签，不在 PRD 之外推剂量）、`schedule_times:string[]`（去重的 `HH:mm` 本地时间）、`starts_on:Date`、可空 `ends_on`、`status:active 或 inactive`、`version:Version`。日期范围有效，调整不改历史实例快照 |
| `ReminderInstance` | `reminder_id,plan_id,elder_id:Id`、`scheduled_at:Instant`、`plan_version:Version`、`state:waiting 或 confirmed 或 escalated`、`last_outcome`（可空 `ConfirmationResult`）、`updated_at:Instant`。唯一 `(plan_id,scheduled_at)`，`refused` 对应人工升级；迟到确认作为事件追加，不关闭原工单 |
| `DeliveryAttempt` | `reminder_id,call_id:Id`、`attempt_no:int`、`due_at:Instant`、`delivery_status:CallStatus`；唯一 `(reminder_id,attempt_no)`。来电状态和用户确认不共用同一字段 |
| `ConfirmationResult` | `confirmed`、`not_taken`、`refused`、`unclear`。`confirmed` 标记本人自述；离线、无应答等由投递或调度记录。按 `reminder_id` 核验本人、计划和会话 |
| `PlanChange` | `change_id,elder_id,plan_id,requested_by:Id`、`base_plan_version:Version`、`changes:PlanPatch`、`reason:string`、`status:pending 或 approved 或 rejected`、`requested_at:Instant`、可空 `reviewed_by,reviewed_at,review_note`。计划字段白名单同计划 PATCH；不允许改长者或计划 ID |
| `HealthRecord` | `record_id,elder_id,thread_id:Id`、`recorded_at:Instant`、`source:self_report`、`systolic`/`diastolic` 可空正整数（mmHg）、`sleep_hours` 可空数值 0–24、`mood`/`chief_complaint` 可空文本、`missing_fields:string[]`、`grade:HealthGrade`、`matched_rules:string[]`、`review_state:ReviewState`。分级、来源、时间与 ID 由服务端确定，缺项不填 0 |
| `HealthGrade` / `ReviewState` | `green`、`yellow`、`red`、`undetermined`；复核状态 `none`、`pending_staff`、`pending_doctor`、`resolved`。医生复核意见建议 `confirm`、`dismiss`、`follow_up`；黄色护工可 `confirm`、`dismiss` 或 `escalate` 到医生，不因此自动改为红色 |
| `WorkOrder` | `order_id,source_event_id:Id`、可空 `elder_id`、`building_id:Id`、`kind:WorkOrderKind`、`status:open 或 in_progress 或 closed`、`detail:string`、可空 `assignee_id,closed_at,resolution`、`created_at:Instant`、`version:Version`。同一来源事件一张工单；通用求助身份不明也可以使用可信设备对应的楼栋 |

`WorkOrderKind` 为 `missed_dose`、`sensitive_event`、`health_alert`、`help_request`、`identity_verify`。同一来源先求助后识别为健康红色，升级同一事件工单并保留变更记录。`thread_id` 作为复核相关的服务端流程标识，必须能定位**一个待处理事项**。会话 ID 可关联多个健康输入，不能拿对话串 ID 去含糊匹配最新记录。

### 5.2 API 与业务操作

业务路径统一加 `/api/v1`。下表的字段可空按 5.1 节，涉及写操作使用第 2 节约定。

| 方法、路径 | 输入 → 输出 | 权限及状态 |
| --- | --- | --- |
| `GET /elders/{elder_id}/medications`、`POST /elders/{elder_id}/medications`、`PATCH /elders/{elder_id}/medications/{plan_id}` | 列表 `status?` + 分页；创建 `medication_label,schedule_times,starts_on,ends_on?,status?`；修改 `expected_version` 加上述可改字段；返回计划或分页 | 读取按本人或岗位范围，直接写限授权医生。创建或修改不会重写已经发生的快照 |
| `POST /elders/{elder_id}/medications/{plan_id}/confirm` | `{reminder_id,result:ConfirmationResult,thread_id}` → `ReminderInstance` | 服务端校验长者、计划、实例、会话；重复键同载荷返回原结果，与原载荷不同 409 |
| `GET /medication-plan-changes`、`POST /medication-plan-changes`、`POST /medication-plan-changes/{change_id}/review` | 列表 `status?,elder_id?` + 分页；申请 `{elder_id,plan_id,base_plan_version,changes,reason}`；审核 `{decision:approve 或 reject,note}`；返回 `PlanChange` | 护工按负责范围申请，授权医生审批。批准需在事务中验证当前计划版本与待审状态，成功后应用计划并留痕；重复不二次应用 |
| `POST /health-sessions` | 已验证设备，无请求体 → `{thread_id,elder_id}` | 平板确认自报后请求一次。服务端按当前身份登记独立的 `health-` 线程。平板核对长者未变后再提交，不借用对话或用药来电线程 |
| `POST /health-records`、`GET /elders/{elder_id}/health-records` | 输入 `{thread_id,systolic?,diastolic?,sleep_hours?,mood?,chief_complaint?}` → `HealthRecord`；查询 `date_from?,date_to?,grade?` + 分页 | 写入必须提供本人设备的活跃线程。专用健康线程随落档关闭，后续复核仍可使用记录上的标识。医生按绑定查询，历史记录的 `thread_id` 可为 `null`，不得据此发起复核 |
| `POST /health/hitl/resume` | `{thread_id,decision,note}` → 更新的 `HealthRecord` | 先按目标未完事项校验角色与状态。护工处理黄色或升级；医生复核红色/转交。每次人工动作绑定去重键；过期线程或状态不符为 409 |
| `GET /work-orders`、`POST /work-orders`、`GET /work-orders/{order_id}` | 列表 `status?,kind?,date_from?,date_to?` + 分页；受控创建 `{kind,source_event_id,detail}`；详情和创建返回 `WorkOrder` | 应用从可信事件和授权上下文定位资源，不从表单接收外部指定授权。倒序排序按 `created_at`，相同按 ID。班组按楼栋过滤 |
| `POST /work-orders/{order_id}/claim`、`POST /work-orders/{order_id}/close` | 认领 `{expected_version}`；关闭 `{expected_version,resolution}`；返回更新工单 | 原子从 open 认领；关闭需为有权处理人且已认领，未认领、已被他人认领或版本错为 409 |

**提醒状态红线。** T 首次来电，T+5 与 T+10 未确认时重试，T+15 仍未确认形成工单；`not_taken` 保持等待，`refused` 立即转人工。重启后补做应该执行的状态，不能顺延原业务时钟；已过 T+15 可补记投递欠账并直接进入待办，避免重启后对过期来电补拨。假时钟的加速演示与 M-08 的正常时间配置测量分开。

**健康红线。** 先判断明确红色主诉，再使用有效自报收缩压：160–179 为黄色待护工；≥180 或明确胸痛、呼吸困难等红色主诉为红色，先提示社区呼叫并内部建紧急事项；缺有效数值且无红色主诉则未判定，低于 160 且无红色主诉记绿色。阈值是 PRD 教学规则。单独求助只走护工。只有红色且授权医生确认后才调用模拟医院，黄转医生和一般求助不会自动产生模拟医院请求；工单失败不能说已经通知。

| 内部 Port | 请求 → 结果 |
| --- | --- |
| `CareGateway.confirm_reminder()` | `reminder_id,result,thread_id,idempotency_key,auth_context` → `ReminderInstance`；成员 2 调用，成员 4 仅提供来电和转写结果 |
| `CareGateway.record_health()` / `create_work_order()` | 健康输入或可信来源事件加权限 → `HealthRecord`/`WorkOrder`；成员 2 通过 Port，不跨域表写入 |
| `CareGateway.daily_facts()` | `elder_id,business_date` + 经授权的内部调用上下文 → `DailyFact[]`，字段 `source_id:Id,kind:medication 或 health 或 follow_up,occurred_at:Instant,summary_fragment:string`。仅返回允许用于脱敏日报的事实，无原音及完整医疗详情；成员 5 无需读取 Care 表 |

**成员 3 验收。** 先测假时钟、并发认领、读写幂等和权限，再替换真实 WS。Day07 必须在真实看板完成查看、认领、关闭。用 159/160/179/180、无有效血压、红色主诉、单独求助测分支。E06–E11、E15、E24–E26 及 M-08，医生确认前模拟医院零调用，确认重放最多一次实际模拟请求。

## 个人执行计划与交付

## 交付目标和负责范围

负责 `src/companion/care/`、FR-03 用药计划和提醒、FR-04 工单、FR-05 求助和人工接手、FR-07 健康分级与复核。Day07 交付两条主线中的提醒与实际护工看板闭环，Day08 交付黄红分流、用药审批和医生复核，Day09 为 MCP 工单工具提供业务实现及取证。

## Day01 对外合同

| 合同 | 本人交付 | 依赖与替代 |
| --- | --- | --- |
| `CareGateway` 和业务 HTTP | PRD 附录 C 的 `/elders/{elder_id}/medications`、计划确认、`/medication-plan-changes`、`/health-records`、`/health/hitl/resume`、`/work-orders` 与认领关闭操作 | 成员 2、共同前端用固定夹具先联调；成员 1 提供角色和资源范围，认证结果不来自请求体里的任意长者 ID |
| 提醒结果与实例 | `confirmed`、`not_taken`、`refused`、`unclear`。离线、投递失败和未应答单独记录。一次计划的发生时刻对应一个 `reminder_id` | 成员 4 只提供传输和识别结果；成员 3 决定业务状态、重试、转单与去重 |
| `CallPublisher` 消费侧 | 发布 `call.requested.v1`，统一事件信封；载荷 `call_id`、`device_id`、`purpose`、`reference_id`、`expires_at`。PR #127 为用药来电增加可选的 `plan_id`、`medication_label`、`schedule_times` | 未接真实 WS 时用 Fake 记录发布、离线和重试。生产该业务事件的时机由本人负责，传输与确认时序由成员 4 负责 |
| 日报事实与 MCP 工单工具 | 按长者和业务日返回经授权的最小事实，注明自报、缺项和状态；工单工具接业务来源、类型及去重标识，返回实际结果 | 成员 5 消费 Care 的四字段事实生成日报；成员 2 负责编排和调用审计，工具内仍走工单审批及访问判断 |

## 实现要求

### 用药计划、提醒和工单

**G1 用药来电快照（PR #127）。** 成员 3 在 `care/call_dispatch.py` 的 `create_event()` 构造 `call.requested.v1`。契约允许三个字段缺省为 `None`，Care 新建用药来电时同时填入三项。

| 载荷字段 | 来源与用途 |
| --- | --- |
| `plan_id` | `reminder.plan_id`，与 `reference_id`（提醒 ID）一起定位确认请求 |
| `medication_label` | `reminder.plan_snapshot.medication_label`，展示实例创建时的教学用药标签 |
| `schedule_times` | 将 `reminder.plan_snapshot.schedule_times` 转为列表，保留原计划的本地时间（`HH:MM`） |

首次来电和 T+5、T+10 的新尝试均读取同一实例快照。计划修改后不得回查新计划覆盖旧值，同一时刻多份计划按提醒 ID 区分。同一次尝试丢失回执时重发已持久化的事件，保留事件 ID、来电 ID 和过期时间。旧 Outbox 事件缺少快照时不补填、不猜测计划。T+15 转单规则不变。

与成员 1、4 联调时验证双人间当前身份与提醒目标一致，身份未定或不匹配时不得展示药名或提交确认。快照不授予权限，接听只记录投递状态。口头确认须使用已定稿文本，并由服务端校验本人、会话、提醒与计划归属。

- 授权医生可直接维护其负责范围内的教学计划。护工提交变更申请，写明理由、变更字段和基线版本；有权医生审批，只有批准且版本一致时才原子应用并留痕。待确认、驳回、重复审批及版本冲突都应有明确结果，运营账号不能改计划。历史提醒保留计划快照。
- T 到点发布首次来电，T+5 与 T+10 未确认时按原实例重试，T+15 仍未确认则转单。「还没吃」记 `not_taken` 并保持等待，含糊则确认或按规定继续，明确拒绝立即人工转单；本人明确确认只记「长者自述已服」。设备离线不是拒绝。重启按原时间补执行，不能顺延 T+15。
- 同一计划执行时刻只建一个提醒实例，同一来源事件最多一个工单。同去重键重复同一确认返回已有结果，载荷不一致返回 409。迟到确认追加到已有记录，已生成的工单仍由护工复核关闭。
- 工单 `open → in_progress → closed`，认领原子更新，关闭需要处理结果；护工查询按负责楼栋过滤。提交失败只返回真实失败与 `UX-08`，后台沿原事件补试；取得实际成功回执才用 `UX-09`。

### 首次来电确认（FR-03，E06）

首次来电可能早于任何对话。调度器预留来电时，只有设备绑定的长者与提醒长者一致，才在同一事务写入 `conversation_threads`。专用会话 ID 为 `med-{call_id}`，每次尝试独立。服务端核验设备、本人、会话有效性、计划及提醒归属，另查来电是否对应本次提醒。用药会话不能用于健康采集。旧 Outbox 不补建会话，无法核验时请人工核对。

接听后按当前本人计划列表精确核对计划 ID，再展示冻结快照。按钮与语音共用确认接口，提交期间互斥，失败重试复用幂等键。幂等键前缀区分平板提交入口，不能代替授权或证明实际服药。未服后的重试由服务端调度，平板不再另设十分钟计时器。

仅接受当前提醒下带轮次的非空定稿和明确整句回答，临时转写不补作定稿。换人时关闭弹窗，重叠来电改用按钮核对。待机时先喊“小伴小伴”，唤醒后再回答。详见 [G3 验收记录](../acceptance/day07-care-g3.md)。

### 家属日报事实（FR-10，E19、E20）

数据库模式下，`main.lifespan` 将 `SqlDailyFactsGateway` 注入 Services。家属访问 `GET /api/v1/family/reports/daily` 时，平台和 Services 先核对当前绑定，Care 再按目标长者和上海业务日查询。内存演示未注入事实源时沿用空态。不得将数据库查询异常转换成“无记录”。

| 事实 | 归属时间与披露范围 |
| --- | --- |
| 用药 | 本人确认按确认时间记“长者自述已服”。转单后迟到确认取首次确认回执时间。未服、接听、投递失败均不能作为已服证据。漏服工单创建仅表示已转人工 |
| 健康 | 按自报时间记录，注明缺项或待复核。不复制健康数值、主诉或复核备注 |
| 跟进 | 仅按漏服、健康告警、普通求助工单的关闭时间报告跟进完成。排除身份核验和敏感事件，不披露处理详情 |

每条事实仅返回 `source_id / kind / occurred_at / summary_fragment`。时间用 UTC 表示，上海零点起算、次日零点不含。日报文字和 TTS 只消费条数和固定摘要片段。相同事实重读不升版，超长摘要合并重复片段并计数。此链路按请求生成，不触发微信推送。

使用已迁移的隔离 PostgreSQL 设置 `TEST_DATABASE_URL`，运行 `python -m pytest src/companion/tests/test_care_daily_facts.py`。确认前为空、本人确认后有摘要、重放不升版、新增健康记录升版、跨人和解绑后返回 403。该测试使用模拟 TTS，不发送真实家属通知。

### 求助、健康和人工确认

- 仅有呼叫键或「快来帮我」时，提示使用社区呼叫渠道并建护工求助工单。没有健康红色信号时不进入医生复核、不调用模拟医院。两类信号同时出现时先提示呼叫，再分级并复用关联工单。
- 健康输入保存自报来源。教学规则先检查明确红色主诉，再比较有效收缩压：低于 160 且无红色主诉走绿色；160–179 走黄色、待负责护工复核；180 及以上或明确自报胸痛/呼吸困难走红色、待授权医生确认。无有效血压且无红色主诉记未判定。规则依据原始输入执行，夹具不预填分级。使用这几条作为课程流程条件，真实医疗规则另有审核。
- 红色事项先有内部紧急工单及护工提示，医生确认后才发起模拟医院请求，重复确认不得重复请求。黄色可由护工归档或转医生复核；转医生复核不自动等同于红色。保存状态、规则、复核人、结论、备注和模拟回执。

## Day01–Day10 开发安排

| 日期 | 动手做什么 | 当天交付与通过标准 |
| --- | --- | --- |
| **Day01** | 冻结提醒、拒绝和晚到确认、用药审批、健康分级、通用求助、工单状态与脱敏日报事实。给成员 1 字段及唯一约束，给成员 4 来电样例 | 对端可用 Fake 验证读写及事件；确认正常、离线、未判定、黄色、红色和拒绝的固定例子 |
| **Day02 · G1** | 用假时钟实现计划实例生成、原时间窗口和 `not_taken`；建立医生审批和角色测试框架 | 同一个计划时刻不会生成多实例；未服仍等待、状态可独立自测。提交迁移提案，由成员 1 管理迁移 PR |
| **Day03** | 实现超时、拒绝转单、原子认领和计划变更申请；先用 Mock 身份及来电 | E07/E08 的状态和去重部分通过；护工提出变更时原计划不动，等待授权医生 |
| **Day04** | 接提醒调度、公共事件、来电发布和投递结果；给全员共建提供看板列表、详情和错误样例 | 不等真机即可用 `CallPublisher` Fake 跑 T/T+5/T+10/T+15，准确看到开始时间和未确认原因 |
| **Day05 · G2** | 基于 `b0d11b1` 接 Care PostgreSQL 仓储，补离线、未服、重启补执行、迟到确认和审批冲突；与成员 1 对齐权限 | E06–E09、E25 的业务测试具备可重复的时间轴与数据库断言；看板尚可先联调 Mock |
| **Day06** | 实现健康采集、绿色/黄/红/未判定，提供真实工单查询接口给共建前端 | 收缩压 159/160/179/180 的结果分别命中预期，且医生确认前无模拟医院调用日志 |
| **Day07 · G3** | 核验 G1 快照与旧 Outbox 重发，接上成员 4 的主动语音来电；在实际看板演示查看、认领、关闭；联调计划审批 | 验证计划变更后重试仍展示原快照。在指定设备上用模拟计划走口头确认和未确认转单两条链。实际看板可操作，记候选提交及 E06–E09 证据 |
| **Day08** | 接健康复核入口，测缺项、红色主诉、通用求助和两类同时出现；修人和角色归属 | E10/E11/E15 结果有提交前后对照，通用求助无模拟医院调用；权限错误没有写入 |
| **Day09 · G4** | 给成员 2 接入工单 MCP 业务接口，验证超时、重复、权限和 E24；给成员 1 提供 `SECURITY.md` 的人工确认内容 | E06–E11、E15、E24–E26 有脱敏证据；模拟医院、工单和审批均可追溯，失败恢复不增副作用 |
| **Day10 · G5** | 演示提醒确认、漏服升级、护工处理和黄红复核；汇总 M-08 的证据 | 用正常时间配置验证 T+15 上限，现场加速演示另列；记录实际工单 ID、触发时间和验收结果 |

## 联调、提交与最后交接

- 建议分支 `feat/care-reminder-instance`、`feat/care-work-order`、`feat/care-health-review`、`feat/care-mcp-tool`。前后端通过固定样例联调，契约修改独立提 PR，绝不以页面字段替代服务端授权。Day04 起前端全员共建，可按文件范围认领当次任务。
- 最终材料包括提醒时间线、审批和工单状态图的实现对照、并发与重启用例、黄红阈值矩阵、M-08 测量及事件日志、模拟医院回执、工单 MCP 凭证与审批检查。共享日志仅放脱敏标识及测试状态。
