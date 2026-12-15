# turn_id 语义冻结说明（E10-D 统一来源事件标识·语音侧）

状态：**已冻结**（成员3 Care 域裁决 2026-12-15，成员4 语音域冻结）。
变更控制：本文 §1 任一条语义改动＝契约改动，需成员1＋Care＋语音三方签认，
并同步 `contracts/events.json` 快照与回归测试；`events.json` 现有语音契约不改。

## 1. 冻结语义（voice/runtime.py `_emit_transcript`）

1. **服务端签发**：turn_id 由 companion 语音运行时赋值，格式 `{session_id}-{turn_seq}`；
   客户端（平板）只relay，不签发。
2. **partial 开句**：`asr_partial` 在当前句已闭或无句时开启新句（seq+1）；
   同句后续 partial 复用同一 turn_id。
3. **final 复用并闭句**：`asr_final` 复用当前句 turn_id 后置闭句标记；
   无 partial 直达 final 同样签发（开句+闭句一步完成）。
4. **取消即弃、不复用**：`speech.cancel.v1` 登记的 turn_id（含 asr_turn_id）
   之后晚到的 partial/final 一律丢弃，不下发平板、不进对话、不触发任何写操作；
   取消不回收序号，下一句用新 turn_id。
5. **会话级**：session_id 随设备连接/绑定版本新建；重连后复述同一句话＝新 turn_id＝
   新事件。去重粒度是"一次事件报告"，不是"一位长者一天"。
6. **契约形状**：turn_id 满足 `^[A-Za-z0-9_-]{1,64}$`；信封固定为
   `speech.transcript.v1` v1，payload 键集合 `{turn_id, kind, text, confidence}`。
7. **partial 不写库**：partial 只更新界面；写操作只接受 final＋已确定 elder_id
   （AGENTS.md 硬规则2，消费方 dialogue/care 负责闸口）。

回归测试：`src/companion/tests/test_voice_turn_id_frozen.py`（5 例）＋
既有 `test_voice_runtime_day03.py::test_transcript_turn_id_sharing`、
`test_voice_playback_day04.py` 取消两例。

## 2. 各链路 source_event_id 取值（与成员3 裁决一致）

| 链路 | 取值 | 说明 |
| --- | --- | --- |
| 话语来源（求助/敏感/健康主诉） | 服务端 turn_id | 平板 relay 定稿帧 turn_id 进 DialogueIn/HealthIn |
| 健康调度外呼 | 该次业务外呼 call_id | 同一事件重试沿用原标识 |
| 漏服升级 | reminder_id | 现状不变（care/missed_dose.py） |
| 无上下文手动健康采集 | NULL | 工单回退 `health_{record_id}` |

标识传递现状：平板 `frontend/pad/js/voice.js` 定稿队列保留服务端 turn_id，
`api.js` DialogueIn 携带 → dialogue/port.py 已用作 source_event_id。
HealthIn 字段由成员3 PR 增加后，平板健康入口按同口径 relay。

## 3. 信任边界与待接线项

- source_event_id **只做业务关联，不做授权依据**；授权仍走四层身份锚点与
  runtime 注入的 elder_id；禁止跨长者关联（care 校验）。
- **核验缺口（待成员2 接线）**：DialogueIn.turn_id 目前由平板 relay、dialogue 未
  对照语音会话登记簿核验。冻结口径要求"服务端签发并核验"：语音域承诺在
  SpeechRuntime 暴露按 (device_id, session_id) 查询已签发 turn 的只读登记簿；
  dialogue 域（成员2）在 device actor 路径上对照核验，核验失败按未确认来源
  降级（不得据此写个人健康/记忆）。接线 PR 由成员2 发起、语音域配合。
- partial、未确认身份、被取消语音结果不得触发个人健康写入（硬规则2/3）。

## 4. 联调顺序

1. 成员3 F2/F3 修复 PR 合入（话语→健康写入 403 解除）；
2. 成员1 迁移：health_records.source_event_id 可空 String(64)＋非空唯一索引；
3. 成员3 Care 去重升级（单事件单工单、红>敏感>求助、不降级、关闭单迟到红色重开人工）；
4. 成员2 真实工单工具接入（build_dialogue_port 默认 InMemoryWorkOrderTool 替换）＋§3 核验；
5. 成员4 配合端到端：复合话语"快来帮我，我胸口疼"→恰好一张 red health_alert 单。

演示库兜底行（health_demo_01.thread_id='seed-demo-01'）在 F2 合入并重灌前保留。