# SentryX_颐养 · 成员 2 对话、快决策与评测开发说明

版本 2.0 · 2026-12-08 · 代码基线 `f8b17b5`

## 本地基线与共同红线

**只需配合 [PRD v1.6](../PRD.md) 阅读。** 本手册以 `D:\Sentry颐养` 的 `feat/day01-contract-scaffold`、`f8b17b5` 为源。新正式入口 `src/companion/main.py` 通过 `create_app(authorizer=..., domain_ports=..., signaling_port=...)` 注入；不要把 `api/v1/`、`schemas/`、`rtc/` 里的历史接口重新挂载。默认入口未装业务提供者，受保护路由缺凭证 401，角色或资源拒绝 403，已获授权但无实现 503。真实测试从 `create_app` 注入独立 Fake，历史 `client` 夹具仅用于旧回归。

共享 `Contract` 拒绝额外字段；`Id` 匹配 `^[A-Za-z0-9_-]{1,64}$`，`Version` 是严格整数 ≥1，`Score` 0–1、排除非有限数。时间必须带时区，瞬时值转 UTC，日历业务 `Asia/Shanghai`。成功 `data/error:null/trace_id`，失败 `data:null/error:{code,message}/trace_id`；`X-Trace-Id` 由服务端回传。列表 `limit=20`（1–100）、`offset=0`，响应 `items/limit/offset/total`，先按授权过滤再计数。PATCH 用 `model_fields_set` 或 `exclude_unset=True` 区分省略与显式 null。

`DomainPort.execute(operation, actor, arguments)` 中的 `body`、`filters` 是验证后的模型，路径字段按原名键入。需要幂等的 `expose()` 路由由 HTTP 读取 `Idempotency-Key`（1–128 字符），在端口参数中键为 `idempotency_key`；真正的查重、锁和事务由业务端口实现。认证、角色、资源校验必须在访问旧回执之前。兼容重复返回原结果，冲突使用 `ContractError(409, "IDEMPOTENCY_CONFLICT", ...)`。不要依赖 ID 前缀、客户端头或模型输出来授予个人权限。

## 并行开发与合并

本域自己实现服务、仓储、Mock 和专属测试，跨域只交换 Port、DTO 或固定 fixture，禁止直接写其他域的表。**成员 1 独占** `main.py`、`platform/http.py`、共享模型与端口、配置、CI、Alembic 和契约快照的最终合并；成员 4 负责提议音频事件字段，其他域消费已签收版本。各域自己的 `api.py` 可并行修改，但凡公开 Schema 变化先提独立合同 PR，由提供方与消费者签收，再更新快照。前端 Day04 起按文件短时认领，共建窗口先平板和护工看板，任何人都不持有固定页面。

开工先核对共享基线；若 `dev` 尚未包含 `f8b17b5`，先从这个已发布的功能基线切各自短分支，等基线进入 `dev` 后再合成员 PR。别把历史 `dev` 骨架混进功能提交。小 PR 至少一人评审和 CI 后 squash。公共改动先合兼容契约，域可用 Fake 先交付。测试放在 `src/companion/tests/` 下独属文件（现有 pytest `testpaths`），共享 fixture 变更单独审查。每次提交登记 FR/E 编号、实测或 Mock、设备/版本与候选提交。

Windows 启动基线：进入 `D:\Sentry颐养`，`uv sync --extra dev --locked`，`uv run uvicorn companion.main:app --reload --host 127.0.0.1`。运行 `uv run --extra dev python scripts/export_contracts.py --check`、`uv run --extra dev pytest --cov=companion --cov-fail-under=50`、Ruff 和 mypy。G1–G4 覆盖率 50%，G5 70%；真实库、设备和性能数据另取证。

## 本域代码现状及开工顺序

**已有和缺口。** `dialogue/api.py` 的 `DialogueIn` 要求 `request_id/thread_id/turn_id/text`，`locale` 默认 `zh-CN`；文本去两端空格后 1–1000 字符。`DialogueOut` 已有公开路由和可选 `client_action`，`play`/`next` 必须带 `media_id`，`set_volume` 必须带 0–1 音量。当前只注册 `create_dialogue`，正式 S1/S2/MCP 与跨域协作尚未装配。旧 `system_one/base.py::Decision` 和 `agents/` 可读作算法起点，旧 `needs_escalation/reply/latency_ms` 不对外返回。

