# 安全说明（SECURITY.md）

> 面向评审与答辩的对外口径。本文区分**已实现**与**未闭合**：已实现项注明代码落点，未闭合项如实登记当前缺口，不把计划写成完成。
> 权威规则见仓库根目录 `AGENTS.md` 第九节「高风险文件清单与硬规则」，业务边界见第四节。

## 一、威胁模型

**资产**：长者的健康自报与用药确认、声纹与长期记忆、家属绑定关系与日报、护工工单、设备凭证与短寿命令牌。

**攻击者与入口**（按本项目真实暴露面，不虚构）：

| 威胁 | 入口 | 现有防线 |
| --- | --- | --- |
| 跨长者越权读记忆/健康 | 伪造 `thread_id`、伪造路径 `elder_id`、篡改工具参数 | 会话 thread_id 绑定、工具从 `runtime_context.elder_id` 取身份、authorizer elder 级判定 |
| 设备凭证冒用 | 盗用 `device_session` cookie 或 JS 注入 | 设备登录只认 `device_id` + `registration_token`，签发 `Secure`/`HttpOnly`/`SameSite=Strict`、限定 `/ws` 的 cookie（`platform/api.py`）；Day05 起支持 HTTPS 启动（`TLS_CERTFILE`/`TLS_KEYFILE` 成对配置、且两个证书文件真实存在才以 TLS 启动，未配或文件缺失均退回明文，见 `main.py` 的 `_tls_files_ready`），实测 `wss://` 带 secure cookie 握手 101、恶意 Origin 403 |
| 跨设备占用 RTC 会话 | 拿 A 的设备凭证去连/关 B 的 `device_id` 或会话 | WS 路径 `/ws/signaling/{device_id}` 双重校验（路径 device_id 必须等于 `actor.device_id`，再经 `authorize(...,"signaling",...)`）；HTTP `/rtc/*` 无 device_id 参数、以 `actor.device_id` 为资源锚点，`SpeechRuntime._owners` 做会话归属校验。Day05 T2 实测 9/9 拒绝（跨设备 close 403/ice 404、WS 跨设备 cookie 1008、过期/无凭证均拒），证据见 `docs/development/day05-t2-auth-semantics.md` |
| 短寿命令牌越权 | 截获媒体/日报音频 URL | JWT 带 `iss`/`aud`/`exp`，端点每次重查绑定，解绑即失效；媒体 token aud=`stream`，日报 token aud=`report-audio`，两者验签不混用 |
| 未定稿语音误触发写操作 | ASR partial、声纹低置信、多人重叠语音 | 硬规则：`partial` 结果不得触发记忆/健康/用药/工单/推送任何写操作，只接受已定稿文本 + 已确定 `elder_id` |
| 语音侧越权授权 | 语音服务返回可授权凭证或日志泄露个人信息 | 硬规则：`elder_id` 只由 companion 四层锚点确定，语音服务只返回候选与分数，日志不得出现 `elder_id`/姓名/房间号 |
| 撤销/换绑后旧会话存活 | 绑定撤销但语音 channel 未关 | `on_binding_revoked` 钩子已接 `close_device`（`main.py` 的 `_on_binding_revoked`，两处注入、一处定义）；**撤销绑定的内部路径不走 HTTP**：companion 先同步摘表再向 8765 发 WS `hangup` 帧（`voice/runtime.py` 的 `close_device` → `_detach_channel` 摘表 → `_close_channel_with_retry` 后台重试），8765 收到后关 PeerConnection（其 `hangup` 分支，`scripts/voice_signaling_service.py`）。**另有独立端点** `DELETE /rtc/session/{session_id}`（`operationId=rtc_close`，路由在 `voice/api.py`，Bearer 鉴权、`roles=DEVICES`）供已鉴权设备主动关自己的会话——与撤销内部路径是两条不同的路，不要混为一谈，也不要因为撤销没调它而判定端点不存在。Day05 补失败重试队列（指数退避、上限 3 次、落 ERROR 日志），同步摘表先失效再后台关连接 |

**明确不做的**（业务边界，非安全承诺）：不做医疗诊断、不替代 SOS 紧急呼叫、不接支付/门禁、不做完整 diarization、不存完整病历和原始录音。

## 二、三道隔离闸门（必须写测试）

