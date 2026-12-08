# SentryX_颐养 · 成员 4 实时语音与设备接入开发说明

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

**已有和缺口。** `voice/api.py` 已接入口校验，offer `type=offer`、输出 `type=answer`；ICE 要求 `sdpMid` 或非负整型 `sdpMLineIndex`。实际业务端口必须再校验会话、轮次与设备绑定当前归属。上传接 `file,turn_id,request_id,thread_id`，当前校验 WAV/PCM MIME、非空和 ≤10 MiB，**尚无真实解码、30 秒限制或 16 kHz 重采样**，这些在语音端口实现后才算达到约定。`UploadFile` 入口不会隐式调用对话。WS 先检 Origin 白名单、设备 Cookie 和路径一致性，再授权；应用调用 close 1008 表示拒绝、缺端口为 1013，握手阶段浏览器可能只显示拒绝。旧 `rtc/peer.py` 的回声可作底层材料，不能复用旧的无认证 ICE/关闭路由。

**按顺序实现。** ① 写 `DomainPort.execute` 的 `rtc_offer/rtc_ice/rtc_close/upload_audio` 分发和 `SignalingPort.serve()`；会话所有权包含设备和绑定版本，服务端生成新 `session_id`，资源结束关闭。② 固定点样例先连回声，再把真实音频与 ASR 处理限定在独立常驻进程；默认 SenseVoice Small INT8 与 Matcha + HiFi-GAN v2；JSON 转写通过 `turn_id` 防取消后串播。③ 只把 `final` 送成员 2，`partial` 供字幕；给成员 3 回传 `delivered/accepted/declined/offline/expired/failed`，业务侧按原时钟重试。④ 独立跑 CAM++ 候选分数并交给成员 1 决定权限。媒体短句、开麦、首段扬声器开播与 KWS 均在指定设备分别取证。

**依赖没就绪时。** 注入成员 1 的设备 `AuthContext` 和 Origin 测试配置，成员 2 的固定 `DialogueOut`，成员 3 的请求样例（`reference_id` 指向提醒或健康事项）。`contracts/events.json` 的五种事件都在合同中，头含 `event_id,event_type,version,occurred_at,trace_id,payload`；停止原因 `interrupted/stopped/timeout`，接听仅 `accepted/declined`。`scripts/bench_audio.py --skip-download` 有缓存才可离线跑，组件数字不是 M-02。只改 `voice/`、本域测试及语音实施脚本；事件字段提案交成员 1，切勿改旧 `rtc` 的公开实现来接新功能。

## 代码生成的 HTTP 与模型清单

以下 4 个 HTTP 操作来自本地 `contracts/openapi.json`。模型表呈现 JSON Schema；跨字段校验另见本域说明。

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

## 本域业务规则与跨域合同

以下是实现任务合同。已注册的字段以上表和本域说明为准，Port 名、内部状态与暂缺实现按任务落地。

### 6.1 RTC、上传和 WS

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
| `call.requested.v1` · 成员 3 发布，4 向平板发送 | `{call_id,device_id,purpose,reference_id,expires_at}`；`purpose` 为 `medication` 或 `health` | 按 `call_id` 去重并关联实例。过期不上屏；离线记录投递原因，不伪造拒服 |
| `call.response.v1` · 平板到 4 | `{call_id,status}`；客户端仅允许 `accepted`、`declined` | 服务端核验设备和呼叫归属，按时效及现有状态裁决。`declined` 是拒接，不是 `refused` |
| `call.delivery.v1` · 4 给成员 3 | `{call_id,status,reason?}`；可用 `delivered`、`accepted`、`declined`、`offline`、`expired`、`failed` | 同一状态重放无额外副作用；成员 3 以实例业务时钟决定重试。`CallStatus` 即本组状态，未投递前可为空 |
| `speech.transcript.v1` · 语音进程到应用/平板 | `{turn_id,kind,text,confidence}`；`kind` 为 `partial` 或 `final`，`confidence` 可空 | `partial` 只更新字幕；`final` 只进入当前有效轮次一次，过期或取消结果丢弃 |
| `speech.cancel.v1` · 应用/平板停止当前轮次 | `{turn_id,reason}`；原因 `interrupted`、`stopped` 或 `timeout` | 停止播放器和口型，清理等待中的音频，取消可取消的合成。迟到的任何音频块都不再播放 |

`CallPublisher.publish(event)` → 投递状态/失败；业务队列适配器面对超时保留原事件 ID。声纹入口建议 `match_speaker(room_id, candidate_ids, audio_ref)` → `{candidate_id,similarity,model_version,reason}`；前三个身份结果字段中候选与相似度可为空。房间候选从成员 1 的授权层取得，成员 4 不返回可直接授权的凭证。

