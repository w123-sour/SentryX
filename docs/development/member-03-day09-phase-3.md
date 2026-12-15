# 成员 3｜Day09 G4 第三阶段工作计划（执行记录）

**主题**　E24 工单失败恢复与 E26 超时、重放、权限回归

**负责人**　成员 3（Care）　　**协作**　成员 2（Dialogue / MCP）、成员 1（平台与迁移）、成员 4（语音与平板）
**计划日期**　2026-12-15　　**优先级**　P0　　**状态**　已执行（持久化与页面项待验）

**阶段结论**　**Care 侧恢复服务与既有工单对账完成，E26 失败回归通过；E24 的跨重启持久化恢复未签收、不计入验收。** 前台重试耗尽后移交事件只含关联与审计字段；恢复服务按来源幂等接收，先按当前授权范围对账既有工单，没有可信定稿证明时停止 `PROOF_UNAVAILABLE`，不直接写工单表。待办表迁移、后台执行器装配与实际接收端注入依赖成员 1、2，未完成前 E24 只算服务层与对账通过。

本阶段要证明一件事。一次已核验的语音求助即使遇到超时、进程重启或回执丢失，也能沿原事件安全恢复。提交失败时长者先看到 UX-08，只有取得同一工单的真实回执后才允许反馈 UX-09。数据库中同一来源最多一张工单。

## 一、基线和依赖核实

| 项目 | 实测 |
|---|---|
| 分支 | `codex/care-day09-recovery`，从 `origin/dev@3708255`（#181 已合入）创建 |
| 本阶段提交 | `f848bf2` 保留工作区 MCP 修复（仅 [care_server.py](../../src/companion/mcp/care_server.py)、[test_mcp_care_tool.py](../../src/companion/tests/test_mcp_care_tool.py)，共 58 行新增）；`7eecee5` 恢复服务、SQL 对账与两套测试 |
| 最新 dev | `3708255 feat(care): Day09 阶段二 MCP 工单业务接口与 E26 服务层联调 (#181)` |
| 测试库 | `TEST_DATABASE_URL` 指向隔离库 `companion_test`；`alembic heads` 唯一 `0016_health_records_source_event`；开发库仍为 `0014_call_records` |
| 容器 | `companion-pg`、`companion-redis` 健康；本阶段故障注入与并发只在测试库执行 |
| 依赖 SDK | 合并 dev 后已执行 `uv sync --all-groups --all-extras`；`mcp` SDK 可用 |
| MCP 修复归属 | `f848bf2` 与成员 2 的错误映射修复一致；单独提交，58 项基线不计入本阶段恢复验收 |

## 二、3.1 先复现，再接入恢复

- [x] `git status -sb`、`git diff --check`、`git diff --cached --stat` 已核对；MCP 修复未丢失并先行独立提交 `f848bf2`。
- [x] 使用有效定稿夹具注入连续两次 503、超时、无效回执和普通 403，记录前台调用、移交、工单数与话术。
- [x] 复现“已提交但响应丢失”：真实库建单后丢弃回执，前台两次调用仍只有一张工单；恢复只对账不重建。
- [ ] 实际装配验收：`build_dialogue_port` 仍默认 `LoggingMcpFailureSink`，未注入持久化接收端；内存仓储只作服务层证据，不作为持久化验收。

### 故障基线（脱敏计数，证据见 [e26-mcp-failure-regression.json](../evidence/day09-care-g4/e26-mcp-failure-regression.json)）

| 注入 | 前台 MCP 调用 | 移交 | 工单 | 结果码 | 长者话术 |
|---|---|---|---|---|---|
| 首次 503 后成功 | 2 | 0 | 1 | 回执 `open` | UX-09（真实回执） |
| 连续两次 503 | 2 | 1 | 0 | `DEPENDENCY_UNAVAILABLE` | UX-08 |
| 连续超时（30ms 超时、业务 200ms） | 2 | 1 | 0 | `DEPENDENCY_UNAVAILABLE` | UX-08 |
| 无效回执（缺 `status`） | 2 | 1 | 0 | `DEPENDENCY_UNAVAILABLE` | UX-08 |
| 普通 HTTP 403 | 1 | 0 | 0 | `FORBIDDEN` | UX-08 |

### 已提交但回执丢失（真实库，证据见 [e24-work-order-recovery.json](../evidence/day09-care-g4/e24-work-order-recovery.json)）

