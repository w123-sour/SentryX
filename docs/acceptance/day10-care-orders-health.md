# Day10 护工工单与健康人工复核验收（步骤 B–D）

**执行日期**　2026-12-16　　**候选**　`fd7edab`（`codex/care-day10-g5`，记录提交 `f9e946a`）　　**结论**　步骤 B 现场操作通过；E10、真人通话兜底与 C/D 分级、复核、审批由专项回归 86 项覆盖通过

本文件汇总第三阶段除 A（E07 补验，已由[另一份证据](../evidence/day10-care-g5/e07-explicit-delivery.json)归档）以外的验收：两张教学漏服单的认领、处置、迟到确认与日报，求助与真人通话兜底，健康分级与人工复核，计划审批权限。

## 一、候选与环境

| 项目 | 实测 |
|---|---|
| 候选 | `fd7edab2e61707b308d49b5eefc96d5d1bab27e5c136621339d7ca9d6568c55b` |
| 数据库 | `companion_test@0017_voiceprint_consent_operator_role`，与开发库隔离 |
| 时钟 | 步骤 B 使用受控时钟（2026-12-07T00:16Z～2026-12-08T00:30Z）验证业务分支，单独标注加速，不计入 M-08 |
| 账号 | 同楼栋护工 A/B、楼外护工、绑定医生、家属、已验证设备与未绑定设备，均为教学实例 |
| 医院接口 | 模拟实现，红色事项只记录复核状态，不发起真实请求 |

## 二、复跑命令与结果

```powershell
$env:TEST_DATABASE_URL="<companion_test>"; $env:DATABASE_URL=$env:TEST_DATABASE_URL
New-Item -ItemType Directory -Force .cache | Out-Null
$run = [guid]::NewGuid().ToString("N")
uv run --locked --extra dev pytest -ra --tb=short --basetemp=".cache/g5-review-$run" -k "test_care_day05_postgres or test_care_day07_phase3_postgres or test_care_work_order_claim or test_care_daily_facts or test_human_call_day07 or test_care_day08_gaps or test_care_day08_phase5_postgres or test_care_day09_health_sessions or test_e25"
```

| 项目 | 结果 |
|---|---|
| 专项回归 | **86 passed**，888 deselected，0 failed，0 skipped（22.28s） |
| 交接复核 | 原 86 项中的 84 项复跑通过（10.65 秒，890 项未选中）。本次将末尾 test_e25 改为 (test_e25 and not test_platform_real)，排除会清理平台表的文件中的两种参数组合。原结果与复跑结果不累加 |
| 首次复跑 | 85 passed、888 deselected、1 error：`test_platform_real.py::test_e25_revoke_denies_family[sql]` 清库时被第二阶段教学会话外键阻塞 |
| 处理 | 步骤 B 现场记录完成后重置 `companion_test` 并迁移到 0017，重跑全绿；平台用例的清库逻辑要求测试库无残留教学会话，已写入交接注意事项 |
| 页面 | 步骤 B 未重复截图；页面在第二阶段已验证（两行待处理、统计 2/2）。本轮为 HTTP + 数据库逐单核对 |

## 三、步骤 B 现场结果（复用两张漏服单）

| 场景 | 实测 |
|---|---|
| 第一张单并发认领 | A/B 同时提交 `expected_version=1` → **200 + 409**；失败方获得 `STATE_CONFLICT`，刷新看到 `in_progress`、归属 A、版本 2 |
| 楼外护工 | 列表 0 条；对同一单认领 403、关闭 403，状态未变 |
| 非认领人关闭 | `expected_version=2` 提交 → 409 `STATE_CONFLICT`，状态未变 |
| 空处置 | 认领人提交 `resolution=""` → **422 VALIDATION_ERROR** |
| 有效关闭 | 认领人提交教学处理记录 → 200，`closed`、版本 3、处理人保持 A、`closed_at` 落库；同请求重放返回同一回执（幂等 1 条） |
| 第二张单迟到确认 | B 认领 → 本人以第 3 次投递线程 `med-24ddb…` 提交 `confirmed` → 200，`escalated/confirmed`；重放返回同一结果，`confirm_reminder` 回执 1 条 |
| 日报事实 | 12-07：两条漏服转人工 + 护工已完成；12-08 关闭前：“长者自述已服。”；关闭后追加“护工已完成人工跟进。”，`report_version` 递增 |
| 第二张单关闭 | B 以版本 2 关闭 → 200，`closed`、版本 3、归属 B、处理记录与关闭时间保留；未静默关单 |
| 数据库 | 每来源工单数均为 1；认领、关闭、确认、关闭回执各 1 条 |

## 四、E10 求助与真人通话兜底

