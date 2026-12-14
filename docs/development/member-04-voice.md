# SentryX_颐养 · 成员 4 实时语音与设备接入开发说明

版本 3.0 · 2026-12-08 · 代码基线 `f8b17b5`

> **本次修订（v2 → v3）要点**：语音链路由"自建 sherpa-onnx 常驻进程"改为"接入课堂 Provider 工程作为独立语音服务"。职责不变（仍主责 FR-01），但工作性质从**造零件**变为**接线、调参、取证**。既有 HTTP 契约与事件信封全部保留，只做最小增量。
>
> 配套阅读：《SentryX_颐养_方案A_成员任务修订说明》（决策依据）、《康伴语音能力接入教学指南》（课堂工程操作手册）、《FunASR-2pass协议与断句判定调研》（断句判定）。

## 0. 本次修订变化一览

| 项 | v2（原） | v3（本版） |
| --- | --- | --- |
| 语音进程 | 自建常驻 sherpa-onnx：SenseVoice Small INT8 + Matcha + HiFi-GAN v2 | 全部本仓库：FunASR 容器（`docker-compose.yml` / `Dockerfile.funasr`）+ 自建信令 8765（scripts，edge-tts 合成）+ 自建声纹 8766（`voiceprint_service.py`，CAM++）+ 本仓库平板页 WebRTC；三段启动走本仓库 `scripts/dev.ps1` |
| 唤醒与 VAD | 自建 KWS，后端静音 500 ms | 自建 KWS（在本仓库）+ FunASR 服务端 FSMN VAD 断句（模型在镜像内、`--vad-dir` 配置在本仓库）；**不采用端侧 TEN-VAD**；500 ms 为 PRD 试验目标而非自建代码 |
| 字幕模型 | Zipformer-zh-14M 可选 | 由 FunASR 容器 + 自建 8765 的 `partial` / `final` 直接提供（配置与脚本均在本仓库），不再单独接模型 |
| 与 companion 的关系 | 同机常驻进程，本域代码内直调 | **跨进程**，经 `SpeechPort` 边界通信；不搬源码、不改上游协议 |
| 主要风险 | 装模型、依赖冲突、无人可问 | 联调边界、断句与 `turn_id` 对齐、性能取证 |
| 交付重心 | 把链路做出来 | 把链路测出来（M-02 / M-10 / E27） |

**注意一个容易误解的点**：本次弃用的是"自建 SenseVoice + Matcha + HiFi-GAN 常驻进程"，**不是弃用 sherpa-onnx**。课堂**历史方案**里 sherpa-onnx 曾用于两处：浏览器端 VAD（WASM）与声纹实现（`sherpa_gate.py`）；**本仓库现行交付均不采用**（声纹走自建 8766 的 CAM++ 服务）。**本仓库交付形态不含端侧 TEN-VAD**：平板持续推流、断句由 FunASR 服务端 VAD 负责；`ten-vad.onnx` 与 WASM 只存在于课堂工程，本仓库无运行时依赖（模型台账见 `docs/voice-models.md` §2）。

---

## 1. 本地基线与共同红线

**只需配合 [PRD v1.6](../PRD.md) 阅读。** 本手册以 `D:\Sentry颐养` 的 `feat/day01-contract-scaffold`、`f8b17b5` 为源。新正式入口 `src/companion/main.py` 通过 `create_app(authorizer=..., domain_ports=..., signaling_port=...)` 注入；不要把 `api/v1/`、`schemas/`、`rtc/` 里的历史接口重新挂载。默认入口未装业务提供者，受保护路由缺凭证 401，角色或资源拒绝 403，已获授权但无实现 503。真实测试从 `create_app` 注入独立 Fake，历史 `client` 夹具仅用于旧回归。

共享 `Contract` 拒绝额外字段；`Id` 匹配 `^[A-Za-z0-9_-]{1,64}$`，`Version` 是严格整数 ≥1，`Score` 0–1、排除非有限数。时间必须带时区，瞬时值转 UTC，日历业务 `Asia/Shanghai`。成功 `data/error:null/trace_id`，失败 `data:null/error:{code,message}/trace_id`；`X-Trace-Id` 由服务端回传。列表 `limit=20`（1–100）、`offset=0`，响应 `items/limit/offset/total`，先按授权过滤再计数。PATCH 用 `model_fields_set` 或 `exclude_unset=True` 区分省略与显式 null。

`DomainPort.execute(operation, actor, arguments)` 中的 `body`、`filters` 是验证后的模型，路径字段按原名键入。需要幂等的 `expose()` 路由由 HTTP 读取 `Idempotency-Key`（1–128 字符），在端口参数中键为 `idempotency_key`；真正的查重、锁和事务由业务端口实现。认证、角色、资源校验必须在访问旧回执之前。兼容重复返回原结果，冲突使用 `ContractError(409, "IDEMPOTENCY_CONFLICT", ...)`。不要依赖 ID 前缀、客户端头或模型输出来授予个人权限。

---

## 2. 并行开发与合并

本域自己实现服务、仓储、Mock 和专属测试，跨域只交换 Port、DTO 或固定 fixture，禁止直接写其他域的表。**成员 1 独占** `main.py`、`platform/http.py`、共享模型与端口、配置、CI、Alembic 和契约快照的最终合并；成员 4 负责提议音频事件字段，其他域消费已签收版本。各域自己的 `api.py` 可并行修改，但凡公开 Schema 变化先提独立合同 PR，由提供方与消费者签收，再更新快照。前端 Day04 起按文件短时认领，共建窗口先平板和护工看板，任何人都不持有固定页面。

**v3 归属约定（Day09 校准）**：课堂 `asr` 工程是**历史方案参考，不是本仓库运行时依赖**。现行交付全部在本仓库：FunASR 容器配置、自建 8765 信令与合成、自建 8766 声纹、平板页。下文凡提及"课堂工程"均为历史背景或版本登记叙述；现行实现位置以 §4 责任表与 `docker-compose.yml` 为准。

开工先核对共享基线；若 `dev` 尚未包含 `f8b17b5`，先从这个已发布的功能基线切各自短分支，等基线进入 `dev` 后再合成员 PR。别把历史 `dev` 骨架混进功能提交。小 PR 至少一人评审和 CI 后 squash。公共改动先合兼容契约，域可用 Fake 先交付。测试放在 `src/companion/tests/` 下独属文件（现有 pytest `testpaths`），共享 fixture 变更单独审查。每次提交登记 FR/E 编号、实测或 Mock、设备/版本与候选提交。

Windows 启动基线：进入 `D:\Sentry颐养`，`uv sync --extra dev --locked`，`uv run uvicorn companion.main:app --reload --host 127.0.0.1`。运行 `uv run --extra dev python scripts/export_contracts.py --check`、`uv run --extra dev pytest --cov=companion --cov-fail-under=50`、Ruff 和 mypy。G1–G4 覆盖率 50%，G5 70%；真实库、设备和性能数据另取证。

**运行口径（2026-12-09 修订）**：本仓库自研实现统一 Python 3.12.8（`pyproject.toml` 锁 `>=3.12.8,<3.13`），测试、探针、服务全部在 3.12.8 下运行；课堂 `asr` 工程只作参考，不由我们执行其 Python 3.13 进程。我们负责的启动顺序：FunASR 容器（本仓库 Compose）→ 自建信令 8765 与声纹 8766（本仓库 scripts，3.12.8）→ companion（3.12.8），由 `scripts/dev.ps1` 与 compose 保证。

---

## 3. 本域代码现状及开工顺序

**已有和缺口。** `voice/api.py` 已接入口校验，offer `type=offer`、输出 `type=answer`；ICE 要求 `sdpMid` 或非负整型 `sdpMLineIndex`。实际业务端口必须再校验会话、轮次与设备绑定当前归属。上传接 `file,turn_id,request_id,thread_id`，当前校验 WAV/PCM MIME、非空和 ≤10 MiB，**尚无真实解码、30 秒限制或 16 kHz 重采样**，这些在语音端口实现后才算达到约定。`UploadFile` 入口不会隐式调用对话。WS 先检 Origin 白名单、设备 Cookie 和路径一致性，再授权；应用调用 close 1008 表示拒绝、缺端口为 1013，握手阶段浏览器可能只显示拒绝。旧 `rtc/peer.py` 的回声可作底层材料，**但不得作为正式实现复用**，v3 起正式链路由课堂语音服务承载。

