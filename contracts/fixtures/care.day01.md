# Care Day01 联调

在仓库根目录运行 `uv run --extra dev pytest src/companion/tests/test_care_day01.py`。示例中的账号、标识、时间和健康输入均为教学数据。

| 对接人 | 签收内容 |
| --- | --- |
| 成员二 | [确认请求、成功响应和冲突](http.examples.json)中的 `care_confirm_replay`。重复请求返回相同 `data`，每个请求使用自己的 `trace_id`。[Care 场景](care.day01.json)包含拒服、迟到确认、求助、健康和计划审批的预期状态。 |
| 成员四 | [来电请求](call.requested.v1.json)和 [Care 场景](care.day01.json)中的 `reminder_outcomes.offline.delivery_event` 使用同一 `call_id`。离线仍按原定 T+5 重试和 T+15 转单。 |
| 成员五 | [Care 场景](care.day01.json)中的 `daily_facts` 给出按长者和业务日查询的样例。授权后返回 `source_id`、`kind`、`occurred_at`、`summary_fragment`，固定查询：`elder_demo_a` 在 `2026-12-07` 有 `medication`、`health`、`follow_up` 三条事实，同一长者在 `2026-12-01` 的 `daily_facts_empty` 返回 `[]`。 |

`FakeCare` 用于验证正式 HTTP 入口如何传递服务端身份、路径参数、请求模型和去重键。确认用例验证重放、冲突、跨长者访问和授权撤回。其他场景提供固定的预期状态，供消费方联调及后续业务测试使用。

## 迁移评审交接给成员一

| 对象 | 约束提案 |
| --- | --- |
| 提醒实例 | 唯一 `(plan_id, scheduled_at)`。计划时间存为带时区的瞬时值，保存 `plan_version` 和历史快照。 |
| 用药变更申请 | 保存 `base_plan_version` 与审核状态。批准时在同一事务核对申请仍待审、计划版本一致，再更新版本并记录审核。 |
| 工单 | `source_event_id` 唯一。同一事件升级时更新原工单并保留变更记录。 |
| Outbox | `event_id` 唯一。每次预约投递的事件身份由提醒实例和尝试序号确定，重放时复用该身份。提醒状态、去重回执和 Outbox 同事务落库。 |
