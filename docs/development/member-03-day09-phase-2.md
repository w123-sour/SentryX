# 成员 3｜Day09 G4 第二阶段工作计划（执行记录）

**主题**　实现工单 MCP 业务接口，完成 E26 工单正常链路联调  
**负责人**　成员 3（Care）　　**协作**　成员 2（Dialogue / MCP）、成员 1（平台）、成员 4（语音与平板）  
**计划日期**　2026-12-15　　**优先级**　P0　　**状态**　已执行（2026-12-15）

**阶段结论**　**Care 侧完成，E26 工单正常链路通过（服务层同进程 MCP）**。模型可见参数与可信上下文分离、语音原文最小化、同源去重、回执与错误映射已在真实库验证；成员 2 的同进程 MCP 已随 #180 合入 `dev`（`448f914`），本阶段经真实 MCP 客户端、求助规则、Care 端口、数据库与护工看板完成闭环。真实平板/语音服务与运行中的对话服务尚未联调，页面级证据留待第三阶段。

## 一、接入条件核实（2.1）

| 项目 | 实测 |
|---|---|
| 本分支基线 | `codex/care-day09-mcp-work-order`，从 `bc2842f` 创建；执行中合并 `origin/dev`，当前基线 `c94edcc`（dev `f993fe4`） |
| 最新 dev | `448f914 feat(dialogue): 同进程 MCP 工单骨架与失败移交（E26） (#180)` |
| 成员 2 MCP 提交 | 已合入：`9b63237` 同进程 MCP 骨架、`637b9c3` 失败事件移交接口，合并提交 `448f914` |
| 注册与开关 | 已随 dev 落地：服务名 `care`、工具名 `create_work_order`，同进程 `Client(server)`；`MCP_TOOL_ENABLED` 默认关闭，联调时显式开启 |
| 真实协议入口 | `src/companion/mcp/client.py` 的 `McpCareWorkOrderTool` 经 MCP SDK 调 `build_care_server`；本阶段在真实库用例中走通 |
| 环境依赖 | 合并后执行 `uv sync --all-groups --all-extras` 安装 `mcp` SDK 并恢复 Ruff、音频与测试依赖 |
| C04/C05 | 同进程调用，上下文绑定 `mcp_call_id` 与 `AuthContext`，模型参数不含身份与来源；服务端二次拒绝 `sos-` 与未确认身份 |
| C06–C09 | 按第一阶段 v1：同源返回原单、2 秒超时、仅依赖故障前台重试 1 次、保留错误码、Trace 记录 `work_order_id` |
| 数据库 | 独立测试库已到唯一 head `0016`；开发库仍为 `0014`，页面联调前需由环境负责人升级 |

成员 2 适配器复核结论：`PortCareWorkOrderBusiness` 直接调用 `care_port.execute("create_work_order", actor, {"body": body})`，不重复业务校验，也未引入 MCP 依赖到 Care。MCP server 只暴露 `kind`、`detail`，并在服务端再次拒绝 `sos-`/非 `sess_` 来源、未验证身份与未开放类型；回执只取 `order_id`、`status`，错误保留 `ContractError.code`。

## 二、测试先行与结果（2.2）

新增 [test_care_day09_mcp_work_orders.py](../../src/companion/tests/test_care_day09_mcp_work_orders.py)（9 项，业务与契约层）与 [test_care_day09_mcp_postgres.py](../../src/companion/tests/test_care_day09_mcp_postgres.py)（1 项，真实库链路）。