### 6.2 实现与红线

- FastAPI 持有会话与业务边界；同机常驻 `sherpa-onnx` 语音进程从配置加载 SenseVoice Small INT8 和 Matcha + HiFi-GAN v2。独立检测唤醒词「小伴」，VAD 静音先按 500 ms 试跑并用慢说、停顿、否定词与数字调整。Zipformer-zh-14M 可选做字幕，SenseVoice 最终转写驱动业务。固定提示可预生成；TTS 不可用显示文字，ASR 不可用可用文字/按钮。
- 语音 HTTP 请求和 WS 帧必须验证会话；服务端保持当前 `turn_id`。音频块在语音进程与应用边界也带 `turn_id`；即使取消无法立刻停推理，播放端和服务端也要丢弃旧块。云 ASR/TTS 是课程获准备选，只使用批准的音频及文本；不同配置的结果分开报告。
- Day04 跑通本地 CAM++ 注册、比对、回退。真实测试短句需许可，注册及验证录音分开，固定向量只用于 CI 分支测试；真实向量默认本地临时使用。初始阈值 0.85，Day08 以同一批数据对 0.80/0.85/0.90 计算同人拒识、异人误识的分子与分母，记录假匹配、冲突与通用模式表现。声纹分数不直接授予权限。
- 指定设备上完整问答 ≥60 轮，直接路由和复杂问答各至少 20 轮；从问题结束至有效回答实际开播，P95 ≤2 秒，失败与超时计入。另测唤醒 ≥20 次，1.5 秒单列目标。对端提供首句可播时间，TTS 回调是阶段数据。保留配置、测速环境、设备、批次及模型版本。E01–E03、E06/E07、E12/E13、E21–E23、E27 是主回归范围。

## 个人执行计划与交付

## 交付目标和负责范围

负责 `src/companion/voice/` 中 WebRTC、WS、语音进程、唤醒、ASR/TTS、`CallPublisher` 和 CAM++ 接入。主责 FR-01，配合 FR-03 主动来电与 FR-06 候选核验。最终交付指定设备上真实语音问答、唤醒、打断、重连、故障降级和三档声纹验证表。前端由五人共建，本人提供客户端合同和设备联调。

## Day01 对外合同与版本清单

| 合同 | 提交内容 | 依赖与替代 |
| --- | --- | --- |
| RTC / WS 与音频接口 | `/rtc/offer`、`/rtc/ice`、`/rtc/session/{session_id}`、`/ws/signaling/{device_id}` 及 `/api/v1/audio/upload` 按 PRD 附录 C；规定会话生命周期、短效授权、掉线及清理 | 成员 1 提供服务端身份和会话授权；Day02 用设备身份 Mock 把 RTC 回声及结束先跑通 |
| 语音内部合同 | 归一到 16 kHz 单声道识别输入，一切结果关联 `turn_id`，区分 `partial` 与 `final`，停止及取消后的音频不得串入新轮次 | 成员 2 的 `DialogueGateway` 只消费当前轮的最终转写；成员 5 可用固定音频替代联调，不依赖真实 TTS 完成家属页面业务 |
| `CallPublisher` 与 `call.requested.v1` | 公共事件信封与 `call_id`、`device_id`、`purpose`、`reference_id`、`expires_at`；定义连接、拒接、离线、过期和重放的结果 | 成员 3 按实例决定重试和业务去重；成员 4 处理传输结果与会话关联，不在语音层改变提醒业务状态 |
| CAM++ 候选 | 输入经成员 1 校验的房间候选与获准测试录音，输出候选、相似度、权重版本和不确定原因 | 权限仍由成员 1 的身份规则决定。固定向量供 CI 分支测试，与 E27 实测分开 |
| 版本及样本登记 | sherpa-onnx、SenseVoice Small INT8、`matcha-icefall-zh-baker`、`hifigan_v2`、CAM++ 以及需要时的 Zipformer，记录权重版本、校验值、文本前端和数据条款 | 课程云 ASR/TTS 仅为获准备选。模型资源缓存不提交 Git；Baker 训练数据的非商业条款记录入版本清单 |

## 实现要求