**按顺序实现（v3 修订第 ② 步）。**

1. 写 `DomainPort.execute` 的 `rtc_offer/rtc_ice/rtc_close/upload_audio` 分发和 `SignalingPort.serve()`；会话所有权包含设备和绑定版本，服务端生成新 `session_id`，资源结束关闭。
2. **语音服务独立运行**：按教学指南第二课起 FunASR 容器与课堂语音进程，先在本机用课堂自带页面（`https://127.0.0.1:8765`，web001 ↔ agent001）验证双向呼叫与转写可用，**这一步不改我们任何代码**。验证通过后再写 `voice/` 侧适配，把 SDP/ICE 与音频转发过去。
3. 只把 `final` 送成员 2，`partial` 供字幕；一次录音产生多条 `final` 时按第 7.2 节约定处理。给成员 3 回传 `delivered/accepted/declined/offline/expired/failed`，业务侧按原时钟重试。
4. 跨进程跑 CAMPPlus 候选分数（只给分数与候选）并交给成员 1 决定权限。媒体短句、开麦、首段扬声器开播与唤醒均在指定设备分别取证。

**依赖没就绪时。** 注入成员 1 的设备 `AuthContext` 和 Origin 测试配置，成员 2 的固定 `DialogueOut`，成员 3 的请求样例（`reference_id` 指向提醒或健康事项）。`contracts/events.json` 的五种事件都在合同中，头含 `event_id,event_type,version,occurred_at,trace_id,payload`；停止原因 `interrupted/stopped/timeout`，接听仅 `accepted/declined`。**语音服务未起来时，用固定音频 + 固定 `speech.transcript.v1` 样例驱动全链路**，前端和业务不被阻塞。只改 `voice/`、本域测试及语音实施脚本；事件字段提案交成员 1，切勿改旧 `rtc` 的公开实现来接新功能。

---

## 4. 语音服务形态与六环节归属

```
平板浏览器                  companion（本仓库）                课堂 asr 工程（独立进程）
─────────                  ───────────────────                ──────────────────────────
麦克风 / AudioWorklet  ──▶  /rtc/offer  /rtc/ice   ──代理──▶   信令服务（WebRTC 会话）
端侧 VAD (WASM)        ──▶  /ws/signaling          ──代理──▶   音频接入
                                                              FunASR 容器（ASR，WS）
                                                              Edge-TTS（合成）
                            voice/：SpeechPort 适配 ◀──WS────   CAMPPlus 声纹
                            AuthContext / 会话所有权 / 授权
```

| 环节 | 谁实现 | 本域要做的 |
| --- | --- | --- |
| 1 采集 | 本仓库平板页（getUserMedia + WebRTC Opus 上行） | 平板页接入、麦克风授权失败降级（E02） |
| 2 断句 | FunASR 服务端 FSMN VAD + 2pass 端点（模型在镜像内，配置在本仓库 `docker-compose.yml`） | 调参并留证据：500 ms 为 PRD 试验目标，覆盖慢说/停顿/改口/否定/数字 |
| 3 转文字 | FunASR 容器 + 自建信令 8765（配置与脚本均在本仓库） | 只消费 `final`；`partial` 仅字幕，零写操作（E03 / E21） |
| 4 决策 | 本仓库（成员 2 的 `DialogueGateway`） | 把 `final` 按 `turn_id` 交给成员 2，不重复投递 |
| 5 合成 | 本仓库自建信令 8765（edge-tts 云端合成，脚本在本仓库） | 固定话术与固定提醒可预生成；TTS 故障降级文字（E22） |
| 6 播放 | 本仓库平板页（WebRTC 下行 + VRM 口型） | 播放起止打点、中断、迟到音频丢弃（E23） |

### 断句与唤醒参数实证（Day09 补，容器内取证）

- **断句端点参数位置**：FunASR 镜像内 VAD 模型目录 `damo/speech_fsmn_vad_zh-cn-16k-common-onnx/config.yaml` → `model_conf`：`max_end_silence_time: 800`（尾静音默认 **800ms**）、`max_start_silence_time: 3000`、`speech_to_sil_time_thres: 150`。
- **可调路径**：服务端开关仅 `--vad-dir / --vad-quant / --vad-revision`，**无静音时长开关**；调尾静音须覆盖该 config.yaml（compose 挂载或 Dockerfile COPY 一份仓库自管配置），属配置变更，另开 PR 并附回归。
- **500ms 口径**：PRD 的 500ms 为初始试验**目标**，现行默认 800ms；是否改 500 待 M-02 真机回归裁决，文档不预称已实现。
- **唤醒灵敏度**：自建 KWS `--wake-threshold` 默认 0.25（`voice_signaling_service.py:966`，越低越灵敏）；平板合并窗口 `FINAL_MERGE_MS=700`（`voice.js:18`）。
- **勿混淆**：8765 的"静默 3 秒收尾本轮 ASR 并重开"是会话级恢复逻辑，不是断句端点。

**信令接入两种模式，按此顺序走：**

- **模式 A（Day02 验证用，不改代码）**：平板直连课堂工程自带页面，只验证链路是否可用，不作为交付形态。
- **模式 B（Day03 起交付形态，主选）**：平板仍连 companion 的 `/rtc/offer`、`/rtc/ice`、`/ws/signaling/{device_id}`，由 companion 校验 `AuthContext` 后**代理**到语音服务。理由：E13 要求"撤销绑定后旧会话立即失效"，鉴权必须留在 companion。
- **备选**：companion 签发短效语音 token，平板携带直连语音服务，语音服务回调 companion 校验 session。仅在模式 B 的代理转发出现性能问题（实测 P95 明显劣化）时启用，并需成员 1 签收。

**`call_id` 的归属与流动（与成员 3 对齐，2026-12-08）。** 课堂语音工程按对端标识呼叫（`web001 ↔ agent001`），本身不带业务语义，因此 `call_id` **不进入课堂信令**：它全程在 companion 侧流转，由成员 3 生成，经 `call.requested.v1` 到平板、经 `call.response.v1` 回传、由本域回写 `call.delivery.v1`。代理层只用 `device_id` 找到课堂侧对端标识来转发 SDP/ICE，**不传递、不改写 `call_id`**。这样课堂信令日后升级或替换，都不影响业务去重。

---

## 5. 语音边界契约（`SpeechPort` v1）

### 5.1 与修订说明草案的收敛（重要）

《方案A 成员任务修订说明》第 4 节列了 6 个新事件作草案。落地时按"契约冻结后只做兼容增量"的红线**收敛为 1 个新增事件**，其余复用既有定义，避免两套事件并存：

| 草案 | 落地决定 | 理由 |
| --- | --- | --- |
| `asr.partial.v1` / `asr.final.v1` | **不新增**，复用 `speech.transcript.v1`（`kind` 区分 `partial`/`final`） | 已冻结，字段完全够用 |
| `speech.started.v1` / `speech.ended.v1` | **合并新增** `speech.playback.v1` | M-02 需要播放起止与时长，一个事件足够 |
| `speech.cancelled.v1` | **不新增**，复用 `speech.cancel.v1` | 已冻结 |
| `call.state.v1` | **不新增**，复用 `call.delivery.v1` | 已冻结，状态集一致 |
| `voiceprint.result.v1` | **改为同步接口** `match_speaker(...)` | 声纹是一次请求一次应答，不必事件化 |

### 5.2 新增事件 `speech.playback.v1`（本域提案，成员 1 签收）

方向：语音服务/平板 → companion

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `turn_id` | `Id` | 必须属于当前有效轮次 |
| `session_id` | `Id` | 会话归属，服务端校验 |
| `audio_ref` | string | 音频引用，不落原始音频 |
| `started_at` | `Instant` | 首段实际开始播放（扬声器出声，不是收到音频） |
| `played_ms` | int ≥0 | 实际播放时长 |
| `completed` | bool | 是否播完；被中断为 false |

