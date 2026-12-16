# Day10 用药提醒与漏服验收（E06–E09、M-08）

**执行日期**　2026-12-16　　**候选**　`fd7edab`（`codex/care-day10-g5`，记录提交 `1a9749e`）　　**结论**　业务用例与现场对账通过；正常时钟严格超限 4.204 毫秒，落在成员 3 工程容差内，待成员 1 确认

本阶段验证：用药确认只生效一次、离线与未服按原计划重试并到期各一单、拒服立即转单且并发只赢一次、迟到确认不改原单；并用正常时钟实测计划 T 到漏服工单创建的时刻。

## 一、环境与命令

| 项目 | 实测 |
|---|---|
| 候选 | `fd7edab2e61707b308d49b5eefc96d5d1bab27e5c136621339d7ca9d6568c55b`，独立工作树，无业务代码改动 |
| 数据库 | `companion_test@0017_voiceprint_consent_operator_role`；`TEST_DATABASE_URL` 与 `DATABASE_URL` 均指向该库 |
| 时区 | Asia/Shanghai（脚本与数据库时间以 UTC 记录） |
| 服务 | PostgreSQL 16.16、Redis 正常；`CARE_REMINDER_JOB_ENABLED=false` 的隔离集成实例用于页面核对 |
| 专项 pytest | **73 passed**，901 deselected，0 failed，0 skipped（8.89s） |
| Node 平板 | **5 passed**（`scripts/test_pad_medication.mjs`） |
| M-08 | 正常时钟 16 分钟，退出码 1（严格断言未过，原因见第四节） |
| 护工页面 | 通过：2 行漏服提醒、待处理、未认领；统计“已超时未处理 2、待认领 2”，无错误提示 |

```powershell
$env:TEST_DATABASE_URL="<companion_test>"; $env:DATABASE_URL=$env:TEST_DATABASE_URL
uv run --locked --extra dev pytest -ra --tb=short -k "test_care_day04_scheduler or test_care_day05_postgres or test_care_day07_phase3_postgres or test_care_missed_dose or test_care_reminder_timeline or test_care_work_order_claim"
node --test scripts/test_pad_medication.mjs
uv run --locked --extra dev python scripts/care_m08_wall_clock.py
```

## 二、E06–E09 结论

| 编号 | 必须满足 | 结果 | 依据（节点用例） |
|---|---|---|---|
| E06 | partial、空定稿不提交；本人明确确认只生效一次；重放原回执、改写冲突、跨身份拒绝；确认后 T+15 不转单 | 通过 | `test_confirm_reminder_through_http_and_postgres`、`test_care_confirm_replay_and_conflict`、`test_accepted_call_followed_by_confirmation_stops_retries`、`test_pad_medication.mjs`（partial/空定稿） |
| E07 | 离线与未服各三次投递、重启不改变截止与快照、到期每实例一单、重复扫描不新增 | 通过 | `test_job_wakes_on_first_minute_then_escalates_before_rescan`、`test_e07_uses_original_deadline_and_returns_original_order_on_restart`、`test_e07_retry_after_plan_change_keeps_frozen_snapshot`、`test_lost_ack_replays_exact_event_then_next_slot_creates_new_call`；隔离实例现场对账见第三节 |
| E08 | 拒服立即转单且仅一单；拒服与超时并发共享一单；两名授权护工只赢一次；越权不能处理或关闭 | 通过 | `test_e08_refusal_via_confirmation_http_escalates_immediately_and_keeps_one_order`、`test_refusal_and_timeout_share_one_order_under_concurrency`、`test_e08_two_authorized_staff_can_only_claim_once`、`test_e08_claim_and_close_permissions_on_real_sessions` |
| E09 | 已转单未关闭时补交自述只追加一条记录，原单与认领保持，不静默关单，日报保留 | 通过 | `test_e09_late_confirmation_keeps_claimed_order_and_report`、`test_late_confirmation_keeps_the_refusal_order_and_original_receipt`、`test_replay_restart_and_late_confirmation` |

未覆盖项：含糊与重叠语音未在 Care 层单独构造；语音侧不发起确认，pad 用例覆盖 partial 与空定稿，视为业务层已验证、语音现场待第四阶段。

## 三、隔离实例现场对账（E07）

使用独立提交、独立连接的教学实例（前缀 `c0cc23c7789940b9b23b67bbe52cc328`），假时钟 2026-12-07T00:00Z 起（= 08:00 Asia/Shanghai），加速演示只用于看板可见性，不作时限判定。