| 闸门 | 规则 | 测试落点（`src/companion/tests/test_guards.py`） |
| --- | --- | --- |
| 会话隔离 | `thread_id` 按 `(elder_id, session_seq)` 生成，伪造他人 `thread_id` 返回 403 | `test_thread_guard_rejects_forged_thread`（守卫拒绝）、`test_forged_thread_id_returns_403`（HTTP 层 403） |
| 记忆隔离 | pgvector 查询强制带 `WHERE elder_id = :runtime.elder_id`，不接受模型/客户端传入的 elder_id | `test_memory_query_always_scoped_by_elder_id` 断言编译后 SQL 含 `memory_chunks.elder_id = 'elder-1'`；`test_memory_query_rejects_family_context` 拒绝 family 上下文 |
| 工具授权 | Tool 函数从 `runtime_context.elder_id` 读身份，不信任客户端或模型生成的 elder_id 参数 | `test_tool_ignores_model_provided_elder_id` 断言传入 `elder-2` 仍返回 `elder-1` |

三道闸门均有独立命名测试，非"计划补测试"。

## 三、三条硬规则（违反即阻断缺陷）

1. **语音进程边界**：companion 进程内不得启动 FunASR 或任何语音模型、不得自行加载音频/声纹权重；只能通过 `SpeechPort` 调用独立语音服务，地址/超时/重试/健康检查端点全部经环境变量注入。启动顺序固定：FunASR 容器 → 课堂语音进程 → companion（`scripts/dev.ps1`、`docker-compose.yml` 保证）。
2. **`partial` 结果不触发任何写操作**：ASR 未定稿结果、声纹低置信或候选冲突、多人重叠语音，一律只继续澄清或转通用模式；写操作只接受已定稿文本 + 已确定 `elder_id`。
3. **语音服务不授权**：`elder_id` 只由 companion 授权层依据"设备—房间—声纹—主动确认"四层锚点确定；语音服务只返回 `candidate_token` 与分数，不得返回可直接授权凭证，语音侧日志不得出现 `elder_id`、姓名或房间号。

**迁移硬门禁**：任何新 revision 必须基于当时的 `origin/dev` 追加，不得自建并行文件；双 head 视为阻断，先修链再谈功能。revision 只能由成员 1 追加。

## 四、Day05 新增已闭合项

- **T2 权限语义一致性 + 跨设备/过期会话拒绝**：WS 与 HTTP `/rtc/*` 两条授权路径已核对，均以服务端 `actor.device_id` 为唯一资源锚点；`scripts/verify_t2_auth_semantics.py` 用真实 `create_app` + 真实 `VoiceDomainPort`/`SpeechRuntime` 实测 9/9 拒绝用例通过（跨设备 close 403、ice 404、无凭证 401、过期会话 401、非 device 角色 403、WS 恶意 Origin/跨设备 cookie/无凭证/过期会话均 1008）。结论与证据见 `docs/development/day05-t2-auth-semantics.md`。
- **T4 冻结评测集复核**：成员 1 已复核成员 2 的 200 条集（140/20/40、ID 唯一、敏感 40 条 handoff 且不触个人数据），校验器 + 单测通过，签字结论见 `docs/development/day05-t4-eval-signoff.md`。范围限集合契约，M-01/M-05–M-07 实测仍属 Day06。
- **U3 出网文本收敛（成员 4 实现，成员 1 已复核，2026-12-13）**：TTS 出网前的脱敏在**本仓库** `scripts/voice_signaling_service.py` 的 `sanitize_for_tts()`，已由早期的"数字/单位一律→若干"改为**选择性三层脱敏**：① 保护——血压 / 体温 / 温度 / 血糖 / 心率 / 脉搏 / 血氧 / 胆固醇 / 甘油三酯 / 身高 / 体重 之后紧跟的数字段**原样保留**（长者要听清）；② 脱敏——数字+剂量单位（`5mg` / `10片`）、中文数字+剂量（`两片` / `半片`）、11 位手机号、`19xx/20xx 年` → 统一替换为「若干」，规则见同文件的 `_SANITIZERS`（先长后短执行）；③ 保留——时间（8 点）、序号与普通数字不动。调用点在 `_synthesize`，音频以 `tts_audio` WS 帧回推。复核方式：读实现 + 跑 `test_voice_tts_sanitize.py`（14 条：4 条健康数值保留 / 3 条剂量脱敏 / 手机号 / 年份 / 时间与序号保留 / 同句混合 / 纯文本不变 / 未变更标志）14 passed。**边界**：本文件只负责 8765 的出网文本脱敏，不决定"播报哪段文本"（由调用方决定），也不覆盖 companion 侧日志脱敏。
- **8766 部署口径确认（不进 docker-compose）**：`config.py` 的 `voiceprint_base_url` 注释、`dev.ps1` 段②.5、`docker-compose.yml` 实际内容三方一致——8766 为宿主 Python 进程，由 `dev.ps1` 统一拉起，不纳入 Compose；模型 28MB 不进镜像。若将来容器化，8765 与 8766 必须一起做，不能只容器化其一。
- 以上各项基线：Day05 时为 dev `331687b`；后续条目已随对应 PR 入库（本机 HTTPS 与 `.env` 回填随 #120、同设备重登顶号随 #124、本文件相关口径同步随 #125），不再以"本地留档、未提交"计。