**打点用途**：与 `speech.transcript.v1` 的 `final` 时间戳、成员 2 的 S2 首句可播时间共同构成 M-02 的分段证据。**首包时间不等于扬声器开播**，报告里必须区分。

**样例（可直接合入 `contracts/events.json` 与 fixtures）**

```json
{
  "event_id": "evt_pb_0001",
  "event_type": "speech.playback.v1",
  "version": 1,
  "occurred_at": "2026-12-08T09:30:14.120+08:00",
  "trace_id": "trace_sp_0001",
  "payload": {
    "turn_id": "sess_0001-3",
    "session_id": "sess_0001",
    "audio_ref": "sp-audio-0001-3",
    "started_at": "2026-12-08T09:30:13.860+08:00",
    "played_ms": 2680,
    "completed": true
  }
}
```

被中断时只有 `completed=false` 与 `played_ms` 变小，其余字段不变。`audio_ref` 是不透明引用，**不得**是可直接下载原始音频的 URL。

### 5.3 声纹标识与存储归属（v3.3 重写，回答成员 1 第 6 问）

**核心结论：语音侧永远不知道 `elder_id`，只用一次性不透明 token 寻址。**

| 环节 | 谁做 | 数据形态 |
| --- | --- | --- |
| 请求比对 | companion | 传入 `candidate_tokens: ["cnd_a7f3...", "cnd_b91c..."]`，由授权层按房间候选生成，**不含 elder_id** |
| 执行比对 | 语音服务 | 只在这些 token 对应的声纹上比对，返回 `{candidate_token, similarity, model_version, reason}` |
| 映射回人 | companion | 用本次会话内的 `token → elder_id` 映射表还原，**该表只存在于 companion 内存与审计日志** |
| 授权判定 | companion（成员 1） | 依据映射后的 elder_id + 绑定关系决定是否放行 |

- `candidate_token` 每次请求重新生成（随机、不可猜、单次会话有效），**不得**复用为长期标识，**不得**等于或可推导出 `elder_id`。
- 语音侧日志只允许出现 token 与分数，**不得**出现 elder_id、姓名、房间号。

**注册与注销的发起方与存储位置**

| 动作 | 发起方 | 存储位置 |
| --- | --- | --- |
| 注册（提取 embedding） | companion 运营后台接口 → 调语音服务 `enroll` | **向量存语音侧本地**（缓存目录，不进业务库）；companion 只存元数据 |
| 比对 | companion → 语音服务 `match_speaker` | 不落盘 |
| 注销 / 退房清理 | companion 事务提交后调语音服务 `delete` | 两侧同时删：语音侧删向量，companion 删元数据 |

**审计链（必须可复现）**

companion 侧记录：`trace_id`、`session_id`、请求时的 token 列表、返回的 `candidate_token` 与 `similarity`、`model_version`、最终判定为哪个 `elder_id`、判定人与时间。凭 `trace_id` 可还原"这次为什么认成这个人"。

> **⚠ 需成员 1 裁决的一处冲突**：PRD 数据模型里 `voiceprints` 表含 `embedding(vector)` 列，但 PRD 第 13 章同时写明"真实提取的测试向量默认采取本地临时方式"。两者冲突。本域建议：`voiceprints` 表**只保留元数据**（`elder_id / model_version / sample_count / created_at / expires_at / status`），`embedding` 列不写入真实向量，仅用于 CI 固定测试向量。真实向量留语音侧本地，按 72 小时上限清理。此项影响迁移与 E27 取证方式，需在 Day02 迁移评审时定。

### 5.4 服务间接口与装配配置（回答成员 1 第 1、4 问）

**鉴权：必须带。** 语音服务只监听回环地址，且要求服务间凭据，不接受任何匿名连接。

请求头固定两个：

```
Authorization: Bearer <SPEECH_INTERNAL_TOKEN>
X-Trace-Id: <当前请求的 trace_id>
```

`X-Trace-Id` 必须透传，否则一次对话在语音侧与 companion 侧的日志串不起来。

**关闭接口（E13 需要）**

```
POST /internal/sessions/{session_id}/close
Authorization: Bearer <SPEECH_INTERNAL_TOKEN>

{"reason": "binding_revoked" | "device_offline" | "logout" | "expired"}

200 {"session_id": "sess_0001", "closed": true, "closed_at": "2026-12-08T09:41:02.310+08:00"}
```

幂等语义：

- **重复调用返回同一结果**（`closed: true`），不报 404、不报 409。理由：这属于补偿重试路径，404 会制造无意义告警。
- `session_id` 从未存在时同样返回 `closed: true`（语义为"目标状态已达成"），并记一条 `not_found` 审计。
- 关闭后该会话的所有 token、未决 turn、待播音频立即失效；晚到的 `final` 与音频按第 7.2 节第 6 条丢弃。

**关键补充（必须实现，否则关闭失败会永久泄漏）**：语音侧每个会话必须有**空闲 TTL**（建议 600 秒）。关闭接口是"加速失效"，不是"唯一保障"。即使 companion 的重试队列丢失，TTL 也会兜底回收。

**装配配置项（可直接写成环境变量）**

| 变量 | 含义 | Day03 实际值 | 备注 |
| --- | --- | --- | --- |
| `SPEECH_BASE_URL` | 语音服务 HTTP 基址 | `ws://127.0.0.1:8765` | 成员 4 Day03 自建信令服务，无单独 HTTP |
| `SPEECH_SIGNALING_URL` | 信令端点 | `ws://127.0.0.1:8765` | 明文 ws + 根路径（无 TLS、无 `/ws` 路径） |
| `SPEECH_INTERNAL_TOKEN` | 服务间凭据 | `dev-token`（`.env.example` 已填） | 留空 = voice 域 fail-closed（应用能起，只是 `/rtc/*` 全部 503、WS close 1013） |
| `SPEECH_CONNECT_TIMEOUT_MS` | 建连超时 | `3000` | 超时视为不可用，非业务失败 |
| `SPEECH_REQUEST_TIMEOUT_MS` | 单次请求超时 | `8000` | 关闭接口用 `2000` |
| `SPEECH_RETRY_MAX` | 重试次数 | `2` | 退避 200 ms / 800 ms，仅幂等接口可重试 |
| `SPEECH_HEALTH_PATH` | 健康检查路径 | `/<待 Day02 确认>` | 若上游无健康端点，留空走探针 |
| `SPEECH_SESSION_TTL_SEC` | 会话空闲回收 | `600` | 必须小于业务会话最长时长 |
| `SPEECH_READY_PROBE_AUDIO` | 就绪探针音频 | `scripts/fixtures/probe_l3_zh_16k.wav` | 公开示例短句，用于 L3 就绪判定 |

**就绪判据（回答第 2 问后半）**

端口通了不等于能干活——模型可能还在加载。按三级判定，`dev.ps1` 只认第三级：

| 级别 | 判据 | 是否可信 |
| --- | --- | --- |
| L1 | TCP 可连 | 否，只说明进程起了 |
| L2 | 健康端点返回 200 | 部分可信，取决于上游实现 |
| **L3** | **发送探针音频，3 秒内收到 `mode=2pass-offline` 且 `text` 非空** | **唯一可信**，证明 VAD + ASR 链路已就绪 |

`dev.ps1` 等待 L3，最长 60 秒，超时即失败退出并打印最后一次探测的错误，不允许"起了就算好"。

**启动命令与三段分工（回答第 2 问前半）**

| 段 | 启动方式 | 归谁 |
| --- | --- | --- |
| ① FunASR 容器 | `docker compose`，compose 里加一个 funasr 服务 | 成员 1 的 `docker-compose.yml` |
| ② 信令/语音上游 | 外部服务，不由本仓库启动（课堂 3.13 进程仅作参考） | 成员 1 在部署阶段提供，或另行立项 |
| ③ companion | `uv run uvicorn companion.main:app --reload` | 成员 1 |

