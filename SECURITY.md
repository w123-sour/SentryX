# 安全说明（SECURITY.md）

> 面向评审与答辩的对外口径。本文区分**已实现**与**未闭合**：已实现项注明代码落点，未闭合项如实登记当前缺口，不把计划写成完成。
> 权威规则见仓库根目录 `AGENTS.md` 第九节「高风险文件清单与硬规则」，业务边界见第四节。

## 一、威胁模型

**资产**：长者的健康自报与用药确认、声纹与长期记忆、家属绑定关系与日报、护工工单、设备凭证与短寿命令牌。

**攻击者与入口**（按本项目真实暴露面，不虚构）：

| 威胁 | 入口 | 现有防线 |
| --- | --- | --- |
| 跨长者越权读记忆/健康 | 伪造 `thread_id`、伪造路径 `elder_id`、篡改工具参数 | 会话 thread_id 绑定、工具从 `runtime_context.elder_id` 取身份、authorizer elder 级判定 |
| 设备凭证冒用 | 盗用 `device_session` cookie 或 JS 注入 | 设备登录只认 `device_id` + `registration_token`，签发 `Secure`/`HttpOnly`/`SameSite=Strict`、限定 `/ws` 的 cookie（`platform/api.py`） |
| 短寿命令牌越权 | 截获媒体/日报音频 URL | JWT 带 `iss`/`aud`/`exp`，端点每次重查绑定，解绑即失效；媒体 token aud=`stream`，日报 token aud=`report-audio`，两者验签不混用 |
| 未定稿语音误触发写操作 | ASR partial、声纹低置信、多人重叠语音 | 硬规则：`partial` 结果不得触发记忆/健康/用药/工单/推送任何写操作，只接受已定稿文本 + 已确定 `elder_id` |
| 语音侧越权授权 | 语音服务返回可授权凭证或日志泄露个人信息 | 硬规则：`elder_id` 只由 companion 四层锚点确定，语音服务只返回候选与分数，日志不得出现 `elder_id`/姓名/房间号 |
| 撤销/换绑后旧会话存活 | 绑定撤销但语音 channel 未关 | `on_binding_revoked` 钩子已接 `close_device`（`main.py:595/736`），走 `DELETE /rtc/session/{id}` |

**明确不做的**（业务边界，非安全承诺）：不做医疗诊断、不替代 SOS 紧急呼叫、不接支付/门禁、不做完整 diarization、不存完整病历和原始录音。

## 二、三道隔离闸门（必须写测试）

| 闸门 | 规则 | 测试落点（`src/companion/tests/test_guards.py`） |
| --- | --- | --- |
| 会话隔离 | `thread_id` 按 `(elder_id, session_seq)` 生成，伪造他人 `thread_id` 返回 403 | `:35` `test_thread_guard_rejects_forged_thread`（守卫拒绝）、`:62` `test_forged_thread_id_returns_403`（HTTP 层 403） |
| 记忆隔离 | pgvector 查询强制带 `WHERE elder_id = :runtime.elder_id`，不接受模型/客户端传入的 elder_id | `:41` `test_memory_query_always_scoped_by_elder_id` 断言编译后 SQL 含 `memory_chunks.elder_id = 'elder-1'`；`:47` 拒绝 family 上下文 |
| 工具授权 | Tool 函数从 `runtime_context.elder_id` 读身份，不信任客户端或模型生成的 elder_id 参数 | `:53` `test_tool_ignores_model_provided_elder_id` 断言传入 `elder-2` 仍返回 `elder-1` |

三道闸门均有独立命名测试，非"计划补测试"。

## 三、三条硬规则（违反即阻断缺陷）

1. **语音进程边界**：companion 进程内不得启动 FunASR 或任何语音模型、不得自行加载音频/声纹权重；只能通过 `SpeechPort` 调用独立语音服务，地址/超时/重试/健康检查端点全部经环境变量注入。启动顺序固定：FunASR 容器 → 课堂语音进程 → companion（`scripts/dev.ps1`、`docker-compose.yml` 保证）。
2. **`partial` 结果不触发任何写操作**：ASR 未定稿结果、声纹低置信或候选冲突、多人重叠语音，一律只继续澄清或转通用模式；写操作只接受已定稿文本 + 已确定 `elder_id`。
3. **语音服务不授权**：`elder_id` 只由 companion 授权层依据"设备—房间—声纹—主动确认"四层锚点确定；语音服务只返回 `candidate_token` 与分数，不得返回可直接授权凭证，语音侧日志不得出现 `elder_id`、姓名或房间号。

**迁移硬门禁**：任何新 revision 必须基于当时的 `origin/dev` 追加，不得自建并行文件；双 head 视为阻断，先修链再谈功能。revision 只能由成员 1 追加。

## 四、未闭合项（如实登记，不藏）

以下均为**当前真实缺口**，不是计划完成项。写进本文是为了答辩时能说清"知道边界在哪"。

1. **`close_device` 无重试队列、跨进程不保证**（对应 E13 语音半边）
   - 现状：`voice/runtime.py:330` 的 `close_device` 只从本进程 `_channels` 取 channel 并关闭；`_close_channel` 内 `close` 用 `suppress(RuntimeError)` 吞异常。失败即吞、无重试队列，且只关本进程内存里的 channel，跨进程/重启不保证旧会话失效。
   - 钩子已在 `main.py:595/736` 注入，缺的是"调用失败后重试"那一层。

2. **`0004` 的 `downgrade()` 无 NULL 计数守卫**
   - 现状：`migrations/versions/0004_platform_legacy_relax.py:36` 的 downgrade 直接对四列 `alter_column(... nullable=False)`，注释写明"前提是这四列无 NULL"，但代码没有前置检查。库里一旦有 NULL 行，回退会被 PG 拒绝、硬失败。

3. **设备登录 cookie 带 `Secure`，本地 HTTP 下 WS 鉴权降级**
   - 现状：`platform/api.py:161-165` 设置 `secure=True`。本地 HTTP 环境下浏览器不回传该 cookie，`/ws/signaling` 拿不到设备身份，鉴权降级。须在 HTTPS 环境（`Day05`）复测收口。

4. **原始音频 72 小时自动删除未落地**
   - 业务边界写明"原始音频 72 小时自动删除、只存结构化摘要与脱敏文本"，但当前代码库未检出任何定时清理/TTL 删除任务；`domain/models.py:90` 只在注释里提到该口径。此项为边界承诺与实现之间的缺口，不得对外声称已落实。

---

*本文由成员 1 按 `AGENTS.md` 第九节要求维护；改动本文属"安全说明"高风险对象，需成员 1 与受影响域 Owner 确认后合入。*
