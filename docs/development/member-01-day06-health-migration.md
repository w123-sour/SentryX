# Day06 · 0013 health_records 契约列 + 平台 elder scope（成员 1）

> 面向成员 3 的 `sql_plans` / `sql_health` 落地前置条件
> 基线：`1f8d824` 之后；本批新增 `0013`，迁移链 `0001 → 0013` 单 head

## 一、0013 做了什么

`health_records` 原来只有 0001 的 `bp/sleep/mood/chief_complaint`，契约 `HealthRecord` 要的字段一个都没有，`record_health`/`list_health_records`/`review_health` 无法落真库。

新增 9 列（全部带 `server_default`，存量行自动回填，不解析旧 `bp` 文本猜数值）：

| 列 | 类型 | 可空 | 默认 |
|---|---|---|---|
| `thread_id` | VARCHAR(128) | ✅ | — |
| `systolic` / `diastolic` | INTEGER | ✅ | — |
| `sleep_hours` | DOUBLE PRECISION | ✅ | — |
| `source` | VARCHAR(16) | ❌ | `self_report` |
| `grade` | VARCHAR(16) | ❌ | `undetermined` |
| `review_state` | VARCHAR(16) | ❌ | `none` |
| `missing_fields` / `matched_rules` | JSONB | ❌ | `[]` |

约束（全部 `NOT VALID`，放行存量行、新写入仍校验）：
`ck_health_records_systolic (>0)`、`diastolic (>0)`、`sleep_hours (0..24)`、
`source IN ('self_report')`、`grade IN ('green','yellow','red','undetermined')`、
`review_state IN ('none','pending_staff','pending_doctor','resolved')`。

索引：
- `ix_health_records_elder_recorded (elder_id, recorded_at DESC)` —— 按长者取时间线
- `uq_health_records_pending_thread` 部分唯一 `(thread_id) WHERE thread_id IS NOT NULL AND review_state IN ('pending_staff','pending_doctor')` —— 一个会话至多一条待处理，`review_health` 不会歧义

**写入侧约定**：同时维护旧列 `bp='{systolic}/{diastolic}'`（缺一为 NULL）、`sleep=sleep_hours`，否则读旧列的报表/看板看不到新数据。

## 二、平台侧两个方法

| 方法 | 用途 | 要点 |
|---|---|---|
| `SqlPlatformRepository.active_elder_scope(actor) -> Select[str \| None]` | `list_plans` / `list_plan_changes` / `list_health_records` 在 SQL 层收窄 | **device 必须单列一支**：设备没有 `access_binding` 行，套 doctor 分支会得空集，而 `list_plans` 的 roles 含 device（`care/api.py:209`），平板查自己的用药计划会变空表。staff 走「楼栋 → DeviceBinding → elder」，doctor/family 走 `access_binding.elder_id` |
| `building_of_room(room_id) -> str \| None` | 设备侧建工单补 `building_id` | 看板按楼栋过滤，不补就看不到单；已进 `PlatformRepository` 契约 + 内存实现（双夹具同测） |

不放进 `PlatformRepository` 协议的原因是 `active_elder_scope` 返回 SQL 表达式，内存形态没有等价物；`building_of_room` 语义通用，两套实现都给了。

## 三、顺手修掉的一个既有 bug

`seed_sql` 原来先 merge `elders` 再 merge `personas`，而 `elders.persona_id` 有外键。`merge` 每次都为取现有行触发 autoflush，**空库第一次灌种子会直接 FK 失败**——之所以一直没暴露，是因为库里有旧 persona 行，走的是命中分支。现已把 persona 循环提到 elder 之前。

这条影响 `scripts/seed_teaching.py` 在全新建库上的可用性，成员 3 搭新环境时不会再撞。

另一处既有漂移也一并修了：0012 迁移给了 `daily_reports.facts_fingerprint` 列注释，模型没写，`alembic check` 报 `modify_comment`。已在模型补同文注释。

## 四、验证

- `alembic upgrade head` / `downgrade -1` / 再 `upgrade head`：通过
- `alembic check`：`No new upgrade operations detected.`
- 离线 `--sql` 双向（upgrade、`0013:0012` downgrade）：各生成 15 条 `ALTER TABLE health_records`
- 新增 `test_platform_elder_scope.py`（5 条，真库）：device 本人、generic 空集、staff 按楼栋、doctor 按授权、撤销后立即收窄
- `test_platform_real.py` 新增 `building_of_room` 双夹具用例
- 全量：**547 passed**，覆盖率 **92%**，`ruff` / `format` / `mypy` 全绿

## 五、交给成员 3 的口径

- 0013 已落地，`health_records` 9 列/4 约束/2 索引可用，直接写 `sql_health.py`
- `active_elder_scope` 已带 device 分支，`list_plans` 可以放心用
- `building_of_room` 用于 device 建单补 `building_id`
- 仍然不要动 `domain/models.py` 和 `migrations/`
