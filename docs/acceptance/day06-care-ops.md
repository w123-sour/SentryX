# 成员 3 Care 生产装配验收（15 操作无 503）

2026-12-12 · 候选提交 `9a1e6d9` · 分支 `feat/care-sql-ops`（已合入 `feat/care-reminder-wiring`） · 基线 `7891cd5`

验收环境为本机隔离 PostgreSQL 16（pgvector 已启用），新建空库 `companion_test` 从零迁移到 `0013_health_records_care_columns`。Care 统一经 `PostgresCareWrites` 生产装配注入，授权回调来自真实的 `SqlPlatformRepository`（`active_elder_scope`、`active_work_order_scope`、`building_of_room`、`building_of_elder`、`owns_active_thread`）。全量 care 相关用例 137 项通过，`alembic check` 无漂移，契约快照检查通过。

## 一、15 个操作与实现落点

| 操作 | 实现 | 落表 |
| --- | --- | --- |
| `confirm_reminder` | `ReminderConfirmationPort` | `reminders`、`care_idempotency_receipts` |
| `request_plan_change` | `PlanChangeRequestPort` | `medication_plan_changes` |
| `review_plan_change` | `PostgresPlanReviewPort` | `medication_plan_changes`、`medication_plans` |
| `list_plan_changes` | `SqlPlans` | `medication_plan_changes` |
| `list_plans` / `create_plan` / `update_plan` | `SqlPlans` | `medication_plans` |
| `record_health` | `SqlHealth` | `health_records` |
| `list_health_records` | `SqlHealth` | `health_records` |
| `review_health` | `SqlHealth` | `health_records`、`care_idempotency_receipts` |
| `list_work_orders` / `get_work_order` | `SqlWorkOrderReads` | `work_orders` |
| `claim_work_order` | `WorkOrderClaimPort` | `work_orders`、回执 |
| `close_work_order` | `WorkOrderClosePort` | `work_orders`、回执 |
| `create_work_order` | `WorkOrderCreatePort` | `work_orders` |

`create_work_order` 与 7 个健康/计划操作此前落 `unavailable()`（503），本次装配后全部有真实仓储。

## 二、业务证据

| 编号 | 证据 | 结果 |
| --- | --- | --- |
| E06 | 真库 + 生产装配 | 本人确认后同键重放返回原结果，库内仅一份有效回执；变更载荷 409。本轮未改动该链路，回归通过。 |
| E07 | 真库 + 假时钟调度 | 离线/「还没吃」不顺延时间轴，T+15 只生成一张工单；`create_work_order` 的 `source_event_id` 重复返回既有单，不产生第二张。 |
| E08 | 真库 + 生产装配 | 认领仅本人楼栋可操作，`expected_version` CAS 成功版本 +1；关闭要求本人认领且 `in_progress`，同键重放返回原结果，改载荷 409 `IDEMPOTENCY_CONFLICT`，未认领/已关闭 409 `STATE_CONFLICT`。 |
| E09 | 真库 | 迟到确认不改变工单状态，重放结果一致。 |
| E25 | 真库 + 生产装配 | 申请/审批链路未改动；新增 `list_plan_changes` 按 `active_elder_scope` 在 SQL 收窄，医生只见绑定长者。 |

## 三、本轮新增能力的验收断言

- **计划读写**：`create_plan` 写契约列同时维护旧列（`drug_name`/`dose`/`schedule`/`start_date`/`end_date`）；`update_plan` 版本 1→2，过期版本返回 409 `VERSION_CONFLICT`；staff 建计划 403。
- **跨楼栋过滤**：staff 查楼栋外的长者计划得到空集，过滤发生在 SQL 的 `elder_id IN (scope)`，不是返回后再筛。
- **健康分级（服务端计算）**：红色主诉（胸痛/呼吸困难）或收缩压 ≥180 → `red` + `pending_doctor`；160–179 → `yellow` + `pending_staff`；缺收缩压 → `undetermined` 且 `missing_fields=["systolic","diastolic"]`；旧列 `bp='{systolic}/{diastolic}'`、`sleep=sleep_hours` 同步。
- **复核流转**：`confirm/dismiss → resolved`、`follow_up → pending_staff`、`escalate → pending_doctor`；同键重放返回原结果；`uq_health_records_pending_thread` 保证一个会话至多一个待处理事项。
- **身份边界**：generic 设备写健康 403、staff 读健康 403、staff/doctor 建单 403、generic 建单 403（提示先确认长者身份）。

## 四、门禁

| 检查 | 结果 |
| --- | --- |
| `pytest -k "care or elder_scope"` | 137 passed |
| `alembic check` | No new upgrade operations detected |
| `scripts/export_contracts.py --check` | 通过（无契约改动） |
| `ruff check` / `ruff format --check` / `mypy` | 通过 |

## 五、边界与遗留

1. **设备建单不叠加 `authorize_building`**：`has_building_access` 只查 `access_bindings`（护工口径），设备没有绑定行，叠加会把平板建单全部打成 403。楼栋取自会话绑定的房间（`building_of_room(actor.room_id)`），不是客户端入参。若后续要求设备也过楼栋判定，需要平台侧提供 device 可见的楼栋来源。
2. **看板「无 503」端到端演示**：依赖提醒调度装配合入后与本批一起跑，D7 演示时补录。
3. **模拟医院**：红色事项在授权医生确认前零调用，"至多一次"回执在 D8 验收，本轮不涉及。
4. **健康数据来源**：当前只接受 `self_report`，`source` 的单值约束保留；新增来源需新 revision。

证据入口：[`test_care_sql_ports_postgres.py`](../../src/companion/tests/test_care_sql_ports_postgres.py)、[`test_care_close_work_order_postgres.py`](../../src/companion/tests/test_care_close_work_order_postgres.py)、[`test_care_f3_work_order_scope.py`](../../src/companion/tests/test_care_f3_work_order_scope.py)。
