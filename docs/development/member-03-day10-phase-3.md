# 成员 3｜Day10 第三阶段 · 护工工单与健康人工复核（执行记录）

2026-12-16 · Care · P0 · **已执行**：步骤 A 由交接前完成并已归档；B–D 本轮完成，专项 86 项通过

**阶段结论**　两张教学漏服单的并发认领、越权拒绝、空处置拒绝、有效关闭与幂等重放全部符合预期；第二张单认领后迟到确认只追加一次自述，日报保留漏服与迟到事实，护工手动关闭；按键、语音求助各自同源一单，楼外不可见。E10 复合事件、真人通话兜底与 E15/E11/E25 由专项回归覆盖，86 项通过。真实平板与语音现场留第四阶段。

## 一、复核与候选

| 项目 | 实测 |
|---|---|
| 候选 | `fd7edab2e61707b308d49b5eefc96d5d1bab27e5c136621339d7ca9d6568c55b`（`codex/care-day10-g5`，记录提交 `f9e946a`） |
| 第二阶段复核 | 原 73 项未含 `test_care_confirm_replay_and_conflict` 与 `test_late_confirmation_repeated_across_midnight`；扩展后 75 项通过，索引不存在项已更正为 `test_expired_original_event_is_not_replayed_or_replaced` |
| M-08 | 复算 900.004204s，严格超限 4.204ms，工程容差内，待成员 1 确认；本轮未重跑 15 分钟计时 |
| 可复用工单 | `35440b…`、`311322…` 各唯一、open、未认领，`last_outcome` 与 `delivery_status` 为空，仅支持无应答场景 |
| 步骤 A | 两条独立分支补验已归档 `e07-explicit-delivery.json`，补验事务回滚，B 复用原两单 |
| 数据库 | `companion_test@0017`；步骤 B 完成后重置并迁移 0017，用于复跑平台与 E25 用例 |

## 二、步骤 B 现场操作

受控时钟 2026-12-07T00:16Z～2026-12-08T00:30Z（加速演示，不作时限判定），隔离 ASGI 实例 + 真实库 + 教学账号。

| 场景 | 实测结果 |
|---|---|
| A/B 并发认领 | 200 + 409 `STATE_CONFLICT`；失败方刷新见 `in_progress`、归属 A、版本 2 |
| 楼外护工 | 列表 0；认领 403、关闭 403，状态不变 |
| 非认领人关闭 | 409 `STATE_CONFLICT`，状态不变 |
| 空处置 | 422 `VALIDATION_ERROR` |
| 有效关闭 | 200，`closed`、版本 3、处理人 A、处理记录与关闭时间落库；重放同回执 |
| 第二张单认领 | 200，版本 2，归属 B |
| 迟到确认 | 200，`escalated/confirmed`；重放同一结果，确认回执 1 条 |
| 日报 | 12-07 两条漏服转人工 + 护工完成；12-08 关闭前“长者自述已服。”，关闭后追加“护工已完成人工跟进。” |
| 第二张单关闭 | 200，`closed`、版本 3、归属 B 保留；未静默关单 |
| 工单唯一性 | 每来源 1 单；认领/关闭/确认/关闭回执各 1 |

## 三、E10 与真人通话兜底

- 无主按键求助：建内部单、`elder_id` 空、重放同一单，本楼栋可见、楼外 0。
- 已验证定稿语音求助：建单成功，详情脱敏，重放同一单。
- 求助合并红色信号：`test_compound_turn` 覆盖先提示呼叫、再进入医生复核、同源一单。
- 真人通话兜底：忙线/无人接听/拒绝按 `call_id` 建单，重复结束不重复建单；已接通结束不另建兜底单（`test_human_call_day07.py` 相关用例）。

## 四、C/D 自动化验收

- E15 分级由 `test_care_day08_phase5_postgres.py` 的样本循环验证。159 绿色，160/179 黄色，180 红色。`no-bp` 保留缺项，`no-bp-chest` 为红色。真实提示顺序由第四阶段核对。
- E11 由 `test_care_day08_phase5_postgres.py::test_care_day08_health_help_and_review` 验证复核权限、模拟医院请求次数和回执重放。`test_care_day09_health_sessions.py` 补充会话与复核入口验证。
- E25 审批：护工申请、运营直改被拒、未绑定医生审批被拒；驳回不改计划、批准仅一次、原快照保留、新实例用新版本、并发审批。由 `test_care_day07_phase4_postgres.py`、`test_care_plan_change_requests.py`、`test_care_day05_postgres.py` 的 `test_e25_*` 覆盖。

## 五、复跑与阻断项

| 项目 | 结果 |
|---|---|
| 专项回归 | **86 passed**，888 deselected，0 failed，0 skipped（22.28s） |
| 首次复跑 | 85 passed + 1 error：平台清库被第二阶段教学会话外键阻塞；重置测试库后全绿，已写入交接注意事项 |
| 页面 | 步骤 B 未重复截图；第二阶段页面已验证 |
| 越权成功 / 重复建单 / 双人认领 / 自动关单 / 模拟请求越权 | 均未发现，详见验收文档第六节 |

遗留：50ms 工程容差待成员 1 确认；远端 CI 未运行；真实平板、语音与呼叫信令留第四阶段。

## 六、签收

| 签收项 | 结果 |
|---|---|
| 步骤 A（E07 补验） | 已完成并归档（交接前） |
| 步骤 B（E08–E10） | 通过（现场操作 + 数据库核对） |
| 步骤 C（E15、E11） | 通过（自动化） |
| 步骤 D（E25） | 通过（自动化） |
| 验证层级 | 服务层 + 真实 PostgreSQL + 隔离 HTTP；无真机 |

证据：[E08–E10 快照](../evidence/day10-care-g5/e08-e10-order-handling.json)、[E07 补验](../evidence/day10-care-g5/e07-explicit-delivery.json)、[验收文档](../acceptance/day10-care-orders-health.md)。
