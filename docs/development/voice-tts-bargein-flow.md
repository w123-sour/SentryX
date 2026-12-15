# 语音播报并发与打断策略（F4 修复 + 2026-12-15 裁决）

面向：成员 1/2/3 联调与评审参考。语音域（成员 4）维护。
关联：`scripts/voice_signaling_service.py`、`frontend/pad/js/voice.js`、
`src/companion/tests/test_voice_tts_concurrency.py`、`scripts/test_pad_bargein.mjs`。

## 1. 背景与裁决

- **F4 缺陷**：8765 每连接 WS 接收循环曾 `await` 整段出网合成。前句未缓存时，
  同连接后续缓存句被拖到实测 **19.5s**；`stopped` 回待机、`hangup` 挂断、重连协商同样排队。
- **成员 4 转达的疑问**：修了之后是否"长者不管说什么都会打断"？环境噪声/旁人说话
  会不会导致一句完整回复都播不完？
- **裁决（2026-12-15，用户）**：修 F4；同时把打断策略收紧为
  **播放期间只认唤醒词打断**，新回复排队等当前句播完，避免回复期间反复被打断。
- 结论先行：F4 修的是**服务器消息排队**，不是打断策略；打断策略由平板侧决定，
  本次单独收紧。ASR 音频走 WebRTC 音轨，**从来不受合成排队影响**。

## 2. 修复后流程（按时间序）

1. 长者说话 → WebRTC 音轨 → FunASR 流式转写（独立通道，合成不阻塞它）。
2. 定稿文本 → dialogue 生成回复 → 平板 `speakReply(text, turnId)`。
3. 平板判断：**未在播放且未等音频** → 立即发 `{type:"tts"}` 请求；
   **播放中或等音频中** → 入排队（上限 3 条，超限丢最旧），**不打断**。
4. 8765 收到 tts：起 per-turn task 合成（云端并发上限 3；缓存命中不占配额）；
   接收循环继续处理 stopped / hangup / offer / 新 tts。
5. 同连接新 tts 请求 = 平板已推进到新回复：取消未完成旧 task（stale 音频不发）。
6. 音频回推 → 平板**完整播完** → 回执 `speech.playback.v1 completed=true`
   → 出队下一条回复接续播报。
7. 打断入口仅三个：**唤醒词**（唯一语音入口，含等音频期间）、手动开始对话、手动退出。
   打断即作废排队回复，防止播陈旧答案。
8. `stopped` → 8765 立即取消合成 task 并回待机（待机音频只进 KWS）；
   `hangup`/断线 → 立即取消 task 并销毁房间/会话。

## 3. 改了什么 / 没改什么

| 改动 | 内容 |
| --- | --- |
| 8765 合成模型 | per-turn task＋跨连接并发上限 3＋stale 取消＋stopped/hangup/断线取消 |
| 平板打断策略 | 播放/等音频期间新回复排队（上限 3）；仅唤醒词/手动可打断；唤醒覆盖等音频期间 |
| 回归 | python 3 例（不阻塞/stale 丢弃/并发上限与缓存跳过）＋node 4 例（排队/唤醒打断/等音频打断/上限丢最旧） |

| 未改 | 说明 |
| --- | --- |
| turn_id 语义与来源核验登记簿 | 冻结口径不变（`voice-turn-id-frozen.md`） |
| 契约事件 | openapi/events 快照零变更；回执格式不变 |
| ASR 音频路径 | WebRTC 音轨独立，修前修后都不被合成阻塞 |
| TTS 7s 超时本地回退、脱敏、缓存键 | 现状保留；本地回退无口型为既有取舍 |
| 环境噪声防线 | 待机只进 KWS、空定稿丢弃、VAD 800ms、定稿防抖，全部保留 |

## 4. 风险与缓解

| 风险 | 缓解 |
| --- | --- |
| edge-tts 云端限流 | 跨连接并发上限 3；缓存命中不出网；失败回 `tts_error` → 平板本地合成兜底 |
| 排队回复陈旧（长者已换话题） | 唤醒/手动打断作废整队；上限 3 丢最旧 |
| 播放期间长者说话不用唤醒词 | 回复排队、播完再答（时延=当前句剩余时长）；取舍=保证每句完整播完 |
| 取消与发送竞态（task 恰在完成瞬间被取消） | 窗口极小；平板迟到音频丢弃双保险 |
| 跨连接同文本重复合成 | 锁内二次检查＋`.part` 原子替换，仅浪费一次合成，不损坏缓存 |
| 本地回退无口型 | 既有取舍，未改变；演示优先用预生成缓存句 |

