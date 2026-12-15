# 成员 3｜Day09 G4 第一阶段工作计划（执行记录）

**主题**　同步最新 dev，梳理工单 MCP 接口，与成员 2 确认契约

**负责人**　成员 3（Care）　　**协作**　成员 2（Dialogue）、成员 1（平台）  
**计划日期**　2026-12-15　　**优先级**　P0　　**状态**　已执行（2026-12-15）

**阶段结论**　**部分可进入第二阶段**。Care 侧的错误映射、来源核验加固提案和适配器测试可先做；MCP 注册位置、跨进程可信身份引用、超时与重试责任尚未与成员 2 确认，E26 正常链路不得提前标记通过。

本阶段未改业务代码、共享契约或数据库结构。为运行现有回归，仅把独立测试库从 `0014` 升级到 `0016`（使用仓库已有迁移，未新建 revision）；开发库仍为 `0014`，进入三端联调前需由环境负责人升级并复跑冒烟。

## 一、执行顺序与结果

| 顺序 | 任务 | 结果 |
|---|---|---|
| 1 | 同步远程信息，核实 #170 及成员 2 进度 | 已完成。`origin/dev@bc2842f`，#170 以 merge commit `6adcf7a` 合入；成员 2 暂无 MCP 客户端、注册入口或新工单模型 |
| 2 | 核对独立测试库、迁移和现有测试 | 已完成。测试库 `companion_test` 与开发库隔离，唯一 head `0016`；Dialogue 直调 7 项、Care 集成 13 项通过 |
| 3 | 从 Dialogue 追踪到 PostgreSQL，再沿回执返回 | 已完成。链路、校验点和一处来源绕过风险见第四节 |
| 4 | 与成员 2 逐项确认契约和样例 | 未取得成员 2 回复；C01–C09 已整理为待确认提案并标明负责人 |
| 5 | 整理交接清单 | 已完成。见第六节 |

## 二、开发基线

```powershell
git status -sb
git branch --show-current
git fetch origin
git log -1 --oneline origin/dev
git log --oneline -12 origin/dev
git diff --stat origin/dev...HEAD
```

| 项目 | 实测 |
|---|---|
| 开发分支 | `codex/care-day09-mcp-work-order`，从 `origin/dev` 创建，基线 `bc2842f272ca0981954bbe0e727676ec75f2e5fd73232576d9ea1c0796090197` |
| `origin/dev` | `bc2842f feat(platform): 运营后台新增设备凭证重置接口与按钮 (#173)` |
| PR #170 | 已合入 `dev`，目标分支 `dev`，merge commit `6adcf7a`（非 squash）；标题为“收尾 Day08 无主求助、同源工单升级和护工复核，接入 #167” |
| 与 dev 差异 | `git diff --stat origin/dev...HEAD` 为空，无未合入依赖 |
| 工作区 | 唯一未跟踪文件是本计划文档，已保留并回填；未清理、覆盖其他文件 |
| 成员 2 进度 | 远程无 MCP 分支；`src/companion` 内无 MCP 客户端/注册入口，仅注释提到 Day09 接入计划 |

- [x] 已核实 #170 的目标分支、合入状态和实际合入提交。
- [x] 已对照 Day08 收尾记录检查无主求助、同源升级、护工复核与 TurnVerifier；`0015`、`0016`、#171 索引修复均在 dev。
- [x] 已检查成员 2 的 MCP 客户端、注册入口和工单模型，未发现同名实现。
- [x] 未提交文件已保留，未自动清理或携带到其他分支。
- [x] 分支名未被占用，已从最新 `origin/dev` 创建开发分支。

## 三、环境与测试基线

| 检查项 | 实测 |
|---|---|
| Python | 3.12.8（`.venv`） |
| 测试库隔离 | `TEST_DATABASE_URL` 指向本机 `companion_test`，与开发库 `companion`、演示数据分离；连接串与口令未写入记录 |
| 迁移 head | `alembic heads` 唯一：`0016_health_records_source_event` |
| 测试库 revision | 初次核对为 `0014_call_records`，低于代码 head；执行 `alembic upgrade head` 应用已有 `0015`、`0016` 后为 `0016`，未新建或改写 revision |
| 契约快照 | `scripts/export_contracts.py --check` 通过，无漂移 |
| Dialogue 直调 | `test_dialogue_care_tool.py` 7 项通过，0 失败，0 跳过 |
| Care 集成 | `test_care_day08_gaps.py` 10 项、`test_care_day09_health_sessions.py` 2 项、`test_care_day07_integration.py` 1 项，共 13 项通过，0 失败，0 跳过 |