信令/语音上游不归本仓库启动：课堂 `asr` 工程（Python 3.13）仅作协议参考，不进入我们的 `dev.ps1`。
`dev.ps1` 只负责 FunASR 容器（成员 1 的 Compose）与 companion（3.12.8）。若部署阶段需要 8765，
由成员 1 提供外部服务并在 README 记录地址、执行人与时间；需要自建时另立计划并锁定 3.12.8。

`SPEECH_SIGNALING_URL` 的端口与路径以实际提供方为准，不从文档推断。

### 5.5 媒体端点归属与 P95 切段（回答成员 1 第 3 问）

**结论：语音服务是媒体端点，companion 只做信令透传，不终结媒体、不改写 SDP。**

| 问题 | 答案 |
| --- | --- |
| 谁终结 RTC | 语音服务（aiortc peer）。companion 不是 peer，不持有 PeerConnection |
| `/rtc/offer`、`/rtc/ice` 要不要改写 SDP | **不改写**。SDP 含 DTLS 指纹、ICE 凭据与候选，任何改写都会导致协商失败 |
| companion 做什么 | 校验 `AuthContext` → 用 `device_id` 找到对端标识 → **原样转发** `sdp` / `candidate` → 原样回传应答 |
| 业务上下文怎么传 | **带外传递**（query 或 header），**不塞进 SDP** |
| 要不要媒体中转（SFU） | **不做**。一旦中转，companion 进入媒体路径，延迟与 CPU 成本都不可控 |

**对 2 秒 P95 的影响**：媒体不经过 companion，信令只在建连时发生一次。因此 companion 的代理**不进入每轮问答的延迟路径**，P95 只受下列各段影响。

| 段 | 起止 | 归属方 | 记账方式 |
| --- | --- | --- | --- |
| S1 端点判定 | 老人说完 → 收到 offline | 语音服务 | 调研已说明有几百毫秒，不可省 |
| S2 转写上报 | offline → companion 收到事件 | 语音服务 + 进程内 | 内部耗时，记 Trace |
| S3 路由决策 | 收到 final → 决定 direct/S1/S2 | companion | M-01：S1 ≤200 ms |
| S4 回复生成 | 决策完成 → 首句可播文本 | companion | 成员 2 打点 |
| S5 合成首块 | 文本 → TTS 首块 | 语音服务（Edge-TTS 云端） | **含公网往返，波动最大** |
| S6 实际出声 | 首块 → 扬声器发声 | 平板 | 由 `speech.playback.v1` 回传 |
| S7 播放完成 | 出声 → 播完 | 平板 | 同上，`played_ms` |

**记账纪律**：S1–S6 各段独立上报，报告里分别给 P50/P95，**禁止只报总数**。云端合成的 S5 必须同时记录测试时段与网络条件，否则数字不可复比。

---

## 6. 代码生成的 HTTP 与模型清单

以下 4 个 HTTP 操作来自本地 `contracts/openapi.json`。模型表呈现 JSON Schema；跨字段校验另见本域说明。**v3 不修改这些契约**，代理模式下这些路由仍由 companion 提供，语义不变。

| 方法和路径 | `operation_id` | 请求体；路径/查询/Header | 成功响应 |
| --- | --- | --- | --- |
| `POST /api/v1/audio/upload` | `audio_upload_api_v1_audio_upload_post` | Body_audio_upload_api_v1_audio_upload_post；— | Response_AudioOut_ |
| `POST /rtc/ice` | `rtc_ice` | IceIn；— | Response_IceOut_ |
| `POST /rtc/offer` | `rtc_offer` | OfferIn；— | Response_OfferOut_ |
| `DELETE /rtc/session/{session_id}` | `rtc_close` | —；path session_id: string | Response_Closed_ |

| Pydantic 模型 | 当前字段（`?` 表示可省略，`null` 表示允许显式空值） |
| --- | --- |
| `AudioOut` | `confidence?` number / null（≥0.0，≤1.0）；`kind?` final（默认 "final"）；`text` string（最长 1000）；`turn_id` string（有格式校验） |
| `Body_audio_upload_api_v1_audio_upload_post` | `file` binary；`request_id` string（有格式校验）；`thread_id` string（有格式校验）；`turn_id` string（有格式校验） |
| `Candidate` | `candidate` string（最短 1，最长 4096）；`sdpMLineIndex?` integer / null（≥0.0）；`sdpMid?` string / null |
| `Closed` | `closed` boolean；`session_id` string（有格式校验） |
| `IceIn` | `candidate` Candidate；`session_id` string（有格式校验） |
| `IceOut` | `accepted` boolean；`session_id` string（有格式校验） |
| `OfferIn` | `call_id?` string / null（有格式校验）；`sdp` string（最短 1，最长 65536）；`session_id?` string / null（有格式校验）；`type` offer |
| `OfferOut` | `sdp` string；`session_id` string（有格式校验）；`type` answer |
| `Response_AudioOut_` | `data` AudioOut；`error?` null；`trace_id` string（有格式校验） |
| `Response_Closed_` | `data` Closed；`error?` null；`trace_id` string（有格式校验） |
| `Response_IceOut_` | `data` IceOut；`error?` null；`trace_id` string（有格式校验） |
| `Response_OfferOut_` | `data` OfferOut；`error?` null；`trace_id` string（有格式校验） |

`GET /ws/signaling/{device_id}` 独立于 OpenAPI，由 `events.json` 定义。

---

## 7. 本域业务规则与跨域合同

以下是实现任务合同。已注册的字段以上表和本域说明为准，Port 名、内部状态与暂缺实现按任务落地。

### 7.1 RTC、上传和 WS

| 方法或事件 | 入参 → 结果 | 约束 |
| --- | --- | --- |
| `POST /rtc/offer` | `{sdp:string,type:offer,session_id?:Id,call_id?:Id}` → `{session_id:Id,sdp:string,type:answer}` | 初次由服务端生成 `session_id`；已有会话协商、设备及 call_id 都校验当前所有权与时效。通用设备也可建通用会话，不能继承个人权限 |
| `POST /rtc/ice` | `{session_id:Id,candidate:{candidate:string,sdpMid?:string,sdpMLineIndex?:int}}` → `{session_id:Id,accepted:bool}` | `sdpMid` 或 `sdpMLineIndex` 至少一个；未认证 401，无权 403，授权范围内会话已不存在 404，合法字段但协商失败 400 |
| `DELETE /rtc/session/{session_id}` | 授权会话 → `{session_id:Id,closed:bool}` | 关闭释放媒体资源；同一属主重复结束可返回原关闭结果，不能结束他人会话 |
| `POST /api/v1/audio/upload` | `multipart/form-data`，`file`、`turn_id`、`request_id`、`thread_id` → `{turn_id,kind:final,text,confidence}`，`confidence` 可空 | 设备认证和会话归属；本期建议仅 WAV/PCM、≤30 秒、≤10 MiB。服务器解码后归一到 16 kHz 单声道，校验内容和时长；仅转写，不隐式调用对话或产生写入 |
| `GET /ws/signaling/{device_id}` | 同源且已认证设备升级到 WS；消息使用下述信封 | 经短期会话凭证验证，路径中的 ID 不能代替认证。重连重新校验，不恢复已过期或未授权的来电 |

信封 `{event_id:Id,event_type:string,version:int,occurred_at:Instant,trace_id:Id,payload:object}`，当前 `version=1`。发出的事件 ID 在重试时稳定；客户端传来的 `occurred_at` 只作诊断，业务时效以服务端时钟为准。

