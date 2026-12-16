# 成员 3｜Day10 第二阶段 · 用药提醒与漏服验收工作计划（执行记录）

2026-12-16 · Care · P0 · **已执行**：E06–E09 通过，M-08 工程容差内通过（严格超限 4.204ms 待成员 1 确认）

**阶段结论**　用药确认、离线、拒服与迟到确认按预期通过；正常时钟实测计划 T 到漏服工单创建 900.004204s，未提前、仅一单，三次尝试完成。业务结论有自动化与隔离实例双重证据；真实平板与语音现场未验证。

本阶段证明：已核验的用药提醒在离线、未服、拒服、迟到确认四种情况下，都能按原计划与唯一工单收口，且看板可见。

## 一、候选与环境

| 项目 | 实测 |
|---|---|
| 候选 | `fd7edab2e61707b308d49b5eefc96d5d1bab27e5c136621339d7ca9d6568c55b`（`codex/care-day10-g5`，阶段一记录提交 `1a9749e`） |
| 数据库 | `companion_test@0017`；专项与现场对账均使用该测试库，开发库未动 |
| 时区 | Asia/Shanghai；脚本内部以 UTC 记录 |
| 服务 | PostgreSQL 16.16、Redis 正常；页面核对使用 `CARE_REMINDER_JOB_ENABLED=false` 的隔离实例 |
| 专项命令 | `pytest -k "test_care_day04_scheduler or test_care_day05_postgres or test_care_day07_phase3_postgres or test_care_missed_dose or test_care_reminder_timeline or test_care_work_order_claim"` → **73 passed**，901 deselected，0 failed，0 skipped（8.89s） |
| Node | `node --test scripts/test_pad_medication.mjs` → **5 passed** |
| 页面 | `http://127.0.0.1:8123/#/staff/orders` 登录后 2 行漏服提醒，待处理、未认领，统计 2/2，无错误 |

## 二、E06–E09 执行记录

### E06 确认只生效一次

- partial 与空定稿：pad 用例断言不提交确认（`test_pad_medication.mjs`）。
- 明确确认：`test_confirm_reminder_through_http_and_postgres` 验证一次生效并落库。
- 同键重放返回原回执、同键改写 409、跨身份 403：`test_care_confirm_replay_and_conflict`。
- 确认后 T+15 不重试、不建漏服单：`test_accepted_call_followed_by_confirmation_stops_retries`。
- 未单独构造：含糊与重叠语音在 Care 层不发起确认，留语音现场验证。

### E07 离线与未服

- 自动化：`test_job_wakes_on_first_minute_then_escalates_before_rescan`、`test_e07_uses_original_deadline_and_returns_original_order_on_restart`、`test_e07_retry_after_plan_change_keeps_frozen_snapshot`、`test_lost_ack_replays_exact_event_then_next_slot_creates_new_call` 全部通过；离线保留投递状态、未服继续等待、按原计划三次投递、截止前不转单、重启沿用原快照。
- 初次对账的两个无应答样本各投递三次、到期各一单，模拟重启后无重复。北京时间 16:17:03 核对到原单 `35440b…`、`311322…`，保留供第三阶段使用。
- [明确离线与未服补验](../evidence/day10-care-g5/e07-explicit-delivery.json) 已通过。离线三次 offline，未服由本人会话提交 not_taken 后继续等待。两条分支均无提前转单，到期各一单，重复扫描不新增。Edge 本楼栋可见两单，外楼栋不可见。受控时钟与模拟回执，事务已回滚。
- 记录：`delivery_status=null` 表示设备无回执，按未确认处理。

### E08 拒服与并发

- 拒服立即转单且仅一单：`test_e08_refusal_via_confirmation_http_escalates_immediately_and_keeps_one_order`。
- 拒服与超时并发共享一单：`test_refusal_and_timeout_share_one_order_under_concurrency`、`test_e08_refusal_and_timeout_race_creates_one_order`。
- 两名授权护工并发只赢一次：`test_e08_two_authorized_staff_can_only_claim_once`；回执重放与版本冲突另有用例。
- 处理与关闭权限：`test_e08_claim_and_close_permissions_on_real_sessions`、`test_e08_refusal_and_parallel_claims_through_http`，越权被拒且审计保留。

### E09 迟到确认

- `test_e09_late_confirmation_keeps_claimed_order_and_report`：已转单、已认领未关闭时补交自述，追加一条记录，原单与认领不变，日报保留。
- `test_late_confirmation_keeps_the_refusal_order_and_original_receipt`、`test_replay_restart_and_late_confirmation`：不静默关单、重复自述幂等。

## 三、M-08 正常时钟实测

| 项目 | 实测 |
|---|---|
| 计划 T | 2026-12-16T08:15:00Z（16:15 本地） |
| 投递 | T+0.027s、T+5min+0.028s、T+10min+0.049s |
| 调度重启 | T+6min05s（第 2 次投递后） |
| 工单 | T+900.004204s 创建，1 单 |
| 提前 | 否 |
| 严格上限 | 超 4.204ms（`within_limit=false`，退出码 1） |
| 工程容差 | 900.000000–900.050000s 内，待成员 1 确认 |

脚本退出码 1 来自 `elapsed == 900` 的精确断言，不是执行异常；PRD 严格结果与工程容差需并列，不得只写“通过”。

## 四、阻断项与交接

| 检查 | 结果 |
|---|---|
| 越权写入 / 重复建单 / 提前转单 / 重启顺延 / 人工单静默关闭 | 均未发现；细节见验收文档第五节 |

遗留：

- 50ms 工程容差待成员 1 书面确认；PRD 严格超限需并列。
- 真实平板、语音服务、麦克风现场验证待成员 4。
- 远端 CI 未运行，PR 创建后补链接。
- 两张教学漏服单（`35440b…`、`311322…`）保留在测试库，第三阶段复用验证护工处理与复核。

## 五、签收

| 签收项 | 结果 |
|---|---|
| E06–E09 业务结论 | 通过（自动化 + 隔离实例） |
| M-08 正常时钟 | 严格超限 4.204ms，工程容差内，待确认 |
| 看板与页面 | 通过（隔离实例 + 浏览器登录核对） |
| 遗留风险 | 语音现场、远端 CI、容差书面确认 |

证据：[E06–E09](../evidence/day10-care-g5/e06-e09-medication-acceptance.json)、[M-08](../evidence/day10-care-g5/m08-wall-clock.json)、[验收文档](../acceptance/day10-care-medication.md)。
