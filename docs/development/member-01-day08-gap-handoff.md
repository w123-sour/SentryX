# 成员 1 · Day08 遗留缺口裁决与交接（E10-C / E11）

**裁决人**　成员 1（平台域：契约 / Alembic / 授权唯一写入者）
**日期**　2026-12-15　　**基线**　`origin/dev` @ `b8209cb`
**分支**　`feat/care-0015-nullable-elder`（从 dev 切出，不含 security 分支的未合入提交）
**对应请求**　成员 3「进入 Day09 前补齐 Day08 缺口」协调消息

本文是成员 1 对成员 3 两项求助的正式裁决与分工回执。成员 3 的
[阶段五计划](member-03-day08-phase-5.md) 与 [Day08 验收](../acceptance/day08-care-g4.md)
把 E10-C、E11 列为待成员 1 处理的缺口，本文逐项收口。

## 一、裁决速览

| 缺口 | 成员 3 提案 | 裁决 | 成员 1 已落地 |
| --- | --- | --- | --- |
| E10-C 身份未定求助 | `elder_id` 改可空 + 补 device_id/room_id | **采纳（方案 B）**，替代 0008 的占位长者口径 | `0015` 迁移 + ORM + Order 契约字段 + openapi 快照 |
| E11 护工黄色复核 | 新增护工专用待复核查询 + 登记 operation | **批准** | `list_pending_health_reviews` 授权登记（staff 白名单） |
| F2/F3（成员 4） | 已完成本地修复，待审核 | **现不动手**：相关提交/PR 尚未进入共享分支，等 PR 到了再签收 | 无 |

## 二、E10-C：数据模型裁决（方案 B）

### 2.1 为什么改口径

0008 docstring 第 25–27 行写的是「elder_id 保持 NOT NULL，身份未定用可信占位长者，
不放宽外键，避免无主工单」。本次裁决**取代**该口径，理由：

1. **契约本就是可空的**：`care/api.py` 的 `Order.elder_id` 一直是 `Id | None`，
   数据库追平契约是纠错，不是放宽。
2. **占位长者是技术债**：往 `elders` 表塞假人，会让家属日报、健康采集、人设配置等
   所有遍历 `elders` 的逻辑都要额外绕开它；无主工单也不该伪造身份归属。
3. **PRD 明确要求**：身份未定只记设备与房间、不猜长者身份。方案 B 用
   `device_id`/`room_id` 锚点如实表达，正合 PRD。
4. **隔离不受影响**：无主工单没有 `elder_id`，医生视图 `_scoped_orders` 按
   `elder_id.in_(scope)` 天然查不到它；护工按 `building_id` 仍可见，求助本就该交护工。

### 2.2 0015 迁移口径

| 项 | 内容 |
| --- | --- |
| revision | `0015_work_order_unassigned_help`，down = `0014_call_records`，单 head |
| `elder_id` | 放宽可空；存量行不动，不臆造设备/房间归属 |
| `device_id` / `room_id` | 可空，分别 FK 到 `devices` / `rooms`，建普通索引 `ix_work_orders_device_id` / `ix_work_orders_room_id` |
| 锚点约束 | **写入侧保证** `elder_id`/`device_id`/`room_id` 至少一个非空；数据库未加 CHECK（成员 3 在仓储层守住） |
| downgrade 守卫 | `assert_no_unassigned()`：存在 `elder_id IS NULL` 的行即带数量报错，拒绝回滚；离线 `--sql` 交给 `scripts/check_downgrade_guards.py` 取证 |

配套：`domain/models.py` 的 `WorkOrder` 已同步三列可空 + 两个索引；
`test_migration_contract.py` 的 head 链/ORM 断言/离线 DDL 计数已更新；
新增 `test_downgrade_guard_0015.py`（2 条，不依赖真库）；
`contracts/fixtures/care.day04.board.json` 的看板样本补 `device_id`/`room_id`（有主工单为 null），
否则 `Order` 加字段会让既有契约样本比对失败（已修）。

### 2.3 契约字段（已落地）

`Order` 出参新增 `device_id: Id | None = None`、`room_id: Id | None = None`，
`contracts/openapi.json` 已重新导出并通过 `export_contracts.py --check`。
`OrderIn` 入参**不变**——设备/房间由服务端从会话注入，客户端不能传。

## 三、E11：接口与授权方案

### 3.1 operation 登记（成员 1 已落地）

`authorizer.py` 新增 `_CARE_STAFF_REVIEW_OPS = {"list_pending_health_reviews"}`，
授权逻辑：`return actor.role == "staff"`。要点：

- **只放行护工**；医生、设备、家属、运营一律 403。
- **不放宽医生健康历史接口**：`list_health_records`（`GET /elders/{elder_id}/health-records`，
  `roles=MD`）保持原样，本查询是独立 operation。
- **不做资源级判定**：authorizer 拿不到健康记录对象，楼栋收窄交给成员 3 仓储，
  与工单类 `_CARE_ORDER_OPS` 同口径。
- 单测 `test_pending_health_reviews_is_staff_only` 已加，授权测试 14 项通过。

### 3.2 接口方案（成员 3 按此实现查询实现 + 页面）