| 事件及方向 | `payload` | 状态及处置 |
| --- | --- | --- |
| `call.requested.v1` · 成员 3 发布，4 向平板发送 | `{call_id,device_id,purpose,reference_id,expires_at}`；`purpose` 为 `medication` 或 `health` | 单次呼叫按 `call_id` 去重；**业务与工单的去重键是 `reference_id`（提醒实例），不是 `call_id`**。超过 `expires_at` 停止投递、不上屏；离线记录投递原因，不伪造拒服 |
| `call.response.v1` · 平板到 4 | `{call_id,status}`；客户端仅允许 `accepted`、`declined` | 服务端核验设备和呼叫归属，按时效及现有状态裁决。`declined` 是拒接，不是 `refused`。平板须持久化当前 `call_id`，重连后按 `call_id` 幂等，重复收到同一 `call.requested.v1` 不重复弹窗 |
| `call.delivery.v1` · 4 给成员 3 | `{call_id,status,reason?}`；可用 `delivered`、`accepted`、`declined`、`offline`、`expired`、`failed` | 同一状态重放无额外副作用；成员 3 以实例业务时钟决定重试。`CallStatus` 即本组状态，未投递前可为空 |
| `speech.transcript.v1` · 语音进程到应用/平板 | `{turn_id,kind,text,confidence}`；`kind` 为 `partial` 或 `final`，`confidence` 可空 | `partial` 只更新字幕；`final` 只进入当前有效轮次一次，过期或取消结果丢弃 |
| `speech.cancel.v1` · 应用/平板停止当前轮次 | `{turn_id,reason}`；原因 `interrupted`、`stopped` 或 `timeout` | 停止播放器和口型，清理等待中的音频，取消可取消的合成。迟到的任何音频块都不再播放 |
| `speech.playback.v1` · 语音进程到应用（v3 新增） | `{turn_id,session_id,audio_ref,started_at,played_ms,completed}` | 仅在扬声器实际出声时发出；用于 M-02 分段与口型取证。被中断时 `completed=false` |

`CallPublisher.publish(event)` → 投递状态/失败；业务队列适配器面对超时保留原事件 ID。

### 7.2 断句与 `turn_id` 对齐（v3.2 重写，与成员 2 共同约定）

> v3.1 原第 2 条写"多条 final 只处理最后一条"，**该口径已废弃**：按 FunASR 2pass 语义，每条 `2pass-offline` 都是一句语义完整的话，只取最后一条会丢掉中间句（如"我想听越剧"被切成两段时，前半句内容丢失）。以下为重写后的口径。

**（1）"一句说完"的判定规则（唯一依据）**

以 `mode == "2pass-offline"` 且 `text` 非空为准，**不得用 `is_final` 当句末**。

| FunASR 回包 | 语义 | 我们的处理 |
| --- | --- | --- |
| `mode=2pass-offline` 且 `text` 非空 | **一句说完**（服务端 VAD 端点 + 离线整段重解码） | 生成一个 `turn_id`，`kind=final` 上报 |
| `mode=2pass-online` | 当前句草稿，`text` 是**增量** | 语音进程内拼接后，以 `kind=partial` 上报**拼好的整句草稿** |
| `is_final=true`（通常 `text` 为空、无 `mode`） | **输入流结束确认**，不是句子边界 | 记 `stream_end`，不生成 `turn_id`、不触发对话 |
| `is_final=true` 且同时带非空 `2pass-offline` 文本 | 既是一句说完，也是流结束 | 先按句处理，再记 `stream_end` |

**（2）`turn_id` 的生成路径（两条，按录音形态区分）**

| 形态 | 生成时机 | 语音侧携带 | 说明 |
| --- | --- | --- | --- |
| 按键录音 `/api/v1/audio/upload` | companion **请求前**下发 | 原样带回 | companion 预知"这次只有一句"，可提前定名 |
| 连续通话（WS 流） | companion 收到**该句首条 partial 或 offline**（以先到者为准）时分配 | `session_id` + FunASR `index` | 一通电话有多句，companion 事先无法预知句数，不能提前下发。同一句的 `partial` 与 `final` **共用同一个 `turn_id`** |

两条路径生成的 `turn_id` 都**归 companion 所有**，格式 `{session_id}-{seq}`（只用 `-` 或 `_`，满足 `^[A-Za-z0-9_-]{1,64}$`，**不能用冒号**）。语音进程不自行定义 `turn_id` 语义。

**（3）逐句处理，不做"只取最后一条"**

每条 offline 都是一个独立 turn，逐句上报、逐句进入业务。一通电话说三句，就是三个 `turn_id`、三次对话调用。

**（4）切碎后的最小合并（语音侧完成，业务侧无感）**

offline 可能把一句话切碎（"还没吃" → "还没" + "吃"）。语音侧做最小合并后再上报：

> 若离线句文本 **少于 2 个字符**，且与上一条 offline 的间隔 **< 800 ms**，则与上一句合并为一条 `final` 上报；否则立即上报。

- 阈值是初始值，Day03 用实测样本调，调整需留记录。
- 合并只发生在语音侧，业务侧收到的永远是"语义可用的整句"。
- **不做无限缓冲**：超过 800 ms 无后续，按原句立即上报，避免卡住。

**（5）同句重复去重（必须做）**

FunASR 在 flush 时可能把同一句再发一次（同一 `index`）。语音侧按 `index` 去重，同 `index` 的 offline 只上报一次。**重连后 `index` 从 0 重置，去重表必须按 `session_id` 清空**，否则新会话的第一句会被误判为重复。

**（6）取消与超时的竞态**

`speech.cancel.v1` 到达后，该 `turn_id` 进入终止态：晚到的 `final`、音频块、口型帧一律丢弃，不播放、不产生写入。若 `final` 已提交给成员 2 并已发起对话，本域不撤回，改由成员 2 按同一 `turn_id` 的终止态处理。

**（7）事件字段约束（避免踩 `additionalProperties: false`）**

`speech.transcript.v1` 的 payload 在 `contracts/events.json` 中为冻结结构，**只允许** `{turn_id, kind, text, confidence}` 四个字段，额外字段会被 schema 拒绝。因此：

- **`elapsed_ms` 不能放进该事件**；ASR 耗时经语音进程内部消息 + 本域 Trace 上报，供 M-02 打点使用，不进入对外事件；
- 事件里的 `partial.text` 是**已拼接的整句草稿**，不是 delta。

**（8）四类边界样例（Day03 实测验证后回填结论）**

| 类型 | 输入 | 预期行为（待实测确认） | 风险 |
| --- | --- | --- | --- |
| 慢说 | "我——今天——想听——越剧" | 停顿超端点阈值时被切成 2–3 个 offline | 中间句过短被合并，或产生多次对话 |
| 句中停顿 | "我想听，那个，越剧" | "我想听"可能单独成句 | 触发一次无意义回复 |
| 否定词 | "还没吃" | 可能切成"还没"+"吃" | **最高风险**，误确认服药 |
| 数字 | "吃两片降压药""晚上八点" | "两/2""八/8"可能不一致 | 用药剂量解析错误 |

前三类必须有回归用例；否定词一类必须验证"合并后为'还没吃'，且不得被识别为已服"。

### 7.3 实现与红线（v3 重写）

- **语音服务不内嵌**。课堂工程独立进程运行，`companion` 不 import 它的任何模块，不复制其源码；`pyproject.toml` 不新增 ASR/TTS 重依赖（onnxruntime、funasr、edge-tts 等一律留在语音侧）。
- **`audio` extra 仅用于本地基准（2026-12-09 对齐）**：`scripts/bench_audio.py` 使用 sherpa-onnx、soundfile、numpy、psutil；`src/` 主代码 0 处 import。Day05 基准跑完后与成员 1 决定是否摘除，当前保留。
- **不改上游协议**。需要额外字段在我们的适配层做映射，不 fork 课堂工程；确需上游变更时单独记录、单独评审，并同步给成员 1。
- **鉴权留在 companion**。代理模式下，语音服务不接受未携带 companion 会话凭证的连接；离线和重连一律重新校验授权。
- **`partial` 永不触发写操作**。服药确认、健康落库、工单创建只认 `final`。这条出错会直接造成误确认，属本域最高优先级缺陷。
- **迟到音频必须丢弃**。取消后即使推理无法立刻停止，播放端与服务端都要丢弃旧 `turn_id` 的音频块与口型帧。
- **合成文本出网范围受控（v3 新增红线）**。Edge-TTS 为云端服务，回复文本会发往第三方。送进 TTS 的文本不得包含完整健康数值、药品剂量、身份凭证；健康与用药类话术优先使用预生成固定音频。
- **声纹只给分数**。分数、候选、不确定原因回给成员 1，权限由其身份规则决定，语音层不得自行授权。
- **唤醒词「小伴」**：课堂工程是否提供独立唤醒检测（区别于 VAD）须在 Day02 核实。若无，先以按键开启为交付形态，唤醒词列入待办并向负责人报备，不得静默降级。