## 四之二、Day06 新增已闭合项（提醒调度与来电回执）

- **用药提醒调度与来电回执生产闭环（成员 1）**：补齐三处断点——
  ①`main.py` 装配 `_build_care_reminder_job`（仅 `PLATFORM_STORE=db` 且 `CARE_REMINDER_JOB_ENABLED`，可关；判断放模块级，避免打回注入 job 的真库用例）；
  ②新增 `care/signaling_publisher.py`，把 `call.requested.v1` 推到在线平板，推不出去抛 `DeviceOffline`，让 `care_call_outbox` 的 pending 行走下一轮重发（静默成功会让 `mark_published` 落不下去）；
  ③`SpeechRuntime` 注入 `on_call_response`，`call.response.v1`（accepted/declined）经 `_delivery_from_response` 转 `call.delivery.v1` 交 `consume_call_delivery` 落 `reminder_call_attempts`；钩子自带 try/except + `LOG.exception`（runtime 侧 `suppress(Exception)` 会吞掉异常）。
  平台侧新增 `device_of_elder`：只认 `status=active` 设备；多台绑定属数据异常（`device_bindings` 无 `elder_id` 唯一约束），返回 None 走到期转单，不按版本号猜。
  证据：`test_platform_real.py`（memory/sql 双夹具）、`test_care_signaling_publisher.py`、`test_care_reminder_job_wiring.py`、`test_care_u5_receipt_closed_loop.py`、`docs/development/member-01-day06-reminder-wiring.md`；真库启动验证 db 形态起 `care-reminders`、退出即停。
  **保持未闭合**：真机平板响铃/接听全链路未实测（需成员 4 设备窗口）；`call.response` 的 `trace_id` 由平板本地生成，与调度侧 trace 不关联。

## 四之三、长期记忆授权口径（2026-12-13，成员1裁决 A）

- **授权语义（裁决 A 严格模式）**：`add_memory` / `search_memory` 只放行**本人 device**（`role=device` + `identity_mode=verified` + 路径 `elder_id` 与服务端绑定一致）；operator/staff/医生/家属一律 403。不复用 `_can_read_elder`（它给 operator 恒 True、有绑定家属可通过）——`memory_chunks` 含病史/家庭/主诉类高敏内容，按权限矩阵 6.2「个性化对话（带记忆）：家属 ❌、管理员 ❌」取最小权限。
- **两道闸门串联**：闸门1 authorizer（白名单 + 本人上下文判定）→ 闸门2 `services/port.py` 的 `_bound_elder` 业务层绑定校验（generic/跨人 403）；任一闸门拒绝即 403。
- **记忆隔离单一事实源**：`SqlMemoryRepo` 读取（`list_all`/`search`）的 WHERE 条件经 `security/guards.scoped_memory_query` 注入 `WHERE elder_id = :elder`，仓储不自拼隔离条件，空 elder 由守卫抛 `GuardViolation(403)`。证据：`test_sql_memory_scope_uses_guard_single_source`。
- **embedding 维度校验在服务端**：1024 维红线由 `services/repos.py` 的 `_check_dim`（ValueError）→ port 转 422 `VALIDATION_ERROR`，不以 DTO 层为唯一校验点。证据：`test_port_memory_bad_dim_rejected`。
- **状态**：闸门1 的 `authorizer.py` 白名单由成员1按裁决代码段合入；合入前两 op fail-closed 全 403、对现有功能零影响。

## 四之四、Day09 Care 人工确认与副作用边界

系统可以按已验证的来源创建内部待办。建单只表示已提交给工作人员，不能据此宣称护工已到场、医生已确认或医院已受理。语音求助保留社区呼叫渠道提示，不替代 SOS。