| 用例 | 结果 | 证据或说明 |
|---|---|---|
| T01 有效定稿分别提交求助与安全事项 | 通过（真实 MCP） | 求助经 `McpCareWorkOrderTool` → MCP `care.create_work_order` → Care 端口；回执 `order_id`、`open` 状态、长者与楼栋正确，详情为结构化摘要 |
| T02 参数携带身份、设备、楼栋、伪造来源 | 通过（Care 侧） | `OrderIn` 拒绝额外字段；伪造 `sess_forged-1` 返回 403，工单数不变；MCP 服务端另行拒绝非 `sess_` 来源 |
| T03 partial、过期、取消、低置信、冲突、重叠 | 部分通过 | partial 与 600 秒过期在本阶段实测 403；取消、低置信、冲突、重叠沿用既有 TurnVerifier 与 Day08 回归，本阶段未重复构造 |
| T04 漏服、健康告警、身份核验 | 通过 | 三种类型均 403，无新增工单；MCP schema 与 Care 端口双重限制 |
| T05 身份未定按键求助 | 通过（HTTP） | 保留固定详情、`elder_id` 为空、楼栋来自房间；重复提交返回同一单 |
| T06 已验证设备按键留言 | 通过（HTTP） | `sos-<call_id>` 原留言可建单，详情保持原行为；同一通话重复提交只有一单 |
| T07 端口拒绝、状态冲突、不可用、回执缺号或状态非法 | 通过 | 错误码原样映射；缺号、非法状态、非法 JSON 统一 `DEPENDENCY_UNAVAILABLE`，不产生 UX-09 |
| T08 同一事件更换协议调用编号重放 | 通过（真实 MCP） | 两次 MCP 调用 `mcp_call_id` 不同，均返回原 `order_id`，数据库工单数为 1 |
| E26 求助规则到护工看板 | 通过（服务层） | `create_dialogue` 求助规则 → MCP → Care → 数据库 → 护工看板；`UX-09`、Trace 的 `work_order_id`、审计 `order_id` 与数据库一致；外楼栋不可见 |

## 三、最小业务适配（2.3）

| 改动 | 说明 |
|---|---|
| [sql_port.py](../../src/companion/care/sql_port.py) | 新增 `VOICE_ORDER_DETAILS` 与 `voice_order`：`sess_` 来源先用定稿原文做 `verified_source` 核验，通过后立即替换为结构化摘要；非求助/安全类型在核验前 403 |
| [sql_work_orders.py](../../src/companion/care/sql_work_orders.py) | 同源升级不再拼回历史原文，只保留新摘要与“原事项已合并”，避免旧原文随升级重新进入看板 |
| 回执 | 直接使用 Care 端口返回的 `Order`；`order_id`、`status` 由真实落库结果生成，状态仅允许 `open`、`in_progress`、`closed` |
| 调用边界 | 未新增 MCP 依赖、未直接调用仓储、未新建工单表；来源检查、设备角色、楼栋解析与同源事务仍由 Care 端口负责 |

隐私验证使用唯一文本（含模拟敏感串）提交，检查新建、重放、升级、数据库与护工看板均不出现原文；按键留言路径保持原文，符合 C02 对 HTTP 按键的例外。

## 四、回归与数据库核对（2.4）

```powershell
$env:TEST_DATABASE_URL="<独立测试库>"
.venv/Scripts/python.exe -m pytest -q -rs src/companion/tests/test_dialogue_care_tool.py src/companion/tests/test_care_day09_mcp_work_orders.py
.venv/Scripts/python.exe -m pytest -q -rs src/companion/tests/test_care_day09_mcp_postgres.py src/companion/tests/test_care_day08_gaps.py src/companion/tests/test_care_day09_health_sessions.py
.venv/Scripts/python.exe scripts/export_contracts.py --check
git diff --check
```

| 检查 | 结果 |
|---|---|
| Dialogue + MCP 业务 | 16 项通过（7 + 9），0 失败，0 跳过 |
| 真实库回归 | 14 项通过（2 + 10 + 2），0 失败，0 跳过 |
| 全量 Python | 合并最新 dev 后 859 项收集，运行退出码 0 |
| Ruff / Mypy | 通过；Mypy 检查 226 个源文件 |
| 契约快照 / 空白检查 | 通过 |