| 项 | 约定 |
| --- | --- |
| operation / 路径 | `list_pending_health_reviews`；建议 `GET /health-records/pending-review`（前缀 `/api/v1`） |
| 角色 | `roles=("staff",)`，`expose` 里带上，和 authorizer 双重把关 |
| 过滤 | 服务端用 `active_elder_scope(actor)` 按楼栋收窄，**不采信客户端传的 elder_id/楼栋** |
| 返回字段（裁剪） | `record_id`、`thread_id`、`elder_id`、`grade`、`review_state`、`recorded_at`、`order_id` |
| 明确不带 | **不含** `chief_complaint`（主诉）与 `systolic`/`diastolic`/`sleep_hours` 等原始自报值——按成员 1 裁决「不带」，护工只看处理待办所需字段；完整数据在医生侧按授权查 |
| 范围 | 只列 `review_state IN ('pending_staff','pending_doctor')` 的待复核记录，不列已归档 |

> 接口路径如成员 3 已有更合适的命名，以 operation 名 `list_pending_health_reviews` 为准保持一致即可；
> 契约模型与 openapi 快照由成员 3 实现后交成员 1 签收（沿用 Day08 做法）。

## 四、分工边界（谁改什么）

**成员 1（已全部完成，本分支）**
- `0015` 迁移、`domain/models.py` ORM 同步
- 迁移契约测试、downgrade 守卫测试、取证脚本
- `Order` 契约加字段 + openapi 快照
- `authorizer.py` 授权登记 + 授权单测
- 本文裁决交接

**成员 3（待实现，需在自己分支合并本分支后做）**
- **E10-C 业务**：`create_order` 接受可空 `elder_id`；设备侧建单时服务端从会话注入
  `device_id`/`room_id`/`building_id`；守住「三锚点至少一个非空」；
  `order_from_row` 把新列读进 `Order`；补对应真库用例（身份未定建单成功、无锚点被拒、
  医生视图查不到无主单、护工按楼栋可见）。
- **E11 业务**：按 3.2 实现待复核仓储查询 + `expose` 路由 + 护工页面接入 + 回归测试；
  字段裁剪在仓储完成，不返回主诉/原始血压值。
- 新接口契约模型与 openapi 变更后交成员 1 签收。

## 五、验证状态（截至本文）

- 迁移契约 + 守卫单测：24 passed / 6 skipped（6 项为 `TEST_DATABASE_URL` 未配置的真库用例）
- 授权测试：14 passed
- 全量 `pytest src/companion/tests`：通过（exit 0，真库用例按 `TEST_DATABASE_URL` 未配置跳过）
- `ruff check` / `ruff format --check`：全绿；`mypy src/companion`：202 文件无问题
- 契约快照：`export_contracts.py --check` 通过
- 离线 DDL：`0014:head` 生成正常，6 处 `DROP NOT NULL`（0004 四处 + 0005 一处 + 0015 一处）
- `alembic heads`：单 head `0015_work_order_unassigned_help`
- **待真库验证**：`alembic check`（本机 PostgreSQL 未启动，连接被拒）、
  `upgrade head` / `downgrade -1` / 再 `upgrade head` 往返、
  0015 守卫真库取证、成员 3 的真库用例——需在配好 `TEST_DATABASE_URL` 的环境补跑。

## 六、备注

- 分支策略：本分支从 `dev` 切出，未包含 `security/n5-n6-n2` 的安全修复提交；
  两者合入 `dev` 时若触及同一文件需正常冲突处理，本分支未碰安全相关代码。
- F2/F3：成员 4 的本地修复尚未进入共享分支，等 PR 到达后单独审核健康会话接口与契约调整，
  本次不做任何改动。

## 七、E10-D 统一来源事件标识（成员 4 提案）——待成员 3 确认，成员 1 暂不动迁移

成员 4 于 2026-12-15 提出统一 `source_event_id`，落点确认如下，**但字段与去重语义未定，成员 1 暂不追加迁移**：

- **我方（平台域）待办**：`health_records` 加可空 `source_event_id` 列 + 同步 ORM/契约/openapi。
  这是成员 4 明确归成员 1 的迁移，但**前提**是成员 3 先确认：字段名与可空性、升级 vs 关联二选一、调度 `call_id` 取值。
- **依赖链**：话语来源写 `turn_id`（语音域冻结语义）、调度采集写 `call_id`、手动按钮留 NULL 回退 `health_{record_id}`；
  去重语义（单 event 一单 + 严重度升级 red > sensitive > help）由成员 3 裁决。
- **回归前置**：话语→健康写入路径当前被 F2（`403 owns_active_thread`）挡着，E10-D 端到端回归须排在 F2 修复之后；
  此前可用种子线程行做注入级回归。
- **状态**：等成员 3 回确认后，成员 1 一次性追加迁移 + 契约同步；本 PR 不含此项。

## 八、平台域小缺陷修复（本 PR）

- `platform/http.py` 三个异常处理器原直接读 `request.state.trace_id`；WebSocket 握手不走
  `add_trace` HTTP 中间件，state 无此属性 → 处理器自身抛 AttributeError → 真实拒绝码
  （403/1013）被掩成 500（成员 4 排查 F2 时踩到）。
- 修复：新增 `_trace(request)` 用 `getattr(..., None) or uuid4().hex` 兜底（ErrorResponse.trace_id
  是必填 Id，不能给空串），三个处理器统一调用；补 `test_platform_ws_trace_id.py` 三条回归
  （无 trace 保真状态码 / 有 trace 原样透传 / unexpected_error 不二次抛错）。