| 项目 | 无应答样本 A | 无应答样本 B |
|---|---|---|
| 计划 / 提醒 | `plan_ac7c…` / `93f388…` | `plan_4235…` / `fe9827…` |
| 投递 | 00:00、00:05、00:10Z 三次，设备无回执（`delivery_status=null`），状态保留 | 00:00、00:05、00:10Z 三次，本人未确认，继续等待 |
| 到期转单 | T+15 一单 `35440b…` | T+15 一单 `311322…` |
| 重复扫描 | 模拟重启后仍 1 单 | 同左仍 1 单 |
| 看板 | 16:17:03（北京时间）本楼栋可见，外楼栋 0 | 同左可见 |
| 页面 | `http://127.0.0.1:8123/#/staff/orders` 两行均显示，待处理、未认领 | 同左 |

两张原单保留用于第三阶段。原始样本的投递回执和本人结果均为空，仅支持无应答场景。专项复核在原筛选中加入 `or test_care_confirm_replay_and_conflict or test_late_confirmation_repeated_across_midnight` 后共 75 项通过，包含原 73 项。

### E07 独立分支补验（2026-12-16）

[逐次回执与工单记录](../evidence/day10-care-g5/e07-explicit-delivery.json) 使用全新教学实例、真实 PostgreSQL、受控时钟与模拟投递回执。按计划隔离运行调度，每轮重新创建仓储，T+6 重建平台仓储，验证从数据库恢复进度。本轮没有重启操作系统进程。

| 分支 | T、T+5、T+10 的数据库回执 | 本人结果 | T+15、T+16 对账 |
|---|---|---|---|
| 设备离线 | 三次 offline，重复回执均忽略 | 无 | 唯一工单 `c9c208…`，重复扫描不变 |
| 明确未服 | 三次 accepted，重复回执均忽略 | T+2 秒本人设备会话提交 not_taken，HTTP 200，继续 waiting，到期仍保留 not_taken | 唯一工单 `5ecc9c…`，重复扫描不变 |

T+14 检查均未建单。北京时间 17:14:31.236，Edge 首次核对到两行漏服提醒，看板响应工单号与数据库一致，楼外账号查询两单均不可见。页面观测时间与模拟业务时间分开记录，不计算真实送达延迟。补验事务结束回滚，第三阶段仍使用原两单。

## 四、M-08 正常时钟判定

| 项目 | 实测 |
|---|---|
| 计划时刻 T | 2026-12-16T08:15:00Z（16:15 Asia/Shanghai） |
| 三次投递 | T+0.027s、T+5min+0.028s、T+10min+0.049s |
| 调度重启 | T+6min05s（第 2 次投递后） |
| 工单创建 | T+900.004204s（08:30:00.004204Z） |
| 工单数 | 1 |
| 提前建单 | 否 |
| 严格上限 900s | 超出 4.204ms，`within_limit=false`，脚本退出码 1 |
| 工程容差 900.000000–900.050000s | 落在容差内，**待成员 1 确认** |

结论：非执行异常、非提前转单；严格口径超限 4.204 毫秒，按工程容差通过。PRD 严格结果与工程容差需并列记录，不能只写“通过”。

## 五、阻断项检查

| 阻断项 | 结果 |
|---|---|
| 越权写入 | 无：跨身份确认 403、越权处理与关闭被拒 |
| 重复建单 | 无：拒服/超时并发、重启扫描、重复迟到确认均为 1 单 |
| 提前转单 | 无：M-08 `early=false`，截止前仅投递不建单 |
| 重启顺延 | 无：重启沿用原截止与冻结快照 |
| 人工单被静默关闭 | 无：迟到确认只追加记录，原单与认领保持 |

## 六、遗留与交接

- 工程容差 50ms 需成员 1 书面确认，并与 PRD 严格超限并列写入阶段材料。
- 真实平板、语音服务与麦克风现场验证待成员 4；本阶段页面证据来自本机隔离实例。
- 远端 CI 未运行，PR 创建后补链接；候选变更需重跑本文件命令。
- 第三阶段复用教学实例的两张漏服单（`35440b…`、`311322…`）验证护工处理、复核与日报。

## 七、证据

- [E06–E09 验收证据](../evidence/day10-care-g5/e06-e09-medication-acceptance.json)
- [M-08 真实时钟原始结果](../evidence/day10-care-g5/m08-wall-clock.json)
- 阶段执行记录：[member-03-day10-phase-2.md](../development/member-03-day10-phase-2.md)