数据库按来源核对工单数量与归属；护工看板可见本楼栋求助，其他楼栋为空。测试库中历史遗留的无主工单已清理，并在 Day08 用例末尾补了按来源删除，避免后续平台用例删除设备时触发外键失败；该修改仅用于测试隔离，不改变业务行为。

## 五、E26 真实 MCP 联调（2.5）

`#180` 合入后，同进程 MCP 已具备真实客户端与服务端。本阶段用真实库夹具签发 `sess_` 定稿事件，经 `build_dialogue_port` 的求助规则调用 `McpCareWorkOrderTool`，再经 `PortCareWorkOrderBusiness` 落到 Care 端口。

| 步骤 | 结果 |
|---|---|
| 启动已注册 MCP 工具 | 通过。`mcp` SDK 已安装，`McpCareWorkOrderTool` 以同进程 `Client(server)` 调用 `care.create_work_order`，超时 2 秒、最多重试 1 次 |
| 经 MCP 协议发起求助 | 通过。求助规则命中 → MCP 调用 → Care 建单；回执 `wo_c3605f03b832444a8dfe2af5d037766b`，状态 `open`，单次尝试 |
| 回执、数据库、审计、Trace、看板核对 | 通过。数据库该来源仅 1 单且详情为结构化摘要；审计 `mcp_18269f170613452eaf7240319a02876a` 与 Trace 的 `work_order_id` 均为同一单号；本楼栋护工可见，外楼栋为空 |
| 重放 | 通过。同 `request_id` 命中对话缓存，不新增 MCP 调用；新 `request_id` 同 turn 再调用一次 MCP，仍返回原单，数据库仍 1 单 |
| 脱敏证据 | 已生成 [e26-mcp-work-order.json](../evidence/day09-care-g4/e26-mcp-work-order.json)，仅含调用号、工单号、状态、布尔核对项，不含长者、房间、原文、令牌或连接串 |
| 未执行部分 | 真实平板/语音服务、运行中的 8100 对话服务与浏览器页面未联调；原因是现场 TurnRegistry 尚无可用定稿事件，且 `MCP_TOOL_ENABLED` 未在运行实例开启。页面级 E26 留待第三阶段 |

## 六、验收与第三阶段交接

| 项目 | 实测记录 |
|---|---|
| Care / MCP 调用端提交、契约版本、联调库 revision | Care `1ea36d1`（合并后 `c94edcc`）；MCP `448f914`；契约 v1；测试库 `0016`，开发库 `0014` |
| T01–T08 结果、命令、失败及跳过原因 | T01/T02/T04–T08 通过，T03 部分通过（取消/低置信/重叠沿用既有回归）；无跳过 |
| 两类按键求助兼容性、验证层级 | 身份未定与已验证留言均通过 HTTP 实测；语音 MCP 不接收 `sos-` |
| 真实 MCP 调用、数据库唯一性、看板核对 | 真实 MCP 调用、数据库、审计、Trace 与看板已核对一致 |
| 未决事项 | C07 移交接口与反馈通道、跨进程方案、重启后授权复核、页面端 E24/E26 联调 |
| 第二阶段结论 | Care 侧完成，E26 服务层通过；页面与真实语音待验证 |

### 第三阶段交接

- **可复用夹具**：`test_care_day09_mcp_postgres.py` 内的定稿事件签发、`TEXT` 唯一文本、HTTP 按键路径；`test_care_day09_mcp_work_orders.py` 内的参数隔离与回执校验。
- **故障注入点**：Care 端口可注入 `ContractError(503)`/超时模拟 UX-08；持久化成功后的响应丢失可在 MCP 调用侧断言“找回原单”。
- **唯一性断言**：按 `source_event_id` 统计工单数，重放、升级、失败补试后均应为 1。
- **待验证**：E24 原事件补试、重试期间撤权、进程重启后 TurnRegistry 失效、UX-08/UX-09 显示时机；C07 移交持久化需要新迁移时由成员 1 追加。