**按顺序实现。** ① 在 `dialogue/` 写 `DomainPort.execute("create_dialogue",actor,arguments)`，取已经校验的 `arguments["body"]`，通过同一方法接文字与语音最终转写。② 用服务端真实关系核验线程和轮次，重复 `request_id` 复用原结果；取消后不发新写入。③ 依 PRD 的安全前置、规则、真 S1、澄清及 S2 顺序，阻断敏感请求和不确定个人身份向外传递。④ 先用本域口径测试代码，再接获准 S2、MCP，报首句可播文本时间给成员 4。

**消费接口，不跨域。** 成员 1 交 `AuthContext` 替身；成员 3 的确认输入只含 `reminder_id/result/thread_id` 加可信身份及去重键，工单用 `kind/source_event_id/detail`；成员 5 返回本人偏好或媒体 `media_id`，不传未鉴权地址；成员 4 以 `turn_id` 对齐 `partial/final/cancel`。Fake 至少断言澄清不写业务、敏感不外发、取消不重复执行。`DialogueGateway` 是本域协作意图，当前 app 只装配 `DomainPort`，需要新增共享 Protocol 时请成员 1 集中签收。本人只改 `dialogue/`、本域测试与 `eval/`，天气先实际 MCP，工单/模拟微信等对端按合同就绪再切换。

## 代码生成的 HTTP 与模型清单

以下 1 个 HTTP 操作来自本地 `contracts/openapi.json`。模型表呈现 JSON Schema；跨字段校验另见本域说明。

| 方法和路径 | `operation_id` | 请求体；路径/查询/Header | 成功响应 |
| --- | --- | --- | --- |
| `POST /api/v1/dialogues` | `create_dialogue` | DialogueIn；— | Response_DialogueOut_ |

| Pydantic 模型 | 当前字段（`?` 表示可省略，`null` 表示允许显式空值） |
| --- | --- |
| `DialogueIn` | `locale?` string（默认 "zh-CN"）；`request_id` string（有格式校验）；`text` string（最短 1，最长 1000）；`thread_id` string（有格式校验）；`turn_id` string（有格式校验） |
| `DialogueOut` | `client_action?` MediaAction / null；`needs_clarification` boolean；`reply_text` string（最短 1，最长 1000）；`route` direct / clarify / agent / handoff / fallback |
| `MediaAction` | `media_id?` string / null（有格式校验）；`type` play / pause / resume / next / set_volume；`volume?` number / null（≥0.0，≤1.0） |
| `Response_DialogueOut_` | `data` DialogueOut；`error?` null；`trace_id` string（有格式校验） |

## 本域业务规则与跨域合同

以下是实现任务合同。已注册的字段以上表和本域说明为准，Port 名、内部状态与暂缺实现按任务落地。

| DTO / 接口 | 输入、输出与控制点 |
| --- | --- |
| `POST /api/v1/dialogues` | `DialogueIn={request_id:Id,thread_id:Id,turn_id:Id,text:string,locale:string}`，`text` 1–1000 字符，`locale` 建议默认由调用方填 `zh-CN`；`DialogueOut={reply_text:string,route:Route,needs_clarification:bool,client_action?:MediaAction}`，`trace_id` 在外层。HTTP 须检验会话归属，重复 `request_id` 不再执行同一业务动作 |
| `DialogueGateway.handle(input, auth_context)` | 内部输入沿用 `DialogueIn`，返回公开回复加内部 Trace。成员 4 只送 `final`。播报与取消以同一 `turn_id` 对齐，已过期或取消的轮次不启动新写入 |
| `S1Decision`（内部） | `intent:string`、`confidence:Score`、`needs_clarification:bool`、`model_version:string`、`elapsed_ms:number`、`status:ok 或 timeout 或 unavailable`；失败时 `intent`、`confidence` 可空，不能伪造成功。日志记录安全前置结果、规则名和实际消费路径 |
| `MediaAction`（可选） | `type:play 或 pause 或 resume 或 next 或 set_volume`、`media_id?:Id`、`volume?:Score`。播放/下一条须有服务端已核验 `media_id`；`set_volume` 需要 `volume`。客户端只负责动作执行，播放地址由成员 5 的受控接口取，不接受模型返回的任意 URL |
| 测试样本 | `case_id:Id`、`split:direct 或 complex_or_clarify 或 sensitive`、`text:string`、`expected_intent:string`、`expected_route:Route`、`allowed_personal:bool`、`expected_tool?:string`；例子均使用教学数据，回归另建版本 |

`Route` 固定为 `direct`、`clarify`、`agent`、`handoff`、`fallback`。执行顺序为会话权限与安全前置 → 确定性规则 → 本地 S1 → 澄清或 S2 → 实际工具或失败反馈。初始置信阈值 0.85。S1 不可用时继续安全与确定性规则，未被拦截的普通请求才回退 S2。S2 首段可播文本对成员 4 打点，首 token 不替代平板出声。