| 步骤 | 实测 |
|---|---|
| 前台 | 同进程 MCP → Care 端口 → PostgreSQL；2 次调用均提交成功但回执丢失，同一来源仍只有 1 单 |
| 移交 | 1 次，事件带 `turn_id`、`kind`、`code`、`mcp_call_id`、`retries`，不含身份、原文或令牌 |
| 恢复 | `accept` → `pending`；`run_due` 先按当前授权范围对账 → 命中原单 → `done`，`attempts=1`，反馈 1 次 |
| 数据库 | 恢复前后该来源工单数均为 1，恢复未新增工单 |
| 跨身份 | 换 `elder_id` 查询返回空，不泄露单号 |
| 无证明 | 另一 `sess_` 定稿无工单且 `create_order=None` → `stopped/PROOF_UNAVAILABLE`，该来源 0 单 |
| 并发（服务层） | 5 次并发 `accept` → 1 个待办；2 个执行者抢占 → 1 个完成，仅 1 单 |

## 三、3.2 冻结跨域接口（C07 v1）

| 项目 | 冻结内容 |
|---|---|
| 移交事件 | 沿用 `McpFailureEvent(turn_id, kind, mcp_call_id, code, elapsed_ms, retries)`；`FailureNotice` 只投影 `turn_id / kind / code / mcp_call_id / retries` |
| 可信输入 | `accept` 要求 `code ∈ {DEPENDENCY_UNAVAILABLE}`、`kind ∈ {help_request, sensitive_event}`、来源 `sess_`、非空调用号、`role=device`、`identity_mode=verified` 且 `elder_id/device_id/binding_version` 齐全；拒绝时不写待办 |
| 持久化字段 | `task_id, source_event_id, kind, elder_id, device_id, binding_version, state, attempts, created_at, updated_at, next_attempt_at, expires_at, lease_until, order_id, last_code, stop_reason`；不含原文、音频、令牌或完整 `AuthContext` |
| 业务状态 | `pending → processing → done / stopped`；执行者中断按租约回收 |
| 预算 | 最多 3 次、退避 5/15/45 秒、TTL 30 分钟、租约 30 秒；仅 `DEPENDENCY_UNAVAILABLE` 可重试 |
| 终止原因 | `FORBIDDEN`（撤权、换人、绑定降级）、`PROOF_UNAVAILABLE`（无可核验证明）、`EXPIRED`、`INVALID_RECEIPT`、非重试错误码、`RETRY_EXHAUSTED` |
| 反馈 | `notify_result(task, order_id)` 回调；反馈异常只记 `feedback_sent=False`，保持 `done`，不重新建单 |
| 责任分工 | 成员 1：待办表迁移、原子领取、应用装配与生命周期；成员 2：`McpFailureSink` 持久化适配、原会话反馈与去重；成员 4：定稿证明有效期、取消与重启失效边界；成员 3：状态机、去重、预算与对账 |
| 安全边界 | partial、低置信、冲突、重叠、取消或核验失败不进入 `accept`；不得用新生成的调用号当业务键；恢复任务禁止直接插工单表 |

**重启边界**　恢复服务不接触 `TurnVerifier`：接入层只有在当前仍能核验定稿时才注入 `create_order`；重启后没有证明即传 `None`，任务停止而不是补写。已提交的工单必须先通过当前授权复核才能返回结果。

## 四、3.3 Care 恢复服务

| 文件 | 内容 |
|---|---|
| [work_order_recovery.py](../../src/companion/care/work_order_recovery.py) | `FailureNotice`、`RecoveryTask`、`RecoveryOutcome`、`RecoveryRepository` 协议、`InMemoryRecoveryRepository`（按来源唯一 + 原子租约）、`WorkOrderRecoveryService` |
| [sql_work_order_recovery.py](../../src/companion/care/sql_work_order_recovery.py) | `SqlWorkOrderLookup.find`：按 `source_event_id` + 当前 `elder_id` + `active_elder_scope` 只读对账，越权返回 `None` |
| [test_care_day09_recovery.py](../../src/companion/tests/test_care_day09_recovery.py) | 20 项服务层用例 |
| [test_care_day09_recovery_postgres.py](../../src/companion/tests/test_care_day09_recovery_postgres.py) | 2 项真实库对账与无证明用例 |

状态机与处置：

| 状态 | 触发条件 | 允许的下一步 |
|---|---|---|
| `pending` | 待办事务已提交 | 到期后原子领取 |
| `processing` | 执行者取得有期限的处理权 | 成功、限次重排、终止；租约过期可回收 |
| `done` | 已核对真实工单回执 | 返回原结果；反馈失败只重试反馈 |
| `stopped` | 权限失效、证明不足、已过期或次数耗尽 | 保留最小审计，禁止无限重试 |

`run_due` 顺序：到期检查 → 重新核验身份（`role/identity_mode/elder_id/device_id/binding_version`）→ 先查已有工单 → 无 `create_order` 则 `PROOF_UNAVAILABLE` → 补试（`ContractError` 可重试退避、不可重试立即停止；`TimeoutError` 归 `DEPENDENCY_UNAVAILABLE`）→ 空回执 `INVALID_RECEIPT` → `done` 并反馈。