| 操作 | 由谁确认 | 服务端约束与复核证据 |
| --- | --- | --- |
| 用药自述与漏服（E06–E09） | 长者本人报告，负责楼栋的护工认领并记录处理结果 | 含糊回答不确认服药。明确拒绝立即转单，未确认按原计划重试。同一实例只建一单，迟到确认保留原工单及认领状态，不能代替人工关闭。见 [E08、E09 回归](src/companion/tests/test_care_day07_phase3_postgres.py) |
| 计划变更（E25） | 护工提交申请，绑定医生批准或驳回 | 护工不能直接改计划，申请待审或驳回时不生效。审批校验权限与版本，并发提交不能重复生效，保留历史提醒快照。医生直接维护计划走医生专用入口。见 [审批回归](src/companion/tests/test_care_day07_phase4_postgres.py) |
| 健康复核（E10、E11、E15） | 黄色由负责楼栋的护工先复核，可转医生。红色由绑定医生复核 | 内部紧急工单可先生成。仅当原记录为红色、状态待医生、绑定医生明确提交 `confirm`，才请求模拟医院。普通求助、黄色转医生、继续跟进均不触发。重放复用回执。见 [复核实现](src/companion/care/sql_health.py) 和 [数据库回归](src/companion/tests/test_care_day08_phase5_postgres.py) |
| 工单失败与恢复（E24、E26） | 自动补试只延续原定稿事件，人工认领、关闭和医生复核仍分别授权 | 先提示 UX-08。后台复核原会话、绑定和来源，同源对账后才向原会话反馈 UX-09。重启后可查回已提交工单。原单不存在且定稿证明已失效时停止补写。见 [恢复回归](src/companion/tests/test_care_day09_durable_recovery.py) |

**恢复数据与限制**　启用数据库、真实对话端口和工单 MCP 后，恢复任务在 Care 幂等回执表中保留来源、设备与长者关联、绑定版本、语音会话标识、会话指纹和处理状态。不得把这些标识作为独立授权凭据。任务不保存原始定稿文本或登录令牌。恢复查询只返回状态，护工及其他设备会话不能代查。移交时数据库不可用可能导致任务未入队，前端不得报告成功。

上述证据覆盖本地教学环境和模拟医院。实体设备、真实麦克风及合入复核进度见 [Care G4 签收记录](docs/development/member-03-day09-phase-5.md)。

## 五、未闭合项（如实登记，不藏）

以下均为**当前真实缺口**，不是计划完成项。写进本文是为了答辩时能说清"知道边界在哪"。