```powershell
.venv/Scripts/python.exe -m alembic heads
.venv/Scripts/python.exe scripts/export_contracts.py --check
.venv/Scripts/python.exe -m pytest -q -rs src/companion/tests/test_dialogue_care_tool.py
$env:TEST_DATABASE_URL="<独立测试库>"
.venv/Scripts/python.exe -m pytest -q -rs src/companion/tests/test_care_day08_gaps.py src/companion/tests/test_care_day09_health_sessions.py src/companion/tests/test_care_day07_integration.py
```

首次运行 Care 集成失败的原因是本机 PostgreSQL 容器未启动且测试库停留在 `0014`，报错为 `ProgrammingError`；启动容器并升级到 head 后全部通过，属环境问题，未归入业务失败。pytest 缓存目录权限告警不影响用例结果。开发库仍在 `0014`，联调前需升级。

## 四、现有调用链核查

| 顺序 | 代码位置 | 核查结论 |
|---|---|---|
| 1 | [dialogue/port.py](../../src/companion/dialogue/port.py)、[defaults.py](../../src/companion/dialogue/defaults.py) | 求助规则在 [rules.py](../../src/companion/dialogue/rules.py) `_help_rule`；S1 敏感事件在 `port.py` `_s1_sensitive`。两处都用 `WorkOrderRequest(source_event_id=body.turn_id)`。工具成功后才写 `UX-09`，`ToolError` 一律 `UX-08`；`defaults.py` 在注入 `care` 时使用 `CareWorkOrderTool`，否则用进程内 Fake |
| 2 | [dialogue/tools.py](../../src/companion/dialogue/tools.py)、[care_tools.py](../../src/companion/dialogue/care_tools.py) | 枚举含五种工单类型；`WorkOrderRequest` 的三字段即 MCP 入参候选。`CareWorkOrderTool` 只做 `OrderIn` 转换与错误映射，`ContractError` 保留 `code`，无 `code` 的 503 映射为 `DEPENDENCY_UNAVAILABLE`，非法回执同样降级 |
| 3 | [contracts/ports.py](../../src/companion/contracts/ports.py)、[care/api.py](../../src/companion/care/api.py) | `AuthContext` 仅服务端构造，身份、设备和绑定版本不来自业务参数；`OrderIn` 只有 `source_event_id`、`kind`、`detail`，`Order` 额外返回 `device_id`、`room_id` 与 `building_id`。MCP 层不得把身份、房间或楼栋放进模型可填参数 |
| 4 | [care/sql_port.py](../../src/companion/care/sql_port.py)、[sources.py](../../src/companion/care/sources.py) | `PostgresCareWrites.execute` 对 `sess_` 前缀的 `OrderIn` 调 `verified_source`：要求设备、绑定版本、会话归属、已定稿、未取消且在 600 秒窗口内。`sos-` 前缀不进入该校验 |
| 5 | [care/work_orders.py](../../src/companion/care/work_orders.py) | `WorkOrderCreatePort` 仅接受 `device` 角色，且只允许 `help_request`、`sensitive_event`；身份未定时只允许 `sos-` 前缀的按键求助并覆盖详情，楼栋由房间解析。`missed_dose`、`health_alert`、`identity_verify` 不对 MCP 开放 |
| 6 | [care/sql_work_orders.py](../../src/companion/care/sql_work_orders.py) | `lock_source` 用事务级 advisory lock 序列化首插与升级；`uq_work_orders_source` 保证同一来源唯一。同源升级（求助转敏感/健康告警、红色升级）会升版本并重开工单；长者、楼栋、设备或房间不一致返回 403。认领与关闭按楼栋授权、版本锁和独立回执幂等 |

### 必须明确的两处差异（实测）