## 5. 回归与复测

- 门禁：pytest 全量 78.34%（阈值 70）、ruff/format/mypy(214)/契约 `--check` 全绿；
  `node --test scripts/test_pad_bargein.mjs scripts/test_pad_medication.mjs` 8/8。
- 合入后真测（2026-12-15 15:01，dev c025f96，`f4_retest.py` 留存 workspace）：

  | 项 | 修复前基线 | 合入后实测 |
  | --- | --- | --- |
  | 单轮缓存句首包 | 45ms | 50.0ms |
  | 未缓存句在途时后续缓存句 | 19538ms | 5.2ms（首轮 499.2ms，均 <1s） |
  | stopped 取消在途合成后缓存句 | 排队至合成结束 | 5.1ms |
  | 合成中 hangup（8765 断连） | 排队至合成结束 | 1.7ms |

  复测时 edge-tts 出网不可达，未缓存句走出网超时/失败路径，恰好验证"在途合成
  不阻塞控制面与后续缓存句"；平板侧 ws 关闭传播不在本项口径（close_code=null，
  既有行为，非 F4 引入）。

## 6. 对其他成员的影响

- **零契约变更**：dialogue/care/platform 无需改代码；工单/健康/日报链路不受影响。
- 演示口径放宽：多轮连续对话不再需要"单轮固定句"纪律；排队回复顺序播完。
- 联调注意：播放期间插入的新话语会在当前句播完后才得到回复，属预期行为，不是丢话。

## 7. 真机复发与根因（2026-12-15 下午，已修）

- **现象**：真机上助手回复期间任何说话声仍打断，"播放期间只认唤醒词"看似未实现。
- **根因（不是策略代码错）**：`/pad` 挂载的是 `frontend/pad/dist` **静态副本**
  （`scripts/build_pad.py` 纯复制）。#172 改的是 `frontend/pad/js/voice.js` 源码，
  但 dist 最后一次构建停在 12/14（#172 合入前）；手动 uvicorn 启动 companion 不经过
  dev.ps1 的自动重建。平板实际加载的旧 `voice.js` 里 `speakReply` 开头就是
  `cancelSpeech('interrupted')`——**每条新定稿（旁人说话、甚至助手自己的回声被收音）
  都会先打断当前句**，与用户观察完全一致。源码策略本身正确（排队逻辑在、node 回归绿）。
- **修复**：
  1. 重建 dist（`python scripts/build_pad.py`），合入的策略立即真正生效；
  2. **防复发**：build_pad.py 给 dist 内 `index.html` 的 js/css 引用与 JS 模块相对
     import 统一追加 `?v=<内容指纹>`（sha256 前 12 位）。内容不变指纹不变（命中缓存），
     内容一变 URL 必变（浏览器模块缓存必然失效）。只改 dist 副本，源码零改动；
  3. 回归：`src/companion/tests/test_build_pad.py` 3 例（dist 打标/源码不动、
     指纹稳定与内容变更失效、production 剔除演示凭证）。
- **纪律（全员）**：改完 pad 源码必须重建 dist；联调/演示发现"行为像旧版"，
  先查 dist 新鲜度再怀疑代码（已入 `demo-ops-guide.md` 故障速查）。
- **口径澄清**：待机类词（"关闭/待机"等，dialogue 返回 `client_action=standby`）
  走 `stopVoice` 打断并回待机，属用户允许的打断入口；其确认回复以文字气泡呈现，
  音频随打断作废（既有行为）。用药外呼弹窗打断播报属系统主动事件，不在语音打断口径内。

## 8. 半双工静默期（2026-12-15 二次裁决，覆盖 §7 末条口径）

**裁决原文口径**：回复期间（含等合成音频）除唤醒词与转待机词外，其余声音不转写、
不上屏、不送后端、不排队；对话文字页冻结在当前回复；播完才听下一句；
**系统主动播报（用药/来电/健康采集）也要打断当前回复并排最前**；
**被打断回复的未播部分不入会话记忆**。

### 8.1 流程（按时间序）

1. 平板发起回复 `startReply` → 发内部帧 `{type:'reply_gate', on:true}`；
   8765 置 `session.reply_gated=True`、`awake=False`、`asr.muted=True`、重建 KWS 流。
   此后音频**只进 KWS**（词表含唤醒词＋转待机词），不进 ASR、不做声纹、不落盘。
