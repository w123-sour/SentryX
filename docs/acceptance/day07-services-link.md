# Day07 G3 · services 域最小链路验收记录（E16–E19）

2026-12-14 · 分支 `feat/services-day07-real-deps` · 基线 555 passed / 84 skipped

## 结论

真实依赖接入的**唯一差异**是 E18 的 `check_playable` 资产存在性缺口（已修，见下）；
真实 `DailyFact` 事实源与我方消费面**零形状差异**（对账全绿）。

## 运行模式与数据来源标注

| 链路 | 数据来源 | 运行模式 | 证据 |
| --- | --- | --- | --- |
| 日报事实 | 成员3 `SqlDailyFactsGateway`（真库 care 表） | **真实** | `test_services_day07.py::test_real_daily_facts_shape_and_report_rerun` |
| 日报事实（单元） | `FakeCareGateway`（固定夹具） | Mock | `test_services_report.py`（Day04/05/06 段） |
| 偏好读写 | `SqlPreferenceRepo`（0006 表）/ 内存 `PreferenceRepo` | 真实 / Mock 双形态 | `test_services_sql_repo.py`（真库 13 条）+ `test_services_memory.py` |
| 媒体片库 | 内存仓储 + `public/` 真实素材（4 条 AI 教学素材） | Mock 元数据 + **真实文件** | `test_services_media.py`（ASSET_MANIFEST 三方对账） |
| TTS | `MockTtsAdapter`（占位字节） | Mock（real 档 Day08 接 Edge-TTS） | `test_services_report.py::test_tts_receives_only_desensitized_summary` |
| Authorizer | `PlatformAuthorizer`（内存 / Sql 双形态，seed 验证账号） | **真实** | `test_services_memory.py::test_recall_after_real_write` 等 |
| 模拟通知 | `RecordingSender` / 模拟适配器 | Mock（Day09 接真实 MCP） | `test_services_notify.py` |

## E16–E19 最小链路演示清单（"可演示"确认）

| 用例 | 场景 | 证据锚点 | 状态 |
| --- | --- | --- | --- |
| E16 偏好保存/跨会话召回 | HTTP 写入 → 换会话召回同值 | `test_services_memory.py::test_recall_after_real_write` | ✅ |
| E16 更正/换人隔离 | superseded 链 + 异人召回空 | `test_correction_supersedes_old_value` / `test_cross_session_recall_isolated` / `test_sql_cross_elder_isolated` | ✅ |
| E17 搜戏曲/年代找电影 | 过滤检索 + 分页 | `test_services_media.py::test_search_filters_by_genre_era_q` | ✅ |
| E17 换片 | 坏片被 check_playable 挡下、换片直达可播者 | `test_services_day07.py::test_e18_bad_asset_fails_loud_and_swappable` 换片段 | ✅ |
| E18 无匹配/失效 | 授权失效/草稿不出检索、明确 404 | `test_search_excludes_disabled_and_unlicensed` / `test_playback_rejects_draft` | ✅ |
| E18 坏片源 | 读取失败明确报错可重试、修复后恢复、**不假成功** | `test_services_day07.py::test_e18_bad_asset_fails_loud_and_swappable` | ✅（本次修复） |
| E19 有摘要/空态 | 真实事实 → ready v1 摘要逐字；空日 → empty 三无 | `test_real_daily_facts_shape_and_report_rerun` + `test_database_lifespan_serves_confirmed_facts_and_rechecks_family`（成员3，真库全链路） | ✅ |
| E19 版本链 | 重放不升版、事实变化升版 | `test_replay_generation_keeps_version` / `test_facts_change_bumps_version` + 成员3 lifespan 测试 | ✅ |

## 本次修复（真实接入差异）

**`check_playable` 资产存在性缺口**（E18 红线）：PR#35/37 冻结"资产缺失=不可播（任意原因）"，
但实现只查 `asset_ref` 登记不查实际存在——文件被移走（E18 坏片源演示手法）时仍报"可播"。
修复：`MediaRepo._asset_available`（内存字节 or `public/` 真实文件，路径锚定项目根，
PR#41 教训），资产缺失 `check_playable` 返回 None。检索口径不变（冻结合同只滤发布+授权，
坏片可出现在检索中，换片=试播过程）。

## 遗留

- 模拟通知真实 MCP 归 Day09；Edge-TTS real 档归 Day08；
- mock 侧 `_MockServicesPort` 的 check_playable 与真实现资产存在性判定的双侧对齐待知会成员1。