1. **工单类型面**：Dialogue 契约枚举五种，设备建单入口只接受两种。MCP 工具若直接暴露 `kind` 给模型，必须限制枚举并在服务端二次校验；不得因接入 MCP 开放漏服、健康告警或身份核验。
2. **来源核验面**：`sess_` 来源会经 TurnRegistry 六要素核验；`sos-` 只被“未确认身份”分支当作按键标识使用，**已验证身份若传入 `sos-` 不会触发来源核验**。MCP 调用端必须禁止模型或客户端自选 `source_event_id`，由服务端从可信 turn 上下文注入；建议第二阶段在 Care 侧补一条硬校验（已验证身份不接受 `sos-` 来源），作为不依赖契约变更的加固项。

### 其他风险

| 风险 | 影响 | 建议 |
|---|---|---|
| TurnRegistry 在语音进程内存中，进程重启即清空 | MCP 若跨进程调用 Care，`verified_source` 无法验证或误判过期 | C04 优先确认同进程直调还是带签名引用的跨进程调用；跨进程需成员 1 提供短时可信引用 |
| Dialogue 未保存工单回执 | trace 只有 `tool_calls` 与 `ux_code`，无法按调用关联 `order_id` | C09：MCP 调用端把 `order_id` 写入 trace/审计；Care 侧以数据库唯一工单与 `source_event_id` 对账 |
| 同一来源重复提交但详情不同 | `merge_order` 仅在升级时更新，普通重复会静默返回原单 | C06 明确“同源不同载荷”是返回原单还是 409；至少记录审计差异 |

## 五、工单 MCP 契约提案（待成员 2 / 成员 1 确认）

成员 2 尚未回复，以下为成员 3 建议，**不是已签署结论**。

| 编号 | 事项 | 最终结论 |
|---|---|---|
| C01 | 注册与调用 | 待确认。建议 MCP 编排与注册归成员 2（`src/companion/dialogue/` 或其新建 MCP 目录），Care 保持内部操作名 `create_work_order`；对外工具名、传输方式（同进程/stdio/HTTP）和开关由成员 2 定稿，成员 1 确认入口装配 |
| C02 | 输入 | 待确认。建议模型仅可见 `kind`（限 `help_request`、`sensitive_event`）和已脱敏 `detail`；`source_event_id` 不进模型参数，由运行时从定稿 turn 注入。若 MCP schema 必须保留该字段，接收端必须丢弃模型值并覆写为可信值 |
| C03 | 回执 | 待确认。建议复用 `order_id`、`status`（`open`/`in_progress`/`closed`）；协议调用编号单独记录，与 `order_id` 通过审计关联，不混作业务幂等键 |
| C04 | 身份 | 待确认。建议 MVP 采用同进程直调：平台构造 `AuthContext` 后传入 Care，MCP 层不接触身份字段。若必须跨进程，由成员 1 设计短时签名引用并在 Care 侧复核设备、绑定版本与长者，禁止采信工具参数中的身份和楼栋 |
| C05 | 来源与审批 | 待确认。建议调用前同时满足：已验证设备、定稿 turn、非 partial/低置信/冲突/重叠、`kind` 白名单；来源校验保留在 `PostgresCareWrites.execute`，MCP 层不得绕过。未确认身份按键求助走独立入口，MCP 工具不继承该例外 |
| C06 | 幂等 | 待确认。业务幂等键继续用 `source_event_id`；同一来源重复调用返回原单，协议调用编号只用于审计。载荷冲突、同源合法升级、跨身份来源冲突的处理需成员 2 确认；跨身份冲突保持 403，不泄露他人单号 |
| C07 | 超时及恢复 | 待确认。建议单次工具超时 3 秒、单轮最多前台重试 1 次且沿用原来源，后台补试由对话编排负责，最多 3 次后转 UX-08；Care 只保证幂等，不自行重试。持久化位置与负责人待成员 2 指定 |
| C08 | 错误映射 | 待确认。建议：`FORBIDDEN` 不重试；`STATE_CONFLICT` 提示刷新、不自动重试；`DEPENDENCY_UNAVAILABLE`/超时可按 C07 重试；参数校验错误不重试；无效回执降级为 `DEPENDENCY_UNAVAILABLE`。现有 `CareWorkOrderTool` 已覆盖后两类 |
| C09 | 审计与取证 | 待确认。建议成员 2 记录协议调用编号、`trace_id`、工具耗时、重试次数与 `order_id`；成员 3 以数据库唯一工单、来源、状态与副作用数量对账。禁止记录原始求助全文、凭据与个人信息 |