### 7.4 主动来电口径（与成员 3 对齐，2026-12-08）

本节为 Day06 联调的共同依据，双方按同一组样例并行开发。

**1. `call_id` 的生成权与生命周期**

- `call_id` 由**成员 3 生成**并写入 `call.requested.v1`，本域不生成、不改写。
- 同一提醒实例的 T、T+5、T+10 最多三次呼叫，**每次用独立的 `call_id`**，三次共享同一个 `reference_id`。
- 发送超时或重连需要重发**同一次**呼叫时，沿用原 `call_id`。

**2. 两级去重键，不可混用**

| 层级 | 去重键 | 作用 |
| --- | --- | --- |
| 单次呼叫 | `call_id` | 防止同一次呼叫重复响铃、重复回执 |
| 业务与工单 | `reference_id`（提醒实例） | 保证**每个未确认实例最多一张工单**（E07） |

**用 `call_id` 当工单去重键会直接违反 E07**——三次呼叫会生成三张工单。

**3. 回执复用必须分状态，不能一刀切**

| 该 `call_id` 当前状态 | 重连或重发后的行为 |
| --- | --- |
| 已是终态：`accepted` / `declined` / `expired` / `failed` | 复用原回执，**不重复响铃** |
| 仍在响铃：`delivered`（老人未接听） | **必须重新响铃**，或按 `expires_at` 剩余时长继续；不得静默复用 |

按"有结果就复用"一刀切，会让响铃中的老人因一次网络抖动而丢掉这次提醒——这不是技术细节，是漏服。

**4. 不引入 `call.state.v1`**

统一使用既有的 `call.delivery.v1`，适配层**不做事件名映射**。课堂语音服务内部的呼叫状态名转换只发生在 `voice/` 内部，不跨入事件体系。

**5. 平板侧的容错约定**

- 平板持久化当前 `call_id`；响铃中重连时 WebRTC 会话会重建，页面不得丢失 `call_id`。
- companion 在重连后重发"未决呼叫"，平板按第 3 条状态分流处理。
- 平板不依赖"只收到一次 `call.requested.v1`"，必须按 `call_id` 幂等。

**6. 联调固定样例（双方共用，先进 `contracts/fixtures/`）**

| 样例 ID | 前置状态 | 期望结果 |
| --- | --- | --- |
| `call_offline` | 设备断开，`call.requested.v1` 到达 | 回 `offline`；提醒宽限时间不顺延；不写 `refused` |
| `call_decline` | 平板点拒接 | 回 `declined`；不写 `refused`；不立即建工单 |
| `call_expired` | 超过 `expires_at` 才投递 | 停止投递，回 `expired`，不上屏 |
| `call_replay_terminal` | 已 `accepted` 后重放同一 `call_id` | 复用原回执，不重复响铃 |
| `call_replay_ringing` | 响铃中重连，同一 `call_id` | 重新响铃或按剩余时长继续，不得静默复用 |
| `call_three_attempts` | T/T+5/T+10 三次均未确认 | 产生 3 个 `call_id`、1 个 `reference_id`、**1 张工单** |

### 7.5 与成员 2 的 turn 对齐冻结结论（2026-12-08）

成员 2 提出的 6 点，逐条结论如下。**第 1、2、6 点需调整，其余同意。**

| # | 成员 2 的提法 | 结论 | 调整说明 |
| --- | --- | --- | --- |
| 1 | `asr.final.v1` 一条 = 一个 `turn_id` = 一次 `POST /api/v1/dialogues`；`partial` 只字幕、不写操作 | **需调整事件名** | 事件名不是 `asr.final.v1`，是冻结的 **`speech.transcript.v1`**（`kind=final`）。`asr.final.v1` / `asr.partial.v1` 是已废弃草案，**不要写进 fixtures**。语义部分同意 |
| 2 | `turn_id` 由 companion 生成后随 SpeechPort 请求下发，语音进程原样带回 | **需调整适用形态** | 按键录音成立；连续通话下 companion 无法预知句数，改为"收到该句首条 partial 或 offline 时分配"，语音侧用 `session_id` + `index` 寻址，`turn_id` 仍归 companion 所有 |
| 3 | 多条 final 只处理最后一条完整语义，前序标 `superseded` | **需调整** | 该口径会丢弃中间句，已废弃。改为**逐句处理**：每条 offline 是独立 turn，逐句上报。防切碎改由语音侧"最小合并"规则承担（第 7.2 节第 4 条） |
| 4 | 同一 `turn_id` 的 `speech.cancelled.v1` 到达后，晚到 final 与音频丢弃 | **同意，修正事件名** | 事件名是 **`speech.cancel.v1`**（不带 ed）。若 final 已提交且已发起对话，本域不撤回，由你按该 `turn_id` 终止态处理 |
| 5 | 断句以哪条规则判定？四类边界样例 | **同意提供，含一处澄清** | 判定规则是 `mode == "2pass-offline"` 且 `text` 非空，**不是 `is_final`**。四类样例见第 7.2 节第 8 条，结论待 Day03 实测回填 |
| 6 | 要一份含 `turn_id / text / confidence / elapsed_ms` 的 JSON 样例 | **需调整** | 契约只允许 `{turn_id, kind, text, confidence}` 四个字段（`additionalProperties: false`），**`elapsed_ms` 无法放入**。耗时走 Trace 供 M-02 使用。样例见下 |

**JSON 样例（可直接进 `contracts/fixtures/`）**

同句草稿（partial）：

```json
{
  "event_id": "evt_sp_0001",
  "event_type": "speech.transcript.v1",
  "version": 1,
  "occurred_at": "2026-12-08T09:30:11.900+08:00",
  "trace_id": "trace_sp_0001",
  "payload": {
    "turn_id": "sess_0001-3",
    "kind": "partial",
    "text": "我还没",
    "confidence": null
  }
}
```

同句定稿（final），与上一条**共用同一 `turn_id`**：

```json
{
  "event_id": "evt_sp_0002",
  "event_type": "speech.transcript.v1",
  "version": 1,
  "occurred_at": "2026-12-08T09:30:12.480+08:00",
  "trace_id": "trace_sp_0001",
  "payload": {
    "turn_id": "sess_0001-3",
    "kind": "final",
    "text": "我还没吃药。",
    "confidence": 0.92
  }
}
```

要点：

- `partial.text` 是**已拼接的整句草稿**，不是 delta；`final.text` 是该句离线整段重解码结果，带标点；
- 同一句的 `partial` 与 `final` 共用 `turn_id`，业务侧据此可把字幕与正文对上；
- `turn_id` 形如 `{session_id}-{seq}`，只含 `[A-Za-z0-9_-]`，**不含冒号**；
- `confidence` 为 `null` 表示未提供，不得用 0 冒充"低置信"。

**给成员 2 的 fixtures 建议命名**：`speech.transcript.partial.v1.json`、`speech.transcript.final.v1.json`，放在 `contracts/fixtures/`，与本域共用。事件名不要写成 `asr.final.v1`。

### 7.6 Day02 课堂源码核实结论（2026-12-08）

- **信令标识**：课堂按设备 UID 呼叫；`signaling.py` 中 `call_id`、`custom`、`metadata` 均为 0 次，`uid` 77 次。`call_id` 由 companion 持有，Day03 代理层维护 `device_id → UID` 映射，不向课堂协议塞自定义字段。
- **端口**：FunASR 10096（宿主，wss）、信令 8765（wss）、网页 18765（http）、Redis 6379；与 `companion-redis` 冲突时用 `REDIS_PORT=6380`。
- **唤醒**：无独立 KWS；前端 VAD 触发后送 3 秒 16 kHz 单声道 PCM，校验通过即自动 invite `agent001`（`signaling.py:1044`）。E01「喊小伴」口径需同步改为“直接说话触发”。
- **鉴权**：课堂用设备级 token（Redis `kb:token:{device_id}`，原生 TTL），不是 HTTP Bearer；服务间鉴权由 companion 代理层补。
- **置信度**：本镜像 `confidence` 恒为 `0.0`（接口文档 421 行），不得用于低置信兜底或自动工单。
- **版本**：课堂工程 `5184adb`，工作区含 4 个修改 + 8 个未跟踪文件；实际运行版本以本机副本为准。