2. 静默期命中**唤醒词** → 8765 发 `wake` 帧、解除闸门、`asr.restart(drop_pending=True)`
   丢弃环境音缓冲；平板 `handleWake` 停播报、恢复普通收音。
3. 静默期命中**转待机词** → 8765 发 `wake{standby:true}`、保持待机；平板停播报回 idle。
   待机期（非静默期）说待机词**不唤醒**，保持待机。
4. 回复播完 `finishPlayback` → 发 `reply_gate{on:false, resume:mode==='dialogue'}`；
   8765 解除闸门并重开 ASR（丢缓冲）；平板恢复收音。静默期晚到的同 turn 尾句由
   平板 `gateTurns` 集合二次作废，见到新 turn 才恢复。
5. **主动播报抢占**：`speakReply(..., {priority:'proactive'})` 遇普通回复播放中 →
   `cancelSpeech('interrupted')` 后立即播；遇主动播报播放中 → `unshift` 排最前不互断。
   普通回复（含手动文字）仍排队等播完（上限 3 丢最旧）。
6. **记忆截断**：dialogue 轮次落历史时登记 `turn_id→(thread, 全文)`；companion 收到
   `speech.playback.v1` 回执：`completed=true` 保留全文；`false` 按
   `played_ms × 4.5 字/秒`（zh-CN TTS 估算口径）换算已听字数，**按句粒度**截断
   assistant 文本（`ThreadRegistry.amend_last_assistant`，仅末轮仍是该 turn 才改）。

### 8.2 改了什么

- `frontend/pad/js/voice.js`：静默期转写闸门＋`gateTurns` 尾句作废＋`reply_gate` 帧＋
  主动抢占/插队＋待机词入口；`main.js` 六处系统播报标 `proactive`。
- `scripts/voice_signaling_service.py`：`Session.reply_gated`、`FunAsrBridge.muted`、
  `restart(drop_pending)`、`_reply_gate`、`_gate_wake` 双词表分支；
  `scripts/fixtures/kws_keywords.txt` 增补 11 个转待机词（拼音 token）。
- `src/companion/dialogue/port.py`／`s2.py`：播放回执截断（`REPLY_CHARS_PER_SEC=4.5`、
  `_heard_prefix` 按句截断、`ConversationTurn.turn_id` 仅内部定位不出网）。
- `src/companion/main.py`（**高风险装配文件**）：`on_playback` 换 `_on_playback_receipt`
  （证据落盘＋截断），`create_app` 末尾登记最终 dialogue 端口。

### 8.3 风险与缓解

- **KWS 短词误触发**：关闭/退出/回去等双字词比四字唤醒词更易被电视音误命中；
  仅静默期生效（待机期已过滤），阈值沿用 0.25 不自改；误触发后果＝提前回待机，
  唤醒词可随时叫回，不产生写操作。真机批恢复后需专项观察误触发率。
- **记忆截断是估算**：回执只带 played_ms 不带字边界，4.5 字/秒为估算口径，
  按句取整保证不留半句；误差≤一句。长期记忆（memory_chunks）不受影响——
  它只由显式"记住…"句式写入，本就不含播报全文。
- **双闸冗余**：服务端闸 ASR、平板闸显示/送后端；旧 dist 或服务端旧版时至少一层生效。
  改 pad 源码后必须重建 dist（§7 纪律）。
- **主动抢占打断普通回复**：被抢占回复未播部分按 §8.1-6 截断记忆；排队中的普通
  回复随打断作废（沿用 #172 口径）。

### 8.4 回归

- node：`scripts/test_pad_bargein.mjs` 新增 6 例（闸门帧/环境音丢弃/唤醒词 final 兜底/
  待机词回 idle/尾句作废/主动抢占插队），合计 15 例全绿。
- pytest：`test_voice_reply_gate.py` 6 例＋`test_reply_gate_memory.py` 6 例；
  全量 78.72%（≥70% 门禁过）；ruff/format/mypy/契约 --check 全绿。

### 8.5 对其他成员的影响

- 成员2（dialogue）：`ConversationTurn` 增可选 `turn_id`、`ThreadRegistry` 增
  `amend_last_assistant`、`DialoguePort` 增 `apply_playback_receipt`；历史语义不变，
  仅打断轮次的 assistant 文本可能被截短。
- 成员1（平台/装配）：main.py 挂钩改动属高风险清单，需会审；契约零改动。
- 演示口径：回复期间旁人说话不再产生任何气泡/回复；喊"小伴小伴"立即接话，
  喊"关闭/退出/休息吧…"立即安静回待机。