1. **`close_device` 跨进程不保证（单进程部署已闭合，多进程需额外机制）；同设备重登顶号已闭合（#124）**（对应 E13 语音半边）
   - 已闭合（进程内）：Day05 起 `voice/runtime.py` 的 `close_device` 先同步 `_detach_channel` 摘表（立即失效、不抛），网络关闭交给后台任务 `_close_channel_with_retry` 按指数退避重试（0.2s×2、上限 3 次、耗尽落 ERROR 日志，不静默吞、不冒泡到 `bind_device`）；`platform/port.py` 撤销回调另加 try/except 兜底。落点见 `test_day05_https_e13.py`。
   - 已闭合（单进程单实例，2026-12-11 复核）：① `authenticate()` 每请求比对 `binding_version`（`authorizer.py`），撤销后旧设备即使仍握着 cookie，任何 HTTP 请求都 401 并删会话，**业务写不会因旧会话存活而越权**；② `SpeechRuntime` 是进程内单例（`main.py` 的 `_speech` 模块级实例），撤销请求与长连接读的是同一份 `_channels`，不存在"找不到握有连接的进程"；③ 进程重启时到 8765 的上游 WS 必然断开，8765 侧 `finally: session.close()` 自行释放会话（`scripts/voice_signaling_service.py` 的 `hangup` 分支）。当前启动方式是 `uvicorn.run(...)` 单进程、未传 `workers`（`main.py` 的 `run()`），故语音半边不构成越权残留，最坏只留一条待重试的上游连接（耗尽后落 ERROR 日志）。
   - 已闭合（同设备重登，2026-12-13，#124）：原缺口是 8765 侧"同 `device_code` 重登不顶旧连接"，companion 异常退出后存在约 40 秒双连接并存窗口。现由 8765 在 login 时按 `device_code` 登记连接（`_register` 全程持 `asyncio.Lock` 串行化）：同 code 重登先给旧连接发 `error(replaced)` 帧并 `close(4001, "replaced")`（同在 `_register` 内），等旧 handler 清理完（上限 3s）再放行新登录。顶替发生在新连接完成握手 + 鉴权 + login 之后，新连接失败不触碰旧连接。companion 侧 `_read` 识别上游 4001 并以同码关平板（`voice/runtime.py` 的 `_read()`；其余情况仍 1011，故不会把 1005/1006 等保留码主动发出去）；平板 `voice.js` 的 `onclose` 分支收到 4001 停止自动重连、长者手动点「说话」仍可重连，切断两个 companion 误用同 code 时的互顶乒乓。
   - 40 秒窗口的定性（2026-12-13 复核为**无串台**）：窗口内旧轨道可能仍在收，但**绝不会发**——8765 的 PeerConnection 是纯接收端：本仓库 `scripts/voice_signaling_service.py` 全文件无 `addTrack`/`addTransceiver`，而该文件正是 `dev.ps1` 段②与 compose 的 `voice-signaling` 服务实际启动的那一份，TTS 下行走 WS 帧（`tts_audio`，由 `_synthesize()` 生成）不走 RTP，旧会话的转写只流向已死的那条信令连接、进不了新会话，**物理上不存在"两边出声"**。"约 40 秒"为成员 4 侧观测值，本仓库无对应超时常量（只有 5s/3s/0.6s 三处），故只登记其观测、不据此推算。媒体停止的三个触发点：平板重连瞬间释放旧轨、ICE consent 失效（约 30s）触发主动回收、顶号后旧 session ≤3s 清。故此项按"仅资源占用"登记，不按越权或串台登记。
   - 证据：`test_voice_signaling_login_replace.py`（重登顶替 / 等待清理 / 异 code 并存 / 重复 login / hangup 收会话 / 断连兜底 / close 幂等 + 并发串行化）、`test_voice_replaced_close.py`（4001 透传、网络断开仍 1011 两条对照，跑真实 server）；平板 4001 语义 Node 桩 8 项、真实进程双客户端 5 项。
   - 仍缺（多进程/多实例部署）：加 `--workers N` 或多副本后，撤销请求落在进程 A、长连接挂在进程 B，A 在自己 `_channels` 里查不到该设备即直接返回，B 无从得知。届时应补进程外机制，二选一：在 WS 上行循环里复核 `current_binding_version`、不一致即断（1008）；或撤销时写 Redis/DB 待关队列，由各实例消费。二者当前均未实现，也未做跨进程联调。**注**：上面的「同设备重登顶号」按 `device_code` 在 8765 侧生效，与 companion 跑几个进程无关，多进程下依然有效；多进程真正缺的只是「撤销但不重登」时 `close_device` 找不到 channel 这条路径。

2. ~~**`0004` 的 `downgrade()` 无 NULL 计数守卫**~~ **【已闭合 2026-12-11】**
   - 现状（已修复）：`migrations/versions/0004_platform_legacy_relax.py` 的 `downgrade()` 在执行四个 `alter_column(... nullable=False)` 之前，先调 `assert_no_nulls(op.get_bind())` 逐列 `SELECT count(*) ... IS NULL`，发现 NULL 即带表名和数量抛 `RuntimeError`，拒绝回退且不改库。离线 `--sql` 模式无活动连接，守卫跳过、由 `scripts/check_downgrade_guards.py` 只读取证。
   - 证据：`src/companion/tests/test_downgrade_guard_0004.py`（假 conn 覆盖四列有 NULL 拒绝、无 NULL 放行、多列报首个）；`alembic check` 无漂移。