## 五、3.4 持久化与装配（待成员 1、2，本阶段不签收）

- [x] 字段需求已定稿（见 3.2 表），建议唯一约束 `(source_event_id)`，领取用 `FOR UPDATE SKIP LOCKED` 或等效原子机制。
- [ ] 待办表迁移：未创建，等待成员 1 基于最新 `origin/dev` 单 head 追加；本分支不新增迁移。
- [ ] 数据库级并发唯一：当前仅内存仓储原子锁验证；真库并发领取待迁移落地后复测。
- [ ] 运行时注入：`build_dialogue_port` 仍默认 `LoggingMcpFailureSink`，`MCP_TOOL_ENABLED` 未在运行实例开启；接管后需回归原直调、HTTP 按键与用药调度。
- [ ] 反馈通道：`notify_result` 回调已定义，原会话可达性、切换住户与重复播报去重待成员 2、4 验证。
- [ ] 后台任务：启动、关闭与异常隔离依赖成员 1 的装配方案。

## 六、3.5 验收矩阵 R01–R13

| 编号 | 场景 | 结果 | 依据 |
|---|---|---|---|
| R01 | 首次 503，第二次成功 | 通过（自动化） | `test_dependency_error_retries_and_succeeds`；证据 E26 `R01`：2 次调用、0 移交、1 单、真实回执 |
| R02 | 两次依赖失败后恢复 | 服务层通过；持久化待验 | `test_dependency_failure_recovers_on_next_attempt`：`pending → done`，同源 1 单，反馈 1 次；跨重启待办未落库 |
| R03 | 连续超时，请求未到 Care | 通过（服务层） | `test_timeout_retries_once_with_same_source_event`、`test_timeout_retry_reuses_same_source`、E26 `R03`；`accept` 拒绝无定稿/未验证身份 |
| R04 | 已提交但两次回执都丢失 | 通过（真实库） | `test_recovery_reconciles_committed_order`；E24：同一 `order_id`、1 单、0 新增、升级不重复 |
| R05 | 无效回执、非法状态 | 通过（自动化） | `test_invalid_port_receipt_retries_then_hands_off`；E26 `R05`：`DEPENDENCY_UNAVAILABLE` + 1 次移交 |
| R06 | 普通 HTTP 4xx、ContractError 拒绝 | 通过（自动化） | `test_plain_http_error_retry_and_handoff`、`test_failure_handoff_skips_non_retryable_errors`；E26 `R06`：1 次调用、0 移交、0 单 |
| R07 | 同一事件并发移交、两个执行者抢占 | 服务层通过；数据库待验 | `test_concurrent_accept_and_claim_are_single`；E24 `concurrency_service_layer`：1 待办、1 完成、1 单 |
| R08 | 移交后解绑、换人或撤权 | 通过（服务层） | `test_revoked_identity_stops_without_write`、`test_binding_downgrade_stops`；真实库跨身份对账不可见 |
| R09 | 待办提交后重启、领取后崩溃、落单后崩溃 | 部分通过 | 租约回收 `test_lease_expiry_reclaims_interrupted_task`；回执丢失对账；无证明停止 `PROOF_UNAVAILABLE`；真实进程重启与待办表未验 |
| R10 | 恢复库不可用、次数耗尽、任务到期 | 通过（服务层） | `test_accept_reports_storage_unavailable`、`test_retryable_failure_backs_off_then_exhausts`、`test_expired_task_stops`；不伪报已入队 |
| R11 | 取消、低置信、冲突、重叠、partial、伪造来源 | 部分通过 | `test_accept_rejects_untrusted_or_terminal` 拒绝伪造来源、非允许类型与非验证身份；取消/低置信/冲突/重叠沿用 `test_care_day08_gaps.py` 与 `test_voice_turn_registry.py` 既有回归，本阶段未重复构造 |
| R12 | 按键求助、同源升级、跨楼栋查询 | 通过（既有回归） | `test_care_day09_mcp_work_orders.py` T05/T06 两条 HTTP 路径仍可用；MCP 拒绝 `sos-`；真实库跨身份查询为空 |
| R13 | 平板与看板现场联调 | 未执行 | 无真机与运行实例（`MCP_TOOL_ENABLED` 未开启）；页面级 UX-08/UX-09 留待第四阶段 |

## 七、验证命令与结果