---

## 8. 交付目标和负责范围

负责 `src/companion/voice/` 中语音服务接入、RTC/WS 信令代理、`SpeechPort` 适配、`CallPublisher` 投递，以及跨进程的 CAMPPlus 声纹接入。主责 FR-01，配合 FR-03 主动来电与 FR-06 候选核验。

**v3 的交付重心前移**：不再是"把语音链路造出来"，而是"**把语音链路测出来**"。最终交付四份可复算的证据：

1. 指定设备上真实语音问答的完整链路记录（E01）；
2. M-02 分段延迟表与 M-10 唤醒表（分开取证，不混算）；
3. E27 三档声纹验证表（0.80 / 0.85 / 0.90，含分子分母与选档理由）；
4. 故障降级矩阵实测记录（E02 / E03 / E21–E23）。

前端由五人共建，本人提供客户端合同与设备联调。

---

## 9. Day01 对外合同与版本清单

Day01 契约已于 `f8b17b5` 冻结，v3 只改第 5 行的版本登记内容，其余合同继续有效。样例与版本登记按 Day01 核验计划补齐后，Day01 才算关闭。

| 合同 | 提交内容 | 依赖与替代 |
| --- | --- | --- |
| RTC / WS 与音频接口 | `/rtc/offer`、`/rtc/ice`、`/rtc/session/{session_id}`、`/ws/signaling/{device_id}` 及 `/api/v1/audio/upload` 按 PRD 附录 C；规定会话生命周期、短效授权、掉线及清理 | 成员 1 提供服务端身份和会话授权；Day02 用设备身份 Mock 把 RTC 回声及结束先跑通 |
| 语音内部合同 | 归一到 16 kHz 单声道识别输入，一切结果关联 `turn_id`，区分 `partial` 与 `final`，停止及取消后的音频不得串入新轮次 | 成员 2 的 `DialogueGateway` 只消费当前轮的最终转写；成员 5 可用固定音频替代联调 |
| `CallPublisher` 与 `call.requested.v1` | 公共事件信封与 `call_id`、`device_id`、`purpose`、`reference_id`、`expires_at`；定义连接、拒接、离线、过期和重放的结果 | 成员 3 按实例决定重试和业务去重；本域只处理传输结果与会话关联，不改变提醒业务状态 |
| CAMPPlus 候选 | 输入经成员 1 校验的房间候选与获准测试录音，输出候选、相似度、权重版本和不确定原因 | 权限由成员 1 的身份规则决定。固定向量供 CI 分支测试，与 E27 实测分开 |
| **版本及样本登记（v3 替换）** | 课堂 `asr` 工程版本（commit 或发布日期）、FunASR 镜像与 ASR 模型只读层（路线 A）、Edge-TTS 服务可用性与条款、CAMPPlus ONNX 权重与校验值、Python 3.12.8 运行时、音频参数（16 kHz 单声道 PCM16） | 云 TTS 为当前默认，本地合成作隐私模式备选；ASR 模型随镜像层，声纹模型随外部语音服务目录；模型与镜像缓存不提交 Git |

---

## 10. 实现要求

1. **语音进程边界固定（v3 修订）。** 课堂语音进程启动时准备 ASR、TTS、VAD 与声纹能力；FastAPI 持有会话、权限、路由与信令代理。进程内外接口在 Day03 前以 `SpeechPort` v1 固化，真实实现与 Mock 保持同一合同。运行参数可配置，按指定设备同负载结果冻结，避免每轮重新加载模型。
2. **准确断句优先。** 先以 500 ms 静音起测，加入慢说、句中停顿、改口、否定和数字。最终转写驱动业务；`partial` 只供字幕。部分结果不产生服药确认或其它写操作；含糊服药结果按第 7.2 节交成员 2、3 澄清。语音侧的情绪或声音事件标签不能用于姓名确认、健康分级或自动工单。
3. **能出声、能中止、能解释故障。** 动态回复由 Edge-TTS 逐句合成，固定话术和固定提醒预生成。切换轮次时取消可取消的合成，丢弃过时音频与口型帧。失去字幕不影响默认识别；失去主 ASR 切文字或按钮；失去 TTS 保留文字或固定提示。设备重连重新核验授权并清理旧会话。云端 TTS 不可用视为常态故障路径，必须有可用降级，不得白屏（E22）。
4. **主动来电按两级键关联（v3.1 修订）。** `call_id` 由成员 3 生成并写入事件，本域只负责传输与结果回写，不得另行生成。**单次呼叫按 `call_id` 去重，业务与工单按 `reference_id` 去重**，两者不可混用（第 7.4 节）。回执复用分状态：终态复用不重复响铃，响铃中重连必须重新响铃。超过 `expires_at` 停止投递。设备离线回传投递状态，不能写成长者拒绝或服药确认。保证清理关闭的 PeerConnection 与过时来电。身份冲突、模型不可用或低置信退通用模式。
5. **实测从人的听感算。** M-02 起点为问题说完，终点为平板扬声器首段有效答案；记录 VAD、ASR final、路由、S2 首句可播文本、TTS 首块与**实际播放**（`speech.playback.v1`）。至少 60 轮完整问答，其中直接与复杂各至少 20 轮，报整体及分组 P95，失败及超时不从统计中删掉。M-10 单测至少 20 次真实唤醒，1.5 秒单列体验目标。E27 同一批获准样本用 0.80/0.85/0.90 三档，注册与验证录音分开；记录同人、异人试验数、误识与拒识分子分母及选档理由。云端合成的首包受网络影响，须记录测试时段与网络条件。

---

## 11. Day01–Day10 开发安排

| 日期 | 动手做什么 | 当天交付与通过标准 |
| --- | --- | --- |
| **Day01**（契约已冻结，样例与登记待补） | 冻结语音、来电、轮次、状态与声纹契约 | `f8b17b5` 已冻结信封与字段；固定 `partial/final`、离线、取消样例与版本登记按 `Day01 核验与补漏计划` 补齐 |
| **Day02 · G1** | ① 按教学指南第二课起 FunASR 容器与课堂语音进程，用自带页面完成双向呼叫；② 记录环境、镜像、模型与版本清单；③ 核实唤醒词是否独立可用；④ **确认课堂信令的呼叫标识方式**（按对端标识还是可携带自定义字段），结论写入代理层设计 | 课堂工程本机可复跑（截图 + 启动步骤）；版本清单含来源与校验；对端标识方式有书面结论；companion 侧 Mock 可让 `pytest` 过 50% 门禁 |
| **Day03** | 写 `SpeechPort` v1 提案交成员 1 签收；切代理模式：平板 → companion `/rtc/offer` → 语音服务；按第 7.2 节第 8 条实测四类边界样例（慢说、句中停顿、否定词、数字），校准 800 ms 合并阈值 | 契约已签收；平板能收音并拿到 `final`；`partial` 对业务零副作用；四类样例结论回填第 7.2 节；"还没吃"不被识别为已服 |
| **Day04** | 跨进程接通 CAMPPlus 注册、比对与回退；平板完成一次端到端问答；参加全员共建 | 注册与验证短句分离；低置信不解锁个人数据；一次真实问答录像 |
| **Day05 · G2** | 打点与测量：VAD → ASR final → 路由 → S2 首句 → TTS 首块 → 实际播放；跑 20 次取 P50/P95；验证插话与迟到音频丢弃 | 延迟基线表出表；首包与扬声器开播分开记录；中断用例通过 |
| **Day06** | 与成员 3 联调来电：按第 7.4 节六个样例逐一跑——离线、拒接、过期、终态重放、响铃中重连、三次未确认 | 同一 `call_id` 不重复响铃（终态复用、响铃中重响两种都验）；`offline`/`declined` 不写成 `refused`；三个 `call_id` 只生成**一张**工单；重连重建授权 |
| **Day07 · G3** | 真机接收提醒、播放、收口头确认；演练设备离线与重连 | E06/E07 的语音与来电证据；工单由成员 3 实际生成；记录事件时间与故障模式 |
| **Day08** | 对获准样本跑三档真实声纹，测试唯一候选、低置信、冲突、重叠语音与换绑 | E27 表含模型、样本数、分子分母、指标、阈值理由与回退；真实向量仅临时本地使用 |
| **Day09 · G4** | 指定设备采集 ≥60 轮问答与单独 ≥20 次唤醒；跑 E02/E03/E21–E23 降级、插话与迟到音频 | 报整体、直接、复杂 P95，列失败/超时与预热状态；M-02 与 M-10 分开取证 |
| **Day10 · G5** | 演示真实问答与来电，核对设备、声音与候选提交，交最终报告 | M-02 问答 P95 ≤2 秒；M-10 独立提交；失败时如实说明慢段与样本 |