3. **跨设备 HTTPS 未实测（本机 HTTPS 已闭合且自动回填）**
   - 已闭合（本机，2026-12-11 补齐）：companion 支持 HTTPS 启动，且**证书文件真实存在才启用**——`_tls_files_ready`（`main.py`）要求 `TLS_CERTFILE`/`TLS_KEYFILE` 成对且有值、两个文件都在盘上，否则退回 HTTP；横幅打印的协议与启动方式同源判定（由同一 `_tls_ready` 判定，见 `main.py` 的 `run()`），不再出现"提示 https、实际起 http"。`scripts/dev.ps1` 段0.7 缺证书时自动签发，段0.7b 把 `.env` 里**空着的** TLS 两行回填为 `deploy/dev-tls/` 下路径（已有自定义值不动、证书不齐全时一行不写）——新成员 clone 后一次 `dev.ps1` 启动即为 HTTPS，无需手工填配置。本地实测：`https://127.0.0.1:8000/docs` 200、`wss://` 带 secure cookie 握手 101、白名单外恶意 Origin 403；`secure=True` 语义保持不变，不靠去掉 secure 绕过。
   - 证书链：`scripts/make_dev_cert.py`（#83，`22f664e` 起）为**本地 CA 签发**——生成 `ca.pem`（根 CA）、`cert.pem`（服务器证书，`issuer=CA ≠ subject`，真实证书链）、`key.pem`；自动枚举本机 IPv4 进 SAN，`--ip <地址>` 可多次追加（替代早期 `DEV_CERT_EXTRA_HOSTS`）。
   - 范围说明（2026-12-11 更新）：当前演示形态是**各成员本机 kiosk web**（`https://127.0.0.1:8000/pad/`），不涉及真机平板或局域网跨设备访问，原"平板装 `ca.pem`"的步骤在本形态下不适用。代码默认值仍为空串（`config.py` 的 `tls_certfile`/`tls_keyfile`），未配证书即退回 HTTP 的兼容行为不变；`SIGNALING_ORIGINS` 默认只含回环源（`config.py` 的 `signaling_origins`），任何人要从其他设备用局域网 IP 访问，必须先把该地址加入白名单，否则 WS 握手 403（`voice/api.py` 的 Origin 校验，精确匹配）。
   - 仍缺（未验证，不作承诺）：跨设备场景（真机平板 / 局域网 IP / 投屏机）访问未实测；`ca.pem` 在 Android/iPad 上的安装、麦克风权限授予、Secure cookie 持久化均无设备侧证据。需要恢复该场景时按此顺序执行：装 `ca.pem` → `make_dev_cert.py --ip <设备可达 IP>` 重签（重签会换 CA，所有设备需重装一次）→ 把该地址加入 `SIGNALING_ORIGINS` → 取证 `wss://` 握手 101 与麦克风授权。这几步只能在设备上做，代码侧无法代替。

4. ~~**原始音频 72 小时自动删除未落地**~~ **【已闭合 2026-12-11】**
   - 落点：`scripts/cleanup_audio.py` 扫描原始音频目录（默认 `var/audio/raw`、可配），按文件 mtime 删除超过 72h 的音频（`.wav/.mp3/.m4a/.ogg/.flac/.pcm/.aac`），只保留结构化摘要与脱敏文本；删除前先向 `var/evidence/audio_cleanup.jsonl` 写审计（相对路径/年龄/字节/动作，不含 elder_id 或音频内容），支持 `--dry-run` / `--once` / 常驻 `--interval-hours`。声纹向量属长期落盘、不在此脚本范围。
   - 定时：`docker-compose.yml` 的 `audio-cleanup` 服务挂载 `var/`，每 24h 跑一轮。
   - 证据：`src/companion/tests/test_audio_cleanup.py`（73h 旧音频被删+审计、71h 保留、dry-run 不删、非音频不碰、空目录静默）；`docker compose config` 校验通过。

5. **声纹候选态全内存，重启 / 多副本即失效（单进程演示可用）**（对应 N-8；与 N-11 未决来电态共用未来方案）
   - 现状（未闭合）：`platform/speaker_state.py` 的 `PendingPromotionStore._items`、`CandidateBook._buckets` 只存在 companion 进程内存（TTL 300s），无 Redis / DB 持久化。单进程、不重启时可用；加 `--workers N` 或多副本后请求落到不同实例会"认不出"彼此的候选，重启后长者需重新下发候选短句。
   - 边界说明：本项属**可用性/一致性**限制，不是越权或隐私泄露——候选 token 只是声纹比对索引，`PendingPromotion` 虽带 `elder_id`，但只在下一个已鉴权 HTTP 请求上经 `platform/authorizer.py` 的 `_promote_pending` 兑现，且校验 `binding_version` 一致性（换绑即作废），**不直接构成授权凭证**；最终 `elder_id` 仍由 `platform/authorizer.py` 的设备—房间—声纹—主动确认四层锚点确定。语音服务只返回 `candidate_token` 与分数（见本文第二节硬规则 3）。
   - 仍缺：单进程演示可用、多副本部署前必须改造。短期按本文如实登记为已知限制；中期把 `_items`/`_buckets` 迁 Redis（带 TTL），与 N-11 `voice/runtime.py` 的 `_pending_calls` 共用一套持久化方案。二者当前均未实现，也未做多副本联调，不写成已闭合。
   - 责任：成员 1（持久化方案）+ 成员 4（声纹业务流程确认）。

---

*本文由成员 1 按 `AGENTS.md` 第九节要求维护；改动本文属"安全说明"高风险对象，需成员 1 与受影响域 Owner 确认后合入。*
