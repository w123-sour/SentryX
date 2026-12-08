# Care Day01 联调

在仓库根目录运行 `uv run --extra dev pytest src/companion/tests/test_care_day01.py`。示例中的账号、标识、时间和健康输入均为教学数据。

| 对接人 | 签收内容 |
| --- | --- |
| 成员二 | [确认请求、成功响应和冲突](http.examples.json)中的 `care_confirm_replay`。重复请求返回相同 `data`，每个请求使用自己的 `trace_id`。[Care 场景](care.day01.json)包含拒服、迟到确认、求助、健康和计划审批的预期状态。 |
| 成员四 | [来电请求](call.requested.v1.json)和 [Care 场景](care.day01.json)中的 `reminder_outcomes.offline.delivery_event` 使用同一 `call_id`。离线仍按原定 T+5 重试和 T+15 转单。 |
| 成员五 | [Care 场景](care.day01.json)中的 `daily_facts` 给出按长者和业务日查询的样例。授权后返回 `source_id`、`kind`、`occurred_at`、`summary_fragment`，固定查询：`elder_demo_a` 在 `2026-12-07` 有 `medication`、`health`、`follow_up` 三条事实，同一长者在 `2026-12-01` 的 `daily_facts_empty` 返回 `[]`。 |

`FakeCare` 用于验证正式 HTTP 入口如何传递服务端身份、路径参数、请求模型和去重键。确认用例验证重放、冲突、跨长者访问和授权撤回。其他场景提供固定的预期状态，供消费方联调及后续业务测试使用。

## Day02 迁移评审交接给成员一

| 对象 | 约束提案 |
| --- | --- |
| 提醒实例 | 唯一 `(plan_id, scheduled_at)`。计划发生时刻存为带时区的瞬时值，实例保留 `plan_version` 与原计划快照。 |
| 呼叫尝试 | 唯一 `(reminder_id, attempt_no)`，每次尝试的 `call_id` 唯一。保存尝试时刻，投递结果与服药确认分开。 |
| Outbox | `event_id` 唯一。预留呼叫尝试与完整 `call.requested.v1` 事件在同一事务写入，包括 `call_id`、目标设备和原到期时间。发送获传输回执后标记已发布。重放复用原事件。 |
| 用药变更申请 | 保留 `base_plan_version`、变更内容、申请人、审核状态与审核记录。 变更内容只保存显式提交的字段，保留 `ends_on: null` 的清空语义。核验当前资源权限后，批准事务锁定申请和计划，核对申请仍待审且版本一致，再更新计划、记录审核并保存幂等回执。 |
| 工单 | `source_event_id` 唯一。漏服来源使用提醒实例的 `reference_id`。同一来源升级时更新原工单并保留变更记录。 |

### E25 审批验收

用 `uv run --extra dev pytest src/companion/tests/test_care_approval.py` 验证正式入口的角色、资源范围和参数传递。当前资源授权由测试替身提供。平台默认授权器还需为申请接入长者范围校验，为审核接入变更 ID 到所属长者的可信解析。

真实审批事务接入后，用同一份 `plan_change` 样例覆盖以下场景：

| 场景 | 真库验收标准 |
| --- | --- |
| 待审或驳回 | 原计划时刻和版本保持原值，申请及审核记录可查。 |
| 审批前计划被更新 | 返回 `409`，审批不应用变更，申请仍待审，计划保持并发更新后的版本。 |
| 批准后同键同载荷重放 | 返回原批准结果，计划只升一次版本，只留一次有效审批。 |
| 同一去重键改传载荷 | 返回 `409 IDEMPOTENCY_CONFLICT`，原计划和原审核结果保持原值。 |