### 联调样例落点（第二、三阶段使用）

| 场景 | 入口与夹具 | 验收证据 | 负责人 |
|---|---|---|---|
| E26 正常求助 | 已验证测试设备 + 语音运行时签发的 `sess_` 定稿 turn，经对话或 MCP 入口提交；夹具运行时生成，不手写前缀 | MCP 回执 `order_id` 与数据库唯一工单、护工看板三处一致 | 成员 2 / 成员 3 |
| E26 重放 | 更换协议调用编号，保留同一 `source_event_id` | 返回原 `order_id`，工单数与副作用不增加 | 成员 2 |
| E26 越权 | 伪造身份、伪造来源、撤销绑定后重放 | 403 且无写入；不返回他人单号 | 成员 1 / 成员 2 |
| E26 未定稿 | partial、身份未定、多人重叠 | 澄清或通用模式，健康/记忆零写入 | 成员 2 / 成员 4 |
| E24 提交失败 | Care 端口注入依赖故障后按原事件恢复 | 首次 UX-08，真实回执后才 UX-09 | 成员 2 / 成员 3 |
| E24 回执丢失 | 持久化成功后模拟响应超时，再以原来源补试 | 找回原单，数据库仍只有一张工单 | 成员 2 / 成员 3 |

## 六、验收与交接

- [x] 已记录实际 dev 提交、开发分支、#170 状态和未合入依赖。
- [x] 已回填测试基线，列出失败或跳过的用例及影响范围（本轮无跳过）。
- [x] 已核对调用链，标明 MCP 接入位置、授权边界和可复用代码。
- [x] C01–C09 已逐项记录建议与待解决事项，标明负责人；尚未取得成员 2 确认。
- [x] 已提出 E26 联调入口、脱敏夹具、证据归属及 E24 故障注入位置（入口待 MCP 注册定稿后固化）。
- [x] 已识别高风险文件：若新增 MCP 入口涉及 `src/companion/main.py`、`platform/authorizer.py`、`contracts/*` 或应用装配，按项目规则由成员 1 与受影响域负责人评审；本阶段未改这些文件。

| 交接项 | 执行后填写 |
|---|---|
| 成员 2 确认记录及契约版本 | 未确认。仓库内无 MCP 客户端/注册入口/新工单模型；本文件 C01–C09 为成员 3 v0 提案，待成员 2 逐项回复后升级为契约版本 |
| 成员 1 需协助的事项 | 1）确定 MCP 是同进程直调还是跨进程，并提供可信身份/会话引用方案；2）若新增 MCP 入口，登记授权 operation 并评审 `main.py`/授权器/契约快照；3）无需新迁移，复用 `0008` 唯一来源索引与 `0015`、`0016` |
| 尚未解决的问题、负责人及影响 | C01/C04/C07 未定（成员 2，阻塞 MCP 调用端与 E26）；已验证身份可用 `sos-` 绕过 turn 核验（成员 3，第二阶段加固）；TurnRegistry 重启清空与跨进程核验（成员 1/4）；Dialogue 未留存 `order_id` 审计（成员 2） |
| 第二阶段可开发范围及联调时间 | Care 侧可先做：错误映射回归、`sos-` 来源硬化提案与测试、MCP 适配器桩（不改共享契约）；E26 正常链路等待 MCP 注册与身份传递定稿后再联调。联调时间待成员 2 回复后约定 |
| 阶段结论 | **部分可进入**：分析与测试基线就绪，契约与身份传递未确认，E26 不得提前标记通过 |

## 参考资料

- [成员 3 开发手册](member-03-care.md)与[成员 2 开发手册](member-02-dialogue.md)
- [Day09 交付计划](../delivery-plan.md)与[PRD 验收用例 E24、E26](../PRD.md)
- [语音 turn_id 约定](voice-turn-id-frozen.md)与[平台 Day08 交接记录](member-01-day08-gap-handoff.md)
- [Day08 收尾记录](../acceptance/day08-care-g4.md)与 [F2/F3 健康修复复验](../acceptance/day09-care-health-f2-f3.md)