| 场景 | 结果 | 依据 |
|---|---|---|
| 无主按键求助 | 建内部单、`elder_id` 为空、同来源重放同一单；本楼栋可见、楼外 0 | 现场 HTTP（`wo_be96…`） |
| 已验证定稿语音求助 | 建单成功，详情脱敏为“语音求助：长者请求护工到房间协助”，重放同一单 | 现场 HTTP + 语音证明（`wo_23f9…`） |
| 求助合并红色信号 | 先提示呼叫渠道，再进入医生复核，同源一单 | `test_care_day08_gaps.py::test_compound_turn` |
| 忙线 / 无人接听 / 拒绝 | 按 `call_id` 建兜底单，重复结束不重复建单 | `test_human_call_day07.py::test_finish_busy_or_no_answer_files_fallback_order`、`test_replayed_finish_receipt_never_files_second_order` |
| 已接通后结束 | 不另建兜底单 | `test_human_call_day07.py::test_finish_after_connected_never_files_second_order` |
| 场景定位 | 兜底单按 `call_id` 去重并带出呼叫场景 | `test_call_fallback_order_keys_on_call_id_and_locates_scene` |

## 五、C/D 自动化验收映射

E15 分级由 `test_care_day08_phase5_postgres.py::test_care_day08_health_help_and_review` 的样本循环验证。

| 输入 | 预期 | 结果 |
|---|---|---|
| 159，无红色主诉 | 绿色，无待复核 | 通过（`sys159`） |
| 160 / 179，无红色主诉 | 黄色 pending_staff | 通过（`sys160`、`sys179`）；归档与转医生见复核用例 |
| 180 | 红色 pending_doctor | 通过（`sys180`），未授权确认被拒、绑定医生确认与重放见 E11 用例 |
| 缺血压、无红色主诉 | 未判定，保留缺项 | 通过（缺项用例不补造数值） |
| 缺血压、明确红色主诉 | 红色 pending_doctor | `no-bp-chest` 验证分级和缺项。语音提示顺序留第四阶段现场核对 |

E11 复核与模拟请求由 `test_care_day08_phase5_postgres.py::test_care_day08_health_help_and_review` 验证。红色复核样本使用 185，越权后请求数为 0，医生确认后为 1，重放后仍为 1，回执一致。`test_care_day09_health_sessions.py` 另验健康会话及复核入口。

E25 计划审批：

| 场景 | 结果 | 依据 |
|---|---|---|
| 护工申请、运营直改被拒、未绑定医生审批被拒 | 通过 | `test_care_day07_phase4_postgres.py::test_e25_permissions_and_revoked_binding_replay`、`test_e25_direct_update_blocks_stale_request_then_resubmit` |
| 驳回不修改计划、批准只生效一次 | 通过 | `test_e25_staff_apply_doctor_reject_then_approve`、`test_e25_review_receipt_is_isolated_per_change` |
| 审批重放仅一次、原快照保留、新实例用新版本 | 通过 | `test_e25_approval_keeps_old_snapshot_and_new_slot_uses_new_version` |
| 并发审批与竞争请求 | 通过 | `test_e25_concurrent_review_and_competing_requests` |

## 六、阻断项检查

| 阻断项 | 结果 |
|---|---|
| 越权成功 | 未发现：楼外认领/关闭 403，非认领人关闭 409，医生/家属/楼外关闭 403 |
| 重复建单 | 未发现：并发认领一胜一败；按键、语音、迟到确认重放均同一单/同一回执 |
| 双人认领成功 | 未发现：仅 200 + 409 |
| 迟到确认自动关单 | 未发现：工单保持 `in_progress`，日报追加自述，护工手动关闭 |
| 未授权或重复模拟医院请求 | 未发现：模拟请求只在有效确认后一次，越权与重放为 0 |

## 七、验证层级与遗留

- 自动化：E10 复合事件、真人通话兜底、E15/E11/E25 为服务层 + 真实 PostgreSQL + ASGI 实例。
- 现场操作：步骤 B 两张教学单通过隔离 HTTP 实例与数据库逐单核对；完成后测试库已重置，行数据不保留，快照见证据文件。
- 未验证：真实平板、语音服务、呼叫信令与麦克风现场；页面未重复截图。
- 遗留：50ms 工程容差待成员 1 确认；远端 CI 未运行；第四阶段需复验语音现场与页面。

## 八、证据

- [E08–E10 工单处理快照](../evidence/day10-care-g5/e08-e10-order-handling.json)
- [E07 补验（步骤 A）](../evidence/day10-care-g5/e07-explicit-delivery.json)
- 阶段记录：[member-03-day10-phase-3.md](../development/member-03-day10-phase-3.md)