```powershell
$env:TEST_DATABASE_URL="<独立测试库>"
.venv/Scripts/python.exe -m alembic heads
.venv/Scripts/python.exe -m pytest -q -rs src/companion/tests/test_dialogue_care_tool.py src/companion/tests/test_care_day09_mcp_work_orders.py src/companion/tests/test_care_day09_mcp_postgres.py src/companion/tests/test_care_day08_gaps.py src/companion/tests/test_care_day09_health_sessions.py src/companion/tests/test_mcp_care_tool.py
.venv/Scripts/python.exe -m pytest -q -rs src/companion/tests/test_care_day09_recovery.py src/companion/tests/test_care_day09_recovery_postgres.py
.venv/Scripts/python.exe scripts/export_contracts.py --check
git diff --check
```

| 检查 | 结果 |
|---|---|
| `alembic heads` | 唯一 head `0016_health_records_source_event`（测试库同） |
| 基线 6 文件 | 58 项通过，0 失败、0 跳过 |
| 恢复两文件 | 22 项通过（20 服务层 + 2 真实库），0 失败、0 跳过 |
| 全量 Python | 889 项通过，退出码 0（仅 Alembic 配置弃用与 pytest 缓存目录权限两条既有告警） |
| 契约快照 / 空白检查 | `export_contracts.py --check` 与 `git diff --check` 通过 |
| Ruff | `ruff check`、`ruff format --check` 通过（260 个文件） |
| Mypy | 230 个源文件无问题（较第二阶段 +4） |
| 脱敏证据 | [e24-work-order-recovery.json](../evidence/day09-care-g4/e24-work-order-recovery.json)、[e26-mcp-failure-regression.json](../evidence/day09-care-g4/e26-mcp-failure-regression.json) |

### 收尾复验（基于 4de1740 的工作区修复）

新增边界用例在修复前复现 6 个失败。修复后复跑相关八组测试，89 项通过（原 80 项加 9 项），包括独立 PostgreSQL 对账。上方 889 项为修复前全量记录。

- 重复移交与执行均要求长者、设备、绑定版本完全匹配。版本升高、降低或缺失均拒绝旧任务，跨身份重复移交不返回原任务或单号。
- 领取时原子检查尝试预算。最后一次租约过期后进入只读对账状态 `reconciling`，不增加写入次数。授权有效且找到原单时完成，否则无单时以 `RETRY_EXHAUSTED` 停止。
- 保存结果时比较领取快照，旧执行者不能回写、重新排队或重复反馈。未来 PostgreSQL 待办仓储须实现相同的条件更新和领取语义。本次租约并发验证使用内存仓储，未覆盖真实进程重启。

## 八、阶段签收

| 签收项 | 结果 |
|---|---|
| C07 移交、可信证明、后台预算与反馈机制 | 接口 v1 已冻结并落为代码约束；待成员 1、2、4 回签 |
| E24 先失败后恢复、回执丢失、工单唯一 | 服务层与真实库对账通过；跨重启持久化恢复**未签收** |
| E26 权限、超时、重放及 T03 补验 | 通过（同进程 MCP + 自动化）；T03 取消/低置信/重叠沿用既有回归 |
| 持久化、进程重启、撤权与并发恢复 | 撤权、并发（服务层）通过；持久化与进程重启待验 |
| 页面及真机验证范围 | 未执行；无浏览器与真机证据 |
| 实际提交、测试计数、证据路径及遗留风险 | `f848bf2`、`7eecee5`；58 + 22 + 全量 889；证据两文件；风险见下 |

验收依据为 [PRD 的 UX-08、UX-09](../PRD.md#L444)、[E24、E26](../PRD.md#L487) 和 [成员 3 开发手册](member-03-care.md)。只有日志移交、内存队列或前台重试通过时，E24 持久化恢复仍为待验。

## 九、第四阶段交接

- **用例索引**：恢复接收/拒绝/退避/对账/撤权/无证明/过期/并发/租约 → `test_care_day09_recovery.py`；真实库对账与无证明 → `test_care_day09_recovery_postgres.py`；失败基线 → `test_mcp_care_tool.py`；E26 正常链路 → `test_care_day09_mcp_work_orders.py`、`test_care_day09_mcp_postgres.py`。
- **可复现命令**：见第七节；证据由真实库夹具与同进程 MCP 生成，移动端/页面不含在内。
- **证据位置**：`docs/evidence/day09-care-g4/` 三个 JSON（正常链路、失败回归、恢复对账）。
- **第三阶段后续进展**　[第四阶段复测](../acceptance/day09-care-g4.md) 已用现有回执表验证持久化领取、跨进程对账、撤权、并发和浏览器反馈。定稿证明丢失时不新增工单，仍需成员 1 与受影响域 Owner 复核装配和契约，补实体平板联调。
- **遗留风险**：`create_order` 只在接入层仍能核验定稿时注入，恢复实际补试能力依赖该证明策略；若证明在重启后一律失效，则重启前未落单的求助只能人工兜底，需在第四阶段与成员 1、4 确认可接受范围。