| MCP 合同 / 负责人 | 输入和回执 |
| --- | --- |
| `weather.read` · 成员 2 | `location:string`，返回 `location,summary,source`；教学数据，规则可直接调用，Day06 通过实际 MCP |
| `care.work_order.create` · 成员 3 实现，成员 2 编排 | `kind,source_event_id,detail`，授权和去重在工具执行上下文提供；回执 `order_id,status` 或结构化失败。使用成员 3 的真实内部工单服务 |
| `family.report.notify` · 成员 5 实现，成员 2 编排 | `elder_id,business_date,report_version`，授权和去重来自可信上下文；返回 `notification_id,status` 与实际模拟回执，未取得授权不能发送 |

工具名与内部签名为本版 Day01 建议。每轮最多 8 次，给重试设有界预算，不能重复执行已经确认的操作。模型只提供工具意图和允许的参数；授权上下文、去重键、内部事件身份由服务端生成，不能让模型自行扩展范围。危险、未授权、身份不确定的内容不交外部 S2，也不能用 SenseVoice 情绪标签作分级、授权或工单依据。

**成员 2 验收。** 教师 Key 只读环境变量。Day05 冻结样本 140/20/40，Day06 跑真实 200 条、真实天气 MCP；Day09 完成工单与模拟微信 MCP 和安全回归。M-01 在指定预热配置下每次 S1 ≤200 ms，M-05/M-06/M-07 分别按 200/40/200 的分母必测必报。仅转人工和占位不算闭环。E04、E05、E10、E23、E26，并交 `INTERVIEW_QA.md`。

## 个人执行计划与交付

## 交付目标和负责范围

负责 `src/companion/dialogue/` 与 MCP 编排，对 FR-02 的安全前置、确定性规则、S1、澄清、S2、工具调度和决策 Trace 负责。和成员 3 配合 FR-05 的业务分流，和成员 4 对接 FR-01 的最终转写与回复，和成员 5 对接 FR-08 至 FR-10 的工具。最终能证明普通请求走正确路线、故障按约回退、敏感或未授权请求不会被无控制地送入模型或工具。

## Day01 对外合同

| 合同 | 提交内容 | 依赖与替代 |
| --- | --- | --- |
| `DialogueGateway` / `POST /api/v1/dialogues` | 输入 `request_id`、`thread_id`、`turn_id`、`text`、`locale` 与服务端授权上下文；输出 `reply_text`、`route`、`needs_clarification`、`trace_id`。路由 `direct`、`clarify`、`agent`、`handoff`、`fallback` | 成员 4 和共同前端消费；先用 Mock 回复样例。只接受语音最终转写或明确文字输入，临时字幕留在成员 4 的传输层 |
| `AuthContext` | 读取成员 1 提供的授权范围、`identity_mode` 与可信长者 ID，传给允许的调用 | 本人与通用状态用两套夹具；业务工具不能由模型提供的身份覆盖服务端身份 |
| `CareGateway`、`SupportGateway` | 用药、健康、求助和写工单走成员 3；媒体、记忆和家属服务走成员 5。冻结普通、空态、无权、超时及重放样例 | 对端未合入前运行同合同 Fake；禁止直接访问对端数据库或绕过审批 |
| MCP 工具 | Day02 完成天气读、工单写及模拟微信的合同和授权模型；结果有调用标识、状态和可追踪编号 | Day06 天气使用实际 MCP 协议；Day09 成员 3、5 提供写工具实现，本人接入登记、授权调用和审计 |

## 实现要求

1. **按清晰顺序路由。** 先核验上下文与安全。通用求助交内部护工流程；有健康输入交实际健康规则。天气、明确点播、已授权本人用药查询等先查确定性规则；其余由本地 S1 判断。初始置信阈值 0.85，信息不足先澄清，普通复杂请求走 S2。初始阈值调整须留版本和评测证据。
2. **同步实现故障路径。** S1 超时或不可用时，安全规则和授权照常执行；已知规则可直达，其余经检查的普通请求才交 S2。敏感或身份不明的个人请求走固定话术或人工入口。S2 也失败时返回 `UX-04`。收到同轮取消或过时结果时，不启动新的副作用。
3. **工具从服务端授权和限额。** 每轮最多 8 次，重复或高风险写入按业务去重键处理。MCP 的天气路径可以直接调用，不必进入 S2；工单和模拟微信要测试权限、超时、重放、审批边界。SenseVoice 情绪和声音事件只辅助陪聊语气。个人信息和敏感文本在出站和记录前按 PRD 收敛；教师 Key 通过环境变量注入。
4. **分开报告 S1 与全链路。** 200 条固定评测集分成 140 条可直达、20 条复杂或需澄清、40 条敏感或安全事件，每条有稳定 ID、预期路由和权限标注。M-01 直接调用真实本地 S1，固定预热下每次 ≤ 200 ms，超时失败并取证，冷启动单列。M-05 正确分类数除以 200，M-06 真实 S1 命中数除以 40，M-07 正确完成且未调用大模型的请求数除以 200；仅拦截、转人工或占位不算闭环。三项质量目标必测必报，除课程另有明确要求，不改硬门槛。
5. **Trace 给联调用。** 保存实际路线、判定阶段、回退原因、适配器与模型版本、采集模式、结果状态及耗时。给成员 4 输出 S2 首句可播文本事件用于实测；平板实际出声时间单独取证，首 token 与 TTS 回调仅作为分段时间。