---

## 12. 已确认口径与执行验证项

本节在 v3.1 更新：原"待裁决"事项已按《方案A 成员任务修订说明》第 2 节变更总览确认，拆为「已定口径」与「本域执行验证」两类，不再挂起等待裁决。

### 12.1 已定口径（可直接执行，无需再上报）

| 事项 | 已定口径 | 依据 |
| --- | --- | --- |
| Edge-TTS 云端合成、文本出网 | **接受出网**，但必须：① 登记出网文本范围；② 健康数值、药品剂量、身份凭证不得进入合成文本；③ 健康与用药类话术优先使用预生成固定音频；④ 文档中标注"演示为云端合成，本地合成作隐私模式备选" | 变更总览第 5 行同一口径（日报语音若走 Edge-TTS 需登记出网范围），推广至本域 |
| `call_id` 生成权 | 由**成员 3 生成**并写入事件；本域只负责传输与结果回写，不得另行生成 | 变更总览第 3 行 |
| 鉴权归属 | 留在 companion；语音服务不接受未携带 companion 会话凭证的连接 | 变更总览第 1 行（成员 1 装配与授权） |
| 声纹权限 | 只返回分数、候选与不确定原因，不返回可授权凭证 | 变更总览第 1 行（成员 1 定权限） |
| 前端形态 | 平板页面与 viseme 口型仍按 Day04–Day05 全员共建，本域提供客户端合同 | 变更总览第 4 行 |

### 12.2 本域执行验证项（成员 4 自测，按日期出证据，不需裁决）

| 事项 | 影响 | 验证方式 | 截止 |
| --- | --- | --- | --- |
| 统一 Python 3.12.8 | 避免双环境导致新同学起不来 | 全仓库一套 venv；课堂工程进程不由我们执行 | Day02（已完成） |
| 代理模式引入额外一跳 | 理论上增加延迟，可能影响 P95 | Day05 实测对比直连与代理两种模式的端到端耗时；劣化明显才启用短效 token 直连备选，此时需成员 1 签收 | Day05 |
| 唤醒词是否独立可用 | 若无 KWS，E01 的"喊一声"形态无法交付 | Day02 跑通课堂工程时核实；若无则先按键开启为交付形态，并在 G1 检查点报备，不静默降级 | Day02 |
| 课堂信令是否可携带自定义字段 | 决定代理层是否需要维护 `device_id → 对端标识` 映射表 | Day02 跑通时确认呼叫标识方式并书面记录。即使不可携带自定义字段也不影响契约，因为 `call_id` 本来就不进课堂信令，映射表留在 companion | Day02 |
| 断句判定与 `turn_id` 对齐 | 半句进业务会造成误确认服药 | 按第 7.2 节约定；"还没吃"被切分用例进本域测试集 | Day03 |
| 课堂工程后续更新 | 上游变动可能破坏适配 | 记录使用版本；上游升级单独评审，不随功能 PR 顺手升 | 全程 |

### 12.3 与成员 1 的对齐进度（截至 2026-12-08 18:00）

| 事项 | 状态 |
| --- | --- |
| `speech.playback.v1` 字段与样例 | **已提供**（第 5.2 节），成员 1 直接合入 `contracts/events.json`，签收前本域用固定 fixture 自测 |
| 关闭接口签名与幂等语义 | **已提供**（第 5.4 节），含 TTL 兜底要求 |
| 装配配置项与就绪判据 | **已提供**（第 5.4 节），端口与路径待 Day02 实测填入 |
| 媒体端点归属 | **已定**（第 5.5 节）：语音服务终结媒体，companion 只透传信令、不改写 SDP |
| 声纹 token 方案与存储归属 | **已提供**（第 5.3 节）；`voiceprints.embedding` 列与 PRD 13 章的冲突需成员 1 在 Day02 迁移评审时裁决 |
| `call_id` 不进课堂信令 | 已定（第 4 节），成员 1 的装配无需处理 |

---

## 13. 联调、提交与最后交接

- 建议分支：`feat/voice-port-adapter`、`feat/voice-signaling-proxy`、`feat/voice-playback-metrics`、`feat/voice-cam-verification`。短 PR 按同伴评审、CI 与 squash 规则合入。跨真实设备与 Mock 的日志包含运行模式、版本和遮罩后的关联标识。
- 提交信息登记 FR/E 编号，并注明"真实语音服务 / Mock 样例 / 课堂工程版本"三者中的哪一种。
- 最终交付：运行配置与校验清单、语音时序表、M-02/M-10 报告、E27 阈值表、RTC/WS 会话及 E01–E03/E21–E23 证据、版本清单（含课堂工程 commit、FunASR 镜像、CAMPPlus 权重、Edge-TTS 条款）。音频样本按授权使用，临时录音遵守 PRD 72 小时上限，报告保留统计而非原声。

---

## 14. Day03 遗留问题（转入 Day04）

| # | 遗留项 | 现状 | Day04 处理 |
| --- | --- | --- | --- |
| L1 | AC7 证据 PR 未合入 `dev` | 本地 `fix/day03-closeout` 已携带 `ac7-segmentation-evidence.md` | 由成员 4 合入或与 Day04 首个 PR 一并提交 |
| L2 | 平板局域网 HTTPS 未执行 | 计划 v1.1 待审核；Android 可优先 `adb reverse`，iPad 走 mkcert + 8443 | 审核后执行 H1–H9，并回填证据 |
| L3 | 前端 partial/final 断句 | 已在本地修复：partial 按 `turn_id` 累积，final 700 ms 合并；尚未真机验证 | Day04 真机复验，并确认 700 ms 窗口不引入明显延迟 |
| L4 | `dist` 不自动重建 | `build_pad.py` 可重建；`dev.ps1` 未内置 | 建议把重建写入启动脚本，归成员 1 签收 |
| L5 | 8000 默认语音关闭 | `.env` 无 `SPEECH_INTERNAL_TOKEN`；`dev.ps1` 启动时 `/rtc/*` 503 | 决定是否在 `.env.example` 标注演示 token，或统一走 8443 |
| L6 | 8765 暴露面 | Compose 映射 `0.0.0.0:8765` | 请成员 1 评估改 `127.0.0.1:8765:8765`，或文档注明演示偏差 |
| L7 | TTS / 语音播报缺失 | **已接**：8765 用 edge-tts 合成 mp3（按文本哈希缓存、数字脱敏后出网），平板 `<audio>` 播放后上报 `speech.playback.v1`；1.8 s 无音频或 `tts_error` 自动回退浏览器本地合成 | 音色/语速进配置项；容器内缓存目录建议挂卷（Compose 由成员 1 维护） |
| L8 | AC7 800 ms 结论 | **已修**：8765 改为上报整句 `partial`、按句标识去重、`<2` 字且 `<800 ms` 的碎片并入上一句；AC7 12/12 复跑通过，final 未变 | 残余：先长后短的切分仍由前端 700 ms 窗口兜底，Day04 真机复验 |
| L9 | `/audio/upload` 仍 503 | 按 Day03 边界设计 | Day04 决定是否做 multipart ASR 兜底 |
