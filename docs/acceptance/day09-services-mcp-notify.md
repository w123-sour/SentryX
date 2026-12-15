# Day09 G4 · services 域报告（E16–E20、E26 模拟微信本域部分）

2026-12-15 · 基线 `dev` @ `41a070b`（PR#176 供出面 + PR#177 授权登记双闸，均已合入）
本域实测：`test_services_notify/report/memory/media/day07` 共 100 passed / 1 skipped（`TEST_DATABASE_URL` 真库段），全量 exit 0。

## 结论

E16–E20 本域证据链完整，全部 ✅；E26 模拟微信**本域部分**（业务实现、授权、幂等、回执、失败不冒充）全绿，
**真实 MCP 调用面联调段待成员 2 接入后补**（本文登记到时补录的三项口径，见"待联调"）。

## 一、三口径（2026-12-15 开工定案，双侧已守）

| 口径 | 内容 | 守护 |
| --- | --- | --- |
| ①供出面 | `ServicesPort.execute("notify_family", actor, {elder_id, business_date, report_version, channel})` → 七键记录裸 dict；MCP 包装与 Day02 `FamilyReportReceipt` 映射归成员 2 | `test_notify_family_port_*` 五条 |
| ②回执映射 | 冻结不动 Day02 合同：`status=sent` 只对应 `simulated_sent`，其余一律 `failed` 不冒充成功；`notification_id` 统一 `notification_id_for()`（`notify_<sha12>` 与回执 `mock_rcpt_<sha12>` 同 `_send_key` 同构）禁自造 | `test_notification_id_mapping_frozen`（本域侧）；工具层侧待成员 2 补 |
| ③授权 | 严格本人（Day02 逐字）：verified 且 elder_id 匹配才放行，generic/跨人/operator 403；业务层二次执行 + authorizer 双闸 | `test_notify_family_port_strict_self_only` ↔ `test_authorizer_notify_family_*` + `test_notify_family_real_authorizer_double_gate` 逐条对账（PR#177） |

## 二、E16–E20 证据（含 Day08/09 增量）

| 用例 | 场景（PRD 口径） | 证据锚点 | 状态 |
| --- | --- | --- | --- |
| E16 跨会话偏好/更正/换人 | 同人按最新有效偏好回答，异人无法召回 | `test_services_memory.py`（偏好四连 E16 核心：`test_correction_supersedes_old_value` / `test_cross_session_recall_isolated` / `test_sql_cross_elder_isolated` / `test_recall_after_real_write`） | ✅ |
| E17 检索/播放控制 | 仅教学目录素材可播，控制指令更新播放状态 | `test_search_filters_by_genre_era_q` / `test_search_excludes_disabled_and_unlicensed` / `test_progress_sequence_idempotent` + 逆序忽略/409 冲突/越界 422 | ✅ |
| E18 无匹配/坏片源 | 明确报错可换可重试，未写入虚假完成 | `test_services_day07.py::test_e18_bad_asset_fails_loud_and_swappable` + `test_check_playable_direct_contract`（资产缺失 None 不冒充可播，PR#140） | ✅ |
| E19 摘要/空态/版本链 | ready 脱敏文字+可选音频；空日清晰空态；重放不升版 | `test_real_daily_facts_shape_and_report_rerun` / `test_replay_generation_keeps_version` / `test_facts_change_bumps_version`；**Day08 增量**：`test_family_report_empty_day_http_three_nulls`（接口级三无全等 `family_report_empty` 冻结样例逐字段）+ `test_empty_day_never_calls_tts`（空态零合成），PR#163 | ✅ |
| E20 本人可读/隔离/旧地址失效 | 未授权账号与旧音频地址均不可读，只返回披露范围内字段 | `test_old_audio_url_denied_after_unbind`（解绑旧 URL 立即 403，token 只证身份不授内容权）+ `test_old_stream_url_denied_after_media_disabled` / `test_old_stream_url_denied_after_license_revoked` + `test_family_can_read_bound_report` / `test_unbound_family_403_json_and_audio` / `test_revoked_binding_denied`；披露面=日报 DTO 键封闭 + `HTTP_SAMPLES` 冻结样例双侧对账 | ✅ |

## 三、E26 模拟微信本域部分（样例、模拟回执、内容授权、访问范围）

| 验收点 | 证据 | 状态 |
| --- | --- | --- |
| 权限（未授权） | 严格本人双闸六类拒绝：generic/跨人/operator/staff/doctor/缺 elder_id fail-closed（PR#177 授权段）；被拒请求**不触达渠道**（`sender.calls == 1` 守护） | ✅ |
| 幂等（重放） | `test_notify_family_port_dedup_replay`：同 `(elder, date, version, channel)` 幂等返回原记录、渠道只发一次 | ✅ |
| 模拟回执 | `SimulatedWeChatSender`：键封闭 `{receipt_ref, error_code}`、回执形态 `mock_rcpt_<sha12>` 确定性（同发送键重放对账稳定）、错误码冻结五类 | ✅ |
| 失败不冒充成功 | 三态红线与 DB CHECK `ck_simulated_notifications_receipt` 同构：无回执停 `queued`、错误码落 `failed`、真实回执才 `simulated_sent`（`test_notify_requires_receipt`） | ✅ |
| 样例 | 通知记录七键封闭（`RECORD_KEYS` 守卫）；映射面 `notification_id` 派生守卫 | ✅ |
| 内容授权 | 素材统一 `lic_ai_teaching_01`，撤销即全部下线；检索/播放授权过滤 + `check_playable` 单一事实源 | ✅ |
| 访问范围 | 偏好对外只出五键（`PreferenceRepo.records()` 仅对内审计）；日报只出披露字段；`get_preferences` 只返回本人 active | ✅ |
| 确认 | 按 Day02 冻结工具合同本工具无确认字段；"确认"场景归工单类写工具（成员 3 线），本域不虚报 | ✅（口径说明） |
| 审计 | 七键通知记录留发送键/回执/错误码；**已知缺口**：`NotificationRepo` 内存版，`simulated_notifications` 真库表已有无 Sql 仓储，持久化审计按需补 | ⚠️ 登记 |

## 四、素材来源与授权状态

底稿 [member-05-asset-manifest.md](../development/member-05-asset-manifest.md)（2026-12-15 核对：清单↔`ASSET_MANIFEST`↔磁盘三方全等）：
4 条 AI 生成教学模拟素材（戏曲 2 + 老电影 2），来源教师/项目组生成，无第三方版权、无演出者肖像权主张，
许可 `lic_ai_teaching_01` 统一登记，SHA256 哈希基线；仅限教学演示与自动化测试。

## 五、待联调（真实 MCP 接入后补录，归 E26 整体验收）

1. **映射守卫双侧另一侧**（→ 成员 2）：工具层补 `notification_id_for()` 派生 + `status` 映射守卫各一条。
2. **超时场景口径缺口（新发现）**：E26 要求"未授权、超时、重放"三场景；本域错误码冻结五类（`channel_unavailable` / `recipient_unreachable` / `rate_limited` / `template_mismatch` / `unknown`）**无超时专用码**。建议口径：MCP 调用面超时归 MCP 层 `ToolError("DEPENDENCY_UNAVAILABLE")`（不落通知记录、不冒充 failed 发送）；渠道级超时映射 `channel_unavailable`。待成员 2 联调时钉定后回填。
3. **E26 整体**：天气、模拟工单归成员 2/3 汇总；本工具联调段（成功/失败/无权/去重经真实 MCP 全链）补录本文。