## Day01–Day10 开发安排

| 日期 | 动手做什么 | 当天交付与通过标准 |
| --- | --- | --- |
| **Day01** | 冻结意图、路由、澄清和故障样例；确认教师 DeepSeek 或 Qwen 的接入、模型与额度；和成员 4 对齐最终转写及轮次 | 合同、`verified/generic` 路由样例和回退断言先可评审；只登记凭证变量和配置方法 |
| **Day02 · G1** | 实现安全前置、确定性规则和 Mock 测试；签三个 MCP 工具的业务输入、授权及回执约定 | 不依赖真实 S1/S2 可跑允许、拒绝、直接规则及工单模拟用例；当天 CI 门禁随平台验证 |
| **Day03** | 做 S1 Adapter、阈值与澄清，完成 S1 故障回退 S2 的可测分支 | E05 用 Mock 验证规则命中、普通回退、敏感不外发、双故障文案，先提交路由逻辑 |
| **Day04** | 接通一种真实 S2，跑经批准的无敏感复杂问答；联调回复及取消轮次，参加全员共建 | S2 有可播文本与安全的失败响应；复杂普通请求能接语音 Mock，公开结果字段不变 |
| **Day05 · G2** | 冻结 140/20/40 的 200 条样本及预期，成员 1 复核敏感与权限；埋 S2 首句可播文本时间戳 | 提交评测集版本与分布，不将今天新发现的坏例直接混入同次基线分母。与成员 4 对照真实设备分段数据 |
| **Day06** | 接本地 S1，天气走真实 MCP；跑 200 条首测并保存报告 | 证据可区分规则、S1 和 S2，天气无需启动 S2；输出首轮 M-01/M-05–M-07 及失败列表 |
| **Day07 · G3** | 验证直接路由、复杂对话、S1 不可用回退及待办分流；与成员 3、4 跑两条主线 | E04/E05 及对话侧集成证据随候选提交归档，耗时问题注明发生阶段，无隐式开模型绕过规则 |
| **Day08** | 按 PRD 的 UX 编号统一文案，补超时、工具失败和身份限制；联调人工接管 | E10、E23、E24 的路由侧结果正确；模型失败不伪造已创建或已确认，旧轮次不继续播报 |
| **Day09 · G4** | 接成员 3、5 的模拟工单和模拟微信工具；重跑 E26、固定集和至少 10 条安全注入验收 | 真实 MCP 有授权、审计和幂等证据，写工具按原审批合同处理；坏例回归另列，正式评测集版本保持冻结 |
| **Day10 · G5** | 交 S1 硬门槛与三个质量目标报告，汇总 `INTERVIEW_QA.md`、失败案例和复跑方法 | 分子、分母、版本、设备、预热、超时、P95、最大值及异常回退均可复核；不把组件数字当整链路成绩 |

## 联调、提交与最后交接

- 建议分支 `feat/dialogue-policy-routing`、`feat/dialogue-s1-adapter`、`feat/dialogue-mcp-weather`。代码和测试随小 PR 提交；契约变更由提供方和消费方共同评审。评测集和日报、工单等跨域夹具使用模拟数据。
- Day04 起前端全员共建，个人仅提供回复状态、工具结果和 UX 合同。可以按当次共建领页面任务，公开字段仍以 `contracts/` 为准。
- 最终材料包括冻结的评测集和期望标签、M-01/M-05–M-07 报告、S2 首句埋点、MCP 工具合同和三类证据、E04/E05/E26 回归、`INTERVIEW_QA.md`。S2 Key 缺失或 S1 硬门槛失败时，保留 Mock 联调结果，向团队明确实测缺口。