1. **语音进程固定边界。** 同机常驻进程启动时准备 ASR、TTS 和唤醒能力；FastAPI 持有会话、权限、路由和媒体信令。约定 Day01 进程内外接口，实际/Mock 保持同一合同。运行参数可配置，4 线程是附件实测设备的起点，按指定设备同负载结果冻结，避免每轮重新加载。
2. **准确断句优先。** 先以 `500 ms` 静音起测，加入慢说、断句、改口、否定和数字。默认由 SenseVoice 给最终转写；可选 Zipformer 只供字幕。部分结果不产生服药确认或其它写操作，含糊服药结果由成员 2、3 按约定澄清。SenseVoice 事件和情绪不能用于姓名确认、健康分级或自动工单。
3. **能出声、能中止、能解释故障。** 动态回复用 Matcha + HiFi-GAN v2 逐句播报，固定话术和固定提醒可预生成。切换轮次时取消能取消的合成并丢弃过时音频和口型。失去字幕模型不影响默认分段识别；失去主 ASR 切文字或按钮，失去 TTS 保留文字或固定提示。设备重连重新核验授权并清理旧会话。
4. **主动来电按标识关联。** `call_id` 去重，校验设备与时效。设备离线回传投递状态，不能写成长者拒绝或服药确认。保证清理关闭的 PeerConnection 与过时来电。身份冲突、模型不可用或低置信退通用模式，语音候选不能直接授予个人权限。
5. **实测从人的听感算。** M-02 起点为问题说完，终点为平板扬声器首段有效答案；记录 VAD、ASR、路由、S2 首句可播文本、TTS 首块与播放时间。至少 60 轮完整问答，其中直接和复杂各至少 20 轮，报整体及分组 P95，失败及超时不从统计中删掉。M-10 单测至少 20 次真实唤醒，1.5 秒单列体验目标。E27 同一批获准样本用 0.80/0.85/0.90 三档，注册与验证录音分开；记录同人、异人试验数、误识和拒识分子分母及选档理由。

## Day01–Day10 开发安排

| 日期 | 动手做什么 | 当天交付与通过标准 |
| --- | --- | --- |
| **Day01** | 冻结语音、来电、轮次、状态和声纹契约；核对权重、测试音频许可、演示设备及教师备选 | 可跑固定 `partial/final`、离线、取消和声纹通用模式样例；版本清单有来源和校验规则 |
| **Day02 · G1** | WebRTC 回声、会话创建/终止、设备 Mock 鉴权；准备 HTTPS 下的麦克风测试 | 回声与会话清理能复跑，授权和异常回执可供成员 1 验证，无需真实模型 |
| **Day03** | 接入规范化音频、VAD 与真实 SenseVoice；用短句覆盖停顿、否定和数字，预留手动分段 | 提交端点和转写样例，避免误确认；`partial` 对业务无副作用。按实际设备调整静音条件 |
| **Day04** | 同机常驻 Matcha 与 HiFi-GAN v2，记录 TTS 首块，验证插话；跑通真实 CAM++ 注册、提取、比对及回退 | 平板能消费语音音频样例，注册和验证短句分离，低置信没有解锁；参加全员共建 |
| **Day05 · G2** | 同机同负载接真实唤醒与问答，测直接/复杂各段和平板实际出声；必要时比较获准云备选 | 中间证据可区分唤醒回应与完整问答；首包不是扬声器开播，记录失败和当前配置 |
| **Day06** | WS 接成员 3 的真实来电事件，核对重复、过期和重连 | 同一 `call_id` 不重复播报；离线结果回到业务层。字幕可作为独立可选任务，不阻断主线 |
| **Day07 · G3** | 用真机接收提醒、播放、收口头确认；演练设备离线及重连等转单输入 | 对应 E06/E07 的语音与来电证据，工单由成员 3 实际生成，记录事件时间和故障模式 |
| **Day08** | 对获准样本运行三档真实 CAM++，测试唯一候选、低置信、冲突、重叠语音与换绑 | E27 表含模型、样本数、分子分母、指标、阈值理由和回退；真实测试向量按约仅临时本地使用 |
| **Day09 · G4** | 在指定设备采集 ≥60 轮问答与单独 ≥20 次唤醒；跑 E02/E03/E21–E23 降级、插话及迟到音频 | 报整体、直接与复杂 P95，列失败/超时和预热状态；报告 M-02、M-10 分开取证，保留实测配置 |
| **Day10 · G5** | 演示真实问答和来电，核对设备、声音和候选提交，交最终报告 | M-02 问答 P95 ≤2 秒，M-10 独立提交；失败时如实说明慢段与样本，项目负责人决定验收处置 |

## 联调、提交与最后交接

- 建议分支 `feat/voice-rtc-session`、`feat/voice-local-asr`、`feat/voice-tts-playback`、`feat/voice-cam-verification`。短 PR 按同伴评审、CI 与 squash 规则合入。跨真实设备和 Mock 的日志包含运行模式、版本和遮罩后的关联标识。
- 最终交付运行配置与校验清单、唤醒和语音时序表、M-02/M-10、E27 阈值表、RTC/WS 会话及 E01–E03/E21–E23 证据。音频样本按授权使用，临时录音遵守 PRD 72 小时上限，报告保留统计而非原声。
